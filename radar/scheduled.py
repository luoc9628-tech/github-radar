"""Unattended orchestration around the existing, validated collector and reports."""
import json
import logging
import os
import sqlite3
import subprocess
import sys
import tempfile
from datetime import timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from .collector import Collector
from .github import GitHubClient
from .reporting import create_report, verify_reports
from .util import digest, dumps, redact, stamp, utcnow

LOG = logging.getLogger(__name__)
SHANGHAI = ZoneInfo("Asia/Shanghai")


def atomic_json(path, payload):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".scheduled-", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(dumps(payload) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def scheduled_auth(use_keychain=False):
    """Read credentials into memory, never put them in a command argument or file."""
    for name in ("GITHUB_TOKEN", "GH_TOKEN"):
        value = os.environ.get(name, "").strip()
        if value:
            return value, "environment"
    if use_keychain and sys.platform == "darwin":
        try:
            result = subprocess.run([
                "/usr/bin/security", "find-generic-password", "-s", "GitHub-Radar",
                "-a", "github-token", "-w"], stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=10, check=False)
            if result.returncode == 0:
                value = result.stdout.decode("utf-8").strip()
                if value:
                    return value, "macos_keychain"
        except (OSError, UnicodeError, subprocess.TimeoutExpired):
            pass
    return None, "missing"


def backup_before_run(db, root, local_day):
    """SQLite online backup includes committed WAL; never overwrites today's backup."""
    target = Path(root) / "data/backups" / (local_day + ".before.sqlite3")
    if target.exists():
        return str(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".backup-", dir=str(target.parent))
    os.close(fd)
    try:
        destination = sqlite3.connect(temporary)
        try:
            db.conn.backup(destination)
            if destination.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise RuntimeError("backup_integrity_failed")
        finally:
            destination.close()
        os.replace(temporary, target)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return str(target)


def run_scheduled(db, db_path, root, config, simulate=False, use_keychain=False,
                  now=None, client_factory=GitHubClient):
    """Caller holds the existing database process lock for the entire pipeline.

    Simulation uses existing evidence only, never collects or invents observations,
    and has a checkpoint separate from actual successful daily collection.
    """
    now = (now or utcnow()).astimezone(timezone.utc)
    root, db_path = Path(root).resolve(), Path(db_path).resolve()
    local = now.astimezone(SHANGHAI)
    local_day = local.date().isoformat()
    utc_day = now.date().isoformat()
    weekly_due = local.weekday() == 6
    state_path = root / "data/scheduled-state.json"
    state_key = "last_simulation" if simulate else "last_success"
    summary = {"started_at": stamp(now), "local_date": local_day, "utc_date": utc_day, "timezone": "Asia/Shanghai",
               "db_path": str(db_path), "simulation": simulate, "weekly_due": weekly_due,
               "status": "running", "counts_before": db.stats(), "reports": []}
    auth = None

    def finish(status, code):
        summary.update(status=status, exit_code=code, finished_at=stamp(), counts_after=db.stats())
        # Defense in depth: no actual credential is ever serialized, even on errors.
        safe = redact(summary, auth or "")
        atomic_json(root / "logs/scheduled-latest.json", safe)
        LOG.log(logging.INFO if code == 0 else logging.ERROR,
                "scheduled status=%s local_date=%s simulation=%s exit_code=%s", status, local_day, simulate, code)
        return code, safe

    try:
        summary["verification_before"] = verify_reports(db, root)
        if not summary["verification_before"]["ok"]:
            return finish("verification_failed_before_collection", 1)
        state = json.loads(state_path.read_text(encoding="utf-8")) if state_path.exists() else {"version": 1}
        if not isinstance(state, dict) or state.get("version") != 1:
            return finish("invalid_checkpoint", 1)
        previous = state.get(state_key, {})
        expected_kinds = ["daily", "weekly"] if weekly_due else ["daily"]
        if (previous.get("local_date") == local_day and previous.get("utc_date") == utc_day
                and previous.get("db_path") == str(db_path)
                and previous.get("config_hash") == digest(config)
                and previous.get("kinds") == expected_kinds):
            # Checkpoint is not sufficient if reports were deleted or replaced.
            saved = previous.get("report_hashes", {})
            current = {r["path"]: r["content_hash"] for r in db.conn.execute("SELECT path,content_hash FROM reports")}
            if saved and all(current.get(path) == checksum for path, checksum in saved.items()):
                summary["reports"] = previous["reports"]
                return finish("already_completed", 0)
        if not simulate:
            auth, source = scheduled_auth(use_keychain)
            summary["auth_source"] = source
            if not auth:
                summary["error"] = "缺少凭据，未访问API、未生成新快照、未覆盖报告；请按SECURITY.md自行配置"
                return finish("blocked_missing_auth", 3)
        else:
            summary["auth_source"] = "not_checked_in_offline_simulation"
        summary["backup"] = backup_before_run(db, root, local_day)
        if not simulate:
            client = client_factory(db, auth, config["max_requests"], config["max_wait_seconds"], config["min_request_interval"])
            collection = Collector(db, client, config).collect()
            summary["collection"] = collection
            if collection["status"] != "ok":
                summary["verification_after"] = verify_reports(db, root)
                # Keep existing reports and retain partial real collection for retry.
                return finish("collection_partial", 2)
        for kind in expected_kinds:
            summary["reports"].append(create_report(db, root, kind, config, now))
        summary["verification_after"] = verify_reports(db, root)
        if not summary["verification_after"]["ok"]:
            return finish("verification_failed_after_reports", 1)
        counts_after = db.stats()
        for table in ("repositories", "star_snapshots", "observations", "activity"):
            if counts_after[table] < summary["counts_before"][table]:
                return finish("unexpected_history_loss", 1)
        paths = {str(Path(r["path"]).relative_to(root)) for r in summary["reports"]}
        state[state_key] = {"local_date": local_day, "utc_date": utc_day, "db_path": str(db_path), "config_hash": digest(config),
            "kinds": expected_kinds, "reports": summary["reports"], "completed_at": stamp(),
            "report_hashes": {r["path"]: r["content_hash"] for r in db.conn.execute("SELECT path,content_hash FROM reports") if r["path"] in paths}}
        atomic_json(state_path, state)
        return finish("simulated" if simulate else "ok", 0)
    except Exception as error:
        # Do not leak arbitrary exception text (could include request headers/secrets).
        summary["error_type"] = type(error).__name__
        try:
            summary["verification_after"] = verify_reports(db, root)
        except Exception:
            summary["verification_after"] = {"ok": False, "errors": ["verification_unavailable"]}
        return finish("failed", 1)
