"""Job sources. Each fetcher returns a list of normalized job dicts.

Normalized job:
  id, source, company, title, location, loc_tags, remote, url, apply_url, posted_at (ISO UTC),
  description, salary_min, salary_max, salary_text, job_type, tags, detail_url (optional)
"""
import json
import logging
import re
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor

from .locations import tag_location, tags_from_timezones
from .textutil import iso, parse_dt, strip_html

log = logging.getLogger("sources")
UA = {"User-Agent": "Mozilla/5.0 (RemoteHunt personal job tracker)"}


def http_get(url, timeout=30):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def get_json(url, timeout=30):
    return json.loads(http_get(url, timeout))


def _job(**kw):
    base = dict(location="", loc_tags=None, remote=True, url="", apply_url="", posted_at=None,
                description="", salary_min=None, salary_max=None, salary_text="", job_type="",
                tags=[], detail_url=None, logo="")
    base.update(kw)
    if base["loc_tags"] is None:
        base["loc_tags"] = tag_location(base["location"])
    # A country in the title wins: "Junior Software Engineer (Mexico)" is not worldwide.
    for part in re.split(r"[|()–,]| - ", base.get("title") or "")[1:]:
        if not 2 <= len(part.strip()) <= 40:
            continue
        t = tag_location(part)
        if set(t) <= {"india", "apac", "emea", "americas", "worldwide"}:
            base["loc_tags"] = t
            break
    base["apply_url"] = base["apply_url"] or base["url"]
    base["title"] = (base["title"] or "").strip()
    base["company"] = (base["company"] or "").strip()
    return base


_NOT_REMOTE = re.compile(r"\bhybrid\b|\bon-?site\b|\bin[- ]office\b|\bno remote\b|\bnot remote\b|"
                         r"\bremote not\b|\boffice[- ]based\b", re.I)


def _remote_loc(text):
    """Location/first line says remote and doesn't also say hybrid/onsite/'no remote'.
    'Onsite or Remote' / 'Remote (not on-site)' still count as remote."""
    t = (text or "").lower()
    if not ("remote" in t or "anywhere" in t or "worldwide" in t):
        return False
    t2 = re.sub(r"\bnot on-?site\b|on-?site or remote|remote or on-?site|on-?site/remote|remote/on-?site", "", t)
    if re.search(r"\bno remote\b|\bnot remote\b|\bremote not\b", t2):
        return False
    return not _NOT_REMOTE.search(t2) or bool(re.search(r"\b(100%|fully|full) remote\b", t2))


# ---------------- remote job boards ----------------

def remoteok():
    data = get_json("https://remoteok.com/api")
    out = []
    for j in data[1:]:  # first element is a legal notice
        out.append(_job(
            id=f"remoteok:{j['id']}", source="remoteok", company=j.get("company"),
            title=j.get("position"), location=j.get("location") or "",
            url=j.get("url"), apply_url=j.get("apply_url") or j.get("url"),
            posted_at=iso(parse_dt(j.get("epoch") or j.get("date"))),
            description=strip_html(j.get("description")),
            salary_min=j.get("salary_min") or None, salary_max=j.get("salary_max") or None,
            tags=j.get("tags") or [], logo=j.get("company_logo") or j.get("logo") or ""))
    return out


def weworkremotely():
    root = ET.fromstring(http_get("https://weworkremotely.com/remote-jobs.rss"))
    out = []
    for it in root.iter("item"):
        g = lambda tag: (it.findtext(tag) or "").strip()
        raw = g("title")
        company, _, title = raw.partition(": ")
        if not title:
            company, title = "", raw
        region = g("region")
        out.append(_job(
            id=f"wwr:{g('guid') or g('link')}", source="weworkremotely", company=company,
            title=title, location=region, url=g("link"),
            posted_at=iso(parse_dt(g("pubDate"))), description=strip_html(g("description")),
            job_type=g("type"), tags=[g("category")] if g("category") else []))
    return out


def jobicy():
    data = get_json("https://jobicy.com/api/v2/remote-jobs?count=100")
    out = []
    for j in data.get("jobs", []):
        sal = ""
        if j.get("salaryMin"):
            sal = f"{j.get('salaryCurrency', '')} {j['salaryMin']}-{j.get('salaryMax', '')} {j.get('salaryPeriod', '')}"
        usd = j.get("salaryCurrency") == "USD" and j.get("salaryPeriod") == "yearly"
        out.append(_job(
            id=f"jobicy:{j['id']}", source="jobicy", company=j.get("companyName"),
            title=strip_html(j.get("jobTitle")), location=j.get("jobGeo") or "",
            url=j.get("url"), posted_at=iso(parse_dt(j.get("pubDate"))),
            description=strip_html(j.get("jobDescription")),
            salary_min=j.get("salaryMin") if usd else None,
            salary_max=j.get("salaryMax") if usd else None, salary_text=sal.strip(),
            job_type=", ".join(j.get("jobType") or []), tags=j.get("jobIndustry") or [],
            logo=j.get("companyLogo") or ""))
    return out


def himalayas(max_age_hours=12, max_pages=8):
    out = []
    from .textutil import age_hours
    for page in range(max_pages):
        data = get_json(f"https://himalayas.app/jobs/api?limit=20&offset={page * 20}")
        jobs = data.get("jobs", [])
        for j in jobs:
            locs = j.get("locationRestrictions") or []
            tz = j.get("timezoneRestrictions") or []
            if locs:
                tags = tag_location(", ".join(locs))
            elif tz:
                tags = tags_from_timezones(tz) or ["unknown"]
            else:
                tags = ["worldwide"]
            out.append(_job(
                id=f"himalayas:{j.get('guid')}", source="himalayas", company=j.get("companyName"),
                title=j.get("title"), location=", ".join(locs) or "Worldwide", loc_tags=tags,
                url=j.get("applicationLink") or j.get("guid"),
                posted_at=iso(parse_dt(j.get("pubDate"))),
                description=strip_html(j.get("description")),
                salary_min=j.get("minSalary") if j.get("currency") == "USD" else None,
                salary_max=j.get("maxSalary") if j.get("currency") == "USD" else None,
                job_type=j.get("employmentType") or "",
                tags=(j.get("categories") or []) + (j.get("seniority") or []),
                logo=j.get("companyLogo") or ""))
        if not jobs or age_hours(out[-1]["posted_at"]) > max_age_hours:
            break
    return out


def himalayas_search(queries, country="IN"):
    """Himalayas search, newest first, limited to jobs open to `country`.
    Every result is hireable from that country, so it is tagged accordingly."""
    from urllib.parse import quote
    out = []
    cc_tag = "india" if country.upper() == "IN" else "unknown"
    import time
    for n, q in enumerate(queries):
        if n:
            time.sleep(0.6)  # Himalayas rate-limits bursts (HTTP 429)
        url = f"https://himalayas.app/jobs/api/search?q={quote(q)}&country={country}&sort=recent"
        try:
            data = get_json(url)
        except urllib.error.HTTPError as e:
            if e.code != 429:
                raise
            time.sleep(5)
            data = get_json(url)
        for j in data.get("jobs", []):
            locs = j.get("locationRestrictions") or []
            tags = sorted(set(tag_location(", ".join(locs)) if locs else ["worldwide"]) - {"unknown"} | {cc_tag})
            out.append(_job(
                id=f"himalayas:{j.get('guid')}", source="himalayas", company=j.get("companyName"),
                title=j.get("title"), location=", ".join(locs) or "Worldwide", loc_tags=tags,
                url=j.get("applicationLink") or j.get("guid"),
                posted_at=iso(parse_dt(j.get("pubDate"))),
                description=strip_html(j.get("description")),
                salary_min=j.get("minSalary") if j.get("currency") == "USD" else None,
                salary_max=j.get("maxSalary") if j.get("currency") == "USD" else None,
                job_type=j.get("employmentType") or "",
                tags=(j.get("categories") or []) + (j.get("seniority") or []),
                logo=j.get("companyLogo") or ""))
    return out


def hackernews():
    """Top-level comments of the latest 'Ask HN: Who is hiring?' thread.
    Convention: 'Company | Role | Location | REMOTE | ...' on the first line."""
    stories = get_json("https://hn.algolia.com/api/v1/search_by_date?tags=story,author_whoishiring&hitsPerPage=5")
    story = next((s for s in stories["hits"] if "who is hiring" in s["title"].lower()), None)
    if not story:
        return []
    sid = story["objectID"]
    out = []
    for page in range(3):
        d = get_json(f"https://hn.algolia.com/api/v1/search_by_date?tags=comment,story_{sid}"
                     f"&hitsPerPage=200&page={page}")
        for h in d["hits"]:
            if str(h.get("parent_id")) != sid or not h.get("comment_text"):
                continue
            text = strip_html(h["comment_text"].replace("<p>", "\n"))
            first = text.split("\n", 1)[0]
            parts = [p.strip() for p in first.split("|")]
            if len(parts) < 2:
                continue
            url = f"https://news.ycombinator.com/item?id={h['objectID']}"
            out.append(_job(
                id=f"hn:{h['objectID']}", source="hackernews", company=parts[0][:80],
                title=parts[1][:150], location=" | ".join(parts[2:])[:200],
                remote=_remote_loc(first), url=url, posted_at=iso(parse_dt(h["created_at"])),
                description=text))
        if page + 1 >= d.get("nbPages", 1):
            break
    return out


WFH = re.compile(r"\b(remote|work from home|work-from-home|wfh|home based|home-based|fully remote)\b", re.I)


def _adz_time(value, ac):
    """Adzuna India labels local (IST) times as UTC ('19:13Z' for 13:43 UTC); undo that."""
    from datetime import timedelta
    dt = parse_dt(value)
    off = ac.get("timestamp_offset_hours", 5.5)
    return dt - timedelta(hours=off) if dt and off else dt


def adzuna(cfg):
    """Adzuna job search, India: office and work-from-home jobs by category, newest first.
    Needs a free key (ADZUNA_APP_ID / ADZUNA_APP_KEY). The free plan allows a limited number of
    calls a day, so each run asks for a few categories in rotation."""
    import os
    import time
    from urllib.parse import urlencode
    app_id, app_key = os.environ.get("ADZUNA_APP_ID", ""), os.environ.get("ADZUNA_APP_KEY", "")
    if not (app_id and app_key):
        return []
    ac = cfg.get("adzuna") or {}
    cats = ac.get("categories") or []
    per_run = ac.get("per_run", 2)
    every = ac.get("run_every_minutes", 60) * 60
    # checks run every 30 min; only call Adzuna in the first one of each `every` window
    # "Run workflow" button: always fetch. The external timer also uses workflow_dispatch but
    # sends trigger=timer, so it follows the hourly budget like a scheduled run.
    manual = (os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch"
              and os.environ.get("RH_TRIGGER", "manual") != "timer")
    if not manual and every > 30 * 60 and time.time() % every >= 30 * 60:
        return []
    slot = int(time.time() // every)
    pick = [cats[(slot * per_run + i) % len(cats)] for i in range(min(per_run, len(cats)))] if cats else [None]
    out = []
    for cat in pick:
        q = {"app_id": app_id, "app_key": app_key, "results_per_page": 50, "sort_by": "date",
             "max_days_old": ac.get("max_days_old", 2), "content-type": "application/json"}
        if cat:
            q["category"] = cat
        data = get_json(f"https://api.adzuna.com/v1/api/jobs/{ac.get('country', 'in')}/search/1?{urlencode(q)}")
        for j in data.get("results", []):
            title = strip_html(j.get("title"))
            desc = strip_html(j.get("description"))
            loc = (j.get("location") or {}).get("display_name") or "India"
            remote = bool(WFH.search(title) or WFH.search(loc) or WFH.search(desc[:600]))
            sal = ""
            if j.get("salary_min"):
                sal = f"₹{j['salary_min']:,.0f}" + (f"–₹{j['salary_max']:,.0f}" if j.get("salary_max") else "") + " / year"
            out.append(_job(
                id=f"adzuna:{j['id']}", source="adzuna",
                company=(j.get("company") or {}).get("display_name") or "",
                title=title, location=loc + (" (Remote)" if remote else ""),
                loc_tags=["india"], remote=remote, url=j.get("redirect_url"),
                posted_at=iso(_adz_time(j.get("created"), ac)), description=desc, salary_text=sal,
                job_type=" ".join(x for x in (j.get("contract_time"), j.get("contract_type")) if x).replace("_", " "),
                tags=[(j.get("category") or {}).get("label") or ""]))
    return out


def remotive():
    data = get_json("https://remotive.com/api/remote-jobs?limit=200")
    return [_job(
        id=f"remotive:{j['id']}", source="remotive", company=j.get("company_name"),
        title=j.get("title"), location=j.get("candidate_required_location") or "",
        url=j.get("url"), posted_at=iso(parse_dt(j.get("publication_date"))),
        description=strip_html(j.get("description")), salary_text=j.get("salary") or "",
        job_type=j.get("job_type") or "", tags=j.get("tags") or [])
        for j in data.get("jobs", [])]


# ---------------- company applicant-tracking boards ----------------

def greenhouse(slug):
    data = get_json(f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs")
    out = []
    for j in data.get("jobs", []):
        loc = (j.get("location") or {}).get("name") or ""
        out.append(_job(
            id=f"greenhouse:{slug}:{j['id']}", source="greenhouse",
            company=j.get("company_name") or slug, title=j.get("title"), location=loc,
            remote=_remote_loc(loc),
            url=j.get("absolute_url"),
            posted_at=iso(parse_dt(j.get("first_published") or j.get("updated_at"))),
            detail_url=f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs/{j['id']}"))
    return out


def greenhouse_detail(job):
    d = get_json(job["detail_url"])
    return strip_html(d.get("content"))


def lever(slug):
    data = get_json(f"https://api.lever.co/v0/postings/{slug}?mode=json")
    out = []
    for j in data:
        cat = j.get("categories") or {}
        locs = cat.get("allLocations") or [cat.get("location") or ""]
        loc = "; ".join(x for x in locs if x)
        desc = j.get("descriptionPlain") or ""
        for lst in j.get("lists") or []:
            desc += f"\n\n{lst.get('text', '')}\n" + strip_html(lst.get("content"))
        desc += "\n\n" + (j.get("additionalPlain") or "")
        wp = (j.get("workplaceType") or "").lower()
        out.append(_job(
            id=f"lever:{slug}:{j['id']}", source="lever", company=slug, title=j.get("text"),
            location=loc, remote=wp == "remote" if wp else _remote_loc(loc),
            url=j.get("hostedUrl"), apply_url=j.get("applyUrl"),
            posted_at=iso(parse_dt(j.get("createdAt"))), description=desc.strip(),
            job_type=cat.get("commitment") or "", tags=[cat.get("team") or ""]))
    return out


def ashby(slug):
    data = get_json(f"https://api.ashbyhq.com/posting-api/job-board/{slug}?includeCompensation=true")
    out = []
    for j in data.get("jobs", []):
        if j.get("isListed") is False:
            continue
        locs = [j.get("location") or ""] + [s.get("location", "") for s in j.get("secondaryLocations") or []]
        loc = "; ".join(x for x in locs if x)
        comp = (j.get("compensation") or {}).get("compensationTierSummary") or ""
        out.append(_job(
            id=f"ashby:{slug}:{j['id']}", source="ashby", company=slug, title=j.get("title"),
            location=loc, remote=(j.get("workplaceType") or "").lower() == "remote"
            if j.get("workplaceType") else bool(j.get("isRemote")) and _remote_loc(loc),
            url=j.get("jobUrl"), apply_url=j.get("applyUrl"),
            posted_at=iso(parse_dt(j.get("publishedAt"))),
            description=j.get("descriptionPlain") or strip_html(j.get("descriptionHtml")),
            salary_text=comp, job_type=j.get("employmentType") or "",
            tags=[j.get("department") or "", j.get("team") or ""]))
    return out


BOARD_FETCHERS = {"remoteok": remoteok, "weworkremotely": weworkremotely, "jobicy": jobicy,
                  "himalayas": himalayas, "remotive": remotive, "hackernews": hackernews}
ATS_FETCHERS = {"greenhouse": greenhouse, "lever": lever, "ashby": ashby}


def fetch_all(cfg):
    """Fetch every enabled source in parallel. Returns (jobs, per-source report)."""
    enabled = cfg.get("sources", {})
    tasks = [(name, None) for name in BOARD_FETCHERS if enabled.get(name)]
    hs = cfg.get("himalayas_search") or {}
    if enabled.get("himalayas_search") and hs.get("queries"):
        tasks.append(("himalayas_search", "*"))  # one task: queries run one after another
    if enabled.get("adzuna"):
        tasks.append(("adzuna", "*"))
    for ats in ATS_FETCHERS:
        if enabled.get(ats):
            tasks += [(ats, slug) for slug in cfg.get("companies", {}).get(ats, [])]

    def run(task):
        name, slug = task
        try:
            if name == "himalayas_search":
                jobs = himalayas_search(hs["queries"], hs.get("country", "IN"))
            elif name == "adzuna":
                jobs = adzuna(cfg)
            else:
                jobs = ATS_FETCHERS[name](slug) if slug else BOARD_FETCHERS[name]()
            return task, jobs, None
        except Exception as e:  # one broken source must never stop the rest
            msg = f"{e.code}" if isinstance(e, urllib.error.HTTPError) else type(e).__name__ + ": " + str(e)[:120]
            return task, [], msg

    jobs, report = [], {}
    with ThreadPoolExecutor(max_workers=16) as ex:
        for (name, slug), js, err in ex.map(run, tasks):
            key = f"{name}:{slug}" if slug and slug != "*" else name
            report[key] = err or len(js)
            if err:
                log.warning("source %s failed: %s", key, err)
            jobs += js
    return jobs, report
