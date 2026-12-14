import base64
import io
import json
import tempfile
import unittest
import urllib.error
from datetime import datetime, timedelta, timezone
from pathlib import Path

from radar.analysis import WEIGHTS, analyze_repo, license_assessment, substantive_change
from radar.collector import Collector
from radar.db import Database
from radar.github import APIError, GitHubClient, NotFound, OfficialRedirects, StopCollection, validate_url
from radar.reporting import create_report, verify_reports
from radar.util import dumps, redact, stamp, year_ago

NOW = datetime(2026, 11, 11, 8, tzinfo=timezone.utc)


def repo(repo_id=123, stars=100, name="example/task-engine"):
    return {"id": repo_id, "node_id": "abc", "full_name": name,
            "html_url": "https://github.com/" + name, "description": "Workflow automation engine for teams",
            "created_at": "2026-06-01T00:00:00Z", "updated_at": "2026-11-10T00:00:00Z",
            "pushed_at": "2026-11-10T00:00:00Z", "stargazers_count": stars, "forks_count": 10,
            "language": "Python", "topics": ["automation"], "license": {"spdx_id": "MIT"},
            "archived": False, "disabled": False, "fork": False, "size": 100, "default_branch": "main"}


def response_json(value, headers=None, status=200):
    class FakeResponse:
        def __init__(self):
            self.headers = headers or {}
            self.status = status
        def __enter__(self):
            return self
        def __exit__(self, *args):
            pass
        def read(self, limit):
            return json.dumps(value).encode()
    return FakeResponse()


def http_error(code, headers=None, body=b"error"):
    return urllib.error.HTTPError("https://api.github.com/test", code, "test", headers or {}, io.BytesIO(body))


class Opener:
    def __init__(self, *replies):
        self.replies = list(replies)
        self.calls = []
    def open(self, request, timeout=None):
        self.calls.append(request)
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


class RadarTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.db = Database(self.root / "radar.sqlite3")
        self.config = json.loads((Path(__file__).resolve().parent.parent / "config/radar.json").read_text())
        self.config.update(min_request_interval=0, watchlist=[], candidate_limit=4, detail_limit=4)

    def tearDown(self):
        self.db.close()
        self.temp.cleanup()

    def client(self, opener, **kwargs):
        return GitHubClient(self.db, opener=opener, interval=0, sleep=lambda _: None, now=lambda: NOW, **kwargs)

    def seed(self, meta=None, date=NOW):
        self.db.save_repo(meta or repo(), stamp(date), "https://api.github.com/repositories/123", ["AI Agent 与自动化"])

    def evidence(self):
        content = "Task Engine automates multi-stage workflows for small teams.\n" + "Docker deploy with API plugins. " * 30
        with self.db.conn:
            self.db.save_detail(123, "readme", {"text": content, "url": "https://github.com/example/task-engine#readme", "missing": False}, fetched_at=stamp(NOW))
            self.db.save_detail(123, "license", {"spdx": "MIT", "text": "MIT text", "missing": False}, fetched_at=stamp(NOW))
            for kind in ("commits", "issues", "releases"):
                self.db.save_detail(123, kind, {"missing": False}, fetched_at=stamp(NOW))
            for i in range(4):
                date = stamp(NOW - timedelta(days=1))
                commit = {"sha": str(i), "date": date, "url": "https://github.com/example/task-engine/commit/" + str(i), "message": "Add task workflow"}
                self.db.conn.execute("INSERT INTO activity VALUES(?,?,?,?,?,?)", (123, "commits", str(i), date, date, dumps(commit)))

    def item(self):
        return analyze_repo(self.db, self.db.conn.execute("SELECT * FROM repositories WHERE id=123").fetchone(), NOW)

    def test_missing_history_not_zero_growth(self):
        self.seed()
        self.assertIsNone(self.db.growth(123, "2026-11-11", 7, 100)["delta"])
        self.assertEqual(self.item()["scores"]["Star 增长"], 0)

    def test_exact_baseline_negative_and_30_day_growth(self):
        self.seed(repo(stars=150), NOW - timedelta(days=8))
        self.assertIsNone(self.db.growth(123, "2026-11-11", 7, 100)["delta"])
        self.seed(repo(stars=120), NOW - timedelta(days=7))
        self.seed(repo(stars=50), NOW - timedelta(days=30))
        self.seed()
        self.assertEqual(self.db.growth(123, "2026-11-11", 7, 100)["delta"], -20)
        self.assertEqual(self.db.growth(123, "2026-11-11", 30, 100)["delta"], 50)

    def test_daily_upsert_and_rename_keep_stable_id(self):
        self.seed()
        self.seed(repo(stars=105, name="new-owner/renamed"), NOW + timedelta(hours=1))
        self.assertEqual(self.db.stats()["star_snapshots"], 1)
        self.assertEqual(self.db.stats()["observations"], 2)
        self.assertEqual(self.db.stats()["repositories"], 1)

    def test_conditional_304_is_fresh_observation(self):
        opener = Opener(response_json({"ok": True}, {"ETag": '"abc"'}), http_error(304))
        client = self.client(opener)
        first = client.get("/test")
        second = client.get("/test")
        self.assertEqual(first.data, second.data)
        self.assertEqual(opener.calls[1].get_header("If-none-match"), '"abc"')
        self.assertFalse(second.reused)

    def test_ttl_cache_no_network(self):
        opener = Opener(response_json({"ok": True}))
        client = self.client(opener)
        client.get("/test")
        cached = client.get("/test", ttl=86400)
        self.assertTrue(cached.reused)
        self.assertEqual(len(opener.calls), 1)

    def test_primary_rate_limit_stops_without_long_sleep(self):
        opener = Opener(http_error(403, {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": str(int(NOW.timestamp()) + 3600)}))
        with self.assertRaises(StopCollection):
            self.client(opener, max_wait=1).get("/test")
        self.assertEqual(len(opener.calls), 1)

    def test_secondary_rate_limit_bounded_retry(self):
        opener = Opener(http_error(403, body=b"secondary rate limit"), response_json({"ok": True}))
        sleeps = []
        client = self.client(opener)
        client.sleep = sleeps.append
        self.assertEqual(client.get("/test").data, {"ok": True})
        self.assertEqual(sleeps, [60])

    def test_retry_after_and_server_retry(self):
        opener = Opener(http_error(429, {"Retry-After": "2"}), http_error(503), response_json([]))
        sleeps = []
        client = self.client(opener)
        client.sleep = sleeps.append
        client.get("/test")
        self.assertEqual(sleeps, [2, 2])

    def test_401_stops_not_logged_with_body(self):
        with self.assertRaises(StopCollection) as caught:
            self.client(Opener(http_error(401, body=b"private-secret"))).get("/test")
        self.assertNotIn("private-secret", str(caught.exception))

    def test_404_and_403_permission_different(self):
        with self.assertRaises(NotFound):
            self.client(Opener(http_error(404))).get("/test")
        with self.assertRaises(APIError) as caught:
            self.client(Opener(http_error(403))).get("/test")
        self.assertNotIsInstance(caught.exception, StopCollection)

    def test_request_budget(self):
        client = self.client(Opener(response_json([])), max_requests=1)
        client.get("/a")
        with self.assertRaises(StopCollection):
            client.get("/b")

    def test_pagination_and_truncation(self):
        link = {"Link": '<https://api.github.com/test?page=2>; rel="next"'}
        client = self.client(Opener(response_json([1], link), response_json([2])))
        items, complete, _ = client.pages("/test", max_pages=2)
        self.assertEqual(items, [1, 2])
        self.assertTrue(complete)
        client = self.client(Opener(response_json([1], link)))
        self.assertFalse(client.pages("/test", max_pages=1)[1])

    def test_search_incomplete_flag(self):
        client = self.client(Opener(response_json({"items": [1], "incomplete_results": True})))
        self.assertFalse(client.pages("/search/repositories", item_key="items")[1])

    def test_external_links_and_redirects_rejected(self):
        for url in ("http://api.github.com/test", "https://api.github.com.evil/test", "https://evil.test/test", "https://token@api.github.com/test"):
            with self.assertRaises(APIError):
                validate_url(url)
        with self.assertRaises(APIError):
            GitHubClient.next_link({"link": '<https://evil.test>; rel="next"'})
        import urllib.request
        with self.assertRaises(APIError):
            OfficialRedirects().redirect_request(urllib.request.Request("https://api.github.com/test"), None, 302, "", {}, "https://evil.test")

    def test_credentials_redacted_in_cache_including_base64_content(self):
        secret = "test-secret-12345"
        data = {"temp_clone_token": secret, "description": "Credential: " + secret,
                "encoding": "base64", "content": base64.b64encode(("Readme " + secret + " ghp_example123456").encode()).decode()}
        client = self.client(Opener(response_json(data)), token=secret)
        result = client.get("/test").data
        decoded = base64.b64decode(result["content"]).decode()
        self.assertNotIn(secret, dumps(result) + decoded)
        self.assertNotIn("ghp_example123456", decoded)
        self.assertNotIn("temp_clone_token", result)
        self.assertNotIn(secret, self.db.conn.execute("SELECT payload FROM api_cache").fetchone()[0])

    def test_issue_pr_split_no_double_count(self):
        self.seed()
        issue = {"id": 1, "number": 1, "created_at": stamp(NOW), "updated_at": stamp(NOW), "title": "Bug", "state": "open", "html_url": "https://github.com/example/task-engine/issues/1"}
        pr = {**issue, "id": 2, "number": 2, "pull_request": {}}
        client = self.client(Opener(response_json([issue, pr])))
        Collector(self.db, client, self.config, now=lambda: NOW)._activity(123, "/repos/example/task-engine", "issues", None)
        item = self.item()
        self.assertEqual(item["counts"]["issues"], 1)
        self.assertEqual(item["counts"]["prs"], 1)

    def test_incremental_since_has_overlap(self):
        self.seed()
        with self.db.conn:
            self.db.save_detail(123, "issues", {}, fetched_at=stamp(NOW - timedelta(days=2)))
        client = self.client(Opener(response_json([])))
        Collector(self.db, client, self.config, now=lambda: NOW)._activity(123, "/repos/example/task-engine", "issues", self.db.detail(123, "issues"))
        detail = self.db.detail(123, "issues")
        self.assertTrue(detail["payload"]["incremental"])
        self.assertEqual(detail["payload"]["since"], stamp(NOW - timedelta(days=3)))

    def test_scoring_bounds_and_unknown_license(self):
        self.seed()
        self.evidence()
        item = self.item()
        self.assertEqual(round(sum(item["scores"].values()), 1), item["score"])
        self.assertLessEqual(item["scores"]["创新性"], 4)
        for key, cap in WEIGHTS.items():
            self.assertTrue(0 <= item["scores"][key] <= cap)
        self.assertEqual(license_assessment("NOASSERTION", {"text": "Custom"})[0], 0)
        self.assertEqual(license_assessment("MIT", None)[0], 0)
        self.assertEqual(license_assessment("AGPL-3.0", {"text": "copyleft"})[0], 6)

    def test_substantive_dedup_thresholds(self):
        before = {"stars": 1000, "commits": ["a"], "release": 1, "license": "x"}
        self.assertEqual(substantive_change(before, before), [])
        self.assertEqual(substantive_change(before, {**before, "stars": 1049}), [])
        self.assertTrue(substantive_change(before, {**before, "stars": 1050}))
        self.assertEqual(substantive_change(before, {**before, "commits": ["a", "b", "c", "d"]}), [])
        self.assertEqual(substantive_change(before, {**before, "release": 2}), [])
        self.assertTrue(substantive_change({**before, "evaluated_at": "2026-11-01T00:00:00Z"},
            {**before, "release": 2, "release_published_at": "2026-11-11T00:00:00Z"}))

    def test_noise_commits_do_not_inflate_development_score(self):
        from radar.analysis import noisy_commit
        self.assertTrue(noisy_commit("Auto-update README timestamp: 2026-11-11"))
        self.assertTrue(noisy_commit("chore(deps): update dependency"))
        self.assertFalse(noisy_commit("fix: repair task persistence"))
        self.seed()
        self.evidence()
        before = self.item()["scores"]["开发活跃"]
        with self.db.conn:
            for row in self.db.conn.execute("SELECT item_id,payload FROM activity").fetchall():
                payload = json.loads(row["payload"])
                payload["message"] = "Auto-update README timestamp"
                self.db.conn.execute("UPDATE activity SET payload=? WHERE item_id=?", (dumps(payload), row["item_id"]))
        self.assertLess(self.item()["scores"]["开发活跃"], before)

    def test_report_verify_roundtrip_and_tamper(self):
        self.seed(repo(stars=75), NOW - timedelta(days=7))
        self.seed()
        self.evidence()
        result = create_report(self.db, self.root, "daily", self.config, NOW)
        self.assertEqual(result["selected"], 1)
        self.assertTrue(verify_reports(self.db, self.root)["ok"])
        target = Path(result["path"])
        content = target.read_text()
        self.assertIn("7天增长：+25 Star", content)
        self.assertIn("30天增长：数据不足", content)
        target.write_text(content.replace("**100**", "**900**"))
        self.assertFalse(verify_reports(self.db, self.root)["ok"])

    def test_report_idempotent_and_separate_daily_weekly_dedup(self):
        self.seed()
        self.evidence()
        self.assertEqual(create_report(self.db, self.root, "daily", self.config, NOW)["selected"], 1)
        self.assertEqual(create_report(self.db, self.root, "daily", self.config, NOW)["selected"], 1)
        self.assertEqual(create_report(self.db, self.root, "daily", self.config, NOW + timedelta(days=1))["selected"], 0)
        weekly = create_report(self.db, self.root, "weekly", self.config, NOW)
        self.assertEqual(weekly["selected"], 1)
        self.assertTrue(weekly["path"].endswith("2026-W46.md"))

    def test_report_not_broken_by_new_same_day_observation(self):
        self.seed()
        self.evidence()
        create_report(self.db, self.root, "daily", self.config, NOW)
        self.seed(repo(stars=105), NOW + timedelta(hours=1))
        self.assertTrue(verify_reports(self.db, self.root)["ok"])

    def test_stale_metadata_not_recommended(self):
        self.seed(date=NOW - timedelta(days=4))
        self.evidence()
        self.assertEqual(create_report(self.db, self.root, "daily", self.config, NOW)["selected"], 0)

    def test_license_url_change_is_not_substantive(self):
        self.seed()
        self.evidence()
        before = self.item()["fingerprint"]
        with self.db.conn:
            lic = self.db.detail(123, "license")["payload"]
            lic["url"] = "https://github.com/new-owner/renamed/LICENSE"
            self.db.save_detail(123, "license", lic, fetched_at=stamp(NOW))
        self.assertEqual(before["license"], self.item()["fingerprint"]["license"])

    def test_dedup_uses_latest_report_even_if_observation_is_unchanged(self):
        self.seed()
        self.evidence()
        first = create_report(self.db, self.root, "daily", self.config, NOW)
        self.assertEqual(first["selected"], 1)
        def release(tag, date):
            payload = {"id": tag, "published_at": stamp(date), "html_url": "https://github.com/example/task-engine/releases", "tag_name": str(tag)}
            with self.db.conn:
                self.db.conn.execute("INSERT INTO activity VALUES(?,?,?,?,?,?)", (123, "releases", str(tag), stamp(date), stamp(date), dumps(payload)))
        release(1, NOW + timedelta(hours=10))
        self.assertEqual(create_report(self.db, self.root, "daily", self.config, NOW + timedelta(days=1))["selected"], 1)
        # Two earlier reports have exactly the same metadata observed_at.
        result = create_report(self.db, self.root, "daily", self.config, NOW + timedelta(days=2) - timedelta(minutes=1))
        self.assertEqual(result["selected"], 0)

    def test_partial_run_preserves_data_and_records_failure(self):
        self.seed()
        collector = Collector(self.db, self.client(Opener(), max_requests=0), self.config, now=lambda: NOW + timedelta(days=1))
        result = collector.collect(discover=False)
        self.assertEqual(result["status"], "partial")
        self.assertEqual(self.db.stats()["repositories"], 1)
        self.assertEqual(self.db.stats()["star_snapshots"], 1)

    def test_cached_search_cannot_replace_newer_metadata(self):
        self.seed(repo(stars=200))
        collector = Collector(self.db, self.client(Opener()), self.config, now=lambda: NOW)
        collector._save_groups([[(repo(stars=100), stamp(NOW - timedelta(hours=1)), "https://api.github.com/search/repositories", "AI Agent 与自动化")]])
        meta = json.loads(self.db.conn.execute("SELECT metadata FROM repositories").fetchone()[0])
        self.assertEqual(meta["stargazers_count"], 200)

    def test_same_day_complete_evidence_makes_no_requests(self):
        self.seed()
        self.evidence()
        client = self.client(Opener())
        result = Collector(self.db, client, self.config, now=lambda: NOW).collect(discover=False)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(client.requests, 0)
        self.assertEqual(self.db.stats()["star_snapshots"], 1)

    def test_truncated_coverage_retries_full_window(self):
        self.seed()
        with self.db.conn:
            self.db.save_detail(123, "issues", {}, complete=False, fetched_at=stamp(NOW - timedelta(days=2)))
        client = self.client(Opener(response_json([])))
        Collector(self.db, client, self.config, now=lambda: NOW)._activity(123, "/repos/example/task-engine", "issues", self.db.detail(123, "issues"))
        detail = self.db.detail(123, "issues")
        self.assertFalse(detail["payload"]["incremental"])
        self.assertTrue(detail["complete"])

    def test_report_source_cache_mismatch_is_detected(self):
        self.seed()
        self.evidence()
        create_report(self.db, self.root, "daily", self.config, NOW)
        with self.db.conn:
            self.db.conn.execute("INSERT INTO api_cache VALUES(?,?,?,?,?)", ("https://api.github.com/test", None,
                dumps(repo(stars=999)), "{}", stamp(NOW)))
        result = verify_reports(self.db, self.root)
        self.assertFalse(result["ok"])
        self.assertTrue(any("原始API" in error for error in result["errors"]))

    def test_leap_year_calendar_window(self):
        self.assertEqual(year_ago(datetime(2024, 2, 29).date()).isoformat(), "2023-02-28")

    def test_markdown_escaping_untrusted_text(self):
        from radar.util import text
        self.assertNotIn("<script>", text("<script>alert(1)</script> [click](bad)"))
        self.assertIn("\\[click\\]", text("[click](bad)"))


if __name__ == "__main__":
    unittest.main()
