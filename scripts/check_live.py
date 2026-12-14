"""Optional three-repository, read-only live spot check; writes an audit JSON.

No snapshots are changed. Later star counts may naturally differ from a report.
Run from project root: python3 scripts/check_live.py
"""
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from radar.db import Database
from radar.github import APIError, GitHubClient
from radar.util import stamp


def main():
    db = Database(ROOT / "data/radar.sqlite3")
    try:
        row = db.conn.execute("SELECT * FROM reports WHERE kind='daily' ORDER BY generated_at DESC LIMIT 1").fetchone()
        if not row:
            print("No daily report available")
            return 1
        manifest = json.loads(row["manifest"])
        if not manifest:
            print("Daily report has no eligible items")
            return 1
        # One low-star project, one high-star project, one mature project if available.
        picks = [min(manifest, key=lambda i: i["stars"]), max(manifest, key=lambda i: i["stars"])]
        picks.extend([i for i in manifest if i["mature"]][:1])
        client = GitHubClient(db, os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN"), max_requests=3, max_wait=1)
        results = []
        for item in {i["id"]: i for i in picks}.values():
            try:
                response = client.get("/repositories/%s" % item["id"])
                raw = response.data
                results.append({"id": item["id"], "name": raw["full_name"], "report_stars": item["stars"],
                    "live_stars": raw["stargazers_count"], "report_observed_at": item["observed_at"],
                    "checked_at": response.checked_at, "created_at_matches": raw["created_at"] == item["created_at"],
                    "stable_id_matches": raw["id"] == item["id"], "language_matches": raw["language"] == item["language"],
                    "source": "https://api.github.com/repositories/%s" % item["id"]})
            except APIError as error:
                results.append({"id": item["id"], "error": str(error)})
        result = {"checked_at": stamp(), "report": row["path"], "results": results,
                  "note": "复核发生于报告观测之后，Star差异属于不同时间的实测，不会回写快照或编造历史"}
        (ROOT / "docs/live-check.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(result, ensure_ascii=False))
        return 1 if any(i.get("error") or not i.get("stable_id_matches") or not i.get("created_at_matches") or not i.get("language_matches") for i in results) else 0
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
