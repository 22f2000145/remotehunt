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


GROUPINGS = {
    "region": [("india", "🇮🇳  India", lambda j: "india" in (j.get("loc_tags") or [])),
               ("other", "🌍  Worldwide & other regions (open to India)", lambda j: True)],
    "workmode": [("wfh", "🏠  Work from home", lambda j: bool(j.get("remote"))),
                 ("office", "🏢  Work from office (India)", lambda j: True)],
}
PER_SECTION = 15     # jobs listed per sub-section
SHOW_UNFOLDED = 5    # the rest sit behind "Show more"


def _job_row(j, show_score):
    bits = [_where(j) if j.get("remote") else (j.get("location") or "India")]
    if show_score:
        bits.append(f"score {int(j.get('score') or 0)}")
    if _salary(j):
        bits.append(_salary(j))
    if j.get("job_type"):
        bits.append(j["job_type"])
    return {"decoratedText": {
        "startIcon": {"iconUrl": j.get("logo") or JOB_ICON, "imageType": "CIRCLE"},
        "topLabel": _esc(f"{j.get('company') or 'Company not listed'} · {ago(j.get('posted_at'))}")[:300],
        "text": f"<b>{_esc(j['title'])}</b>",
        "bottomLabel": _esc(" · ".join(bits))[:300],
        "wrapText": True,
        "button": {"text": "Apply", "onClick": {"openLink": {"url": j["apply_url"]}}}}}


def build_tile(preset, jobs):
    """One card for one filter: header + a sub-section per group, one row per job."""
    f = preset.get("filters") or {}
    if f.get("group_by") == "custom" and f.get("groups"):
        from .textutil import kw_regex
        groups = []
        for g in f["groups"]:
            rx = kw_regex(g.get("title_include") or [])
            groups.append((g["label"], g["label"], (lambda rx: lambda j: bool(rx and rx.search(j["title"] or "")))(rx)))
        groups.append(("other", "Other", lambda j: True))
    else:
        groups = GROUPINGS.get(f.get("group_by") or "region", GROUPINGS["region"])
    show_score = f.get("show_score", True)
    color = f.get("color") or "#1a73e8"
    n = len(jobs)
    # Chat cards have no border styling: a bold coloured banner + coloured headings set each tile apart
    sections, placed = [{"widgets": [{"textParagraph": {"text":
        f'<font color="{color}"><b>▌ {_esc(preset["name"]).upper()}</b></font><br>'
        f'<font color="{color}">━━━━━━━━━━━━━━━━━━━━━━━━━━━━</font>'}}]}], set()
    for key, label, test in groups:
        grp = [j for j in jobs if j["id"] not in placed and test(j)]
        placed |= {j["id"] for j in grp}
        if not grp and key == "other" and f.get("group_by") == "custom":
            continue
        if not grp:
            sections.append({"header": f'<font color="{color}"><b>{label} · 0</b></font>', "widgets": [
                {"textParagraph": {"text": "<i>No new jobs this time.</i>"}}]})
            continue
        shown = grp[:PER_SECTION]
        widgets = []
        for i, j in enumerate(shown):
            if i:
                widgets.append({"divider": {}})
            widgets.append(_job_row(j, show_score))
        if len(grp) > len(shown):
            widgets.append({"textParagraph": {"text": f"<i>+{len(grp) - len(shown)} more not shown</i>"}})
        sec = {"header": f'<font color="{color}"><b>{label} · {len(grp)}</b></font>', "widgets": widgets}
        if len(shown) > SHOW_UNFOLDED:
            sec.update(collapsible=True, uncollapsibleWidgetsCount=SHOW_UNFOLDED * 2 - 1)
        sections.append(sec)
    return {"cardId": f"tile-{preset.get('id', 0)}", "card": {
        "header": {"title": _esc(preset["name"]),
                   "subtitle": f"{n} new job{'s' if n != 1 else ''} · newest first",
                   "imageUrl": f.get("icon") or JOB_ICON, "imageType": "CIRCLE"},
        "sections": sections}}


def send_job_cards(url, preset, jobs, dashboard_url):
    """Send one tile (card) for this filter. `preset` may be a dict or just a name."""
    if isinstance(preset, str):
        preset = {"name": preset, "filters": {}}
    jobs = sorted(jobs, key=lambda j: j.get("posted_at") or "", reverse=True)
    try:
        return send_gchat(url, cards=[build_tile(preset, jobs)])
    except urllib.error.HTTPError as e:
        if e.code != 400:
            raise
        log.warning("Chat rejected the card (%s); sending plain text", e.read()[:300])
        return send_gchat(url, format_alert(preset["name"], jobs, dashboard_url))


def alert(preset, jobs, dashboard_url, default_webhook):
    urls = webhook_list(preset.get("webhook_url") or default_webhook)
    if not urls:
        log.info("No webhook set for preset %r; alert would say:\n%s", preset["name"],
                 format_alert(preset["name"], jobs, dashboard_url))
        return False
    sent = False
    for url in urls:
        try:
            send_job_cards(url, preset, jobs, dashboard_url)
            sent = True
        except Exception as e:
            log.warning("Google Chat alert failed for %r (space %s): %s",
                        preset["name"], url.split("/spaces/")[-1][:12], e)
    return sent
