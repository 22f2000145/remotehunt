import logging
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path

import yaml

from . import db
from .filters import Matcher
from .notify import alert
from .scoring import GeminiScorer, KeywordScorer
from .sources import fetch_all, greenhouse_detail
from .textutil import age_hours, iso, utcnow

log = logging.getLogger("poller")
ROOT = Path(__file__).resolve().parent.parent


def load_env():
    """Minimal .env loader (KEY=value lines); real environment variables win."""
    p = ROOT / ".env"
    if p.exists():
        for line in p.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def load_config():
    load_env()
    cfg = yaml.safe_load((ROOT / "config.yaml").read_text())
    profile = yaml.safe_load((ROOT / "profile.yaml").read_text())
    return cfg, profile


def dashboard_url(cfg):
    return (os.environ.get("DASHBOARD_URL") or cfg.get("dashboard_url") or "http://localhost:8000").rstrip("/")


def _dupe_key(j):
    norm = lambda s: re.sub(r"[^a-z0-9]+", " ", (s or "").lower()).strip()
    return norm(j["company"]) + "|" + norm(j["title"])


_lock = threading.Lock()


def poll_once(cfg, profile):
    if not _lock.acquire(blocking=False):
        log.info("poll already running, skipping")
        return None
    try:
        return _poll(cfg, profile)
    finally:
        _lock.release()


def _poll(cfg, profile):
    t0 = time.time()
    now = iso(utcnow())
    # profile.yaml changed since last poll? re-score what's stored with the new weights
    import hashlib, json as _json
    ph = hashlib.sha256(_json.dumps(profile, sort_keys=True).encode()).hexdigest()[:16]
    if db.get_meta("profile_hash") != ph:
        n = db.rescore_all(KeywordScorer(profile).score)
        db.set_meta("profile_hash", ph)
        log.info("profile changed: re-scored %d stored jobs", n)
    jobs, report = fetch_all(cfg)

    # de-duplicate: same id, or same company+title already stored within a week
    keep_h = cfg.get("keep_days", 14) * 24
    seen, uniq = {}, []
    for j in jobs:
        # skip untitled and old postings (company boards list jobs open for months)
        if not j["title"] or (j["posted_at"] and age_hours(j["posted_at"]) > keep_h):
            continue
        if j["id"] in seen:  # same job from two feeds (e.g. Himalayas latest + search): merge tags
            first = seen[j["id"]]
            tags = set(first["loc_tags"]) | set(j["loc_tags"])
            first["loc_tags"] = sorted(tags - {"unknown"} if len(tags) > 1 else tags)
            continue
        seen[j["id"]] = j
        uniq.append(j)
    known = db.existing_ids(j["id"] for j in uniq)
    recent_keys = {_dupe_key(r) for r in db.recent_title_keys(iso(utcnow() - timedelta(days=7)))}
    new = []
    for j in uniq:
        if j["id"] in known:
            continue
        k = _dupe_key(j)
        if k in recent_keys:
            continue
        recent_keys.add(k)
        new.append(j)

    # full descriptions for fresh Greenhouse jobs (its list API omits them)
    window = cfg.get("detail_window_hours", 24)
    need = [j for j in new if j.get("detail_url") and (j["remote"] or "india" in j["loc_tags"])
            and age_hours(j["posted_at"]) <= window]

    def fill(j):
        try:
            j["description"] = greenhouse_detail(j)
        except Exception as e:
            log.debug("detail failed %s: %s", j["id"], e)
    with ThreadPoolExecutor(8) as ex:
        list(ex.map(fill, need))

    kw = KeywordScorer(profile)
    for j in new:
        j["score"], j["score_reasons"] = kw.score(j)
    db.insert_jobs(new, now)

    # Gemini second opinion for new jobs that pass some preset (newest first, capped)
    presets = db.presets()
    order = [pr.get("name") for pr in (cfg.get("presets") or [])]  # alerts in config order
    presets.sort(key=lambda p: (order.index(p["name"]) if p["name"] in order else len(order), p["id"]))
    matchers = [(p, Matcher(p["filters"])) for p in presets]
    gem = GeminiScorer(profile, cfg.get("gemini", {}).get("models", []))
    llm_done = 0
    if gem.enabled:
        cands = [j for j in new if any(m.prefilter(j) for _, m in matchers)]
        cands.sort(key=lambda j: j["posted_at"] or "", reverse=True)
        for j in cands[: cfg.get("gemini", {}).get("max_per_poll", 25)]:
            res = gem.score(j)
            if res:
                score, out = res
                reasons = dict(j["score_reasons"], llm=out, keyword_score=j["score"])
                db.update_score(j["id"], score, reasons, True)
                llm_done += 1

    # alerts, per preset
    alerts = 0
    default_hook = os.environ.get("GCHAT_WEBHOOK_URL", "")
    # ALERTS=off: fetch and score only (e.g. the laptop copy while GitHub Actions sends alerts)
    alerts_on = os.environ.get("ALERTS", "on").lower() not in ("off", "0", "false", "no")
    for p, m in matchers:
        if not p["notify"] or not alerts_on:
            continue
        hours = m.f["max_age_hours"] or 24
        fresh = db.jobs_since(iso(utcnow() - timedelta(hours=hours)), status="new")
        cand = [j for j in fresh if m.match(j)]
        done = db.notified_ids(p["id"], [j["id"] for j in cand]) if cand else set()
        hits = [j for j in cand if j["id"] not in done]
        if not hits:
            continue
        hits.sort(key=lambda j: (-(j["score"] or 0)))
        sent = alert(p, hits, dashboard_url(cfg), default_hook)
        if sent or not (p.get("webhook_url") or default_hook):
            db.mark_notified(p["id"], [j["id"] for j in hits], now)
        alerts += len(hits) if sent else 0

    if alerts_on:
        daily_checkin(cfg, matchers, default_hook)

    db.prune(iso(utcnow() - timedelta(days=cfg.get("keep_days", 14))))
    failed = {k: v for k, v in report.items() if isinstance(v, str)}
    summary = dict(at=now, seconds=round(time.time() - t0, 1), fetched=len(uniq), new=len(new),
                   llm_scored=llm_done, alerted=alerts, sources_ok=len(report) - len(failed),
                   sources_failed=failed)
    db.set_meta("last_poll", summary)
    log.info("poll: %s", {k: v for k, v in summary.items() if k != "sources_failed"} |
             {"failed": list(failed)})
    return summary


def daily_checkin(cfg, matchers, default_hook):
    """Once a day (first check after 09:00 IST) post a short 'still running' summary,
    so a quiet Chat space means 'no matching jobs', not 'broken'."""
    from datetime import timezone
    ist = utcnow().astimezone(timezone(timedelta(hours=5, minutes=30)))
    today = ist.date().isoformat()
    if ist.hour < cfg.get("checkin_hour_ist", 9) or db.get_meta("checkin_day") == today:
        return
    since = iso(utcnow() - timedelta(hours=24))
    with db.conn() as c:
        new_24h = c.execute("SELECT COUNT(*) AS n FROM jobs WHERE first_seen >= ?", (since,)).fetchone()["n"]
    recent = db.jobs_since(since)
    widgets = [{"decoratedText": {"topLabel": "Last 24 hours", "startIcon": {"knownIcon": "CLOCK"},
                                  "text": f"<b>{new_24h}</b> new jobs checked"}}]
    for p, m in matchers:
        if not p["notify"]:
            continue
        hits = [j for j in recent if Matcher(dict(p["filters"], max_age_hours=24)).match(j)]
        top = sorted(hits, key=lambda j: -(j["score"] or 0))[:3]
        widgets.append({"decoratedText": {
            "topLabel": p["name"], "startIcon": {"knownIcon": "STAR"}, "wrapText": True,
            "text": f"<b>{len(hits)}</b> match{'es' if len(hits) != 1 else ''} in 24h",
            "bottomLabel": " · ".join(f"{j['title']} ({j['score'] or 0})" for j in top)[:300]}})
        if top:
            widgets.append({"buttonList": {"buttons": [
                {"text": (j["title"][:28] + "…") if len(j["title"]) > 29 else j["title"],
                 "onClick": {"openLink": {"url": j["apply_url"]}}} for j in top]}})
    card = {"cardId": "checkin", "card": {
        "header": {"title": "RemoteHunt daily check-in",
                   "subtitle": f"{ist.strftime('%d %b, %I:%M %p')} IST · running fine",
                   "imageUrl": "https://www.gstatic.com/images/icons/material/system/2x/check_circle_black_48dp.png",
                   "imageType": "CIRCLE"},
        "sections": [{"widgets": widgets}]}}
    from .notify import send_gchat, webhook_list
    sent = False
    for url in webhook_list(default_hook):
        try:
            send_gchat(url, cards=[card])
            sent = True
        except Exception as e:
            log.warning("daily check-in failed: %s", e)
    if sent:
        db.set_meta("checkin_day", today)


def loop(stop_event=None):
    while not (stop_event and stop_event.is_set()):
        cfg, profile = load_config()
        try:
            poll_once(cfg, profile)
        except Exception:
            log.exception("poll crashed; will retry next cycle")
        wait = max(2, cfg.get("poll_minutes", 10)) * 60
        db.set_meta("next_poll", iso(utcnow() + timedelta(seconds=wait)))
        if stop_event:
            stop_event.wait(wait)
        else:
            time.sleep(wait)
