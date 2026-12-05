"""Google Chat incoming-webhook alerts, sent as one card per job.

Several webhooks (several Chat spaces) can be given, separated by commas, spaces or new lines,
in GCHAT_WEBHOOK_URL or in a filter's own webhook field.
"""
import html
import json
import logging
import re
import urllib.error
import urllib.request
from urllib.parse import quote

from .textutil import ago

log = logging.getLogger("notify")

JOB_ICON = "https://www.gstatic.com/images/icons/material/system/2x/work_outline_black_48dp.png"
REGION_LABELS = {"worldwide": "Worldwide", "india": "India", "apac": "Asia-Pacific",
                 "emea": "Europe / Africa", "americas": "Americas", "other": "Other countries"}
MAX_CARDS = 10


def webhook_list(value):
    return [u for u in re.split(r"[\s,]+", value or "") if u.startswith("https://")]


def _post(url, payload):
    req = urllib.request.Request(url, data=json.dumps(payload).encode(),
                                 headers={"Content-Type": "application/json; charset=UTF-8"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return r.status


def send_gchat(url, text=None, cards=None):
    payload = {}
    if text:
        payload["text"] = text
    if cards:
        payload["cardsV2"] = cards
    return _post(url, payload)


# ---------------- cards ----------------

def _esc(s):
    return html.escape(str(s or ""), quote=False)


def _score_color(score):
    return "#188038" if score >= 65 else ("#b06000" if score >= 45 else "#5f6368")


def _where(j):
    tags = [REGION_LABELS[t] for t in j.get("loc_tags") or [] if t in REGION_LABELS]
    return ", ".join(tags) or (j.get("location") or "Remote (region not stated)")


def _salary(j):
    if j.get("salary_text"):
        return j["salary_text"]
    if j.get("salary_max"):
        lo = f"${j['salary_min']:,.0f}–" if j.get("salary_min") else "up to "
        return f"{lo}${j['salary_max']:,.0f} / year"
    return ""


def job_card(j, i, dashboard_url=None):
    score = int(j.get("score") or 0)
    reasons = j.get("score_reasons") or {}
    llm = reasons.get("llm") or {}
    widgets = [
        {"decoratedText": {"topLabel": "Open to", "text": _esc(_where(j)),
                           "startIcon": {"knownIcon": "MAP_PIN"}}},
        {"decoratedText": {"topLabel": "Posted", "text": f"{_esc(ago(j.get('posted_at')))} · via {_esc(j.get('source'))}",
                           "startIcon": {"knownIcon": "CLOCK"}}},
        {"decoratedText": {
            "topLabel": "Fit score" + (" (AI)" if j.get("llm_scored") else ""),
            "text": f'<font color="{_score_color(score)}"><b>{score}</b></font> / 100'
                    + (f" · {_esc(llm.get('verdict', ''))}" if llm.get("verdict") else ""),
            "bottomLabel": _esc(llm.get("summary") or (
                "Mentions: " + ", ".join(reasons.get("skills", [])[:6]) if reasons.get("skills") else "")),
            "wrapText": True,
            "startIcon": {"knownIcon": "STAR"}}},
    ]
    sal = _salary(j)
    if sal:
        widgets.append({"decoratedText": {"topLabel": "Salary", "text": _esc(sal),
                                          "startIcon": {"knownIcon": "DOLLAR"}}})
    if j.get("job_type"):
        widgets.append({"decoratedText": {"topLabel": "Type", "text": _esc(j["job_type"]),
                                          "startIcon": {"knownIcon": "DESCRIPTION"}}})

    buttons = [{"text": "Apply now", "onClick": {"openLink": {"url": j["apply_url"]}},
                "color": {"red": 0.10, "green": 0.45, "blue": 0.91, "alpha": 1}}]
    if j.get("url") and j["url"] != j["apply_url"]:
        buttons.append({"text": "View posting", "onClick": {"openLink": {"url": j["url"]}}})
    if dashboard_url:
        buttons.append({"text": "Review", "onClick": {"openLink": {
            "url": f"{dashboard_url}/job?id={quote(j['id'], safe='')}"}}})
    widgets.append({"buttonList": {"buttons": buttons}})

    return {"cardId": f"job-{i}", "card": {
        "header": {"title": _esc(j["title"])[:200], "subtitle": _esc(j.get("company") or "Company not listed"),
                   "imageUrl": j.get("logo") or JOB_ICON, "imageType": "CIRCLE",
                   "imageAltText": _esc(j.get("company") or "job")},
        "sections": [{"widgets": widgets}]}}


def _usable_dashboard(dashboard_url):
    return dashboard_url if dashboard_url and dashboard_url.lower() not in ("none", "-") \
        and "localhost" not in dashboard_url and "127.0.0.1" not in dashboard_url else None


def format_alert(preset_name, jobs, dashboard_url):
    """Plain-text version (fallback if cards are rejected, and for the dashboard's test button)."""
    dash = _usable_dashboard(dashboard_url)
    lines = [f"*{len(jobs)} new job{'s' if len(jobs) != 1 else ''}* for _{preset_name}_"]
    for j in jobs[:MAX_CARDS]:
        sal = f" · {_salary(j)}" if _salary(j) else ""
        lines.append(
            f"\n• *{j['title']}* at {j['company'] or '?'}\n"
            f"   {_where(j)} · {ago(j['posted_at'])} · score {j.get('score') or 0}{sal}\n"
            f"   <{j['apply_url']}|Apply page>"
            + (f" · <{dash}/job?id={quote(j['id'], safe='')}|Review>" if dash else ""))
    if len(jobs) > MAX_CARDS:
        lines.append(f"\n…and {len(jobs) - MAX_CARDS} more" + (f": <{dash}|open dashboard>" if dash else ""))
    return "\n".join(lines)


GROUPS = [("india", "🇮🇳 *India*"),
          ("other", "🌍 *Worldwide & other regions* (open to candidates in India)")]


def _group(j):
    return "india" if "india" in (j.get("loc_tags") or []) else "other"


def send_job_cards(url, preset_name, jobs, dashboard_url):
    """One message per group (India / worldwide & other), each a set of job cards."""
    dash = _usable_dashboard(dashboard_url)
    status = None
    for key, label in GROUPS:
        grp = [j for j in jobs if _group(j) == key]
        if not grp:
            continue
        shown = grp[:MAX_CARDS]
        more = f" (top {len(shown)} shown)" if len(grp) > len(shown) else ""
        intro = f"{label} · {len(grp)} new job{'s' if len(grp) != 1 else ''}{more}"
        try:
            status = send_gchat(url, intro, [job_card(j, i, dash) for i, j in enumerate(shown)])
        except urllib.error.HTTPError as e:
            if e.code != 400:
                raise
            log.warning("Chat rejected the cards (%s); sending plain text", e.read()[:300])
            status = send_gchat(url, intro + "\n" + format_alert(preset_name, grp, dashboard_url))
    return status


def alert(preset, jobs, dashboard_url, default_webhook):
    urls = webhook_list(preset.get("webhook_url") or default_webhook)
    if not urls:
        log.info("No webhook set for preset %r; alert would say:\n%s", preset["name"],
                 format_alert(preset["name"], jobs, dashboard_url))
        return False
    sent = False
    for url in urls:
        try:
            send_job_cards(url, preset["name"], jobs, dashboard_url)
            sent = True
        except Exception as e:
            log.warning("Google Chat alert failed for %r (space %s): %s",
                        preset["name"], url.split("/spaces/")[-1][:12], e)
    return sent
