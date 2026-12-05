"""Filter presets: each is a dict of rules. A job passes when every rule passes.

Rules (all optional; empty list / 0 means "don't filter on this"):
  title_include      any of these words/phrases in the title
  title_exclude      none of these in the title (e.g. senior, lead)
  text_include       any of these in title + description (e.g. python, sql)
  text_exclude       none of these in title + description (e.g. security clearance)
  locations          job must carry one of these region tags:
                     worldwide, india, apac, emea, americas, other (a place we
                     don't recognise), unknown (no location given)
  remote_only        drop jobs not marked remote
  max_age_hours      posted within the last N hours
  min_score          fit score at least N (0-100)
  sources            only these sources (remoteok, greenhouse, ...)
  job_types          any of these in the job type (full-time, contract, internship, part-time)
  min_salary_usd     drop jobs whose stated max USD salary is below this (no salary = kept)
  companies_exclude  drop these companies
"""
from .textutil import age_hours, kw_regex

DEFAULTS = dict(title_include=[], title_exclude=[], text_include=[], text_exclude=[],
                locations=[], remote_only=True, max_age_hours=3, min_score=0, sources=[],
                job_types=[], min_salary_usd=0, companies_exclude=[])

LIST_FIELDS = ["title_include", "title_exclude", "text_include", "text_exclude", "locations",
               "sources", "job_types", "companies_exclude"]
LOCATION_TAGS = ["worldwide", "india", "apac", "emea", "americas", "other", "unknown"]


def normalize(f: dict) -> dict:
    out = dict(DEFAULTS)
    out.update({k: v for k, v in (f or {}).items() if k in DEFAULTS})
    for k in LIST_FIELDS:
        v = out[k]
        if isinstance(v, str):
            v = v.split(",")
        out[k] = [s.strip() for s in v if s and str(s).strip()]
    out["max_age_hours"] = float(out["max_age_hours"] or 0)
    out["min_score"] = int(out["min_score"] or 0)
    out["min_salary_usd"] = int(out["min_salary_usd"] or 0)
    out["remote_only"] = out["remote_only"] in (True, 1, "1", "true", "on", "yes")
    return out


class Matcher:
    def __init__(self, filters: dict):
        f = self.f = normalize(filters)
        self.t_inc, self.t_exc = kw_regex(f["title_include"]), kw_regex(f["title_exclude"])
        self.x_inc, self.x_exc = kw_regex(f["text_include"]), kw_regex(f["text_exclude"])
        self.jt = kw_regex(f["job_types"])
        self.companies_exc = {c.lower() for c in f["companies_exclude"]}

    def prefilter(self, j) -> bool:
        """Every rule except score (used before a job is scored)."""
        f = self
        if f.f["max_age_hours"] and age_hours(j["posted_at"]) > f.f["max_age_hours"]:
            return False
        if f.f["remote_only"] and not j["remote"]:
            return False
        if f.f["sources"] and j["source"] not in f.f["sources"]:
            return False
        if f.f["locations"] and not set(j["loc_tags"]) & set(f.f["locations"]):
            return False
        title = j["title"] or ""
        if f.t_inc and not f.t_inc.search(title):
            return False
        if f.t_exc and f.t_exc.search(title):
            return False
        text = title + "\n" + (j.get("description") or "")
        if f.x_inc and not f.x_inc.search(text):
            return False
        if f.x_exc and f.x_exc.search(text):
            return False
        if f.jt and not f.jt.search(j.get("job_type") or ""):
            return False
        if f.f["min_salary_usd"] and j.get("salary_max") and j["salary_max"] < f.f["min_salary_usd"]:
            return False
        if (j.get("company") or "").lower() in f.companies_exc:
            return False
        return True

    def match(self, j) -> bool:
        return self.prefilter(j) and (j.get("score") or 0) >= self.f["min_score"]
