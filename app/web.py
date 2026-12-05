import hashlib
import hmac
import os
import threading
from datetime import timedelta
from pathlib import Path
from urllib.parse import quote, urlencode

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from . import db
from .filters import DEFAULTS, LOCATION_TAGS, Matcher, normalize
from .notify import send_gchat, send_job_cards, webhook_list
from .poller import dashboard_url, load_config, poll_once
from .textutil import age_hours, ago, iso, utcnow

app = FastAPI(title="RemoteHunt")
tpl = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))
ON_VERCEL = bool(os.environ.get("VERCEL"))


# ---- access: visitors read; the admin (ADMIN_PASSWORD) changes things ----
# With no ADMIN_PASSWORD set (running on your own laptop) everyone is admin.

def _admin_token():
    pw = os.environ.get("ADMIN_PASSWORD", "")
    return hmac.new(pw.encode(), b"remotehunt-admin-v1", hashlib.sha256).hexdigest() if pw else ""


def is_admin(request) -> bool:
    tok = _admin_token()
    return not tok or hmac.compare_digest(request.cookies.get("rh_admin", ""), tok)


def _deny(request):
    return RedirectResponse("/login?next=" + quote(_back(request)), 303)


tpl.env.globals.update(ago=ago, age_hours=age_hours, quote=quote, LOCATION_TAGS=LOCATION_TAGS,
                       is_admin=is_admin, login_enabled=lambda: bool(_admin_token()))

SOURCES = ["himalayas", "greenhouse", "lever", "ashby", "remoteok", "weworkremotely", "jobicy",
           "hackernews", "remotive"]
STATUSES = ["new", "shortlisted", "applied", "skipped", "all"]
AGE_CHOICES = [(1, "1 hour"), (2, "2 hours"), (3, "3 hours"), (6, "6 hours"), (12, "12 hours"),
               (24, "24 hours"), (72, "3 days"), (168, "7 days"), (336, "14 days")]


def filters_from_form(form) -> dict:
    get_list = lambda k: form.getlist(k) if hasattr(form, "getlist") else form.get(k, [])
    f = {k: form.get(k, "") for k in ["title_include", "title_exclude", "text_include",
                                       "text_exclude", "job_types", "companies_exclude"]}
    f.update(locations=get_list("locations"), sources=get_list("sources"),
             remote_only=form.get("remote_only") == "on",
             max_age_hours=form.get("max_age_hours") or 0,
             min_score=form.get("min_score") or 0, min_salary_usd=form.get("min_salary_usd") or 0)
    return normalize(f)


def _back(request, fallback="/"):
    ref = request.headers.get("referer", "")
    i = ref.find("/", ref.find("//") + 2) if "//" in ref else -1
    path = ref[i:] if i >= 0 else fallback
    return path if path.startswith("/") else fallback


@app.get("/", response_class=HTMLResponse)
def index(request: Request):
    q = request.query_params
    presets = db.presets()
    pid = int(q.get("preset") or (presets[0]["id"] if presets else 0))
    preset = next((p for p in presets if p["id"] == pid), None)
    if q.get("applied"):
        f = filters_from_form(q)
    else:
        f = normalize(preset["filters"] if preset else DEFAULTS)
    admin = is_admin(request)
    status = q.get("status", "new") if admin else "all"  # visitors don't see your statuses
    sort = q.get("sort", "newest")
    search = (q.get("q") or "").strip().lower()
    # The filter's own "posted within" is the ALERT window (e.g. 3h). The page shows a wider
    # window, picked with the time buttons at the top (default 3 days).
    hours = float(q.get("hours") or 72)

    m = Matcher(dict(f, max_age_hours=hours))
    jobs = [j for j in db.jobs_since(iso(utcnow() - timedelta(hours=hours)), "all") if m.match(j)]
    if search:
        jobs = [j for j in jobs if search in f"{j['title']} {j['company']} {j['description']}".lower()]
    counts = {}
    for j in jobs:
        counts[j["status"]] = counts.get(j["status"], 0) + 1
    counts["all"] = len(jobs)
    if status != "all":
        jobs = [j for j in jobs if j["status"] == status]
    elif not admin:
        jobs = [j for j in jobs if j["status"] != "skipped"]
    if sort == "score":
        jobs.sort(key=lambda j: -(j["score"] or 0))
    # "Save as preset" needs the current filters; pass them along as a query string
    current = urlencode([(k, v) for k, v in q.multi_items() if k not in ("preset",)])
    return tpl.TemplateResponse(request, "index.html", dict(
        jobs=jobs[:300], total=len(jobs), f=f, presets=presets, preset=preset, status=status,
        sort=sort, search=q.get("q", ""), statuses=STATUSES, sources=SOURCES,
        age_choices=AGE_CHOICES, counts=counts, current=current, hours=hours,
        hour_tabs=[(3, "Last 3 hours"), (24, "24 hours"), (72, "3 days"), (168, "7 days"), (336, "14 days")],
        last=db.get_meta("last_poll"), next_poll=db.get_meta("next_poll")))


@app.get("/login", response_class=HTMLResponse)
def login_page(request: Request):
    return tpl.TemplateResponse(request, "login.html", dict(
        next=request.query_params.get("next", "/"), error=request.query_params.get("error"),
        last=None, next_poll=None))


@app.post("/login")
async def login(request: Request):
    form = await request.form()
    nxt = form.get("next") or "/"
    nxt = nxt if nxt.startswith("/") and not nxt.startswith("//") else "/"
    tok = _admin_token()
    if not tok or not hmac.compare_digest(form.get("password", ""), os.environ.get("ADMIN_PASSWORD", "")):
        return RedirectResponse("/login?error=1&next=" + quote(nxt), 303)
    resp = RedirectResponse(nxt, 303)
    resp.set_cookie("rh_admin", tok, max_age=90 * 86400, httponly=True, samesite="lax",
                    secure=ON_VERCEL)
    return resp


@app.get("/logout")
def logout():
    resp = RedirectResponse("/", 303)
    resp.delete_cookie("rh_admin")
    return resp


@app.get("/api/cron/poll")
def cron_poll(request: Request):
    """Called by the Vercel schedule. Public URL, so it checks CRON_SECRET."""
    secret = os.environ.get("CRON_SECRET", "")
    if not secret or not hmac.compare_digest(request.headers.get("authorization", ""), f"Bearer {secret}"):
        return JSONResponse({"error": "unauthorized"}, 401)
    return JSONResponse(_poll_sync() or {"skipped": "already running"})


def _poll_sync():
    cfg, profile = load_config()
    out = poll_once(cfg, profile)
    db.set_meta("next_poll", iso(utcnow() + timedelta(minutes=cfg.get("cloud_poll_minutes", 15))))
    return out


@app.get("/job", response_class=HTMLResponse)
def job_page(request: Request, id: str):
    j = db.get_job(id)
    if not j:
        return HTMLResponse("Job not found (it may have been pruned).", 404)
    return tpl.TemplateResponse(request, "job.html", dict(j=j, last=db.get_meta("last_poll"),
                                                          next_poll=db.get_meta("next_poll")))


@app.post("/status")
async def set_status(request: Request):
    if not is_admin(request):
        return _deny(request)
    form = await request.form()
    if form.get("status") in STATUSES[:-1]:
        db.set_status(form["id"], form["status"])
    return RedirectResponse(_back(request), 303)


@app.post("/poll")
def poll_now(request: Request):
    if not is_admin(request):
        return _deny(request)
    if ON_VERCEL:  # no background threads on serverless: check now and wait (~30-60s)
        _poll_sync()
    else:
        cfg, profile = load_config()
        threading.Thread(target=poll_once, args=(cfg, profile), daemon=True).start()
    return RedirectResponse(_back(request), 303)


@app.get("/presets", response_class=HTMLResponse)
def presets_page(request: Request):
    if not is_admin(request):  # shows webhook URLs: admin only
        return RedirectResponse("/login?next=/presets", 303)
    q = request.query_params
    draft = None  # pre-fills "New filter" when coming from "Save as new filter…"
    if q.get("applied"):
        draft = filters_from_form(q)
    elif q.get("from", "").isdigit() and db.get_preset(int(q["from"])):
        draft = db.get_preset(int(q["from"]))["filters"]
    return tpl.TemplateResponse(request, "presets.html", dict(
        presets=db.presets(), draft=draft, blank=normalize(DEFAULTS), sources=SOURCES, age_choices=AGE_CHOICES,
        msg=q.get("msg", ""), last=db.get_meta("last_poll"), next_poll=db.get_meta("next_poll")))


@app.post("/presets/save")
async def preset_save(request: Request):
    if not is_admin(request):
        return _deny(request)
    form = await request.form()
    name = (form.get("name") or "").strip() or "Untitled filter"
    pid = db.save_preset(int(form.get("id") or 0) or None, name, filters_from_form(form),
                         (form.get("webhook_url") or "").strip(), form.get("notify") == "on")
    return RedirectResponse(f"/presets?msg=Saved+%E2%80%9C{quote(name)}%E2%80%9D#p{pid}", 303)


@app.post("/presets/delete")
async def preset_delete(request: Request):
    if not is_admin(request):
        return _deny(request)
    form = await request.form()
    db.delete_preset(int(form["id"]))
    return RedirectResponse("/presets?msg=Deleted", 303)


@app.post("/presets/test")
async def preset_test(request: Request):
    if not is_admin(request):
        return _deny(request)
    form = await request.form()
    cfg, _ = load_config()  # also loads .env
    p = db.get_preset(int(form["id"]))
    urls = webhook_list(p.get("webhook_url") or os.environ.get("GCHAT_WEBHOOK_URL", ""))
    if not urls:
        return RedirectResponse("/presets?msg=No+webhook+URL+for+this+filter+or+in+.env", 303)
    m = Matcher(dict(p["filters"], max_age_hours=72))
    sample = [j for j in db.jobs_since(iso(utcnow() - timedelta(hours=72))) if m.match(j)][:3]
    ok = 0
    errors = []
    for url in urls:
        try:
            if sample:
                send_job_cards(url, dict(p, name="Test · " + p["name"]), sample, dashboard_url(cfg))
            else:
                send_gchat(url, f"Test from RemoteHunt: filter “{p['name']}” is connected.")
            ok += 1
        except Exception as e:
            errors.append(str(e))
    msg = f"Test sent to {ok} of {len(urls)} space(s)" + (f". Failed: {errors[0]}" if errors else "")
    return RedirectResponse(f"/presets?msg={quote(msg)}#p{p['id']}", 303)
