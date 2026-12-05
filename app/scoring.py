"""Fit score 0-100: a fast keyword score for every job, plus an optional Gemini
judgement for jobs that already pass a filter preset."""
import json
import logging
import os
import re
import urllib.error
import urllib.request

from .textutil import kw_regex

log = logging.getLogger("scoring")

SENIOR = kw_regex(["senior", "sr", "staff", "principal", "lead", "director", "head of", "manager",
                   "vp", "architect", "chief"])
YEARS = re.compile(r"(\d{1,2})\s*\+?\s*(?:-\s*\d{1,2}\s*)?(?:years|yrs)", re.I)


class KeywordScorer:
    def __init__(self, profile):
        self.titles = sorted(profile.get("titles", {}).items(), key=lambda kv: -kv[1])
        self.title_res = [(t, w, kw_regex([t])) for t, w in self.titles]
        self.skills = profile.get("skills", {})
        self.skill_res = [(s, w, kw_regex([s])) for s, w in self.skills.items()]
        self.max_skill = sum(sorted(self.skills.values(), reverse=True)[:12]) or 1

    def score(self, j):
        title, text = j["title"] or "", (j["title"] or "") + "\n" + (j.get("description") or "")
        tags_text = " ".join(j.get("tags") or [])
        reasons = {"title": None, "skills": [], "penalties": []}
        pts = 0
        for t, w, rx in self.title_res:
            if rx.search(title):
                pts += w
                reasons["title"] = t
                break
        hit = [(s, w) for s, w, rx in self.skill_res if rx.search(text) or rx.search(tags_text)]
        reasons["skills"] = [s for s, _ in hit]
        pts += round(45 * min(1.0, sum(w for _, w in hit) / self.max_skill))
        tags = set(j.get("loc_tags") or [])
        if tags & {"worldwide", "india"}:
            pts += 15
        elif "apac" in tags:
            pts += 10
        elif "unknown" in tags:
            pts += 5
        if SENIOR.search(title):
            pts -= 25
            reasons["penalties"].append("senior title")
        yrs = [int(m.group(1)) for m in YEARS.finditer(text[:6000]) if int(m.group(1)) < 20]
        if yrs and min(yrs) >= 4:
            pts -= 15
            reasons["penalties"].append(f"asks {min(yrs)}+ years")
        return max(0, min(100, pts)), reasons


PROMPT = """You screen remote jobs for one candidate. Be strict and honest.

CANDIDATE
{profile}

JOB
Title: {title}
Company: {company}
Location: {location}
Type: {job_type}
Description:
{description}

Answer in JSON with keys:
  score: integer 0-100, how likely this candidate gets an interview (consider role fit,
         seniority/years asked, skills overlap, and whether someone living in India can be hired)
  verdict: "apply", "maybe" or "skip"
  eligible_from_india: true, false or null if unclear
  summary: one sentence on why
  matches: up to 4 short phrases, the candidate's strongest matching points
  gaps: up to 3 short phrases, requirements the candidate lacks
"""


class GeminiScorer:
    def __init__(self, profile, models):
        self.key = os.environ.get("GEMINI_API_KEY", "").strip()
        self.models = models
        self.profile = "\n".join(f"{k}: {v}" for k, v in profile.items()
                                 if k in ("headline", "location", "experience_years", "education", "summary"))
        self.profile += "\nskills: " + ", ".join(profile.get("skills", {}))

    @property
    def enabled(self):
        return bool(self.key)

    def score(self, j):
        prompt = PROMPT.format(profile=self.profile, title=j["title"], company=j["company"],
                               location=j["location"], job_type=j.get("job_type") or "",
                               description=(j.get("description") or "")[:9000])
        body = json.dumps({
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"responseMimeType": "application/json", "temperature": 0.2},
        }).encode()
        last = None
        for model in self.models:
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
            req = urllib.request.Request(url, data=body, headers={
                "Content-Type": "application/json", "x-goog-api-key": self.key})
            try:
                with urllib.request.urlopen(req, timeout=60) as r:
                    data = json.loads(r.read())
                text = data["candidates"][0]["content"]["parts"][0]["text"]
                out = json.loads(text)
                out["model"] = model
                return max(0, min(100, int(out.get("score", 0)))), out
            except urllib.error.HTTPError as e:
                last = f"{model}: HTTP {e.code}"
                if e.code in (400, 401, 403):  # bad key: other models won't help
                    break
            except Exception as e:
                last = f"{model}: {type(e).__name__}"
        log.warning("Gemini scoring failed (%s); keeping keyword score", last)
        return None
