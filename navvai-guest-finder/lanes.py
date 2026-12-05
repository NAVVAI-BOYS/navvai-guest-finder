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
    lookback = int(icp.get("lookback_days") or 365)
    min_shows = int(icp.get("min_shows") or 1)
    want = int(icp.get("target_podcast") or 100)
    per_term = max(100, min(200, want * 2))  # Apple returns up to 200 shows a search
    countries = icp.get("countries") or ["us"]
    shows = {}
    pi_count = 0
    yt_eps = []
    ep_hits = []
    for term in icp.get("podcast_topics") or []:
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
        try:
            got = sources.youtube_episodes(term, lookback)
            if got is not None:
                yt_eps += got
        except sources.SourceError as e:
            log(f"YouTube search failed for '{term}': {e}")
    log(f"Found {len(shows)} shows across {len(icp.get('podcast_topics') or [])} topics"
        + (f" ({pi_count} extra from Podcast Index)" if pi_count else "")
        + (f", plus {len(yt_eps)} YouTube episodes" if yt_eps else "")
        + (f", plus {len(ep_hits)} matching episodes from Apple's episode search" if ep_hits else ""))

    episodes = []
    max_shows = max(int(icp.get("max_shows") or 300), want * 3)
    for s in list(shows.values())[:max_shows]:
        try:
            items = sources.read_feed(s["feed"])
        except sources.SourceError as e:
            log(f"Skipped feed {s['name']}: {str(e).splitlines()[0][:90] if str(e) else 'not readable'}")
            continue
        for it in items:
            if _within(it["date"], lookback):
                episodes.append({**it, "show": s})
    episodes += [e for e in yt_eps if _within(e["date"], lookback)]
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
    episodes.sort(key=lambda e: (bool(e.get("tagged_guests")), e.get("date") or ""), reverse=True)
    cap = max(400, want * int(os.environ.get("EPISODES_PER_GUEST", "40")))
    if len(episodes) > cap:
        log(f"Reading the newest {cap} episodes, enough for {want} people")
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


def run_hiring(icp, log):
    kws = icp.get("hiring_roles") or []
    countries = icp.get("countries") or ["us"]
    if not kws:
        log("No hiring roles set, skipped")
        return []
    jobs = []
    used, failed = [], []
    want = int(icp.get("target_hiring") or 100)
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
        self.jobs = [(t, a, pl) for pl in places for a in ANGLES for t in self.topics]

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
        if not hasattr(self, "seen_urls"):
            self.seen_urls = set()

        def one(job):
            t, a, pl = job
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
        cost = (CHEAP_PER_SEARCH * len(batch) + CHEAP_PER_PAGE * pages_read[0]) if cheap else COST_PER_SEARCH * len(batch)
        self.spent += cost
        if self.wallet:
            self.wallet.add(cost)
        self.seen_events.update(r["event"] for r in raw if r.get("event"))
        leads = self._check(raw)
        new = [l for l in leads if l["key"] not in self.seen_people]
        self.seen_people.update(l["key"] for l in leads)
        self.dry = self.dry + 1 if len(new) < 3 else 0
        types = sorted({a for _, a, _ in batch})
        self.log(f"Event search round {self.round} ({', '.join(types)[:90]}): {len(new)} new speakers, "
                 f"about ${self.spent:.2f} spent so far")
        if self.dry >= 3:
            self.stopped = "3 rounds in a row found almost no one new, so these topics have run dry"
        return leads

    def _check(self, raw):
        """Keep a name only if it is on the event page given for it."""
        pages = {}
        for url in {r["url"] for r in raw}:
            try:
                pages[url] = norm(sources.page_text(url))
            except sources.SourceError:
                pages[url] = None
        people, dropped = {}, 0
        for r in raw:
            key = norm(r["name"])
            if not key or key in self.hosts or len(key.split()) < 2:
                continue
            text = pages.get(r["url"])
            if text is not None and key not in text:
                dropped += 1
                continue
            p = people.setdefault(key, {"name": r["name"], "titles": [], "companies": [], "sites": [], "events": {}})
            if r["title"]:
                p["titles"].append(r["title"])
            if r["company"]:
                p["companies"].append(r["company"])
            if r["website"]:
                p["sites"].append(r["website"])
            p["events"].setdefault(norm(r["event"]) or r["url"], {"event": r["event"] or _event_from_url(r["url"]), "url": r["url"],
                                                                  "date": r["date"], "checked": text is not None})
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
            leads.append({
                "lane": "podcast", "key": "p:" + key, "shows": 0, "source": "events", "name": p["name"],
                "title": title, "company": company, "domain": norm_domain(p["sites"][0]) if p["sites"] else "",
                "events": len(evs), "last_seen": evs[0]["date"] or "",
                "evidence": [{"label": e["event"] + ("" if e["checked"] else " (page not checked)"), "url": e["url"],
                              "date": e["date"], "kind": "event"} for e in evs[:8]],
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
        g["events"] = g.get("events", 0) + len(added)
        g["evidence"] = (g.get("evidence") or []) + added
        for k in ("score", "band", "score_reasons"):
            g.pop(k, None)  # more reasons to reach out, so score again
        g["last_seen"] = max(g.get("last_seen") or "", s.get("last_seen") or "")
        for k in ("title", "company", "domain"):
            if not g.get(k) and s.get(k):
                g[k] = s[k]
    guests.sort(key=lambda x: (x.get("shows", 0) + x.get("events", 0), x.get("last_seen") or ""), reverse=True)
    return guests


# ---------------------------------------------------------------- free pre filter, before any website is read or scored

SENIOR = re.compile(r"\b(founder|co ?founder|ceo|chief|president|owner|partner|principal|managing director|md|"
                    r"cxo|cto|cfo|coo|cmo|cro|cpo|ciso|cio|vp|vice president|svp|evp|head of|head|director|gm|general manager|"
                    r"advisor|adviser|banker|cpa|attorney|lawyer|broker|lender|product manager|program manager|channel manager|"
                    r"partner manager|partnerships manager|sales manager)\b", re.I)
NOT_ICP = re.compile(r"\b(coach|coaching|author|professor|lecturer|student|intern|recruiter|journalist|reporter|editor|"
                     r"influencer|podcaster|host of|speaker|keynote speaker|investor|venture capitalist|vc|angel|"
                     r"analyst|associate|assistant|coordinator|specialist|representative|consultant|freelance|"
                     r"retired|ambassador|evangelist|advocate|mayor|senator|governor|minister)\b", re.I)
BIG = {"google", "alphabet", "microsoft", "amazon", "aws", "apple", "meta", "facebook", "ibm", "oracle", "salesforce",
       "deloitte", "accenture", "pwc", "ey", "ernst young", "kpmg", "mckinsey", "bcg", "bain", "jpmorgan", "jp morgan",
       "goldman sachs", "morgan stanley", "walmart", "cisco", "intel", "nvidia", "adobe", "sap", "linkedin", "netflix"}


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
