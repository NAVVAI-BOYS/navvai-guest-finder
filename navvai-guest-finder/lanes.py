"""The two lanes: podcast guests and companies hiring. Each returns leads keyed for merging."""
import datetime as dt
import re

import alerts
import sources
from store import norm, norm_company, norm_domain

# ------------------------------------------------------------ guest extraction (no AI fallback)

NAME = r"([A-Z][a-zA-Z'\.]+(?:[ \-][A-Z][a-zA-Z'\.]+){1,2})"
ROLE = (r"(Co[\- ]?Founder(?: and| &)? CEO|Founder(?: and| &)? CEO|Co[\- ]?Founder|Founder|CEO|CRO|CMO|COO|CTO|CFO|"
        r"President|Managing Director|Managing Partner|Partner|Principal|"
        r"Chief [A-Za-z]+(?: [A-Za-z]+)? Officer|(?:SVP|EVP|VP|Vice President|Head|Director)(?: of)? [A-Z][A-Za-z&]+(?: [A-Z][A-Za-z&]+)?)")
COMPANY = r"([A-Z0-9][\w&\.\-]*(?: [A-Z0-9][\w&\.\-]*){0,3})"

PATTERNS = [
    re.compile(NAME + r",? (?:the )?" + ROLE + r" (?:of|at|@) " + COMPANY),
    re.compile(r"(?:with|featuring|feat\.?|ft\.?|w/|guest:?)\s+" + NAME + r"(?:,? (?:the )?" + ROLE + r"(?: (?:of|at|@) " + COMPANY + r")?)?", re.I),
    re.compile(r"^" + NAME + r"\s*(?:[|:]| \- | – | — )"),
    re.compile(r"(?:[|:]| \- | – | — )\s*" + NAME + r"\s*$"),
    re.compile(r"(?:[|:]| \- | – | — )\s*" + NAME + r"(?:,| of| from| at)? (?:the )?" + ROLE + r"(?: (?:of|at|@) " + COMPANY + r")?"),
]

NOT_NAMES = set("""the how why what when where who episode ep part our your my this that with from inside building scaling
growth sales marketing ai b2b saas leadership interview special bonus live season trailer welcome new best top future
podcast show weekly daily monday friday founder ceo""".split())


def _good_name(n):
    parts = n.replace("-", " ").split()
    if not 2 <= len(parts) <= 3:
        return False
    if any(p.lower().strip(".") in NOT_NAMES for p in parts):
        return False
    return all(p[0].isupper() and len(p) > 1 for p in parts)


def regex_guest(title, desc):
    for text in (title, desc[:400]):
        for pat in PATTERNS:
            m = pat.search(text or "")
            if not m:
                continue
            g = [x for x in m.groups()]
            name = (g[0] or "").strip()
            if pat.flags & re.I:
                # case insensitive pattern can grab a lowercase word; recheck
                if not _good_name(name):
                    continue
            if not _good_name(name):
                continue
            role = (g[1] or "").strip() if len(g) > 1 and g[1] else ""
            company = (g[2] or "").strip(" .,") if len(g) > 2 and g[2] else ""
            return {"name": name, "title": role, "company": company}
    return None


# ------------------------------------------------------------ ICP helpers

def _hits(text, words):
    t = " " + norm(text) + " "
    return [w for w in words if w and (" " + norm(w) + " ") in t]


def _within(date, days):
    if not date:
        return True
    try:
        d = dt.date.fromisoformat(date[:10])
    except ValueError:
        return True
    return (dt.date.today() - d).days <= days


# ------------------------------------------------------------ podcast lane

def run_podcast(icp, log, host_names=None):
    host_names = {norm(h) for h in (host_names or [])}
    lookback = int(icp.get("lookback_days") or 180)
    min_shows = int(icp.get("min_shows") or 2)
    want = int(icp.get("target_podcast") or 100)
    per_term = max(40, min(200, want))  # Apple returns up to 200 shows a search
    countries = icp.get("countries") or ["us"]
    shows = {}
    pi_count = 0
    yt_eps = []
    for term in icp.get("podcast_topics") or []:
        for c in countries:
            try:
                for s in sources.search_shows(term, c, per_term):
                    shows.setdefault(s["id"], s)
            except sources.SourceError as e:
                log(f"Apple search failed for '{term}' ({c}): {e}")
        try:
            got = sources.podcastindex_shows(term)
            if got is not None:
                feeds = {s["feed"] for s in shows.values()}
                for s in got:
                    if s["feed"] not in feeds:
                        shows.setdefault(s["id"], s)
                        pi_count += 1
        except sources.SourceError as e:
            log(f"Podcast Index search failed for '{term}': {e}")
        try:
            got = sources.youtube_episodes(term, lookback)
            if got is not None:
                yt_eps += got
        except sources.SourceError as e:
            log(f"YouTube search failed for '{term}': {e}")
    log(f"Found {len(shows)} shows across {len(icp.get('podcast_topics') or [])} topics"
        + (f" ({pi_count} extra from Podcast Index)" if pi_count else "")
        + (f", plus {len(yt_eps)} YouTube episodes" if yt_eps else ""))

    episodes = []
    max_shows = max(int(icp.get("max_shows") or 150), want * 2)
    for s in list(shows.values())[:max_shows]:
        try:
            items = sources.read_feed(s["feed"])
        except sources.SourceError as e:
            log(f"Skipped feed {s['name']}: {e}")
            continue
        for it in items:
            if _within(it["date"], lookback):
                episodes.append({**it, "show": s})
    episodes += [e for e in yt_eps if _within(e["date"], lookback)]
    tagged = sum(1 for e in episodes if e.get("tagged_guests"))
    log(f"Read {len(episodes)} episodes from the last {lookback} days"
        + (f", {tagged} with the guest named in the feed's own guest tag" if tagged else ""))

    parsed = [None] * len(episodes)
    used_ai = False
    try:
        for start in range(0, len(episodes), 40):
            chunk = episodes[start:start + 40]
            got = sources.claude_extract(chunk)
            if got is None:
                break
            used_ai = True
            parsed[start:start + len(chunk)] = got
    except sources.SourceError as e:
        log(f"AI guest reading failed, using pattern matching instead: {e}")
        alerts.check("Anthropic", e)
        parsed = [None] * len(episodes)
        used_ai = False
    for i, ep in enumerate(episodes):
        if ep.get("tagged_guests"):
            g = ep["tagged_guests"][0]
            from_text = regex_guest(ep["title"], ep["desc"]) or {}
            same = norm(from_text.get("name", "")) == norm(g["name"])
            parsed[i] = {"name": g["name"], "title": from_text.get("title", "") if same else "",
                         "company": from_text.get("company", "") if same else ""}
        elif parsed[i] is None and not used_ai:
            parsed[i] = regex_guest(ep["title"], ep["desc"])

    people = {}
    for ep, g in zip(episodes, parsed):
        if not g or not _good_name(g["name"]):
            continue
        key = norm(g["name"])
        if key in host_names:
            continue
        p = people.setdefault(key, {"name": g["name"], "titles": [], "companies": [], "appearances": []})
        if g.get("title"):
            p["titles"].append(g["title"])
        if g.get("company"):
            p["companies"].append(g["company"])
        if not any(a["show_id"] == ep["show"]["id"] and a["episode"] == ep["title"] for a in p["appearances"]):
            p["appearances"].append({"show_id": ep["show"]["id"], "show": ep["show"]["name"],
                                     "episode": ep["title"], "date": ep["date"],
                                     "url": ep["link"] or ep["show"]["url"], "text": ep["desc"][:300],
                                     "links": ep.get("links", [])})

    titles = icp.get("titles") or []
    excludes = icp.get("exclude") or []
    leads = []
    for key, p in people.items():
        show_ids = {a["show_id"] for a in p["appearances"]}
        if len(show_ids) < min_shows:
            continue
        title = max(set(p["titles"]), key=p["titles"].count) if p["titles"] else ""
        company = max(set(p["companies"]), key=p["companies"].count) if p["companies"] else ""
        blob = " ".join([title, company] + [a["episode"] + " " + a["text"] for a in p["appearances"]])
        if _hits(blob, excludes):
            continue
        title_hit = _hits(title, titles) if title else []
        if title and titles and not title_hit:
            continue
        industry_hit = _hits(blob, icp.get("industries") or [])
        p["appearances"].sort(key=lambda a: a["date"] or "", reverse=True)
        leads.append({
            "lane": "podcast",
            "key": "p:" + key,
            "name": p["name"],
            "title": title,
            "company": company,
            "domain": "",
            "site_links": sorted({u for a in p["appearances"] for u in a.get("links", [])})[:40],
            "shows": len(show_ids),
            "last_seen": p["appearances"][0]["date"] or "",
            "evidence": [{"label": f"{a['show']}: {a['episode']}", "url": a["url"], "date": a["date"]}
                         for a in p["appearances"][:8]],
            "checks": {
                "title": "matches" if title_hit else ("not found" if not title else "no filter"),
                "industry": ", ".join(industry_hit[:3]) if industry_hit else "",
            },
        })
    leads.sort(key=lambda x: (x["shows"], x["last_seen"]), reverse=True)
    log(f"{len(people)} named guests, {len(leads)} on {min_shows}+ shows and inside the ICP"
        + (" (guests read by AI)" if used_ai else " (guests read by pattern matching)"))
    return leads


# ------------------------------------------------------------ hiring lane

AREAS = [
    ("marketing", ["marketing", "brand", "content", "demand", "growth", "podcast", "communications", "pr ", "partnership", "events"]),
    ("sales", ["sales", "business development", "account executive", "sdr", "bdr", "revenue", "account manager"]),
    ("finance", ["finance", "accounting", "transaction", "quality of earnings", "qoe", "due diligence", "controller", "audit", "tax"]),
    ("engineering", ["engineer", "developer", "devops", "software", "data"]),
    ("it", [" it ", "infrastructure", "security", "systems administrator"]),
    ("hr", ["hr ", "people", "talent", "recruit"]),
    ("operations", ["operations", "logistics", "supply chain"]),
]


def area_for(text):
    t = " " + norm(text) + " "
    for area, words in AREAS:
        if any(w in t for w in words):
            return area
    return "operations"


def _employees(v):
    m = re.search(r"\d[\d,]*", str(v or ""))
    return int(m.group(0).replace(",", "")) if m else None


def run_hiring(icp, log):
    kws = icp.get("hiring_roles") or []
    countries = icp.get("countries") or ["us"]
    if not kws:
        log("No hiring roles set, skipped")
        return []
    jobs = []
    used = []
    try:
        want = int(icp.get("target_hiring") or 100)
        per_search = max(int(icp.get("max_jobs_per_search") or 100), min(1000, (want * 4) // max(1, len(kws) * len(countries)) + 1))
        got = sources.apify_jobs(kws, countries, per_search, icp.get("max_usd") or 2)
        if got is not None:
            jobs += got
            used.append(f"LinkedIn via Apify ({len(got)})")
    except sources.SourceError as e:
        log(f"Apify failed: {e}")
        alerts.check("Apify", e)
    try:
        got = sources.adzuna_jobs(kws, countries)
        if got is not None:
            jobs += got
            used.append(f"Adzuna ({len(got)})")
    except sources.SourceError as e:
        log(f"Adzuna failed: {e}")
    try:
        got = sources.reed_jobs(kws, countries)
        if got is not None:
            jobs += got
            used.append(f"Reed ({len(got)})")
    except sources.SourceError as e:
        log(f"Reed failed: {e}")
    watch = icp.get("watch_companies") or []
    if watch:
        n = 0
        for slug in watch:
            for j in sources.careers_page_jobs(slug):
                jobs.append(j)
                n += 1
        used.append(f"careers pages of {len(watch)} watched companies ({n} roles)")
    if not used:
        log("No job source connected. Add APIFY_TOKEN, ADZUNA_APP_ID and ADZUNA_APP_KEY, or REED_API_KEY in Render,"
            " or list companies to watch in the ICP")
        return []
    log("Job ads pulled: " + ", ".join(used))

    excludes = (icp.get("exclude") or []) + (icp.get("exclude_hiring") or [])
    min_emp = int(icp.get("min_employees") or 0)
    max_emp = int(icp.get("max_employees") or 0)
    companies = {}
    dropped = {"agency or excluded word": 0, "size": 0, "no company": 0, "role not matched": 0}
    for j in jobs:
        if not j["company"]:
            dropped["no company"] += 1
            continue
        if _hits(j["company"] + " " + j["industry"], excludes):
            dropped["agency or excluded word"] += 1
            continue
        if not _hits(j["title"], kws) and not any(norm(k) in norm(j["title"]) for k in kws):
            dropped["role not matched"] += 1
            continue
        n = _employees(j["employees"])
        if n is not None and ((min_emp and n < min_emp) or (max_emp and n > max_emp)):
            dropped["size"] += 1
            continue
        key = norm_company(j["company"])
        c = companies.setdefault(key, {"company": j["company"], "domain": "", "linkedin": "", "employees": "",
                                       "industry": "", "jobs": []})
        c["domain"] = c["domain"] or norm_domain(j["website"])
        c["linkedin"] = c["linkedin"] or j["linkedin"]
        c["employees"] = c["employees"] or (str(j["employees"]) if j["employees"] else "")
        c["industry"] = c["industry"] or (", ".join(j["industry"]) if isinstance(j["industry"], list) else j["industry"])
        c["about"] = c.get("about") or j.get("about", "")
        c["hq"] = c.get("hq") or j.get("hq", "")
        c.setdefault("locations", []).append(j.get("location", ""))
        if not any(x["url"] == j["url"] or (x["title"] == j["title"] and x["location"] == j["location"]) for x in c["jobs"]):
            c["jobs"].append(j)

    leads = []
    for key, c in companies.items():
        c["jobs"].sort(key=lambda x: x["date"] or "", reverse=True)
        top = c["jobs"][0]
        area = area_for(" ".join(x["title"] for x in c["jobs"]))
        industry_hit = _hits(c["industry"] + " " + c["company"], icp.get("industries") or [])
        leads.append({
            "lane": "hiring",
            "key": "h:" + key,
            "name": "",
            "title": "",
            "company": c["company"],
            "domain": c["domain"],
            "linkedin": c["linkedin"],
            "employees": c["employees"],
            "industry": c["industry"],
            "about": c.get("about", ""),
            "hq": c.get("hq", ""),
            "job_locations": [x for x in c.get("locations", []) if x][:6],
            "hiring_for": top["title"],
            "open_roles": len(c["jobs"]),
            "invite": ["ceo", area] if area != "ceo" else ["ceo"],
            "last_seen": top["date"] or "",
            "evidence": [{"label": f"{x['title']} ({x['location'] or 'location not given'}, {x['source']})",
                          "url": x["url"], "date": x["date"]} for x in c["jobs"][:6]],
            "checks": {"industry": ", ".join(industry_hit[:3]) if industry_hit else "",
                       "size": c["employees"] or "not given"},
        })
    leads.sort(key=lambda x: (x["open_roles"], x["last_seen"]), reverse=True)
    log(f"{len(leads)} companies hiring for the roles you set. Dropped: "
        + ", ".join(f"{v} {k}" for k, v in dropped.items() if v) if any(dropped.values()) else
        f"{len(leads)} companies hiring for the roles you set")
    return leads
