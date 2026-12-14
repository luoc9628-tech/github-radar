import json
import os
import sqlite3
import tempfile
import unittest
import urllib.error
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import test_radar as fixtures
from radar.cli import main, run_lock
from radar.collector import Collector
from radar.db import Database
from radar.github import GitHubClient
from radar.reporting import create_report
from radar.scheduled import run_scheduled, scheduled_auth
from radar.util import stamp


class ScheduledTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.path = self.root / "data/radar.sqlite3"
        self.db = Database(self.path)
        self.config = json.loads((Path(__file__).resolve().parent.parent / "config/radar.json").read_text())
        self.config.update(queries=[], watchlist=[], detail_limit=0, min_request_interval=0)
        self.db.save_repo(fixtures.repo(), stamp(fixtures.NOW), "https://api.github.com/repositories/123")
        self.env = patch.dict(os.environ, {"GITHUB_TOKEN": "", "GH_TOKEN": ""})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.db.close()
        self.temp.cleanup()

    def run_job(self, **kwargs):
        return run_scheduled(self.db, self.path, self.root, self.config, now=kwargs.pop("now", fixtures.NOW), **kwargs)

    def fake_client(self, *args):
        return GitHubClient(self.db, "unit-test-only", opener=fixtures.Opener(), interval=0, now=lambda: fixtures.NOW)

    def fixed_collector(self, db, client, config):
        return Collector(db, client, config, now=lambda: fixtures.NOW)

    def test_missing_auth_preserves_history_and_reports(self):
        before = self.db.stats()
        factory = unittest.mock.Mock(side_effect=AssertionError("network must not run"))
        code, result = self.run_job(client_factory=factory)
        self.assertEqual(code, 3)
        self.assertEqual(result["status"], "blocked_missing_auth")
        self.assertEqual(self.db.stats(), before)
        factory.assert_not_called()
        self.assertFalse((self.root / "data/scheduled-state.json").exists())
        self.assertTrue((self.root / "logs/scheduled-latest.json").exists())

    def test_simulation_never_collects_or_marks_real_success(self):
        before = self.db.stats()
        with patch("radar.scheduled.Collector", side_effect=AssertionError("no simulated collection")):
            code, result = self.run_job(simulate=True)
        self.assertEqual(code, 0)
        self.assertEqual(result["status"], "simulated")
        for table in ("repositories", "star_snapshots", "observations", "activity"):
            self.assertEqual(self.db.stats()[table], before[table])
        state = json.loads((self.root / "data/scheduled-state.json").read_text())
        self.assertIn("last_simulation", state)
        self.assertNotIn("last_success", state)

    def test_same_day_simulation_is_byte_idempotent_for_reports(self):
        self.run_job(simulate=True)
        first = (self.root / "reports/daily/2026-11-11.md").read_bytes()
        before = self.db.stats()
        code, result = self.run_job(simulate=True)
        self.assertEqual((code, result["status"]), (0, "already_completed"))
        self.assertEqual(first, (self.root / "reports/daily/2026-11-11.md").read_bytes())
        self.assertEqual(self.db.stats(), before)

    def test_real_success_then_duplicate_does_not_call_api(self):
        with patch.dict(os.environ, {"GITHUB_TOKEN": "unit-test-only"}), patch("radar.scheduled.Collector", side_effect=self.fixed_collector):
            code, result = self.run_job(client_factory=self.fake_client)
        self.assertEqual((code, result["status"]), (0, "ok"))
        before = self.db.stats()
        factory = unittest.mock.Mock(side_effect=AssertionError("duplicate network"))
        code, result = self.run_job(client_factory=factory)
        self.assertEqual((code, result["status"]), (0, "already_completed"))
        self.assertEqual(self.db.stats(), before)
        factory.assert_not_called()

    def test_simulation_does_not_suppress_real_collection(self):
        self.run_job(simulate=True)
        factory = unittest.mock.Mock(side_effect=self.fake_client)
        with patch.dict(os.environ, {"GITHUB_TOKEN": "unit-test-only"}), patch("radar.scheduled.Collector", side_effect=self.fixed_collector):
            code, result = self.run_job(client_factory=factory)
        self.assertEqual((code, result["status"]), (0, "ok"))
        factory.assert_called_once()

    def test_sunday_decision_uses_shanghai_not_utc(self):
        # UTC Saturday 17:00 is Shanghai Sunday 01:00.
        now = datetime(2026, 11, 14, 17, tzinfo=timezone.utc)
        code, result = self.run_job(simulate=True, now=now)
        self.assertEqual(code, 0)
        self.assertTrue(result["weekly_due"])
        self.assertEqual(result["local_date"], "2026-11-15")
        self.assertEqual(len(result["reports"]), 2)
        self.assertTrue((self.root / "reports/weekly/2026-W46.md").exists())

    def test_weekday_generates_daily_only(self):
        code, result = self.run_job(simulate=True)
        self.assertEqual(code, 0)
        self.assertFalse(result["weekly_due"])
        self.assertEqual(len(result["reports"]), 1)

    def test_manual_run_before_utc_midnight_does_not_skip_nine_am(self):
        first_time = datetime(2026, 11, 11, 17, tzinfo=timezone.utc)
        nine_am = datetime(2026, 11, 12, 1, tzinfo=timezone.utc)
        _, first = self.run_job(simulate=True, now=first_time)
        code, second = self.run_job(simulate=True, now=nine_am)
        self.assertEqual(first["local_date"], second["local_date"])
        self.assertNotEqual(first["utc_date"], second["utc_date"])
        self.assertEqual((code, second["status"]), (0, "simulated"))
        self.assertTrue(second["reports"][0]["path"].endswith("2026-11-12.md"))

    def test_api_failure_retains_reports_and_can_retry(self):
        create_report(self.db, self.root, "daily", self.config, fixtures.NOW)
        report_path = self.root / "reports/daily/2026-11-11.md"
        original = report_path.read_bytes()
        before = self.db.stats()
        self.config["queries"] = [{"name": "test", "terms": "agent", "stars": ">=20", "sort": "stars"}]
        def broken_factory(*args):
            replies = [fixtures.http_error(503, body=b"sensitive-body-unit-test-only") for _ in range(4)]
            return GitHubClient(self.db, "unit-test-only", opener=fixtures.Opener(*replies), interval=0,
                sleep=lambda _: None, now=lambda: fixtures.NOW)
        with patch.dict(os.environ, {"GITHUB_TOKEN": "unit-test-only"}), patch("radar.scheduled.Collector", side_effect=self.fixed_collector):
            code, result = self.run_job(client_factory=broken_factory)
        self.assertEqual((code, result["status"]), (2, "collection_partial"))
        self.assertEqual(report_path.read_bytes(), original)
        self.assertEqual(self.db.stats(), before)
        self.assertNotIn("unit-test-only", (self.root / "logs/scheduled-latest.json").read_text())
        self.assertFalse((self.root / "data/scheduled-state.json").exists())
        # A later retry completes against the very same existing database.
        self.config["queries"] = []
        with patch.dict(os.environ, {"GITHUB_TOKEN": "unit-test-only"}), patch("radar.scheduled.Collector", side_effect=self.fixed_collector):
            code, result = self.run_job(client_factory=self.fake_client)
        self.assertEqual((code, result["status"]), (0, "ok"))

    def test_backup_contains_original_wal_data(self):
        code, result = self.run_job(simulate=True)
        self.assertEqual(code, 0)
        backup = sqlite3.connect(result["backup"])
        self.assertEqual(backup.execute("SELECT COUNT(*) FROM star_snapshots").fetchone()[0], 1)
        self.assertEqual(backup.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        backup.close()

    def test_bad_existing_report_stops_before_collection(self):
        create_report(self.db, self.root, "daily", self.config, fixtures.NOW)
        target = self.root / "reports/daily/2026-11-11.md"
        target.write_text("tampered")
        with patch("radar.scheduled.Collector", side_effect=AssertionError("do not collect")):
            code, result = self.run_job(simulate=True)
        self.assertEqual((code, result["status"]), (1, "verification_failed_before_collection"))
        self.assertEqual(target.read_text(), "tampered")

    def test_process_lock_prevents_overlapping_writers(self):
        with run_lock(self.path):
            with self.assertRaises(RuntimeError):
                with run_lock(self.path):
                    self.fail("second writer acquired lock")
        with run_lock(self.path):
            pass

    def test_missing_database_is_not_silently_initialized(self):
        (self.root / "config").mkdir()
        (self.root / "config/radar.json").write_text(json.dumps(self.config))
        missing = self.root / "data/never-created.sqlite3"
        code = main(["--root", str(self.root), "--db", str(missing), "scheduled"])
        self.assertEqual(code, 1)
        self.assertFalse(missing.exists())

    def test_keychain_read_is_opt_in_and_never_passes_secret_as_argument(self):
        with patch("radar.scheduled.subprocess.run") as run:
            self.assertEqual(scheduled_auth(False), (None, "missing"))
            run.assert_not_called()
        with patch("radar.scheduled.sys.platform", "darwin"), patch("radar.scheduled.subprocess.run") as run:
            run.return_value = unittest.mock.Mock(returncode=0, stdout=b"unit-test-only\n")
            self.assertEqual(scheduled_auth(True), ("unit-test-only", "macos_keychain"))
            self.assertNotIn("unit-test-only", str(run.call_args.args))

    def test_environment_has_priority_over_keychain(self):
        with patch.dict(os.environ, {"GITHUB_TOKEN": "from-environment", "GH_TOKEN": "fallback"}), patch("radar.scheduled.subprocess.run") as run:
            self.assertEqual(scheduled_auth(True), ("from-environment", "environment"))
            run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
