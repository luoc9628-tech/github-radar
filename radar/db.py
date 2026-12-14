import json
import sqlite3
from pathlib import Path

from .util import dumps, stamp

SCHEMA = """
PRAGMA foreign_keys=ON;
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS repositories (
 id INTEGER PRIMARY KEY, full_name TEXT NOT NULL, metadata TEXT NOT NULL,
 observed_at TEXT NOT NULL, source TEXT NOT NULL, discovery TEXT NOT NULL DEFAULT '[]',
 watched INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS repos_name ON repositories(full_name);
CREATE TABLE IF NOT EXISTS observations (
 repo_id INTEGER NOT NULL REFERENCES repositories(id), observed_at TEXT NOT NULL,
 day TEXT NOT NULL, stars INTEGER NOT NULL CHECK(stars>=0), forks INTEGER NOT NULL,
 source TEXT NOT NULL, PRIMARY KEY(repo_id, observed_at)
);
CREATE TABLE IF NOT EXISTS star_snapshots (
 repo_id INTEGER NOT NULL REFERENCES repositories(id), day TEXT NOT NULL,
 observed_at TEXT NOT NULL, stars INTEGER NOT NULL CHECK(stars>=0), forks INTEGER NOT NULL,
 source TEXT NOT NULL, PRIMARY KEY(repo_id, day)
);
CREATE TABLE IF NOT EXISTS api_cache (
 url TEXT PRIMARY KEY, etag TEXT, payload TEXT NOT NULL, headers TEXT NOT NULL,
 checked_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS details (
 repo_id INTEGER NOT NULL REFERENCES repositories(id), kind TEXT NOT NULL,
 payload TEXT NOT NULL, fetched_at TEXT NOT NULL, complete INTEGER NOT NULL,
 PRIMARY KEY(repo_id,kind)
);
CREATE TABLE IF NOT EXISTS activity (
 repo_id INTEGER NOT NULL REFERENCES repositories(id), kind TEXT NOT NULL,
 item_id TEXT NOT NULL, occurred_at TEXT, updated_at TEXT, payload TEXT NOT NULL,
 PRIMARY KEY(repo_id,kind,item_id)
);
CREATE INDEX IF NOT EXISTS activity_window ON activity(repo_id,kind,updated_at);
CREATE TABLE IF NOT EXISTS runs (
 id INTEGER PRIMARY KEY, started_at TEXT NOT NULL, finished_at TEXT,
 status TEXT NOT NULL, summary TEXT
);
CREATE TABLE IF NOT EXISTS reports (
 path TEXT PRIMARY KEY, kind TEXT NOT NULL, generated_at TEXT NOT NULL,
 content_hash TEXT NOT NULL, manifest TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS recommendations (
 kind TEXT NOT NULL, repo_id INTEGER NOT NULL REFERENCES repositories(id),
 path TEXT NOT NULL REFERENCES reports(path), observed_at TEXT NOT NULL,
 fingerprint TEXT NOT NULL, PRIMARY KEY(kind,repo_id,path)
);
PRAGMA user_version=1;
"""


class Database:
    def __init__(self, path):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(path), timeout=15)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)

    def close(self):
        self.conn.close()

    def save_repo(self, metadata, observed_at, source, discovery=None, watched=False):
        # Only repository metadata is retained; no permissions, owner objects or clone tokens.
        keys = ("id", "node_id", "full_name", "html_url", "description", "created_at", "updated_at",
                "pushed_at", "stargazers_count", "forks_count", "language", "topics", "license",
                "archived", "disabled", "fork", "default_branch", "size", "open_issues_count")
        meta = {k: metadata.get(k) for k in keys}
        existing = self.conn.execute("SELECT discovery,watched FROM repositories WHERE id=?", (meta["id"],)).fetchone()
        discoveries = set(json.loads(existing["discovery"])) if existing else set()
        discoveries.update(discovery or [])
        with self.conn:
            self.conn.execute("""INSERT INTO repositories VALUES(?,?,?,?,?,?,?)
                ON CONFLICT(id) DO UPDATE SET full_name=excluded.full_name,metadata=excluded.metadata,
                observed_at=excluded.observed_at,source=excluded.source,discovery=excluded.discovery,
                watched=MAX(repositories.watched,excluded.watched)""",
                (meta["id"], meta["full_name"], dumps(meta), observed_at, source, dumps(sorted(discoveries)), int(watched)))
            values = (meta["id"], observed_at[:10], observed_at, meta["stargazers_count"], meta["forks_count"], source)
            self.conn.execute("""INSERT INTO star_snapshots VALUES(?,?,?,?,?,?)
                ON CONFLICT(repo_id,day) DO UPDATE SET observed_at=excluded.observed_at,
                stars=excluded.stars,forks=excluded.forks,source=excluded.source""", values)
            self.conn.execute("INSERT OR REPLACE INTO observations VALUES(?,?,?,?,?,?)",
                              (values[0], values[2], values[1], *values[3:]))

    def detail(self, repo_id, kind):
        row = self.conn.execute("SELECT * FROM details WHERE repo_id=? AND kind=?", (repo_id, kind)).fetchone()
        if row:
            return {**dict(row), "payload": json.loads(row["payload"])}
        return None

    def save_detail(self, repo_id, kind, payload, complete=True, fetched_at=None):
        self.conn.execute("INSERT OR REPLACE INTO details VALUES(?,?,?,?,?)",
                          (repo_id, kind, dumps(payload), fetched_at or stamp(), int(complete)))

    def growth(self, repo_id, day, days, stars):
        from datetime import date, timedelta
        baseline_day = (date.fromisoformat(day) - timedelta(days=days)).isoformat()
        row = self.conn.execute("SELECT * FROM star_snapshots WHERE repo_id=? AND day=?", (repo_id, baseline_day)).fetchone()
        if not row:
            return {"days": days, "delta": None, "baseline_day": baseline_day, "baseline_stars": None,
                    "baseline_observed_at": None}
        return {"days": days, "delta": stars - row["stars"], "baseline_day": baseline_day,
                "baseline_stars": row["stars"], "baseline_observed_at": row["observed_at"]}

    def stats(self):
        tables = ("repositories", "star_snapshots", "observations", "activity", "details", "reports")
        return {table: self.conn.execute("SELECT COUNT(*) FROM " + table).fetchone()[0] for table in tables}
