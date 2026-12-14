import base64
import json
import logging
from datetime import timedelta
from urllib.parse import quote

from .github import APIError, NotFound, StopCollection
from .util import dumps, parse_time, stamp, utcnow, year_ago

LOG = logging.getLogger(__name__)


def eligible(meta):
    return (not meta.get("archived") and not meta.get("disabled") and not meta.get("fork")
            and meta.get("size", 0) > 0)


class Collector:
    def __init__(self, db, client, config, now=utcnow):
        self.db, self.api, self.config, self.now = db, client, config, now
        self.errors = []
        self.searches = []

    def collect(self, refresh=False, discover=True):
        started = stamp(self.now())
        with self.db.conn:
            run_id = self.db.conn.execute("INSERT INTO runs(started_at,status) VALUES(?,?)", (started, "running")).lastrowid
        summary = {"discovered": 0, "monitored": 0, "enriched": 0, "skipped": 0}
        status = "ok"
        try:
            if discover:
                summary["discovered"] = self.discover(refresh)
            # Every known repository is monitored daily, even when not rediscovered.
            for row in self.db.conn.execute("SELECT * FROM repositories ORDER BY watched DESC,id").fetchall():
                if not refresh and row["observed_at"][:10] == self.now().date().isoformat():
                    summary["skipped"] += 1
                    continue
                try:
                    response = self.api.get("/repositories/%s" % row["id"])
                    self.db.save_repo(response.data, response.checked_at, "https://api.github.com/repositories/%s" % row["id"], watched=row["watched"])
                    summary["monitored"] += 1
                except StopCollection:
                    raise
                except APIError as error:
                    self.errors.append("%s: %s" % (row["full_name"], error))
            # Watchlist is deliberately small, and never determines new-project discovery.
            for name in self.config["watchlist"]:
                known = self.db.conn.execute("SELECT id FROM repositories WHERE lower(full_name)=lower(?)", (name,)).fetchone()
                if known:
                    with self.db.conn:
                        self.db.conn.execute("UPDATE repositories SET watched=1 WHERE id=?", (known["id"],))
                    continue
                try:
                    response = self.api.get("/repos/" + quote(name, safe="/"))
                    self.db.save_repo(response.data, response.checked_at, "https://api.github.com/repos/" + name, watched=True)
                    summary["monitored"] += 1
                except StopCollection:
                    raise
                except APIError as error:
                    self.errors.append("%s: %s" % (name, error))
            for row in self.detail_candidates():
                if self.enrich(row, refresh):
                    summary["enriched"] += 1
        except StopCollection as error:
            status = "partial"
            self.errors.append(str(error))
            LOG.warning("%s", error)
        except Exception:
            with self.db.conn:
                self.db.conn.execute("UPDATE runs SET status='failed',finished_at=? WHERE id=?", (stamp(self.now()), run_id))
            raise
        if self.errors:
            status = "partial"
        summary.update(status=status, requests=self.api.requests, cache_hits=self.api.cache_hits,
                       errors=self.errors, searches=self.searches)
        with self.db.conn:
            self.db.conn.execute("UPDATE runs SET status=?,finished_at=?,summary=? WHERE id=?",
                                 (status, stamp(self.now()), dumps(summary), run_id))
        return summary

    def discover(self, refresh):
        today = self.now().date()
        lower = year_ago(today)
        # Rotate one-month exploration windows; a full-year popularity lane remains.
        exploration_days = (today.toordinal() % 12) * 30
        start = max(lower, today - timedelta(days=exploration_days + 30))
        end = today - timedelta(days=exploration_days)
        groups = []
        for spec in self.config["queries"]:
            dates = "%s..%s" % (start, end) if spec["name"] == "低 Star 新秀" else "%s..%s" % (lower, today)
            query = "%s created:%s stars:%s fork:false archived:false is:public" % (spec["terms"], dates, spec["stars"])
            try:
                items, complete, checked = self.api.pages("/search/repositories",
                    {"q": query.strip(), "sort": spec["sort"], "order": "desc", "per_page": 30},
                    self.config["search_pages"], "items", ttl=0 if refresh else 86400)
            except StopCollection:
                raise
            except APIError as error:
                self.errors.append("搜索 %s: %s" % (spec["name"], error))
                continue
            self.searches.append({"name": spec["name"], "query": query.strip(), "complete": complete, "returned": len(items)})
            group = []
            for item in items:
                if eligible(item) and lower <= parse_time(item["created_at"]).date() <= today:
                    source = "https://api.github.com/search/repositories?q=" + quote(query.strip())
                    group.append((item, checked, source, spec["name"]))
            groups.append(group)
            # Checkpoint a bounded, round-robin pool after each search, so quota failure loses no discoveries.
            self._save_groups(groups)
        return self._save_groups(groups)

    def _save_groups(self, groups):
        selected = {}
        for position in range(max((len(g) for g in groups), default=0)):
            for group in groups:
                if position >= len(group):
                    continue
                item, checked, source, category = group[position]
                if item["id"] not in selected and len(selected) >= self.config["candidate_limit"]:
                    continue
                selected.setdefault(item["id"], (item, checked, source, []))[3].append(category)
        for item, checked, source, categories in selected.values():
            existing = self.db.conn.execute("SELECT observed_at FROM repositories WHERE id=?", (item["id"],)).fetchone()
            # A cached search must never overwrite a more recent direct observation.
            if existing and existing["observed_at"] > checked:
                continue
            self.db.save_repo(item, checked, source, categories)
        return len(selected)

    def detail_candidates(self):
        rows = self.db.conn.execute("SELECT * FROM repositories").fetchall()
        fresh = [r for r in rows if eligible(json.loads(r["metadata"]))
                 and (self.now() - parse_time(r["observed_at"])).total_seconds() < 48 * 3600]
        # Round robin by discovery lane keeps the enriched shortlist diverse.
        lanes = {s["name"]: [] for s in self.config["queries"]}
        for row in sorted(fresh, key=lambda r: json.loads(r["metadata"])["stargazers_count"], reverse=True):
            if row["watched"]:
                continue
            for category in json.loads(row["discovery"]):
                if category in lanes:
                    lanes[category].append(row)
        selected, ids = [], set()
        for position in range(max((len(g) for g in lanes.values()), default=0)):
            for group in lanes.values():
                if position < len(group) and group[position]["id"] not in ids:
                    row = group[position]
                    selected.append(row)
                    ids.add(row["id"])
        watched = [r for r in fresh if r["watched"]][:self.config["mature_report_limit"]]
        return selected[:max(0, self.config["detail_limit"] - len(watched))] + watched

    def enrich(self, row, refresh=False):
        repo_id = row["id"]
        name = json.loads(row["metadata"])["full_name"]
        base = "/repos/" + quote(name, safe="/")
        LOG.info("读取项目证据 %s (id=%s)", name, repo_id)
        successful = True
        # Missing files are meaningful facts, rather than network failures.
        for kind in ("readme", "license", "commits", "issues", "releases"):
            existing = self.db.detail(repo_id, kind)
            if existing and not refresh and existing["fetched_at"][:10] == self.now().date().isoformat() and existing["complete"]:
                continue
            try:
                if kind in ("readme", "license"):
                    response = self.api.get(base + "/" + kind)
                    data = response.data
                    content = base64.b64decode(data.get("content", "")).decode("utf-8", errors="replace")
                    payload = {"text": content[:120000], "truncated": len(content) > 120000,
                               "url": data.get("html_url"), "sha": data.get("sha"),
                               "spdx": (data.get("license") or {}).get("spdx_id"), "missing": False}
                    with self.db.conn:
                        self.db.save_detail(repo_id, kind, payload, not payload["truncated"], response.checked_at)
                else:
                    self._activity(repo_id, base, kind, existing)
            except NotFound:
                with self.db.conn:
                    self.db.save_detail(repo_id, kind, {"missing": True, "text": ""}, True, stamp(self.now()))
            except StopCollection:
                raise
            except APIError as error:
                successful = False
                self.errors.append("%s/%s: %s" % (name, kind, error))
                LOG.warning("%s/%s: %s", name, kind, error)
        return successful

    def _activity(self, repo_id, base, kind, existing):
        window = self.now().replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=30)
        since = window
        if existing and existing["complete"] and kind != "releases":
            since = max(window, parse_time(existing["fetched_at"]) - timedelta(days=1))
        params = {"per_page": 100}
        if kind == "commits":
            params["since"] = stamp(since)
        if kind == "issues":
            params.update(state="all", sort="updated", direction="desc", since=stamp(since))
        items, complete, checked = self.api.pages(base + "/" + kind, params, self.config["activity_pages"])
        with self.db.conn:
            for item in items:
                if kind == "commits":
                    occurred = item["commit"]["committer"]["date"]
                    payload = {"sha": item["sha"], "url": item["html_url"], "date": occurred,
                               "message": item["commit"]["message"][:400]}
                    item_id, updated = item["sha"], occurred
                elif kind == "issues":
                    occurred, updated = item["created_at"], item["updated_at"]
                    item_id = str(item["id"])
                    payload = {k: item.get(k) for k in ("number", "title", "state", "html_url", "created_at", "updated_at", "closed_at", "comments")}
                    payload["type"] = "pr" if "pull_request" in item else "issue"
                else:
                    occurred = item.get("published_at") or item["created_at"]
                    updated = item.get("published_at") or occurred
                    item_id = str(item["id"])
                    payload = {k: item.get(k) for k in ("id", "tag_name", "name", "html_url", "published_at", "created_at", "prerelease", "draft")}
                self.db.conn.execute("INSERT OR REPLACE INTO activity VALUES(?,?,?,?,?,?)",
                                     (repo_id, kind, item_id, occurred, updated, dumps(payload)))
            # Incomplete earlier coverage remains incomplete until a full-window retry succeeds.
            self.db.save_detail(repo_id, kind, {"since": stamp(since), "window_start": stamp(window),
                "returned": len(items), "incremental": since > window,
                "missing": False}, complete, checked)
        if kind == "commits" and not items:
            # An inactive repository still needs a true latest commit, not pushed_at.
            latest = self.api.get(base + "/commits", {"per_page": 1})
            if latest.data:
                item = latest.data[0]
                date = item["commit"]["committer"]["date"]
                payload = {"sha": item["sha"], "date": date, "url": item["html_url"],
                           "message": item["commit"]["message"][:400]}
                with self.db.conn:
                    self.db.conn.execute("INSERT OR REPLACE INTO activity VALUES(?,?,?,?,?,?)",
                                         (repo_id, kind, item["sha"], date, date, dumps(payload)))
