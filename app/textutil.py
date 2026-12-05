import html
import re
from datetime import datetime, timezone

_TAG = re.compile(r"<[^>]+>")
_BLOCK = re.compile(r"</?(p|div|br|li|ul|ol|h[1-6]|tr)[^>]*>", re.I)


def strip_html(s: str | None) -> str:
    """HTML (possibly entity-escaped, as Greenhouse sends it) to readable plain text."""
    if not s:
        return ""
    s = html.unescape(s)
    s = _BLOCK.sub("\n", s)
    s = html.unescape(_TAG.sub("", s))
    s = re.sub(r"[ \t\r\f\v]+", " ", s)
    s = re.sub(r"\n\s*\n+", "\n\n", s)
    return s.strip()


def kw_regex(keywords):
    """One case-insensitive regex matching any keyword as a whole word/phrase."""
    kws = [k.strip().lower() for k in keywords or [] if k and k.strip()]
    if not kws:
        return None
    parts = sorted({re.escape(k) for k in kws}, key=len, reverse=True)
    return re.compile(r"(?<![a-z0-9])(?:" + "|".join(parts) + r")(?![a-z0-9])", re.I)


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime | None) -> str | None:
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds") if dt else None


def parse_dt(v) -> datetime | None:
    """Epoch seconds/ms, ISO 8601 (with or without zone), or RFC 822 to aware UTC."""
    if v in (None, ""):
        return None
    try:
        if isinstance(v, (int, float)) or (isinstance(v, str) and v.isdigit()):
            n = float(v)
            if n > 1e12:
                n /= 1000
            return datetime.fromtimestamp(n, timezone.utc)
        s = str(v).strip()
        try:
            dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        except ValueError:
            from email.utils import parsedate_to_datetime
            dt = parsedate_to_datetime(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


def ago(iso_str: str | None) -> str:
    dt = parse_dt(iso_str)
    if not dt:
        return "?"
    mins = int((utcnow() - dt).total_seconds() // 60)
    if mins < 1:
        return "just now"
    if mins < 60:
        return f"{mins}m ago"
    if mins < 48 * 60:
        return f"{mins // 60}h {mins % 60}m ago" if mins < 6 * 60 else f"{mins // 60}h ago"
    return f"{mins // 1440}d ago"


def age_hours(iso_str: str | None) -> float:
    dt = parse_dt(iso_str)
    return (utcnow() - dt).total_seconds() / 3600 if dt else 1e9
