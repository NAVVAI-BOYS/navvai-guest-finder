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
}
TLD_COUNTRY = {".co.uk": "gb", ".uk": "gb", ".ca": "ca", ".com.au": "au", ".ae": "ae", ".ie": "ie", ".de": "de", ".nl": "nl"}


def _has(text, words):
    t = " " + (text or "").lower() + " "
    return [w for w in words if w in t]


def _word_hits(text, words):
    t = " " + norm(text) + " "
    return [w for w in words if w and (" " + norm(w) + " ") in t]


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
        add("Industry", 25 if len(ind) > 1 else 18, 25, "Mentions " + ", ".join(ind[:3]))
    else:
        add("Industry", 0, 25, "None of your industry words found" + ("" if site else ", and the website could not be read"))

    # 2 who we'd invite
    if lead["lane"] in ("podcast", "speakers"):
        t = lead.get("title", "")
        hit = _word_hits(t, icp.get("titles") or [])
        if hit:
            add("Seniority", 20, 20, f"{t}, a title you want")
        elif t:
            add("Seniority", 0, 20, f"{t} is not one of your titles")
        else:
            add("Seniority", 10, 20, "Title not stated" + (" on the event page" if lead.get("source") == "events" else " in the episodes"))
    else:
        add("Seniority", 20, 20, "We invite the CEO and the head of " + (lead.get("invite") or ["ceo", "the area"])[-1])

    # 3 company size
    pts, note = size_points(lead.get("employees"), icp)
    add("Company size", pts, 15, note)

    # 4 sells big deals to businesses
    b2b, big, cons = _has(text, B2B), _has(text, BIG_DEAL), _has(text, CONSUMER)
    if not site:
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
        n, e = lead.get("shows", 0), lead.get("events", 0)
        parts = ([f"guest on {n} {'show' if n == 1 else 'shows'} lately"] if n else []) + \
                ([f"speaking at {e} {'event' if e == 1 else 'events'}"] if e else [])
        strong = n >= 3 or e >= 2 or (n and e)
        add("Reason to reach out", 10 if strong else (7 if e else 6), 10, " and ".join(parts).capitalize() or "Seen once")
    else:
        n = lead.get("open_roles", 0)
        add("Reason to reach out", 10 if n >= 2 else 6, 10, f"{n} open role{'s' if n != 1 else ''} in this area")

    # points above are out of 100 for easy weighting; the lead is scored out of 10
    for r in reasons:
        r["points"], r["max"] = round(r["points"] / 10, 1), round(r["max"] / 10, 1)
    total = round(sum(r["points"] for r in reasons), 1)
    ex = _word_hits(blob, icp.get("exclude") or [])
    if ex:
        total = min(total, 2.0)
        reasons.append({"label": "Ruled out", "points": 0, "max": 0, "note": "Mentions " + ", ".join(ex[:2])})
    band = "Excellent fit" if total >= 9 else "Strong fit" if total >= 8 else "Good fit" if total >= 7 else "Below 7"
    return total, band, reasons


def what_they_do(lead, site):
    for s in ((site or {}).get("about"), lead.get("about"), (site or {}).get("title")):
        if s and len(s) > 15:
            return s[:220]
    return ""


def enrich(leads, icp, log):
    if not leads:
        return
    with ThreadPoolExecutor(max_workers=8) as pool:
        sites = list(pool.map(lambda l: _safe_site(l), leads))
    read = 0
    for lead, site in zip(leads, sites):
        if site:
            read += 1
            lead["domain"] = lead.get("domain") or site["domain"]
        lead["website"] = site["domain"] if site else lead.get("domain", "")
        lead["what_they_do"] = what_they_do(lead, site)
        lead["score"], lead["band"], lead["score_reasons"] = score(lead, icp, site)
        lead.pop("site_links", None)
    log(f"Read {read} of {len(leads)} company websites and scored each lead against the ICP")


def _safe_site(lead):
    try:
        return find_site(lead)
    except Exception:  # noqa: BLE001
        return None
