import calendar
import hashlib
import json
import re
from datetime import datetime, timezone


def utcnow():
    return datetime.now(timezone.utc)


def stamp(value=None):
    return (value or utcnow()).isoformat(timespec="microseconds")


def parse_time(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def year_ago(day):
    return day.replace(year=day.year - 1, day=min(day.day, calendar.monthrange(day.year - 1, day.month)[1]))


def dumps(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def digest(value):
    return hashlib.sha256(dumps(value).encode()).hexdigest()


def redact(value, secret=""):
    """Remove credentials before any API payload is cached or persisted."""
    if isinstance(value, dict):
        return {k: redact(v, secret) for k, v in value.items()
                if not re.search(r"token|password|authorization|secret|credential", k, re.I)}
    if isinstance(value, list):
        return [redact(v, secret) for v in value]
    if isinstance(value, str):
        if secret:
            value = value.replace(secret, "[REDACTED]")
        value = re.sub(r"(?:github_pat_|gh[pousr]_)[A-Za-z0-9_]+", "[REDACTED]", value)
        value = re.sub(r"(?i)bearer\s+[^\s\"<>]+", "Bearer [REDACTED]", value)
        value = re.sub(r"(?i)([?&](?:access_token|token|api_key)=)[^&\s]+", r"\1[REDACTED]", value)
    return value


def text(value, limit=400):
    """Untrusted repository text is plain escaped text in Markdown reports."""
    value = re.sub(r"\s+", " ", str(value or ""))[:limit]
    value = value.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return re.sub(r"([\\`*_{}\[\]|#!])", r"\\\1", value)
