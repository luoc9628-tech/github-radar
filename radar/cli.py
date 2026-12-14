import argparse
import json
import logging
import os
import sqlite3
import sys
from contextlib import contextmanager
from logging.handlers import RotatingFileHandler
from pathlib import Path

from . import __version__
from .collector import Collector
from .db import Database
from .github import GitHubClient
from .reporting import create_report, verify_reports
from .util import dumps

ROOT = Path(__file__).resolve().parent.parent


@contextmanager
def run_lock(db_path):
    # macOS/Linux advisory lock; process death releases it automatically.
    import fcntl
    path = Path(str(db_path) + ".lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as stream:
        try:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError("已有 GitHub-Radar 进程在操作此数据库") from None
        try:
            yield
        finally:
            fcntl.flock(stream, fcntl.LOCK_UN)


def main(argv=None):
    parser = argparse.ArgumentParser(description="GitHub-Radar：GitHub 开源情报 MVP")
    parser.add_argument("--version", action="version", version=__version__)
    parser.add_argument("--root", type=Path, default=ROOT if (ROOT / "pyproject.toml").is_file() and (ROOT / "config/radar.json").is_file() else Path.cwd(), help="配置、报告和日志根目录")
    parser.add_argument("--db", type=Path, default=None)
    sub = parser.add_subparsers(dest="command", required=True)
    collect = sub.add_parser("collect", help="采集并保存；部分完成返回2，可直接重跑恢复")
    run = sub.add_parser("run", help="采集后生成日报或周报")
    scheduled = sub.add_parser("scheduled", help="无人值守：认证采集、日报、周日周报、验证及同日去重")
    scheduled.add_argument("--simulate", action="store_true", help="离线模拟，仅使用已有真实数据，不标记实际采集成功")
    scheduled.add_argument("--keychain", action="store_true", help="环境变量缺失时只读查询macOS钥匙串中的GitHub-Radar凭据")
    for cmd in (collect, run):
        cmd.add_argument("--refresh", action="store_true", help="同日也重新验证元数据和证据")
        cmd.add_argument("--no-discovery", action="store_true", help="只更新已知仓库和观察名单")
        cmd.add_argument("--max-requests", type=int)
        cmd.add_argument("--candidate-limit", type=int)
        cmd.add_argument("--detail-limit", type=int)
        cmd.add_argument("--activity-pages", type=int)
    run.add_argument("--kind", choices=("daily", "weekly"), default="daily")
    report = sub.add_parser("report", help="离线生成中文报告")
    report.add_argument("--kind", choices=("daily", "weekly"), default="daily")
    sub.add_parser("status", help="查看数据库和最近采集状态")
    sub.add_parser("verify", help="核对报告关键数字、历史观测和数据库完整性")
    args = parser.parse_args(argv)
    args.root = args.root.resolve()
    db_path = args.db or Path(os.environ.get("RADAR_DB", str(args.root / "data/radar.sqlite3")))
    (args.root / "logs").mkdir(parents=True, exist_ok=True)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", handlers=[
        logging.StreamHandler(), RotatingFileHandler(args.root / "logs/radar.log", maxBytes=2_000_000, backupCount=3, encoding="utf-8")], force=True)
    db = None
    try:
        config_path = args.root / "config/radar.json"
        if not config_path.exists():
            packaged = Path(__file__).parent / "config/radar.json"
            config_path = packaged if packaged.is_file() else ROOT / "config/radar.json"
        config = json.loads(config_path.read_text(encoding="utf-8"))
        for key in ("max_requests", "candidate_limit", "detail_limit", "activity_pages"):
            override = getattr(args, key, None)
            if override is not None:
                if override < 1:
                    parser.error("--%s 必须大于0" % key.replace("_", "-"))
                config[key] = override
        with run_lock(db_path):
            if args.command == "scheduled" and not db_path.is_file():
                logging.error("scheduled 拒绝创建空数据库；请核对现有data/radar.sqlite3的绝对路径。")
                return 1
            db = Database(db_path)
            exit_code = 0
            if args.command == "scheduled":
                from .scheduled import run_scheduled
                exit_code, result = run_scheduled(db, db_path, args.root, config, args.simulate, args.keychain)
                print(dumps(result))
                return exit_code
            if args.command in ("collect", "run"):
                token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
                client = GitHubClient(db, token, config["max_requests"], config["max_wait_seconds"], config["min_request_interval"])
                result = Collector(db, client, config).collect(args.refresh, not args.no_discovery)
                print(dumps(result))
                exit_code = 0 if result["status"] == "ok" else 2
            if args.command in ("report", "run"):
                print(dumps(create_report(db, args.root, args.kind, config)))
            elif args.command == "status":
                latest = db.conn.execute("SELECT * FROM runs ORDER BY id DESC LIMIT 1").fetchone()
                print(dumps({**db.stats(), "last_run": dict(latest) if latest else None}))
            elif args.command == "verify":
                result = verify_reports(db, args.root)
                print(dumps(result))
                exit_code = 0 if result["ok"] else 1
            return exit_code
    except (RuntimeError, OSError, ValueError, KeyError, sqlite3.Error) as error:
        # Never print arbitrary exception text, which might contain environment secrets.
        logging.error("运行失败 (%s)。请检查配置、路径、锁与数据库权限；未输出凭据。", type(error).__name__)
        return 1
    finally:
        if db:
            db.close()


if __name__ == "__main__":
    sys.exit(main())
