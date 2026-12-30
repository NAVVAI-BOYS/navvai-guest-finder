"""Company profile and ICP score for every lead.

Reads the company's own homepage (free), then scores the lead against the client's ICP out of 100.
Every point has a reason, so the score can be checked by anyone looking at the lead.
"""
import re
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlparse

import sources
from store import norm, norm_company, norm_domain

SKIP_HOSTS = ("apple.com", "spotify.com", "youtube.com", "youtu.be", "linkedin.com", "twitter.com", "x.com",
              "facebook.com", "instagram.com", "buzzsprout.com", "anchor.fm", "podbean.com", "libsyn.com",
              "transistor.fm", "simplecast.com", "megaphone.fm", "captivate.fm", "riverside.fm", "calendly.com",
              "bit.ly", "google.com", "amazon.com", "eventbrite.com", "zoom.us", "substack.com", "medium.com",
              "tiktok.com", "podcasts.apple.com", "omny.fm", "spreaker.com", "acast.com", "pod.link")

B2B = ["b2b", "enterprise", "clients", "customers", "platform", "solutions", "for teams", "for businesses",
       "organizations", "organisations", "partners", "case studies", "integrations"]
BIG_DEAL = ["book a demo", "request a demo", "schedule a demo", "get a demo", "talk to sales", "contact sales",
            "talk to an expert", "speak to an expert", "request a quote", "request pricing", "enterprise",
            "fortune 500", "soc 2", "iso 27001", "implementation", "rfp"]
CONSUMER = ["add to cart", "shop now", "free shipping", "buy now", "checkout", "our menu", "order online",
            "download the app", "for kids", "subscribe and save"]
COUNTRY_WORDS = {
    "us": ["united states", "usa", " u.s.", "new york", "san francisco", "austin", "boston", "chicago", "texas",
           "california", "denver", "atlanta", "seattle", "miami", "dallas", "+1 "],
    "gb": ["united kingdom", " uk ", "london", "manchester", "england", "+44"],
    "ca": ["canada", "toronto", "vancouver", "montreal", "ottawa", "calgary"],
    "au": ["australia", "sydney", "melbourne"], "ae": ["dubai", "abu dhabi", "uae"],
    "ie": ["ireland", "dublin"], "de": ["germany", "berlin", "munich"], "nl": ["netherlands", "amsterdam"],
    "in": ["india", "bengaluru", "bangalore", "mumbai", "hyderabad", "pune", "new delhi", "gurugram", "noida", "chennai", "+91"],
    "sg": ["singapore", "+65"],
}
US_STATES = {x.lower() for x in """alabama al alaska ak arizona az arkansas ar california ca colorado co connecticut ct delaware de
florida fl georgia ga hawaii hi idaho id illinois il indiana in iowa ia kansas ks kentucky ky louisiana la maine me maryland md
massachusetts ma michigan mi minnesota mn mississippi ms missouri mo montana mt nebraska ne nevada nv ohio oh oklahoma ok
oregon or pennsylvania pa tennessee tn texas tx utah ut vermont vt virginia va washington wa wisconsin wi wyoming wy""".split()}
US_STATES |= {"new hampshire", "nh", "new jersey", "nj", "new mexico", "nm", "new york", "ny", "north carolina", "nc",
              "north dakota", "nd", "rhode island", "ri", "south carolina", "sc", "south dakota", "sd", "west virginia", "wv",
              "district of columbia", "dc", "usa", "united states", "us"}
CA_PROVINCES = {"ontario", "on", "quebec", "qc", "british columbia", "bc", "alberta", "ab", "manitoba", "mb",
                "saskatchewan", "sk", "nova scotia", "ns", "new brunswick", "nb", "canada"}
TLD_COUNTRY = {".co.uk": "gb", ".uk": "gb", ".ca": "ca", ".com.au": "au", ".ae": "ae", ".ie": "ie", ".de": "de", ".nl": "nl", ".in": "in", ".co.in": "in", ".sg": "sg", ".com.sg": "sg"}


def _has(text, words):
    t = " " + (text or "").lower() + " "
    return [w for w in words if w in t]


def _word_hits(text, words):
    t = " " + norm(text) + " "
    return [w for w in words if w and (" " + norm(w) + " ") in t]


# Title matching (dg, 30 Dec 2026): "Chief Executive Officer" scored 0 for seniority at SitePro because only "ceo"
# was on its list. Spelled out and short forms now match each other, and a partner led client (SitePro) accepts any
# senior title at the partner company, since the owner, a VP or a director can all sign a partnership.
TITLE_ALIASES = [("chief executive officer", "ceo"), ("chief technology officer", "cto"), ("chief operating officer", "coo"),
                 ("chief revenue officer", "cro"), ("chief product officer", "cpo"), ("chief marketing officer", "cmo"),
                 ("chief information officer", "cio"), ("chief financial officer", "cfo"),
                 ("vice president", "vp"), ("cofounder", "co founder"), ("co-founder", "co founder")]
SENIOR_RX = re.compile(r"\b(ceo|cto|coo|cro|cpo|cmo|cio|chief|president|founder|owner|partner|principal|managing director|"
                       r"general manager|vp|svp|evp|head of|director)\b", re.I)


def title_ok(t, icp):
    if not t:
        return []
    words = icp.get("titles") or []
    hit = _word_hits(t, words)
    if hit:
        return hit
    low = " " + norm(t) + " "
    for long_, short in TITLE_ALIASES:
        low = low.replace(" " + norm(long_) + " ", " " + short + " ")
    exp = [norm(w) for w in words]
    for long_, short in TITLE_ALIASES:
        exp = [w.replace(norm(long_), short) for w in exp]
    hit = [w for w in exp if w and (" " + w + " ") in low]
    if hit:
        return hit
    if icp.get("partners_only") or icp.get("segments"):
        m = SENIOR_RX.search(t)
        if m and not re.search(r"\b(assistant|associate|intern|coordinator)\b", t, re.I):
            return [m.group(0)]
    return []


# Words that rule a lead out (dg, 30 Dec 2026). A single name such as "microsoft" or "salesforce" is meant to rule
# out people who work at those companies, so it is checked against the company, its domain and the person's title
# only. Read against the whole website it ruled out Pylon and Artisan for listing a Salesforce integration, and
# ConnexPay and Vouched the same way. Words that describe a kind of business (staffing, recruitment, any phrase of
# two or more words) are still read against the website too.
GENERIC_EXCLUDE = {"staffing", "recruitment", "recruiting", "agency", "agencies", "consultancy", "consulting",
                   "nonprofit", "charity", "government", "university", "school", "reseller", "freelance"}


def exclude_hits(lead, icp, blob, short=""):
    """short: the site's title and one line about the company. Generic words are read against that, not the whole
    site, because almost every website has a careers page that says "recruitment" or "staffing agency"
    (Protected Harbor's hospitals and AvaSure were ruled out that way, 30 Dec 2026)."""
    words = icp.get("exclude") or []
    who = " ".join([lead.get("company", ""), lead.get("domain", ""), lead.get("title", ""),
                    (lead.get("domain", "") or "").split(".")[0]])
    blob = " ".join([who, short or "", lead.get("what_they_do") or "", lead.get("industry") or ""])
    out = []
    for w in words:
        if not w:
            continue
        nw = norm(w)
        if " " in nw or nw in GENERIC_EXCLUDE:
            hit = _word_hits(blob, [w])
        else:
            hit = _word_hits(who, [w])
        out += hit
    return out


# ------------------------------------------------------------ find the company website

def _label(domain):
    return domain.split(".")[0].replace("-", "")


def domain_candidates(company, links):
    key = norm_company(company).replace(" ", "")
    if not key:
        return []
    out = []
    for u in links or []:
        host = norm_domain(urlparse(u).netloc or u)
        if not host or any(host == h or host.endswith("." + h) for h in SKIP_HOSTS):
            continue
        lab = _label(host)
        if len(lab) >= 3 and (lab in key or key in lab or lab.startswith(key[:6])):
            out.append(host)
    out += [f"{key}.com", f"{key}.io", f"{key}.ai", f"{key}.co"]
    seen, uniq = set(), []
    for d in out:
        if d not in seen:
            seen.add(d)
            uniq.append(d)
    return uniq[:6]


def find_site(lead):
    """Returns the homepage dict or None. Uses the known domain first, then links in show notes, then guesses."""
    tried = []
    if lead.get("domain"):
        tried.append(lead["domain"])
    tried += [d for d in domain_candidates(lead.get("company", ""), lead.get("site_links")) if d not in tried]
    words = [w for w in norm_company(lead.get("company", "")).split() if len(w) > 2]
    for i, d in enumerate(tried):
        try:
            site = sources.fetch_site(d)
        except sources.SourceError:
            continue
        # a guessed domain must mention the company, or it could be someone else's site
        if i == 0 and lead.get("domain"):
            return site
        blob = (site["title"] + " " + site["text"][:3000]).lower()
        if not words or any(w in blob for w in words):
            return site
    return None


# ------------------------------------------------------------ score

def size_points(employees, icp):
    m = re.search(r"\d[\d,]*", str(employees or ""))
    if not m:
        return 7, "Size not known yet"
    n = int(m.group(0).replace(",", ""))
    lo, hi = int(icp.get("min_employees") or 0), int(icp.get("max_employees") or 0)
    if (lo and n < lo) or (hi and n > hi):
        return 0, f"{employees} staff is outside the range you set"
    return 15, f"{employees} staff, inside your range" if (lo or hi) else f"{employees} staff"


def ai_size_points(n, icp):
    lo, hi = int(icp.get("min_employees") or 0), int(icp.get("max_employees") or 0)
    if lo or hi:
        if (lo and n < lo) or (hi and n > hi):
            return 0, f"About {n} staff (estimate), outside the range you set"
        return 15, f"About {n} staff (estimate), inside your range"
    if 20 <= n <= 2000:
        return 15, f"About {n} staff (estimate)"
    if n > 2000:
        return 8, f"About {n:,} staff (estimate), large and harder to reach the top"
    return (10 if n >= 10 else 4), f"About {n} staff (estimate), small"


def judge(leads, sites, icp, log):
    """Batch AI read of each company against the ICP, 10 per call. Skipped quietly with no AI key."""
    # people with no website on file are still read: the AI often knows the company by name (FreeWave, Hoffer),
    # and the shows and events they appeared on say what field they are in
    todo = [(l, s) for l, s in zip(leads, sites) if s or l.get("about") or l.get("company")]
    if not todo:
        return
    batches = [todo[i:i + 10] for i in range(0, len(todo), 10)]

    def run(batch):
        comps = [{"person": l.get("name", ""), "title": l.get("title", ""), "company": l.get("company", ""),
                  "domain": (s or {}).get("domain") or l.get("domain", ""),
                  "text": " ".join(filter(None, [(s or {}).get("title"), (s or {}).get("about"), (s or {}).get("text"),
                                                  l.get("about")])) or
                          ("No website text. Judge from the company name if you know it, and from where they appeared: "
                           + "; ".join(x.get("label", "") for x in (l.get("evidence") or [])[:4]))} for l, s in batch]
        try:
            return batch, sources.claude_judge(icp.get("summary", ""), icp.get("titles") or [], comps, bool(icp.get("segments")), list(dict.fromkeys((icp.get("lookalike_seeds") or [])[::-1] + (icp.get("target_companies") or []))))
        except sources.SourceError:
            return batch, []

    done = 0
    with ThreadPoolExecutor(max_workers=4) as pool:
        for batch, got in pool.map(run, batches):
            if got is None:
                return
            for (l, _), j in zip(batch, got):
                l["ai"] = j
                done += 1
    log(f"AI read {done} of {len(leads)} company websites against the ICP")


def _norm_co(x):
    x = re.sub(r"[^a-z0-9 ]", " ", (x or "").lower())
    x = re.sub(r"\b(inc|llc|ltd|co|corp|corporation|company|technologies|technology|group|the)\b", " ", x)
    return " ".join(x.split())


def target_match(lead, icp):
    """The target list entry this lead's company matches, by website or name, or ''."""
    targets = icp.get("target_companies") or []
    if not targets:
        return ""
    dom = (lead.get("domain") or "").lower().replace("www.", "")
    name = _norm_co(lead.get("company"))
    for t in targets:
        m = re.match(r"^(.*?)\s*\(([^)]+)\)\s*$", t)
        tname, tdom = (m.group(1), m.group(2).lower()) if m else (t, "")
        if (dom and tdom and (dom == tdom or dom.endswith("." + tdom))) or (name and name == _norm_co(tname)):
            return t
    return ""


def score(lead, icp, site):
    text = " ".join([site["title"], site["about"], site["text"]]) if site else ""
    blob = " ".join([text, lead.get("industry", ""), lead.get("about", ""), lead.get("company", ""), lead.get("title", "")])
    reasons = []

    def add(label, pts, mx, note):
        reasons.append({"label": label, "points": pts, "max": mx, "note": note})

    # 1 industry
    ind = _word_hits(blob, icp.get("industries") or [])
    if not icp.get("industries"):
        add("Industry", 12, 25, "No industry words set")
    elif ind:
        add("Industry", 25 if len(ind) >= 3 else 20 if len(ind) == 2 else 14, 25, "Mentions " + ", ".join(ind[:3]))
    else:
        add("Industry", 0, 25, "None of your industry words found" + ("" if site else ", and the website could not be read"))

    # 2 who we'd invite
    if lead["lane"] in ("podcast", "speakers"):
        t = lead.get("title", "")
        hit = title_ok(t, icp)
        if hit:
            add("Seniority", 20, 20, f"{t}, a title you want")
        elif t:
            add("Seniority", 0, 20, f"{t} is not one of your titles")
        else:
            add("Seniority", 10, 20, "Title not stated" + (" on the event page" if lead.get("source") == "events" else " where they were found" if lead.get("source") == "presence" else " in the episodes"))
    else:
        add("Seniority", 20, 20, "We invite the CEO and the head of " + (lead.get("invite") or ["ceo", "the area"])[-1])

    # 3 company size
    ai = lead.get("ai") or {}
    if not lead.get("employees") and ai.get("employees"):
        pts, note = ai_size_points(ai["employees"], icp)
    else:
        pts, note = size_points(lead.get("employees"), icp)
    add("Company size", pts, 15, note)

    # 4 sells big deals to businesses
    b2b, big, cons = _has(text, B2B), _has(text, BIG_DEAL), _has(text, CONSUMER)
    if ai.get("deal"):
        pts = {"large": 20, "medium": 12, "small": 5, "consumer": 0}[ai["deal"]]
        add("Sells big deals to businesses", pts, 20, {"large": "Big business deals to senior buyers",
            "medium": "Mid sized business deals", "small": "Small or self serve business sales",
            "consumer": "Sells to the public"}[ai["deal"]] + " (AI read of the website)")
    elif not site:
        add("Sells big deals to businesses", 6, 20, "Website not found, so this is unchecked")
    elif cons and not big:
        add("Sells big deals to businesses", 0, 20, "Looks consumer facing: " + ", ".join(cons[:2]))
    else:
        p = (8 if b2b else 0) + (12 if big else 0)
        bits = []
        if big:
            bits.append("site has " + ", ".join(big[:2]))
        if b2b:
            bits.append("sells to businesses")
        add("Sells big deals to businesses", p, 20, "; ".join(bits) if bits else "No sign of business buyers on the site")

    # 5 country
    wanted = icp.get("countries") or []
    loc_text = " ".join([text, lead.get("hq", ""), " ".join(lead.get("job_locations", []))]).lower()
    dom = (site or {}).get("domain", "") or lead.get("domain", "")
    found = None
    for tld, cc in TLD_COUNTRY.items():
        if dom.endswith(tld):
            found = cc
    hq = (lead.get("hq") or "").strip()
    if not found and hq:
        # a US state on the lead beats a guess from the website text (Amsterdam, NY read as the Netherlands)
        last = hq.split(",")[-1].strip().lower()
        if last in US_STATES or hq.lower() in US_STATES:
            found = "us"
        elif last in CA_PROVINCES or hq.lower() in CA_PROVINCES:
            found = "ca"
    if not found:
        for cc, words in COUNTRY_WORDS.items():
            if _has(" " + loc_text + " ", words):
                found = cc
                break
    if not wanted:
        add("Country", 5, 10, "No countries set")
    elif found in wanted:
        add("Country", 10, 10, f"Based in {found.upper()}")
    elif found:
        add("Country", 0, 10, f"Looks based in {found.upper()}, outside your countries")
    else:
        add("Country", 5, 10, "Country not clear")

    # 6 how strong the reason to reach out is
    if lead["lane"] in ("podcast", "speakers"):
        n, e, w = lead.get("shows", 0), lead.get("events", 0), lead.get("posts", 0)
        parts = ([f"guest on {n} {'show' if n == 1 else 'shows'} lately"] if n else []) + \
                ([f"speaking at {e} {'event' if e == 1 else 'events'}"] if e else []) + \
                ([f"writes or posts about the topic ({w} found)"] if w else [])
        kinds = sum(1 for x in (n, e, w) if x)
        strong = n >= 3 or e >= 2 or w >= 3 or kinds >= 2
        pts = 10 if strong else 7 if e or n == 2 or w == 2 else 4
        add("Reason to reach out", pts, 10, " and ".join(parts).capitalize() or "Seen once")
    else:
        n = lead.get("open_roles", 0)
        add("Reason to reach out", 10 if n >= 2 else 6, 10, f"{n} open role{'s' if n != 1 else ''} in this area")

    # points above are out of 100 for easy weighting; the lead is scored out of 10
    if "fit" in ai:
        # the AI's read against the whole ICP is the main weight (60), the rule checks above share the other 40
        # SitePro and other partner led clients: 70 of the 100 is how strong a partner the company would be
        w = 0.7 if icp.get("segments") else 0.6
        for x in reasons:
            x["points"], x["max"] = x["points"] * (1 - w), x["max"] * (1 - w)
        add("Fits as a partner" if icp.get("segments") and ai.get("type") == "partner" else "Matches the ICP",
            ai["fit"] * w * 10, w * 100, (ai.get("note") or "AI read of the website") + f" (AI: {ai['fit']:g}/10)")
    for x in reasons:
        x["points"], x["max"] = round(x["points"] / 10, 1), round(x["max"] / 10, 1)
    total = round(sum(x["points"] for x in reasons), 1)
    if "fit" in ai and total > ai["fit"] + 1.5:
        # good size, title and country cannot carry a company the ICP read says is wrong
        total = round(ai["fit"] + 1.5, 1)
        reasons.append({"label": "Held down by the ICP match", "points": 0, "max": 0,
                        "note": f"The ICP read is {ai['fit']:g}/10, so the score cannot go above {total:g}"})
    kind = ai.get("type") if icp.get("segments") else ""
    if kind == "competitor":
        # partner led clients (SitePro): a company selling its own platform is ruled out, even from the client's list
        reasons[:] = [x for x in reasons if x["label"] != "Held down by the ICP match"]
        reasons.append({"label": "Ruled out", "points": 0, "max": 0, "note": "Sells its own platform, so a competitor"})
        band = "Below 6"
        return 0.0, band, reasons
    if kind == "neither" and total > 5.0:
        total = 5.0
        reasons.append({"label": "Not a partner or buyer type", "points": 0, "max": 0,
                        "note": "Not one of the partner or buyer types in the ICP, so held at 5"})
    if kind == "buyer" and icp.get("partners_only") and total > 5.0:
        total = 5.0
        reasons.append({"label": "Buyer, not a partner", "points": 0, "max": 0,
                        "note": "A possible customer, and this client wants partners only, so it is held at 5"})
    elif kind == "buyer" and total > 7.0:
        # partners are the priority, so a 8 or 9 always means a strong partner
        total = 7.0
        reasons.append({"label": "Buyer, not partner", "points": 0, "max": 0,
                        "note": "A possible customer rather than a partner, so it tops out at 7"})
    tgt = target_match(lead, icp)
    if tgt:
        weak = ("fit" in ai and ai["fit"] < 5) or kind == "neither"
        total = max(total, 7.0 if weak else 9.0)
        reasons.append({"label": "On the client's target list", "points": 0, "max": 0,
                        "note": tgt + (". The ICP read says weak fit, so it is kept at 7 for you to check, not 9" if weak else "")})
    ex = exclude_hits(lead, icp, blob, (site["title"] + " " + site["about"]) if site else "") if not tgt else []
    if ex:
        total = min(total, 2.0)
        reasons.append({"label": "Ruled out", "points": 0, "max": 0, "note": "Mentions " + ", ".join(ex[:2])})
    band = ("Excellent fit" if total >= 9 else "Strong fit" if total >= 8 else "Good fit" if total >= 7
            else "Possible fit" if total >= 6 else "Below 6")
    return total, band, reasons


BUYER_NAME = re.compile(r"\b(city of|town of|village of|county|municipal|utility|utilities|water district|water authority|"
                        r"sewer|sanitation|district|public works|special utility|water supply|rural water|irrigation district|river authority|authority|"
                        r"resources|petroleum|exploration|producing|production company|operating|midstream|pipeline|drilling|energy company|"
                        r"oil and gas company)\b", re.I)
PARTNER_WORDS = re.compile(r"\b(distributor|distribution|manufacturer'?s? rep|rep firm|representatives?|system integrator|integrator|"
                           r"integration|automation|controls|instrumentation|instruments|sensors?|telemetry|scada|plc|rtu|"
                           r"hardware|manufacturer|manufactures|software|iiot|iot|engineering firm|panel|radios?|valves?|flow|metering|pumps?|"
                           r"i/o|signal conditioning|measurement|level sensors?|pressure|gauges?|networking|mesh|edge|opc|"
                           r"engineering|engineers|epcm|monitoring|analytics|wireless|ethernet|switches|relays)\b", re.I)
BUYER_WORDS = re.compile(r"\b(water utility|wastewater treatment|our customers? and ratepayers|ratepayers|serving residents|"
                         r"exploration and production|e&p|oil and gas producer|operator of|we operate|midstream|"
                         r"municipal water|water and sewer service)\b", re.I)


def segment(lead, site):
    """For clients that sort people into potential partners and potential buyers (SitePro): which one this person's company is.
    The company name decides first (a city or a utility is a buyer), then what the website says."""
    t = (lead.get("ai") or {}).get("type")
    if t in ("partner", "buyer"):
        return t
    if t in ("neither", "competitor"):
        return t
    name = lead.get("company") or ""
    text = " ".join([(site or {}).get("title", ""), (site or {}).get("about", ""), ((site or {}).get("text") or "")[:4000],
                     lead.get("what_they_do") or ""])
    if BUYER_NAME.search(name) and not PARTNER_WORDS.search(name):
        return "buyer"
    if PARTNER_WORDS.search(name):
        return "partner"
    p, b = len(PARTNER_WORDS.findall(text)), len(BUYER_WORDS.findall(text))
    if b and b >= p:
        return "buyer"
    if p:
        return "partner"
    return "unsure"


def what_they_do(lead, site):
    for s in ((site or {}).get("about"), lead.get("about"), (site or {}).get("title")):
        if s and len(s) > 15:
            return s[:220]
    return ""


def enrich(leads, icp, log):
    if not leads:
        return
    for l in leads:
        d = _client_domain(l, icp)
        if d and d != (l.get("domain") or "").lower().replace("www.", ""):
            l["domain"] = d
            l.pop("website", None)
    with ThreadPoolExecutor(max_workers=8) as pool:
        sites = list(pool.map(lambda l: _safe_site(l), leads))
    judge(leads, sites, icp, log)
    read = 0
    for lead, site in zip(leads, sites):
        if site:
            read += 1
            lead["domain"] = lead.get("domain") or site["domain"]
        lead["website"] = site["domain"] if site else lead.get("domain", "")
        if lead.get("lane") != "hiring" or lead.get("source") == "import":
            lead["domain_check"] = domain_check(lead, site)
            if lead["domain_check"]["code"] == "other_site":  # theirs did not load and a site naming them did: use it
                lead["domain_check"]["note"] = lead["domain_check"]["note"].replace(" looks like theirs", " names them, so the lead now uses it")
                lead["domain"] = site["domain"]
        lead["what_they_do"] = what_they_do(lead, site)
        lead["score"], lead["band"], lead["score_reasons"] = score(lead, icp, site)
        if icp.get("segments"):
            lead["segment"] = segment(lead, site)
        lead.pop("site_links", None)
        lead["ai_read"] = bool(lead.pop("ai", None))  # scored with the AI read, not just the rules
    log(f"Read {read} of {len(leads)} company websites and scored each lead against the ICP")


PARKED = re.compile(r"domain (?:name )?(?:is |may be )?for sale|buy this domain|this domain (?:has expired|is parked|is available)"
                    r"|parked (?:free|domain|by)|parkingcrew|sedoparking|hugedomains|afternic|dan\.com/buy|"
                    r"domain has been registered|godaddy\.com/domainsearch|future home of something", re.I)


def domain_check(lead, site):
    """Is the domain on the lead really this company's live website? Checked on import, before any email credits:
    a parked or for sale domain is skipped by Find emails; the rest are flags to look at."""
    dom = (lead.get("domain") or "").lower().replace("www.", "")
    if not dom:
        return {"code": "none", "note": "No domain on this lead"}
    if not site:
        return {"code": "no_load", "note": f"{dom} did not load. It may block robots, or it may be wrong"}
    blob = (site.get("title", "") + " " + site.get("about", "") + " " + site.get("text", "")[:4000])
    if PARKED.search(blob) and len(site.get("text", "")) < 3000:
        return {"code": "parked", "note": f"{dom} is parked or for sale, so it is not their website"}
    if site["domain"].lower().replace("www.", "") != dom:
        return {"code": "other_site", "note": f"{dom} did not load, {site['domain']} looks like theirs"}
    words = [w for w in norm_company(lead.get("company", "")).split() if len(w) > 2]
    if words and not any(w in blob.lower() for w in words):
        return {"code": "other_company", "note": f"{dom} does not mention {lead.get('company')}, it may be another company"}
    return {"code": "ok", "note": ""}


def _client_domain(lead, icp):
    """When the company is on the client's own list (or a company they said yes to), use the website from that list,
    not a guessed one: a guess sent ASTERRA (asterra.io, leak detection) to asterra.com, a real estate firm."""
    name = _norm_co(lead.get("company"))
    if not name:
        return ""
    for t in (icp.get("target_companies") or []) + (icp.get("lookalike_seeds") or []) + (icp.get("found_companies") or []):
        m = re.match(r"^(.*?)\s*\(([^)]+)\)\s*$", t)
        if m and _norm_co(m.group(1)) == name and "." in m.group(2):
            return m.group(2).lower().replace("www.", "").strip()
    return ""


def _safe_site(lead):
    try:
        return find_site(lead)
    except Exception:  # noqa: BLE001
        return None
