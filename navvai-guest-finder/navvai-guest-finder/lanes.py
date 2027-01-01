"""The lanes: podcast guests and event speakers, and companies hiring. Each returns leads keyed for merging."""
import datetime as dt
import os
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


LEAD_WORDS = {"head", "director", "vp", "vice", "president", "lead", "chief", "svp", "evp", "avp", "leader"}
ROLE_SAME = {"gen": "generation", "mgr": "manager", "dev": "development", "biz": "business", "eng": "engineer",
             "engineering": "engineer", "engineers": "engineer", "sr": "senior", "partnership": "partnerships",
             "bd": "business development", "bdr": "business development representative",
             "sdr": "sales development representative", "ae": "account executive", "mktg": "marketing"}
ROLE_SKIP = {"of", "and", "the", "for", "a", "an", "to", "in", "at", "senior", "junior", "sr", "associate", "global",
             "regional", "national", "us", "na", "americas", "remote", "hybrid", "i", "ii", "iii", "iv"}


def _role_words(text):
    words = []
    for w in norm(text).split():
        w = ROLE_SAME.get(w, w)
        for x in w.split():
            if x in ROLE_SKIP:
                continue
            words.append("LEAD" if x in LEAD_WORDS else x.rstrip("s") if len(x) > 4 else x)
    return set(words)


def role_match(title, roles):
    """A job title matches a hiring role when every word of the role is in the title, in any order, with titles that
    mean the same treated alike: 'head of marketing' matches 'VP of Marketing' and 'Director, Marketing', and
    'partnerships manager' matches 'Partnership Manager'. Exact wording used to drop about half of the paid ads."""
    have = _role_words(title)
    for r in roles:
        need = _role_words(r)
        if need and need <= have:
            return True
    return False


def _within(date, days):
    if not date:
        return True
    try:
        d = dt.date.fromisoformat(date[:10])
    except ValueError:
        return True
    return (dt.date.today() - d).days <= days


def source_map(icp, log):
    """Where this ICP's people show up (named podcasts, events, publications, hashtags). Made once and kept a month."""
    m = icp.get("source_map") or {}
    try:
        fresh = m.get("made") and (dt.date.today() - dt.date.fromisoformat(m["made"])).days < int(os.environ.get("SOURCE_MAP_DAYS", "30"))
    except ValueError:
        fresh = False
    if fresh:
        return m
    if os.environ.get("SOURCE_MAP", "1") != "1":
        return m
    try:
        got = sources.claude_source_map(icp.get("summary", ""), (icp.get("podcast_topics") or []) + (icp.get("event_topics") or []),
                                        icp.get("titles") or [], icp.get("countries") or ["us"])
    except sources.SourceError as e:
        log(f"Could not map where these people show up: {str(e)[:120]}")
        return m
    if not got:
        return m
    icp["source_map"] = got
    icp["_source_map_new"] = True
    log(f"Mapped where these people show up: {len(got['podcasts'])} named podcasts, {len(got['events'])} events, "
        f"{len(got['publications'])} publications and {len(got['hashtags'])} LinkedIn hashtags, "
        f"for example {', '.join((got['events'] + got['podcasts'])[:4])}")
    return got


# ------------------------------------------------------------ podcast lane

def run_podcast(icp, log, host_names=None):
    host_names = {norm(h) for h in (host_names or [])}
    lookback = int(icp.get("lookback_days") or 1095)
    min_shows = int(icp.get("min_shows") or 1)
    want = int(icp.get("target_podcast") or 100)
    per_term = max(100, min(200, want * 2))  # Apple returns up to 200 shows a search
    countries = icp.get("countries") or ["us"]
    shows = {}
    pi_count = 0
    yt_eps = []
    ep_hits = []
    topics = list(icp.get("podcast_topics") or [])
    extra = []
    if topics and os.environ.get("EXPAND_TERMS", "1") == "1":
        try:
            extra = sources.claude_expand_terms(icp.get("summary", ""), topics, int(os.environ.get("EXTRA_TERMS", "25"))) or []
        except sources.SourceError as e:
            log(f"Could not widen the search terms: {str(e)[:120]}")
        if extra:
            log(f"Widened the search with {len(extra)} more terms, such as {', '.join(extra[:4])}")
    yt_left = int(os.environ.get("YT_MAX_SEARCHES", "30"))
    smap = source_map(icp, log)
    named = 0
    for name in smap.get("podcasts") or []:
        try:
            got = sources.search_shows(name, (icp.get("countries") or ["us"])[0], 3)
        except sources.SourceError:
            continue
        want_words = set(norm(name).split()) - {"the", "podcast", "show", "a", "of", "and"}
        for sh in got[:3]:
            have = set(norm(sh["name"]).split())
            if want_words and len(want_words & have) >= max(1, len(want_words) // 2):
                sh["named"] = True
                if sh["id"] not in shows:
                    named += 1
                shows[sh["id"]] = sh
                break
    if smap.get("podcasts"):
        n_named = sum(1 for x in shows.values() if x.get("named"))
        log(f"Found {n_named} of the {len(smap['podcasts'])} named podcasts these people go on on Apple Podcasts")
    for term in topics + extra:
        for c in countries:
            try:
                for s in sources.search_shows(term, c, per_term):
                    shows.setdefault(s["id"], s)
            except sources.SourceError as e:
                log(f"Apple search failed for '{term}' ({c}): {e}")
            try:
                ep_hits += sources.search_episodes(term, c, 200)
            except sources.SourceError as e:
                log(f"Apple episode search failed for '{term}' ({c}): {e}")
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
        if yt_left > 0:
            try:
                got = sources.youtube_episodes(term, lookback)
                yt_left -= 1
                if got is not None:
                    yt_eps += got
                else:
                    yt_left = 0
            except sources.SourceError as e:
                log(f"YouTube search failed for '{term}': {e}")
                if "quota" in str(e).lower() or "403" in str(e):
                    yt_left = 0
    # people at the client's target companies who have been on any podcast, found by name across every show
    by_company = []
    # the client's own list first, then good fits found by the companies lane, so speakers at those are found too
    named = list(dict.fromkeys((icp.get("target_companies") or []) + (icp.get("found_companies") or [])[::-1]))
    for t in named[: int(os.environ.get("TARGET_PERSON_SEARCHES", "300"))]:
        name = re.sub(r"\s*\([^)]*\)\s*$", "", t).strip()
        if len(name) < 4:
            continue
        try:
            got = sources.podcastindex_byperson(f'"{name}"', 30)
        except sources.SourceError as e:
            log(f"Podcast Index name search failed for {name}: {str(e)[:100]}")
            continue
        if got is None:
            break
        by_company += got
    if by_company:
        log(f"{len(by_company)} episodes name one of the {len(named)} target and found companies")
    log(f"Found {len(shows)} shows across {len(topics) + len(extra)} search terms"
        + (f" ({pi_count} extra from Podcast Index)" if pi_count else "")
        + (f", plus {len(yt_eps)} YouTube episodes" if yt_eps else "")
        + (f", plus {len(ep_hits)} matching episodes from Apple's episode search" if ep_hits else ""))

    episodes = []
    max_shows = max(int(icp.get("max_shows") or 300), want * 3)
    strong_words = (icp.get("industries") or []) + topics
    deep = int(os.environ.get("DEEP_FEED_ITEMS", "150"))
    deep_n = 0
    for s in sorted(shows.values(), key=lambda x: not x.get("named"))[:max_shows]:
        # a show whose name is squarely on the ICP is read further back, since most of its guests will fit
        n_items = deep if (s.get("named") or _hits(s.get("name", ""), strong_words)) else 60
        deep_n += n_items == deep
        try:
            items = sources.read_feed(s["feed"], n_items)
        except sources.SourceError as e:
            log(f"Skipped feed {s['name']}: {str(e).splitlines()[0][:90] if str(e) else 'not readable'}")
            continue
        for it in items:
            if _within(it["date"], lookback):
                episodes.append({**it, "show": s})
    if deep_n:
        log(f"Read {deep_n} shows that are squarely on the ICP further back, up to {deep} episodes each")
    episodes += [e for e in yt_eps if _within(e["date"], lookback)]
    episodes += [e for e in by_company if _within(e["date"], max(lookback, 730))]
    seen_eps = {(e["show"]["id"], norm(e["title"])) for e in episodes}
    for e in ep_hits:
        k = (e["show"]["id"], norm(e["title"]))
        if k not in seen_eps and _within(e["date"], lookback):
            seen_eps.add(k)
            episodes.append(e)
    tagged = sum(1 for e in episodes if e.get("tagged_guests"))
    log(f"Read {len(episodes)} episodes from the last {lookback} days"
        + (f", {tagged} with the guest named in the feed's own guest tag" if tagged else ""))

    # newest first, and only as many as the target needs, so a small run is not slowed by thousands of episodes
    for e in by_company:
        e["target"] = True
    # most relevant first, not newest first: an episode that talks about the ICP's own industry and topics beats a new
    # episode of a loosely matched show, which matters most for a narrow ICP
    rel_words = (icp.get("industries") or []) + topics + extra
    for e in episodes:
        e["_rel"] = len(_hits(e["title"] + " " + e["desc"], rel_words)) + 2 * bool(e["show"].get("named"))
    episodes.sort(key=lambda e: (bool(e.get("target")), min(e["_rel"], 3), bool(e.get("tagged_guests")), e.get("date") or ""),
                  reverse=True)
    on_topic = sum(1 for e in episodes if e["_rel"])
    cap = max(int(os.environ.get("MIN_EPISODES", "1500")), want * int(os.environ.get("EPISODES_PER_GUEST", "40")))
    if len(episodes) > cap:
        log(f"Reading the {cap} most relevant episodes ({on_topic} of {len(episodes)} mention the ICP's industry or topics)")
        episodes = episodes[:cap]

    parsed = [None] * len(episodes)
    used_ai = False
    try:
        from concurrent.futures import ThreadPoolExecutor
        starts = list(range(0, len(episodes), 40))
        with ThreadPoolExecutor(max_workers=4) as pool:
            futs = [(st, pool.submit(sources.claude_extract, episodes[st:st + 40])) for st in starts]
            for n, (st, f) in enumerate(futs):
                got = f.result()
                if got is None:
                    continue
                used_ai = True
                parsed[st:st + len(got)] = got
                if n % 5 == 4 and n + 1 < len(futs):
                    log(f"Reading guest names: {min(st + 40, len(episodes))} of {len(episodes)} episodes")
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
        title_hit = _hits(title, titles) if title else []  # a title outside the list costs points in the score, it does not drop them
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
    log(f"{len(people)} named guests, {len(leads)} on {min_shows}+ {'show' if min_shows == 1 else 'shows'} and passed on to be scored"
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


LAST_PAID_ADS = [0]  # LinkedIn ads pulled through Apify in the last hiring round, to estimate its cost


def run_hiring(icp, log, per_search=None, locations=None, free=True):
    """One round of the hiring search. Round 1 uses the free boards first and tops up from LinkedIn; later rounds
    (per_search and locations set) go deeper on LinkedIn only, as the free boards would give the same ads again."""
    kws = icp.get("hiring_roles") or []
    countries = icp.get("countries") or ["us"]
    if not kws:
        log("No hiring roles set, skipped")
        return []
    jobs = []
    used, failed = [], []
    want = int(icp.get("target_hiring") or 100)
    LAST_PAID_ADS[0] = 0
    if not free:
        try:
            got = sources.apify_jobs(kws, countries, per_search or 100, icp.get("max_usd") or 2, log, locations)
            if got is not None:
                jobs = got
                LAST_PAID_ADS[0] = len(got)
                used.append(f"LinkedIn via Apify ({len(got)})")
        except sources.SourceError as e:
            log(f"Apify failed: {e}")
            alerts.check("Apify", e)
            return []
        if not used:
            return []
        log("Job ads pulled: " + ", ".join(used))
        return _hiring_leads(jobs, icp, kws, log)
    # free job boards first; LinkedIn through Apify (paid) only tops up what they could not cover
    try:
        got = sources.adzuna_jobs(kws, countries)
        if got is not None:
            jobs += got
            used.append(f"Adzuna ({len(got)})")
    except sources.SourceError as e:
        log(f"Adzuna failed: {e}")
        failed.append("Adzuna")
    try:
        got = sources.reed_jobs(kws, countries)
        if got is not None:
            jobs += got
            used.append(f"Reed ({len(got)})")
    except sources.SourceError as e:
        log(f"Reed failed: {e}")
        failed.append("Reed")
    free_cos = len({(j.get("company") or "").strip().lower() for j in jobs if j.get("company")})
    # about half of companies survive the filters and the score floor, so aim for twice the number wanted
    need = max(0, want * 2 - free_cos) if os.environ.get("HIRING_FREE_FIRST", "1") == "1" else want * 2
    if used:
        log(f"Free job boards gave {free_cos} companies" + ("" if need else f", enough for {want}, so LinkedIn (paid) was skipped"))
    if need and os.environ.get("APIFY_TOKEN") and os.environ.get("HIRING_FREE_ONLY", "0") != "1":
        try:
            per_search = min(1000, max(25, (need * 3) // max(1, len(kws) * len(countries))))
            log(f"Topping up from LinkedIn via Apify (paid): up to {per_search} job ads for each of {len(kws)} roles, this can take a few minutes")
            got = sources.apify_jobs(kws, countries, per_search, icp.get("max_usd") or 2, log)
            if got is not None:
                LAST_PAID_ADS[0] = len(got)
                jobs = got + jobs  # LinkedIn first, its company details are the richest when the same job is listed twice
                used.append(f"LinkedIn via Apify ({len(got)})")
        except sources.SourceError as e:
            log(f"Apify failed: {e}")
            failed.append("Apify")
            alerts.check("Apify", e)
    watch = icp.get("watch_companies") or []
    if watch:
        n = 0
        for slug in watch:
            for j in sources.careers_page_jobs(slug):
                jobs.append(j)
                n += 1
        used.append(f"careers pages of {len(watch)} watched companies ({n} roles)")
    if not used and failed:
        log("Every job source failed this time (see above), so nothing to score. Try again, or add another source")
        return []
    if not used:
        log("No job source connected. Add APIFY_TOKEN, ADZUNA_APP_ID and ADZUNA_APP_KEY, or REED_API_KEY in Render,"
            " or list companies to watch in the ICP")
        return []
    log("Job ads pulled: " + ", ".join(used))
    return _hiring_leads(jobs, icp, kws, log)


def hiring_places(icp):
    """Places for the deeper hiring rounds: the client's own focus areas if set, else the main cities and states."""
    out = []
    for c in icp.get("countries") or ["us"]:
        name = sources.COUNTRY_NAMES.get(c, c)
        for pl in (icp.get("hiring_places") or []) or [p for p in PLACES.get(c, []) if p]:
            out.append(f"{pl}, {name}")
    return out


def role_mix(titles, icp):
    """For clients that split hiring roles into tiers (Navvai): is this company hiring for pipeline roles, content roles,
    or both at once. Both is the strongest sign, as the podcast does both jobs."""
    tiers = icp.get("role_tiers") or {}
    if not tiers:
        return ""
    has = {k for k, roles in tiers.items() if any(role_match(t, roles) or _hits(t, roles) for t in titles)}
    if {"content", "pipeline"} <= has:
        return "both"
    return next(iter(has), "")


MIX_RANK = {"both": 3, "pipeline": 2, "content": 1, "": 2}


def _hiring_leads(jobs, icp, kws, log):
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
        if not _hits(j["title"], kws) and not role_match(j["title"], kws):
            dropped["role not matched"] += 1
            continue
        # company size is judged in the score, not used to drop companies before they are seen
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
            "role_mix": role_mix([x["title"] for x in c["jobs"]], icp),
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


# ------------------------------------------------------------ speakers and events lane

ANGLES = ["industry conferences and summits", "association and chapter events, meetups and roundtables",
          "webinars and virtual summits", "trade shows and expos with speaker lineups",
          "panels and fireside chats", "investor, accelerator and university events with speakers",
          "awards events and keynote lineups", "local business events and breakfast briefings",
          "user conferences and customer events run by software companies", "leadership forums and executive dinners",
          "podcast and media live events", "virtual roundtables and online masterclasses"]
PLACES = {"us": ["", "New York", "California", "Texas", "Chicago", "Boston", "Florida", "Atlanta", "Seattle", "Denver",
                 "Washington DC", "Philadelphia", "Arizona", "North Carolina", "Ohio", "Minnesota"],
          "gb": ["", "London", "Manchester", "Birmingham", "Leeds", "Bristol", "Edinburgh", "Glasgow"],
          "ca": ["", "Toronto", "Vancouver", "Montreal", "Calgary"]}
COST_PER_SEARCH = 0.12  # rough dollars for one AI web search round on one topic
CHEAP_PER_SEARCH = 0.001  # one Google search through Serper
CHEAP_PER_PAGE = 0.004  # one short AI read of an event page


def _event_from_url(url):
    """A readable event name from a page address when the page gave none, e.g. saastr.com/annual becomes Saastr Annual."""
    try:
        from urllib.parse import urlparse
        u = urlparse(url)
        host = u.netloc.replace("www.", "").split(".")[0]
        path = [p for p in u.path.split("/") if p and not p.isdigit() and p.lower() not in ("speakers", "agenda", "events", "event")]
        words = " ".join([host] + path[:1]).replace("-", " ").replace("_", " ")
        return words.title()[:80] or "Event"
    except Exception:  # noqa: BLE001
        return "Event"


def _mix(*lists):
    """One list taking a turn from each list in order, so every kind of search gets an early go."""
    out, lists = [], [list(x) for x in lists]
    while any(lists):
        for x in lists:
            if x:
                out.append(x.pop(0))
    return out


class SpeakerSearch:
    """Searches events in rounds until the caller has enough people. Each round tries a new event type
    or a new city, and is told which events it already covered, so every round finds different people."""

    def __init__(self, icp, log, host_names=None, wallet=None):
        self.icp, self.log, self.wallet = icp, log, wallet  # wallet: shared monthly spend check across all clients
        self.hosts = {norm(h) for h in (host_names or [])}
        self.topics = icp.get("event_topics") or icp.get("podcast_topics") or []
        self.countries = icp.get("countries") or ["us"]
        self.months = int(icp.get("event_months") or 6)
        self.budget = float(icp.get("max_search_usd") or 20)
        self.spent, self.round, self.dry = 0.0, 0, 0
        self.seen_events, self.seen_people = set(), set()
        self.stopped = "" if self.topics else "no event or podcast topics set"
        # every topic x event type x place, event types first so the broad searches run before the narrow ones
        places = [p for c in self.countries for p in PLACES.get(c, [""])]
        places = list(dict.fromkeys(places)) or [""]
        self.jobs = [("event", t, a, pl) for pl in places for a in ANGLES for t in self.topics]
        self.jobs = self._presence_jobs(log) + self.jobs if os.environ.get("PRESENCE", "1") == "1" else self.jobs

    def _presence_jobs(self, log):
        """Searches aimed at where these people actually show up, best first: the named events they speak at, guest
        spots by people at target companies, bylines in their trade publications, and what they post on LinkedIn."""
        icp, year = self.icp, dt.date.today().year
        smap = source_map(icp, log) if os.environ.get("SOURCE_MAP", "1") == "1" else (icp.get("source_map") or {})
        topics = (icp.get("podcast_topics") or [])[:8]
        # the client's own named events (hard coded for TradeGauge) plus the mapped ones, started at a different point
        # each day so back to back runs do not read the same agendas first
        evs = list(dict.fromkeys((icp.get("event_names") or []) + (smap.get("events") or [])))
        if evs:
            k = dt.date.today().toordinal() * 7 % len(evs)
            evs = evs[k:] + evs[:k]
        nxt = year + 1 if dt.date.today().month >= 10 else year
        words = ["speakers", "agenda speakers", "session presenters", "faculty", "panel speakers"]
        named = []
        for i, ev in enumerate(evs):
            w = words[(dt.date.today().toordinal() + i) % len(words)]
            named.append(("event", ev, "", "", f'"{ev}" {w} {year}'))
            if nxt != year:
                named.append(("event", ev, "", "", f'"{ev}" {nxt} {w}'))
        named += [("event", ev, "", "", f'"{ev}" {year} agenda speakers') for ev in evs[:10]]
        # the client's list plus companies the companies lane found: anyone at them who shows up anywhere in media
        targets = [re.sub(r"\s*\([^)]*\)\s*$", "", t).strip()
                   for t in list(dict.fromkeys((icp.get("target_companies") or []) + (icp.get("found_companies") or [])[::-1]))]
        targets = [t for t in targets if len(t) > 3][:int(os.environ.get("MEDIA_COMPANIES", "250"))]
        guests = [("guest", f'"{t}" podcast', f'"{t}" podcast OR interview OR webinar') for t in targets]
        media = []
        for t in targets:
            media.append(("media", f'"{t}" video', f'"{t}" webinar OR video OR panel OR "fireside chat" OR keynote'))
            media.append(("media", f'"{t}" social', f'"{t}" site:youtube.com OR site:tiktok.com OR site:instagram.com'))
            media.append(("linkedin", f'"{t}" LinkedIn', f'site:linkedin.com/posts "{t}"'))
        pubs = []
        for pb in smap.get("publications") or []:
            for t in topics[:2]:
                q = f'site:{pb["domain"]} "{t}"' if pb["domain"] else f'"{pb["name"]}" "{t}" contributed article'
                pubs.append(("article", pb["name"], q))
        li = []
        for h in smap.get("hashtags") or []:
            li.append(("linkedin", "#" + h, f'site:linkedin.com/posts "#{h}"'))
        for t in topics:
            li.append(("linkedin", t, f'site:linkedin.com/posts "{t}"'))
            li.append(("linkedin", t, f'site:linkedin.com/pulse "{t}"'))
            li.append(("linkedin", t, f'site:linkedin.com/posts "{t}" podcast OR panel OR keynote OR webinar'))
        for ph in smap.get("phrases") or []:
            li.append(("linkedin", ph, f'site:linkedin.com/posts "{ph}"'))
        topic_guests = [("guest", t, f'"{t}" podcast guest {year}') for t in topics]
        presence = [("presence",) + j for j in _mix(guests, media, pubs, li, topic_guests)]
        if smap or presence:
            log(f"Planned {len(named)} named event searches and {len(presence)} searches for guest spots, articles and LinkedIn posts")
        return _mix([("named",) + j[1:] for j in named], presence)

    def next_round(self, size=8):
        """One round of searches. Returns new or updated speaker leads, or None once the search has to stop."""
        if self.stopped:
            return None
        if not self.jobs:
            self.stopped = "every event type and city has been searched for these topics"
            return None
        cheap = bool(os.environ.get("SERPER_API_KEY"))
        est = (CHEAP_PER_SEARCH + 4 * CHEAP_PER_PAGE) * size if cheap else COST_PER_SEARCH * size
        if self.spent + est > self.budget:
            self.stopped = f"the event search spend cap of ${self.budget:g} for this run was reached"
            return None
        if self.wallet and not self.wallet.ok(est):
            self.stopped = f"the monthly search budget of ${self.wallet.cap:g} across all clients is used up"
            return None
        batch, self.jobs = self.jobs[:size], self.jobs[size:]
        self.round += 1
        where_default = ", ".join(sources.COUNTRY_NAMES.get(c, c) for c in self.countries)

        pages_read = [0]
        extra_cost = [0.0]
        if not hasattr(self, "seen_urls"):
            self.seen_urls = set()

        def one(job):
            if job[0] == "presence":
                _, kind, label, q = job
                rows, cost = sources.find_presence(kind, q, self.icp.get("summary", ""), 3, self.seen_urls)
                extra_cost[0] += cost
                return label, ([dict(r, kind=kind) for r in rows] if rows is not None else [])
            if job[0] == "named":
                _, ev, _a, _pl, q = job
                if not cheap:
                    return ev, []
                rows, n = sources.cheap_find_speakers(ev, self.countries, "", "", self.icp.get("summary", ""), 4,
                                                      self.seen_urls, query=q)
                pages_read[0] += n
                extra_cost[0] += CHEAP_PER_SEARCH
                return ev, [dict(r, event=r.get("event") or ev) for r in rows]
            _, t, a, pl = job
            if cheap:
                rows, n = sources.cheap_find_speakers(t, self.countries, a, pl, self.icp.get("summary", ""), 4, self.seen_urls)
                pages_read[0] += n
                return t, rows
            return t, sources.claude_find_speakers(t, [pl] if pl else self.countries, self.months, 5, a, set(self.seen_events),
                                                   self.icp.get("summary", ""))

        from concurrent.futures import ThreadPoolExecutor
        raw = []
        with ThreadPoolExecutor(max_workers=8) as pool:
            for f in [pool.submit(one, j) for j in batch]:
                try:
                    t, got = f.result()
                except sources.SourceError as e:
                    self.log(f"Event search failed: {str(e)[:140]}")
                    if alerts.check("Anthropic", e):
                        self.stopped = "the Anthropic account is out of credit"
                    continue
                if got is None:
                    self.stopped = "ANTHROPIC_API_KEY is not set in Render"
                    return None
                raw += [{**r, "topic": t} for r in got]
        n_ev = sum(1 for j in batch if j[0] == "event")
        cost = ((CHEAP_PER_SEARCH * n_ev + CHEAP_PER_PAGE * pages_read[0]) if cheap else COST_PER_SEARCH * n_ev) + extra_cost[0]
        self.spent += cost
        if self.wallet:
            self.wallet.add(cost)
        self.seen_events.update(r["event"] for r in raw if r.get("event"))
        leads = self._check(raw)
        new = [l for l in leads if l["key"] not in self.seen_people]
        self.seen_people.update(l["key"] for l in leads)
        self.dry = self.dry + 1 if len(new) < 3 else 0
        types = sorted({{"presence": "guest spots, articles and LinkedIn", "named": "named events"}.get(j[0]) or j[2] for j in batch})
        self.log(f"Event search round {self.round} ({', '.join(types)[:90]}): {len(new)} new speakers, "
                 f"about ${self.spent:.2f} spent so far")
        dry_max = int(os.environ.get("DRY_ROUNDS", "6"))
        if self.dry >= dry_max:
            self.stopped = f"{dry_max} rounds in a row found almost no one new, so these searches have run dry"
        return leads

    def _check(self, raw):
        """Keep a name only if it is on the event page given for it."""
        pages = {}
        for url in {r["url"] for r in raw if not r.get("proof")}:
            try:
                pages[url] = norm(sources.page_text(url))
            except sources.SourceError:
                pages[url] = None
        people, dropped = {}, 0
        for r in raw:
            key = norm(r["name"])
            if not key or key in self.hosts or len(key.split()) < 2:
                continue
            text = norm(r["proof"]) if r.get("proof") else pages.get(r["url"])
            if text is not None and key not in text:
                dropped += 1
                continue
            p = people.setdefault(key, {"name": r["name"], "titles": [], "companies": [], "sites": [], "events": {}})
            if r["title"]:
                p["titles"].append(r["title"])
            if r["company"]:
                p["companies"].append(r["company"])
            if r.get("website"):
                p["sites"].append(r["website"])
            kind = r.get("kind") or "event"
            if kind == "event":
                p["events"].setdefault(norm(r.get("event") or "") or r["url"], {
                    "event": r.get("event") or _event_from_url(r["url"]), "url": r["url"], "date": r.get("date", ""),
                    "checked": text is not None, "kind": "event"})
            else:
                label = {"guest": "Guest spot", "linkedin": "LinkedIn", "article": "Article", "media": "Media"}.get(kind, "Media") + ": " + (r.get("label") or r["url"])[:100]
                p["events"].setdefault(r["url"], {"event": label, "url": r["url"], "date": r.get("date", ""),
                                                  "checked": True, "kind": kind})
        if dropped:
            self.log(f"{dropped} speaker {'name was' if dropped == 1 else 'names were'} not on the event page and left out")
        excludes = self.icp.get("exclude") or []
        leads = []
        for key, p in people.items():
            title = max(set(p["titles"]), key=p["titles"].count) if p["titles"] else ""
            company = max(set(p["companies"]), key=p["companies"].count) if p["companies"] else ""
            if _hits(" ".join([title, company]), excludes):
                continue
            evs = sorted(p["events"].values(), key=lambda e: e["date"] or "", reverse=True)
            n_ev = sum(1 for e in evs if e["kind"] == "event")
            n_guest = sum(1 for e in evs if e["kind"] == "guest")
            n_post = sum(1 for e in evs if e["kind"] in ("linkedin", "article", "media"))
            leads.append({
                "lane": "podcast", "key": "p:" + key, "shows": n_guest,
                "source": "events" if n_ev and not (n_guest or n_post) else "presence", "name": p["name"],
                "title": title, "company": company, "domain": norm_domain(p["sites"][0]) if p["sites"] else "",
                "events": n_ev, "posts": n_post, "last_seen": evs[0]["date"] or "",
                "evidence": [{"label": e["event"] + ("" if e["checked"] else " (page not checked)"), "url": e["url"],
                              "date": e["date"], "kind": e["kind"]} for e in evs[:8]],
                "checks": {"title": "matches" if _hits(title, self.icp.get("titles") or []) else "not found"},
            })
        return leads


def run_speakers(icp, log, host_names=None):
    """One round of event search (used on its own and in tests)."""
    s = SpeakerSearch(icp, log, host_names)
    got = s.next_round()
    if got is None:
        log(f"Event search skipped: {s.stopped}")
        return []
    return got


def merge_people(guests, speakers):
    """One list of people: podcast guests and event speakers. Someone found in both keeps both reasons."""
    by_key = {g["key"]: g for g in guests}
    for g in guests:
        g.setdefault("events", 0)
    for s in speakers:
        g = by_key.get(s["key"])
        if not g:
            by_key[s["key"]] = s
            guests.append(s)
            continue
        have = {(e.get("url"), e.get("label")) for e in g.get("evidence") or []}
        added = [e for e in s["evidence"] if (e.get("url"), e.get("label")) not in have]
        if not added:
            continue
        g["events"] = g.get("events", 0) + sum(1 for e in added if e.get("kind", "event") == "event")
        g["shows"] = g.get("shows", 0) + sum(1 for e in added if e.get("kind") == "guest")
        g["posts"] = g.get("posts", 0) + sum(1 for e in added if e.get("kind") in ("linkedin", "article", "media"))
        g["evidence"] = (g.get("evidence") or []) + added
        for k in ("score", "band", "score_reasons"):
            g.pop(k, None)  # more reasons to reach out, so score again
        g["last_seen"] = max(g.get("last_seen") or "", s.get("last_seen") or "")
        for k in ("title", "company", "domain"):
            if not g.get(k) and s.get(k):
                g[k] = s[k]
    guests.sort(key=lambda x: (x.get("shows", 0) + x.get("events", 0) + x.get("posts", 0), x.get("last_seen") or ""), reverse=True)
    return guests


# ---------------------------------------------------------------- free pre filter, before any website is read or scored

SENIOR = re.compile(r"\b(founder|co ?founder|ceo|chief|president|owner|partner|principal|managing director|md|"
                    r"cxo|cto|cfo|coo|cmo|cro|cpo|ciso|cio|vp|vice president|svp|evp|head of|head|director|gm|general manager|"
                    r"advisor|adviser|banker|cpa|attorney|lawyer|broker|lender|product manager|program manager|channel manager|"
                    r"partner manager|partnerships manager|sales manager|superintendent|plant manager|operations manager|"
                    r"scada manager|utilities manager|utility manager|production manager|public works director)\b", re.I)
NOT_ICP = re.compile(r"\b(coach|coaching|author|professor|lecturer|student|intern|recruiter|journalist|reporter|editor|"
                     r"influencer|podcaster|host of|speaker|keynote speaker|investor|venture capitalist|vc|angel|"
                     r"analyst|associate|assistant|coordinator|specialist|representative|consultant|freelance|"
                     r"retired|ambassador|evangelist|advocate|mayor|senator|governor|minister)\b", re.I)
BIG = {"google", "alphabet", "microsoft", "amazon", "aws", "apple", "meta", "facebook", "ibm", "oracle", "salesforce",
       "deloitte", "accenture", "pwc", "ey", "ernst young", "kpmg", "mckinsey", "bcg", "bain", "jpmorgan", "jp morgan",
       "goldman sachs", "morgan stanley", "walmart", "cisco", "intel", "nvidia", "adobe", "sap", "linkedin", "netflix"}


PUBLIC_BODY = re.compile(r"\b(city of|town of|village of|county|counties|municipal|municipality|utility district|water district|"
                         r"water authority|sewer district|public works|department of|dept of|state of|authority|"
                         r"university|college|school district|epa|army corps|national laboratory|government)\b", re.I)


def prefilter_people(people, icp, log=None):
    """Drop, for free, people whose title or company is clearly outside a guest ICP: junior titles, coaches, authors,
    investors, consultants and staff of very large corporations. Empty titles are kept and scored as usual."""
    if os.environ.get("PREFILTER", "1") != "1" or icp.get("prefilter") is False:
        return 0
    dropped = 0
    for p in people:
        if "score" in p:
            continue
        import enrich as _en
        if _en.target_match(p, icp):
            continue
        title = (p.get("title") or "").strip()
        company = norm(p.get("company") or "")
        why = ""
        if company in BIG:
            why = "Works at a very large corporation"
        elif icp.get("skip_public_sector") and PUBLIC_BODY.search(p.get("company") or ""):
            why = "Works for a utility, city or other public body, a customer rather than a partner"
        elif title and NOT_ICP.search(title) and not re.search(r"\b(founder|ceo|owner)\b", title, re.I):
            why = "Title outside the guest ICP"
        elif title and not SENIOR.search(title):
            why = "Not a senior title"
        if why:
            p["score"], p["band"] = 0.0, "Not a fit"
            p["score_reasons"] = [{"points": 0.0, "max": 10.0, "label": "Quick check", "note": why + f": {title or company}"}]
            dropped += 1
    if dropped and log:
        log(f"Left out {dropped} people on title or company alone, before any paid scoring")
    return dropped


# ------------------------------------------------------------ companies lane

# two people per company: the CEO and the sales or partnerships lead (Anymailfinder's decision maker categories).
# A speaker at the company (podcast, event, media) is the third, as their own lead; if the speaker already holds
# one of these two roles, that lookup is skipped (D, 7 Dec 2026)
COMPANY_INVITE = ["ceo", "sales"]


def company_places(icp):
    places = list(icp.get("hiring_places") or [])
    if not places:
        for cc in (icp.get("countries") or ["us"]):
            places += [p for p in PLACES.get(cc, []) if p]
    return places


def run_companies(icp, log, used_queries, seen_domains, n_queries=30):
    """One round of the companies lane: AI written searches, Google results through Serper, then each result read
    as a company's own site or as a list of companies. Returns new company leads (not yet scored).
    Cost: about $0.001 a search plus a few cheap AI reads."""
    from concurrent.futures import ThreadPoolExecutor
    from store import norm_domain as nd
    summary = icp.get("summary", "")
    like = list(dict.fromkeys((icp.get("lookalike_of") or []) + (icp.get("lookalike_seeds") or [])[::-1]))
    queries = sources.claude_company_queries(summary, icp.get("target_companies"), company_places(icp), used_queries,
                                             n_queries, like)
    if not queries:
        log("Companies: the AI could not write searches this round")
        return []
    used_queries += queries

    def search(q):
        try:
            return q, sources.serper_search(q, 20) or []
        except sources.SourceError as e:
            return q, []

    with ThreadPoolExecutor(max_workers=6) as pool:
        got = list(pool.map(search, queries))
    results = []
    for q, res in got:
        for r in res:
            r["query"] = q
            results.append(r)
    log(f"Companies: {len(queries)} searches gave {len(results)} results")
    found = {}  # domain -> lead

    def add(company, domain, label, url):
        d = nd(domain)
        if not d or "." not in d or d in seen_domains or d in found or any(b in d for b in sources.NOT_COMPANY_SITES):
            return
        found[d] = {"lane": "hiring", "source": "companies", "key": "c:" + d, "name": "", "title": "",
                    "company": company or d, "domain": d, "linkedin": "", "employees": "", "industry": "", "about": "",
                    "hq": "", "job_locations": [], "hiring_for": "", "open_roles": 0, "invite": list(icp.get("company_invite") or COMPANY_INVITE),
                    "last_seen": "", "evidence": [{"label": label[:120], "url": url, "date": ""}], "checks": {}}

    batches = [results[i:i + 25] for i in range(0, len(results), 25)]
    with ThreadPoolExecutor(max_workers=4) as pool:
        reads = list(pool.map(lambda b: (b, sources.claude_companies_from_results(b, summary)), batches))
    lists = []
    for b, rows in reads:
        for row in rows or []:
            r = b[row["i"]]
            if row["kind"] == "company":
                add(row["company"], r["link"], f"Found searching: {r['query']}", r["link"])
            else:
                lists.append(r)
    seen_lists, lists_u = set(), []
    for r in lists:
        if r["link"] not in seen_lists:
            seen_lists.add(r["link"])
            lists_u.append(r)
    lists_u = lists_u[:int(os.environ.get("COMPANY_LIST_PAGES", "12"))]

    def read_list(r):
        try:
            return r, sources.claude_companies_from_page(sources.page_text(r["link"]), r["link"], summary)
        except Exception:  # noqa: BLE001
            return r, []

    named_only = []
    with ThreadPoolExecutor(max_workers=4) as pool:
        for r, rows in pool.map(read_list, lists_u):
            for row in rows:
                label = f"Listed on {r['title'][:80]}"
                if row["website"]:
                    add(row["company"], row["website"], label, r["link"])
                else:
                    named_only.append((row["company"], label, r["link"]))
    # list pages that name companies without a link: one cheap search each finds the website
    named_only = named_only[:int(os.environ.get("COMPANY_NAME_LOOKUPS", "60"))]
    with ThreadPoolExecutor(max_workers=6) as pool:
        for (name, label, url), site in zip(named_only, pool.map(lambda x: sources.serper_find_website(x[0]), named_only)):
            if site:
                add(name, site, label, url)
    log(f"Companies: {len(found)} new companies ({len(lists_u)} list pages read)")
    return list(found.values())


# Buying signals (dg, 1 Jan 2027): companies in the ICP that have just had an event that makes them likely to buy.
# Each kind is found in Google News through Serper (or, for podcasts gone quiet, from Apple Podcasts), then the
# company goes through the same website check and ICP score as the companies lane, and the speakers there are found.
SIGNALS = {
    "funding": ("Raised funding", "a new funding round, investment or growth capital in the last few months", "news", "qdr:m"),
    "tradeshow": ("Exhibiting or sponsoring at a trade show", "named as an exhibitor or sponsor at an upcoming or recent trade show or conference", "news", "qdr:m"),
    "acquisition": ("Bought a company", "acquired or merged with another company (the buyer, not the company sold)", "news", "qdr:m"),
    "new_market": ("Entering a new market", "opened a new office, branch or location, or expanded into a new region or market", "news", "qdr:m"),
    "launch": ("Product launch", "launched or announced a new product, service or platform", "news", "qdr:m"),
    "breach": ("Reported a data breach", "disclosed a data breach, ransomware attack or cyber incident, for example one reported to HHS", "news", "qdr:m"),
    "deal_hiring": ("Hiring for deal work", "hiring for transaction advisory, quality of earnings, due diligence or M&A services roles", "news", "qdr:m"),
    "deal_services": ("New deal services practice", "launched or grew a transaction advisory, quality of earnings or M&A services practice, or hired a partner to lead one", "news", "qdr:y"),
    "rollup": ("Roll up in water and pump distribution", "a water, wastewater or pump distributor, rep firm or integrator buying regional firms or being bought into a platform", "news", "qdr:y"),
    "quiet_podcast": ("Company podcast gone quiet", "a company podcast with no new episode for two months or more", "podcast", ""),
    # added 1 Jan 2027 (dg)
    "new_gtm_leader": ("New head of marketing or sales", "appointed a new CMO, VP or head of marketing, CRO, or VP or head of sales", "news", "qdr:m"),
    "new_tech_leader": ("New technology leader", "appointed a new CIO, CTO, CISO or head of IT or infrastructure", "news", "qdr:m"),
    "new_ai_leader": ("New head of AI", "appointed or created a head of AI, chief AI officer, VP of AI or AI governance lead", "news", "qdr:m"),
    "ehr_move": ("Moving to a new patient records system", "announced or went live on a new EHR or patient records system, for example an Epic or Oracle Health go live", "news", "qdr:y"),
    "partner_programme": ("Joined a partner programme", "became a certified or premier integrator, or joined a technology partner programme (for example Inductive Automation, Ignition)", "news", "qdr:y"),
    "pe_backed_cpa": ("Private equity backed accounting firm", "an accounting or CPA firm received a private equity investment, took on a private equity partner or joined a private equity backed platform", "news", "qdr:y"),
    "water_grants": ("Won grant funded water work", "a water or wastewater integrator or engineering firm won a project funded by a grant, state revolving fund or infrastructure programme", "news", "qdr:y"),
}


def run_signals(icp, log, kinds, used_queries, seen_domains, n_queries=8):
    """One round of the signals lane across the kinds asked for. Returns new company leads (not yet scored)."""
    from concurrent.futures import ThreadPoolExecutor
    from datetime import date, timedelta
    from store import norm_domain as nd
    summary = icp.get("summary", "")
    found = {}

    def add(company, domain, kind, event, url, when=""):
        d = nd(domain)
        if not d or "." not in d or d in seen_domains or d in found or any(b in d for b in sources.NOT_COMPANY_SITES):
            return
        label = SIGNALS[kind][0]
        found[d] = {"lane": "hiring", "source": "companies", "key": "c:" + d, "name": "", "title": "",
                    "company": company or d, "domain": d, "linkedin": "", "employees": "", "industry": "", "about": "",
                    "hq": "", "job_locations": [], "hiring_for": "", "open_roles": 0,
                    "invite": list(icp.get("company_invite") or COMPANY_INVITE), "last_seen": when,
                    "signal_kind": kind, "signal_label": label, "signal_event": event,
                    "evidence": [{"label": (event or label)[:120], "url": url, "date": when}], "checks": {}}

    for kind in kinds:
        if kind not in SIGNALS:
            continue
        label, hint, mode, when = SIGNALS[kind]
        if mode == "podcast":
            terms = (icp.get("podcast_topics") or icp.get("topics") or [])[:8] or [summary[:60]]
            cutoff_old = (date.today() - timedelta(days=60)).isoformat()
            cutoff_dead = (date.today() - timedelta(days=730)).isoformat()
            shows = []
            for t in terms:
                try:
                    shows += sources.search_shows(t, "us", 50)
                except Exception:  # noqa: BLE001
                    pass
            quiet = [s for s in shows if s.get("latest") and cutoff_dead < s["latest"] < cutoff_old and (s.get("episodes") or 0) >= 5
                     and s.get("author")]
            seen_a = set()
            quiet = [s for s in quiet if not (s["author"].lower() in seen_a or seen_a.add(s["author"].lower()))][:40]
            with ThreadPoolExecutor(max_workers=6) as pool:
                for s, site in zip(quiet, pool.map(lambda x: sources.serper_find_website(x["author"]), quiet)):
                    if site:
                        add(s["author"], site, kind, f"Podcast {s['name'][:60]} quiet since {s['latest']}", s.get("url", ""), s["latest"])
            log(f"Signals, {label}: {len(quiet)} quiet company shows checked")
            continue
        avoid = [q for q in used_queries if q.startswith(kind + ":")]
        qs = sources.claude_signal_queries(summary, label, hint, [a.split(":", 1)[1] for a in avoid], n_queries)
        used_queries += [kind + ":" + q for q in qs]

        def news(q):
            try:
                return q, sources.serper_news(q, 20, when) or []
            except sources.SourceError:
                return q, []

        with ThreadPoolExecutor(max_workers=6) as pool:
            got = list(pool.map(news, qs))
        results, seen_links = [], set()
        for q, res in got:
            for r in res:
                if r["link"] not in seen_links:
                    seen_links.add(r["link"])
                    results.append(r)
        batches = [results[i:i + 25] for i in range(0, len(results), 25)]
        with ThreadPoolExecutor(max_workers=4) as pool:
            reads = list(pool.map(lambda b: (b, sources.claude_signal_events(b, summary, label, hint)), batches))
        need_site = []
        before = len(found)
        for b, rows in reads:
            for row in rows:
                r = b[row["i"]]
                ev = row["event"] + (f" ({r.get('source')}, {r.get('date')})" if r.get("source") else "")
                if row["website"]:
                    add(row["company"], row["website"], kind, ev, r["link"], r.get("date", ""))
                else:
                    need_site.append((row["company"], ev, r["link"], r.get("date", "")))
        need_site = need_site[:int(os.environ.get("SIGNAL_NAME_LOOKUPS", "40"))]
        with ThreadPoolExecutor(max_workers=6) as pool:
            for (name, ev, url, dt), site in zip(need_site, pool.map(lambda x: sources.serper_find_website(x[0]), need_site)):
                if site:
                    add(name, site, kind, ev, url, dt)
        log(f"Signals, {label}: {len(qs)} news searches, {len(results)} stories, {len(found) - before} new companies")
    return list(found.values())
