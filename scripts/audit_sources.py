"""Offline acceptance audit of current observations against original REST cache.

Run from the project root: python3 scripts/audit_sources.py
This does not create historical snapshots or access the network.
"""
import json
import sqlite3
from pathlib import Path


def main():
    root = Path(__file__).resolve().parent.parent
    db = sqlite3.connect(str(root / "data/radar.sqlite3"))
    db.row_factory = sqlite3.Row
    evidence = {}
    for row in db.execute("SELECT checked_at,payload FROM api_cache"):
        data = json.loads(row["payload"])
        items = data.get("items", [data]) if isinstance(data, dict) else []
        for item in items:
            if isinstance(item, dict) and "stargazers_count" in item:
                evidence[(item["id"], row["checked_at"])] = item
    matches, missing, errors = 0, 0, []
    for obs in db.execute("SELECT * FROM star_snapshots"):
        raw = evidence.get((obs["repo_id"], obs["observed_at"]))
        if not raw:
            missing += 1
        elif (raw["stargazers_count"], raw["forks_count"]) != (obs["stars"], obs["forks"]):
            errors.append("snapshot/source mismatch: %s" % obs["repo_id"])
        else:
            matches += 1
    # Cross-check report activity using stored, individual activity objects.
    checked_items = 0
    from datetime import datetime, timedelta
    def dt(value):
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    for report in db.execute("SELECT * FROM reports"):
        start = dt(report["generated_at"]) - timedelta(days=30)
        for item in json.loads(report["manifest"]):
            checked_items += 1
            counts = {"commits": 0, "issues": 0, "prs": 0, "releases": 0}
            for row in db.execute("SELECT * FROM activity WHERE repo_id=?", (item["id"],)):
                event = json.loads(row["payload"])
                if row["kind"] == "commits" and dt(event["date"]) >= start:
                    counts["commits"] += 1
                if row["kind"] == "issues" and dt(event["updated_at"]) >= start:
                    counts["prs" if event["type"] == "pr" else "issues"] += 1
                if row["kind"] == "releases" and event.get("published_at") and dt(event["published_at"]) >= start and not event.get("draft"):
                    counts["releases"] += 1
            if any(item["counts"][k] != value for k,value in counts.items()):
                errors.append("report/current activity mismatch: %s" % item["id"])
    result = {"snapshot_source_matches": matches, "snapshot_source_unavailable": missing,
              "activity_items_checked": checked_items, "errors": errors,
              "note": "缓存会被新采集替换；本脚本适合刚生成报告后的验收，长期历史请用 radar verify"}
    output = root / "docs/source-audit.json"
    output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False))
    db.close()
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
