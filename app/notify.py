"""Google Chat incoming-webhook alerts."""
import json
import logging
import urllib.request
from urllib.parse import quote

from .textutil import ago

log = logging.getLogger("notify")


def send_gchat(webhook_url, text):
    req = urllib.request.Request(
        webhook_url, data=json.dumps({"text": text}).encode(),
        headers={"Content-Type": "application/json; charset=UTF-8"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return r.status


def format_alert(preset_name, jobs, dashboard_url):
    lines = [f"*{len(jobs)} new job{'s' if len(jobs) != 1 else ''}* for _{preset_name}_"]
    for j in jobs[:10]:
        where = ", ".join(t for t in j["loc_tags"] if t != "unknown") or j["location"] or "remote"
        has_dash = dashboard_url and dashboard_url.lower() not in ("none", "-")
        sal = f" · {j['salary_text']}" if j.get("salary_text") else ""
        lines.append(
            f"\n• *{j['title']}* at {j['company'] or '?'}\n"
            f"   {where} · {ago(j['posted_at'])} · score {j.get('score') or 0}{sal}\n"
            f"   <{j['apply_url']}|Apply page>"
            + (f" · <{dashboard_url}/job?id={quote(j['id'], safe='')}|Review>" if has_dash else ""))
    if len(jobs) > 10:
        more = f": <{dashboard_url}|open dashboard>" if dashboard_url and dashboard_url.lower() not in ("none", "-") else ""
        lines.append(f"\n…and {len(jobs) - 10} more{more}")
    return "\n".join(lines)


def alert(preset, jobs, dashboard_url, default_webhook):
    url = (preset.get("webhook_url") or default_webhook or "").strip()
    text = format_alert(preset["name"], jobs, dashboard_url)
    if not url:
        log.info("No webhook set for preset %r; alert would say:\n%s", preset["name"], text)
        return False
    try:
        send_gchat(url, text)
        return True
    except Exception as e:
        log.warning("Google Chat alert failed for %r: %s", preset["name"], e)
        return False
