"""Tag a job's location text with regions, so filters can keep only jobs you can take.

Tags: worldwide, india, apac, emea, americas, unknown.
A job can carry several (e.g. "Remote - India or EMEA" -> india, emea).
"""
import re

from .textutil import kw_regex

WORLDWIDE = kw_regex(["worldwide", "anywhere", "global", "globally", "work from anywhere",
                      "remote anywhere", "any location", "international", "all countries"])
INDIA = kw_regex(["india", "bangalore", "bengaluru", "mumbai", "delhi", "new delhi", "hyderabad",
                  "pune", "chennai", "gurgaon", "gurugram", "noida", "kolkata", "ahmedabad",
                  "ist", "utc+5:30", "gmt+5:30", "utc+05:30", "gmt+05:30"])
APAC = kw_regex(["apac", "asia", "asia pacific", "asia-pacific", "south asia", "southeast asia",
                 "singapore", "philippines", "indonesia", "malaysia", "vietnam", "thailand",
                 "japan", "korea", "australia", "new zealand", "sri lanka", "bangladesh",
                 "nepal", "pakistan", "hong kong", "taiwan", "china", "beijing", "shanghai", "shenzhen", "tokyo", "middle east", "uae", "dubai",
                 "kuwait", "qatar", "saudi arabia", "bahrain", "oman", "gcc"])
EMEA = kw_regex(["emea", "europe", "european", "eu", "uk", "united kingdom", "england", "ireland",
                 "germany", "france", "spain", "portugal", "netherlands", "poland", "italy",
                 "sweden", "denmark", "norway", "finland", "switzerland", "austria", "belgium",
                 "romania", "czech", "greece", "estonia", "lithuania", "africa", "nigeria",
                 "kenya", "south africa", "egypt", "israel", "turkey", "cet", "gmt", "berlin",
                 "london", "paris", "amsterdam", "madrid", "lisbon", "warsaw", "dublin"])
AMERICAS = kw_regex(["us", "usa", "u.s.", "united states", "america", "americas", "north america",
                     "canada", "latam", "latin america", "south america", "mexico", "brazil",
                     "argentina", "colombia", "chile", "peru", "est", "pst", "cst", "new york",
                     "san francisco", "toronto", "california", "texas", "seattle", "boston",
                     "austin", "chicago", "remote-us", "remote us", "ny", "nyc", "sf"])


def tag_location(text: str | None) -> list[str]:
    t = (text or "").strip().lower()
    t = re.sub(r"\(hq\)", "", t)
    tags = []
    if WORLDWIDE.search(t):
        tags.append("worldwide")
    if INDIA.search(t):
        tags.append("india")
    if APAC.search(t):
        tags.append("apac")
    if EMEA.search(t):
        tags.append("emea")
    if AMERICAS.search(t):
        tags.append("americas")
    if not tags:
        # Only "Remote"/"Hybrid" etc. or nothing at all: we can't tell -> "unknown".
        # A place is named that we don't recognise (e.g. "Jamaica") -> "other".
        rest = NOISE.sub(" ", t)
        tags.append("other" if re.search(r"[a-z]{3,}", rest) else "unknown")
    return tags


NOISE = re.compile(r"\b(remote|remotely|hybrid|on-?site|office|full[- ]?time|part[- ]?time|"
                   r"contract|distributed|first|friendly|based|only|or|and|in|from|the|"
                   r"time ?zones?|timezone|flexible|location|locations|multiple|team|wfh|"
                   r"work|home|any|opportunity|n/a|tbd)\b|[^a-z ]", re.I)


def tags_from_timezones(offsets) -> list[str]:
    """Himalayas gives allowed UTC offsets; IST (5.5) means India can apply."""
    tags = set()
    for o in offsets or []:
        try:
            o = float(o)
        except (TypeError, ValueError):
            continue
        if 4 <= o <= 6.5:
            tags.add("india")
        if 5 <= o <= 12:
            tags.add("apac")
        if -1 <= o <= 4:
            tags.add("emea")
        if -10 <= o <= -3:
            tags.add("americas")
    return sorted(tags)
