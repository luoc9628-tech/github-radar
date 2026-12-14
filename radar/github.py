"""Small, bounded, read-only client for the official GitHub REST API."""
import base64
import json
import logging
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from email.utils import parsedate_to_datetime

from .util import dumps, parse_time, redact, stamp, utcnow

LOG = logging.getLogger(__name__)
BASE = "https://api.github.com"


class APIError(Exception):
    pass


class NotFound(APIError):
    pass


class StopCollection(APIError):
    """A budget or rate limit stops collection, retaining prior transactions."""


class OfficialRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        validate_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def validate_url(url):
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme != "https" or parsed.netloc != "api.github.com" or parsed.username or parsed.password:
        raise APIError("拒绝访问非 GitHub 官方 API 地址")


@dataclass
class Response:
    data: object
    headers: dict
    checked_at: str
    reused: bool = False


class GitHubClient:
    def __init__(self, db, token=None, max_requests=200, max_wait=65, interval=0.25,
                 opener=None, sleep=time.sleep, now=utcnow):
        self.db, self.token = db, token
        self.max_requests, self.max_wait, self.interval = max_requests, max_wait, interval
        self.opener = opener or urllib.request.build_opener(OfficialRedirects())
        self.sleep, self.now = sleep, now
        self.requests = 0
        self.cache_hits = 0
        self.last_call = 0.0
        self.quotas = {}

    def get(self, path, params=None, ttl=0):
        url = path if path.startswith("https://") else BASE + path
        if params:
            url += ("&" if "?" in url else "?") + urllib.parse.urlencode(params)
        validate_url(url)
        cached = self.db.conn.execute("SELECT * FROM api_cache WHERE url=?", (url,)).fetchone()
        if cached and ttl and (self.now() - parse_time(cached["checked_at"])).total_seconds() < ttl:
            self.cache_hits += 1
            return Response(json.loads(cached["payload"]), json.loads(cached["headers"]), cached["checked_at"], True)
        headers = {"Accept": "application/vnd.github+json", "User-Agent": "GitHub-Radar/0.1",
                   "X-GitHub-Api-Version": "2026-03-10"}
        if self.token:
            headers["Authorization"] = "Bearer " + self.token
        if cached and cached["etag"]:
            headers["If-None-Match"] = cached["etag"]
        for attempt in range(4):
            if self.requests >= self.max_requests:
                raise StopCollection("已达本次请求预算；可再次执行以恢复")
            resource = "search" if urllib.parse.urlparse(url).path.startswith("/search/") else "core"
            quota = self.quotas.get(resource)
            if quota and quota[0] == 0:
                self._wait(max(1, quota[1] - self.now().timestamp() + 1))
            pause = self.interval - (time.monotonic() - self.last_call)
            if pause > 0:
                self.sleep(pause)
            self.last_call = time.monotonic()
            self.requests += 1
            try:
                with self.opener.open(urllib.request.Request(url, headers=headers), timeout=30) as response:
                    status = response.status
                    h = {k.lower(): v for k, v in response.headers.items()}
                    self._quota(resource, h)
                    if status == 202:
                        if attempt == 3:
                            raise APIError("GitHub 异步结果未就绪")
                        self._wait(2 ** attempt)
                        continue
                    raw = response.read(8 * 1024 * 1024 + 1)
                    if len(raw) > 8 * 1024 * 1024:
                        raise APIError("API 响应超过 8 MiB 安全上限")
                    try:
                        data = json.loads(raw)
                    except (ValueError, UnicodeError):
                        raise APIError("API 返回无效 JSON") from None
                    # Content APIs base64-encode files: sanitize the decoded text too.
                    if isinstance(data, dict) and data.get("encoding") == "base64" and data.get("content"):
                        try:
                            decoded = base64.b64decode(data["content"]).decode("utf-8", errors="replace")
                            data["content"] = base64.b64encode(redact(decoded, self.token or "").encode()).decode()
                        except (ValueError, TypeError):
                            raise APIError("文件内容编码无效") from None
                    data = redact(data, self.token or "")
                    checked = stamp(self.now())
                    stored_headers = {k: h[k] for k in ("link", "etag", "last-modified", "date") if k in h}
                    with self.db.conn:
                        self.db.conn.execute("INSERT OR REPLACE INTO api_cache VALUES(?,?,?,?,?)",
                                             (url, h.get("etag"), dumps(data), dumps(stored_headers), checked))
                    return Response(data, stored_headers, checked)
            except urllib.error.HTTPError as error:
                h = {k.lower(): v for k, v in error.headers.items()}
                self._quota(resource, h)
                status = error.code
                body = error.read(8192).decode("utf-8", errors="replace")
                error.close()
                if status == 304 and cached:
                    checked = stamp(self.now())
                    with self.db.conn:
                        self.db.conn.execute("UPDATE api_cache SET checked_at=? WHERE url=?", (checked, url))
                    self.cache_hits += 1
                    return Response(json.loads(cached["payload"]), json.loads(cached["headers"]), checked)
                if status == 404:
                    raise NotFound("GitHub 404：资源不存在或不可访问") from None
                if status == 401:
                    raise StopCollection("GitHub 401：环境变量中的凭据无效或已过期") from None
                limited = status == 429 or (status == 403 and (
                    h.get("x-ratelimit-remaining") == "0" or "rate limit" in body.lower() or "retry-after" in h))
                if limited:
                    if attempt == 3:
                        raise StopCollection("GitHub 限流，重试次数已耗尽；稍后恢复") from None
                    if "retry-after" in h:
                        try:
                            delay = float(h["retry-after"])
                        except ValueError:
                            delay = parsedate_to_datetime(h["retry-after"]).timestamp() - self.now().timestamp()
                    elif h.get("x-ratelimit-remaining") == "0":
                        delay = float(h.get("x-ratelimit-reset", 0)) - self.now().timestamp() + 1
                    else:
                        delay = 60 * 2 ** attempt
                    self._wait(max(1, delay))
                    continue
                if status in (408, 500, 502, 503, 504) and attempt < 3:
                    self._wait(2 ** attempt)
                    continue
                raise APIError("GitHub HTTP %s；未记录响应正文或请求头" % status) from None
            except (urllib.error.URLError, TimeoutError, OSError):
                if attempt == 3:
                    raise APIError("GitHub 网络请求失败，已有限重试；可稍后恢复") from None
                self._wait(2 ** attempt)
        raise APIError("GitHub 请求重试耗尽")

    def _quota(self, resource, headers):
        if "x-ratelimit-remaining" in headers:
            self.quotas[resource] = (int(headers["x-ratelimit-remaining"]), float(headers.get("x-ratelimit-reset", 0)))

    def _wait(self, seconds):
        if seconds > self.max_wait:
            raise StopCollection("GitHub 额度等待 %.0f 秒超过等待上限；数据已保存，待额度恢复后重跑" % seconds)
        LOG.info("API 重试/额度等待 %.1f 秒", seconds)
        self.sleep(seconds)

    @staticmethod
    def next_link(headers):
        match = re.search(r'<([^>]+)>;\s*rel="next"', headers.get("link", ""))
        if match:
            validate_url(match.group(1))
            return match.group(1)
        return None

    def pages(self, path, params=None, max_pages=2, item_key=None, ttl=0):
        items, complete, checked = [], True, None
        for page in range(max_pages):
            response = self.get(path, params if page == 0 else None, ttl=ttl)
            data = response.data
            items.extend(data[item_key] if item_key else data)
            checked = response.checked_at
            if item_key and data.get("incomplete_results"):
                complete = False
            next_url = self.next_link(response.headers)
            if not next_url:
                break
            path = next_url
        else:
            if next_url:
                complete = False
        return items, complete, checked
