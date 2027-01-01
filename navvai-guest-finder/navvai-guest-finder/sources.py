"""Outbound calls: Apple Podcasts, podcast RSS feeds, Apify LinkedIn jobs, Adzuna, optional Claude.

Standard library only. FIXTURE_DIR (tests only) swaps every call for a recorded response.
"""
import base64
import html
import hashlib
import io
import json
import os
import threading
import time
import re
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime

UA = "NavvaiGuestFinder/1.0 (+https://navvai.com)"
FIXTURE_DIR = os.environ.get("FIXTURE_DIR")


class SourceError(Exception):
    pass


def _fixture(url):
    with open(os.path.join(FIXTURE_DIR, "index.json")) as f:
        index = json.load(f)
    for row in index:
        if row["match"] in url:
            with open(os.path.join(FIXTURE_DIR, row["file"]), "rb") as f:
                return f.read()
    raise SourceError(f"no fixture for {url}")


def fetch(url, data=None, headers=None, timeout=20, max_bytes=None):
    """max_bytes: stop reading after this much, so one huge feed or page cannot fill the server's memory."""
    if FIXTURE_DIR:
        return _fixture(url)
    h = {"User-Agent": UA}
    h.update(headers or {})
    body = None
    if data is not None:
        body = json.dumps(data).encode()
        h.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=body, headers=h, method="POST" if body else "GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read(max_bytes) if max_bytes else r.read()
    except urllib.error.HTTPError as e:
        try:
            detail = e.read().decode("utf-8", "replace")[:200]
        except Exception:  # noqa: BLE001
            detail = ""
        raise SourceError(f"{url.split('?')[0]}: {e} {detail}".strip()) from e
    except Exception as e:  # noqa: BLE001
        raise SourceError(f"{url.split('?')[0]}: {e}") from e


def fetch_json(url, data=None, headers=None, timeout=20):
    return json.loads(fetch(url, data, headers, timeout).decode("utf-8", "replace"))


# ---------------------------------------------------------------- podcasts

_APPLE_LOCK = threading.Lock()
_APPLE_LAST = [0.0]
APPLE_GAP = float(os.environ.get("APPLE_GAP", "3.5"))  # Apple allows about 20 searches a minute from one server


def apple_json(url):
    """Apple's search, one call at a time with a gap between calls, and a wait and retry when Apple says slow down
    (429 or 403), so a run no longer loses its podcast searches to rate limits."""
    waits = [15, 45, 90]
    for attempt in range(len(waits) + 1):
        with _APPLE_LOCK:
            gap = _APPLE_LAST[0] + APPLE_GAP - time.time()
            if gap > 0:
                time.sleep(gap)
            _APPLE_LAST[0] = time.time()
        try:
            return fetch_json(url)
        except SourceError as e:
            if attempt < len(waits) and any(c in str(e) for c in ("429", "403", "Too Many")):
                time.sleep(waits[attempt])
                continue
            raise


def serper_news(query, num=20, when="qdr:m"):
    """Google News through Serper: [{title, link, snippet, date, source}], newest first. when: qdr:w (week),
    qdr:m (month), qdr:y (year). About $0.001 a search. None without a key."""
    key = os.environ.get("SERPER_API_KEY")
    if not key:
        return None
    d = fetch_json("https://google.serper.dev/news", data={"q": query, "num": num, "tbs": when},
                   headers={"X-API-KEY": key, "Content-Type": "application/json"}, timeout=30)
    return [{"title": r.get("title", ""), "link": r.get("link", ""), "snippet": r.get("snippet", ""),
             "date": r.get("date", ""), "source": r.get("source", "")}
            for r in d.get("news", []) if r.get("link", "").startswith("http")]


def claude_signal_queries(icp_summary, kind_label, kind_hint, avoid, n=10):
    """Google News searches that surface one kind of buying signal among companies in the ICP."""
    prompt = ("We look for companies that match this profile and have just had this event: " + kind_label + ".\n"
              "Profile: " + icp_summary[:900] + "\nWhat counts: " + kind_hint + "\n"
              f"Write {n} short Google News searches (3 to 8 words each) that would find news of this event at companies "
              "like these. Vary the industry words, places and phrasing. Do not repeat any of these earlier searches: "
              + "; ".join(avoid[-60:]) + '\nReturn only a JSON array of strings.')
    got = _claude_json(prompt, max_tokens=1200)
    return [str(q).strip() for q in got or [] if isinstance(q, str) and q.strip()][:n]


def claude_signal_events(results, icp_summary, kind_label, kind_hint):
    """One AI read of news results: which report this event at one company that could match the profile.
    Returns [{"i", "company", "event", "website"}]. The event is one plain line, e.g. "Raised a $12M Series A"."""
    if not results:
        return []
    lines = "\n".join(f"[{i}] {r['title']} | {r.get('source', '')} {r.get('date', '')} | {r['snippet'][:220]}"
                      for i, r in enumerate(results))
    prompt = ("These are news results. Keep only those that report this event: " + kind_label + " (" + kind_hint + "), "
              "at one named company that could match this profile: " + icp_summary[:800] + "\n"
              "Leave out very large corporations, governments, lists of many companies and opinion pieces. For each one kept, "
              "give the company name, the event in one plain line of at most 12 words (for example: Raised a $12M Series A; "
              "Opened a Houston office; Bought Acme Controls), and the company's own website if the text shows it, else an "
              'empty string. Return only a JSON array of {"i","company","event","website"}.\n\n' + lines)
    got = _claude_json(prompt, max_tokens=3000)
    out = []
    for g in got or []:
        if not isinstance(g, dict) or not g.get("company"):
            continue
        try:
            i = int(g.get("i"))
            results[i]
        except (TypeError, ValueError, IndexError):
            continue
        out.append({"i": i, "company": str(g["company"]).strip(), "event": str(g.get("event") or "").strip(),
                    "website": str(g.get("website") or "").strip()})
    return out


def claude_company_signal(company, domain, results, kinds, today):
    """One AI read of the news found for one named company: does any result report one of these events at this
    company, inside its time window? kinds: {kind: (label, hint, days)}. Returns {"kind", "i", "event"} or None."""
    if not results or not kinds:
        return None
    lines = "\n".join(f"[{i}] {r['title']} | {r.get('source', '')} {r.get('date', '')} | {r['snippet'][:220]}"
                      for i, r in enumerate(results))
    opts = "\n".join(f"- {k}: {v[0]} ({v[1]}), only if it happened in the last {v[2]} days" for k, v in kinds.items())
    prompt = ("Today is " + today + ". These news results came from searching for the company " + company
              + (" (" + domain + ")" if domain else "") + ".\n"
              "Decide if any result reports one of these events at THIS company. Not a different company with a similar "
              "name, not a customer or partner of it, not a list of many companies, and only inside the time window:\n"
              + opts + "\nIf one fits, give the strongest one only: the kind code, the result number and the event in one "
              'plain line of at most 12 words (for example: Raised a $12M Series A). Return only a JSON array with at most '
              'one object {"kind","i","event"}, or [] if nothing fits.\n\n' + lines)
    got = _claude_json(prompt, max_tokens=400)
    for g in got or []:
        if not isinstance(g, dict) or g.get("kind") not in kinds:
            continue
        try:
            i = int(g.get("i"))
            results[i]
        except (TypeError, ValueError, IndexError):
            continue
        return {"kind": g["kind"], "i": i, "event": str(g.get("event") or "").strip()[:140]}
    return None


def search_shows(term, country="us", limit=40):
    q = urllib.parse.urlencode({"media": "podcast", "term": term, "country": country, "limit": limit})
    data = apple_json(f"https://itunes.apple.com/search?{q}")
    shows = []
    for r in data.get("results", []):
        if r.get("feedUrl"):
            shows.append({
                "id": str(r.get("collectionId")),
                "name": r.get("collectionName", ""),
                "feed": r["feedUrl"],
                "url": r.get("collectionViewUrl", ""),
                "genre": r.get("primaryGenreName", ""),
                "author": r.get("artistName", ""),
                "latest": (r.get("releaseDate") or "")[:10],  # date of the newest episode
                "episodes": r.get("trackCount") or 0,
            })
    return shows


def search_episodes(term, country="us", limit=200):
    """Apple's episode search: episodes whose title or notes match the topic, across every show. Free, no key."""
    q = urllib.parse.urlencode({"media": "podcast", "entity": "podcastEpisode", "term": term, "country": country,
                                "limit": limit})
    data = apple_json(f"https://itunes.apple.com/search?{q}")
    eps = []
    for r in data.get("results", []):
        if r.get("kind") not in (None, "podcast-episode") and r.get("wrapperType") not in (None, "podcastEpisode"):
            continue
        title = r.get("trackName", "")
        if not title:
            continue
        desc = r.get("description") or r.get("shortDescription") or ""
        eps.append({"title": title, "desc": clean_html(desc)[:700], "date": (r.get("releaseDate") or "")[:10],
                    "link": r.get("trackViewUrl") or r.get("episodeUrl", ""),
                    "links": re.findall(r"https?://[^\s\"'<>)]+", desc)[:25], "tagged_guests": [],
                    "show": {"id": str(r.get("collectionId", "")), "name": r.get("collectionName", ""),
                             "feed": r.get("feedUrl", ""), "url": r.get("collectionViewUrl", ""), "genre": ""}})
    return eps


_TAG = re.compile(r"<[^>]+>")


def clean_html(s):
    s = _TAG.sub(" ", s or "")
    s = html.unescape(html.unescape(s))  # some feeds encode twice
    s = s.replace("\u2019", "'").replace("\u2018", "'").replace("\u201c", '"').replace("\u201d", '"').replace("\xa0", " ")
    return " ".join(s.split())


FEED_MAX_BYTES = int(os.environ.get("FEED_MAX_BYTES", str(3 * 1024 * 1024)))


def read_feed(feed_url, max_items=60):
    """The newest episodes of a feed. Read as a stream and cut off after max_items or 3 MB, because some feeds
    run to tens of megabytes and parsing them whole is what filled the server's memory."""
    raw = fetch(feed_url, timeout=25, max_bytes=FEED_MAX_BYTES)
    items = []
    pi = "{https://podcastindex.org/namespace/1.0}person"
    try:
        for _ev, it in ET.iterparse(io.BytesIO(raw), events=("end",)):
            if it.tag != "item":
                continue
            title = (it.findtext("title") or "").strip()
            desc = it.findtext("description") or it.findtext("{http://www.itunes.com/dtds/podcast-1.0.dtd}summary") or ""
            pub = it.findtext("pubDate")
            date = None
            if pub:
                try:
                    date = parsedate_to_datetime(pub).strftime("%Y-%m-%d")
                except Exception:  # noqa: BLE001
                    date = None
            link = it.findtext("link") or ""
            if not link:
                enc = it.find("enclosure")
                link = enc.get("url", "") if enc is not None else ""
            links = re.findall(r"https?://[^\s\"'<>)]+", desc)
            guests = []
            for pe in it.findall(pi):
                role = (pe.get("role") or "host").lower()
                if role == "guest" and (pe.text or "").strip():
                    guests.append({"name": pe.text.strip(), "href": pe.get("href", "")})
            items.append({"title": title, "desc": clean_html(desc)[:700], "date": date, "link": link, "links": links[:12],
                          "tagged_guests": guests})
            it.clear()
            if len(items) >= max_items:
                break
    except ET.ParseError as e:
        if not items:
            raise SourceError(f"bad feed {feed_url}: {e}") from e
        # cut off part way through a big feed: keep the episodes read so far
    del raw
    return items


def podcastindex_shows(term, limit=60):
    """Free Podcast Index search. Needs PODCASTINDEX_KEY and PODCASTINDEX_SECRET. None if not set."""
    key, secret = os.environ.get("PODCASTINDEX_KEY"), os.environ.get("PODCASTINDEX_SECRET")
    if not (key and secret):
        return None
    now = str(int(time.time()))
    auth = hashlib.sha1((key + secret + now).encode()).hexdigest()
    q = urllib.parse.urlencode({"q": term, "max": limit})
    data = fetch_json(f"https://api.podcastindex.org/api/1.0/search/byterm?{q}",
                      headers={"X-Auth-Key": key, "X-Auth-Date": now, "Authorization": auth})
    out = []
    for f in data.get("feeds", []):
        if f.get("url"):
            out.append({"id": "pi" + str(f.get("itunesId") or f.get("id")), "name": f.get("title", ""), "feed": f["url"],
                        "url": f.get("link") or f.get("url"), "genre": ""})
    return out


def youtube_episodes(term, days=180, limit=50):
    """Podcast episodes on YouTube for a topic. Needs YOUTUBE_API_KEY (free daily allowance). None if not set."""
    key = os.environ.get("YOUTUBE_API_KEY")
    if not key:
        return None
    after = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - days * 86400))
    q = urllib.parse.urlencode({"part": "snippet", "type": "video", "q": f"{term} podcast", "maxResults": min(50, limit),
                                "publishedAfter": after, "relevanceLanguage": "en", "key": key})
    data = fetch_json(f"https://www.googleapis.com/youtube/v3/search?{q}")
    out = []
    for it in data.get("items", []):
        sn = it.get("snippet", {})
        vid = (it.get("id") or {}).get("videoId")
        if not vid:
            continue
        out.append({"title": clean_html(sn.get("title", "")), "desc": clean_html(sn.get("description", ""))[:700],
                    "date": (sn.get("publishedAt") or "")[:10], "link": f"https://www.youtube.com/watch?v={vid}",
                    "links": [], "tagged_guests": [],
                    "show": {"id": "yt" + (sn.get("channelId") or vid), "name": sn.get("channelTitle", "YouTube"),
                             "url": f"https://www.youtube.com/channel/{sn.get('channelId', '')}"}})
    return out


def podcastindex_byperson(q, limit=40):
    """Free Podcast Index episode search by a person or company name: episodes that name them, across every show.
    Needs PODCASTINDEX_KEY and PODCASTINDEX_SECRET. None if not set."""
    key, secret = os.environ.get("PODCASTINDEX_KEY"), os.environ.get("PODCASTINDEX_SECRET")
    if not (key and secret):
        return None
    now = str(int(time.time()))
    auth = hashlib.sha1((key + secret + now).encode()).hexdigest()
    qs = urllib.parse.urlencode({"q": q, "max": limit, "fulltext": ""})
    data = fetch_json(f"https://api.podcastindex.org/api/1.0/search/byperson?{qs}",
                      headers={"X-Auth-Key": key, "X-Auth-Date": now, "Authorization": auth})
    out = []
    for it in data.get("items", []):
        title = clean_html(it.get("title", ""))
        if not title:
            continue
        desc = it.get("description") or ""
        ts = it.get("datePublished") or 0
        date = time.strftime("%Y-%m-%d", time.gmtime(int(ts))) if ts else ""
        guests = [{"name": p.get("name", "").strip(), "href": p.get("href", "")}
                  for p in (it.get("persons") or []) if (p.get("role") or "").lower() == "guest" and p.get("name")]
        out.append({"title": title, "desc": clean_html(desc)[:700], "date": date,
                    "link": it.get("link") or it.get("enclosureUrl", ""),
                    "links": re.findall(r"https?://[^\s\"'<>)]+", desc)[:25], "tagged_guests": guests,
                    "show": {"id": "pi" + str(it.get("feedItunesId") or it.get("feedId") or ""),
                             "name": it.get("feedTitle", ""), "feed": it.get("feedUrl", ""),
                             "url": it.get("feedUrl", ""), "genre": ""}})
    return out


def _claude_json(prompt, max_tokens=3000, timeout=90):
    key = os.environ.get("ANTHROPIC_API_KEY")
    if not key:
        return None
    model = os.environ.get("ANTHROPIC_MODEL", "claude-haiku-5-5")
    data = fetch_json("https://api.anthropic.com/v1/messages",
                      data={"model": model, "max_tokens": max_tokens, "messages": [{"role": "user", "content": prompt}]},
                      headers={"x-api-key": key, "anthropic-version": "2023-06-01"}, timeout=timeout)
    out = "".join(b.get("text", "") for b in data.get("content", []) if b.get("type") == "text")
    m = re.search(r"\[.*\]", out, re.S)
    try:
        return json.loads(m.group(0)) if m else []
    except ValueError:
        # a plain list of strings with stray quotes inside: keep each line's text
        if m and "{" not in m.group(0):
            return [x.strip().strip(",").strip().strip('"').strip() for x in m.group(0).strip("[]").splitlines()
                    if len(x.strip().strip(",").strip('"').strip()) > 5]
        return []


def _claude_list_or_raise(prompt, max_tokens, timeout, what):
    """Like _claude_json, but says why when the AI gives back nothing usable, so the run log can show it."""
    key = os.environ.get("ANTHROPIC_API_KEY")
    if not key:
        return None
    model = os.environ.get("ANTHROPIC_MODEL", "claude-haiku-5-5")
    data = fetch_json("https://api.anthropic.com/v1/messages",
                      data={"model": model, "max_tokens": max_tokens, "messages": [{"role": "user", "content": prompt}]},
                      headers={"x-api-key": key, "anthropic-version": "2023-06-01"}, timeout=timeout)
    out = "".join(b.get("text", "") for b in data.get("content", []) if b.get("type") == "text")
    m = re.search(r"\[.*\]", out, re.S)
    try:
        got = json.loads(m.group(0)) if m else None
    except ValueError:
        got = None
    if not isinstance(got, list) or not got:
        raise SourceError(f"the AI gave no {what} (stop: {data.get('stop_reason')}, reply: {out[:120]!r})")
    return got


def claude_expand_terms(icp_summary, topics, n=25):
    """More podcast search terms from the ICP, so the search reaches niche shows the starting topics miss. About $0.002."""
    prompt = (f"A podcast guest search is looking for people who fit this profile: {icp_summary[:900]}\n"
              f"It already searches these terms: {', '.join(topics)}.\n"
              f"Give {n} more short search terms (1 to 4 words each) that would find podcasts and episodes these people "
              "appear on: niche industry phrases, job communities, technologies, trade terms. No term from the list above. "
              "Return only a JSON array of strings.")
    got = _claude_list_or_raise(prompt, 1500, 90, "search terms")
    if got is None:
        return None
    seen = {t.lower().strip() for t in topics}
    out = []
    for t in got:
        t = str(t).strip()
        if t and t.lower() not in seen and len(t) < 60:
            seen.add(t.lower())
            out.append(t)
    return out[:n]


def claude_source_map(icp_summary, topics, titles, countries):
    """Works out where the client's ideal guests actually show up: the named podcasts they go on, the events they speak at,
    the trade publications they write for, and the LinkedIn hashtags they post in. One stronger AI read,
    kept on the client for a month. Returns a dict, or None without a key."""
    where = ", ".join(COUNTRY_NAMES.get(c, c) for c in countries) or "anywhere"
    prompt = (
        "You are planning where to find podcast guests. The ideal guest fits this profile:\n"
        f"{icp_summary[:1500]}\nTitles: {', '.join(titles[:20])}\nTopics: {', '.join(topics[:20])}\nCountry: {where}\n\n"
        "Think about where these exact people show up in real life, not the big general places. Name real, specific ones "
        "that exist: niche industry podcasts they are guests on, the conferences, trade shows, association meetings, "
        "regional chapter events and user conferences they speak at, the trade magazines and industry sites they write "
        "bylined articles for, and the LinkedIn hashtags they post under. Prefer niche and regional over famous. "
        "Names only: no descriptions, no reasons, no notes, nothing before or after the JSON. "
        'Return only JSON: {"podcasts": [up to 25 show names], "events": [up to 30 event names], '
        '"publications": [up to 20 {"name", "domain"}], "hashtags": [up to 15, without #], '
        '"phrases": [up to 15 short phrases these people use in posts]}')
    key = os.environ.get("ANTHROPIC_API_KEY")
    if not key:
        return None
    why = []
    for model in dict.fromkeys((os.environ.get("ANTHROPIC_PLAN_MODEL", "claude-sonnet-5-5"),
                                os.environ.get("ANTHROPIC_MODEL", "claude-haiku-5-5"))):
        try:
            data = fetch_json("https://api.anthropic.com/v1/messages",
                              data={"model": model, "max_tokens": 8000, "messages": [{"role": "user", "content": prompt}]},
                              headers={"x-api-key": key, "anthropic-version": "2023-06-01"}, timeout=180)
        except SourceError as e:
            why.append(f"{model}: {str(e)[:100]}")
            continue
        out = "".join(b.get("text", "") for b in data.get("content", []) if b.get("type") == "text")
        m = re.search(r"\{.*\}", out, re.S)
        try:
            d = json.loads(m.group(0)) if m else {}
        except ValueError:
            d = {}
        if not d:
            why.append(f"{model}: no usable reply (stop: {data.get('stop_reason')})")
            continue

        def clean(xs, n):
            return [str(x).strip() for x in (xs or []) if isinstance(x, (str, int)) and str(x).strip()][:n]
        pubs = []
        for p in (d.get("publications") or [])[:20]:
            if isinstance(p, dict) and p.get("name"):
                dom = re.sub(r"^https?://(www\.)?", "", str(p.get("domain") or "")).strip("/ ").lower()
                pubs.append({"name": str(p["name"]).strip(), "domain": dom if "." in dom else ""})
            elif isinstance(p, str) and p.strip():
                pubs.append({"name": p.strip(), "domain": ""})
        return {"podcasts": clean(d.get("podcasts"), 25), "events": clean(d.get("events"), 30), "publications": pubs,
                "hashtags": [h.lstrip("#") for h in clean(d.get("hashtags"), 15)], "phrases": clean(d.get("phrases"), 15),
                "made": time.strftime("%Y-%m-%d"), "model": model}
    raise SourceError("; ".join(why) or "no reply")


PRESENCE_ASK = {
    "guest": "the person who appeared as a guest (on a podcast, show or interview)",
    "linkedin": "the person who wrote the LinkedIn post or article",
    "article": "the author of the article, column or blog post",
    "media": ("the person featured (speaking in the video, webinar, interview, panel, short, TikTok, Instagram or "
              "LinkedIn post, or quoted in the press piece)"),
}


def claude_people_from_snippets(results, kind, icp_summary=""):
    """One cheap AI read of a page of Google results: for each, the named person behind it. No pages fetched.
    Returns rows with the result's title and snippet kept as proof that the name is really there."""
    if not results:
        return []
    fit = f"Only people who could fit this: {icp_summary.strip()[:300]}. " if icp_summary else ""
    lines = "\n".join(f"[{i}] {r['title']} | {r['link']} | {r['snippet']}" for i, r in enumerate(results))
    prompt = (f"These are Google results. For each one, name {PRESENCE_ASK[kind]}, if a named individual is clearly given. {fit}"
              "Only founders, owners, executives or senior leaders at companies; leave out journalists, recruiters, coaches, "
              "students, investors, consultants, hosts and staff writers. title is their job title only (not a headline with "
              "words like speaker or author), company only if stated. Only names that appear in the result. "
              'Return only a JSON array of {"i","name","title","company"}. [] if none.\n\n' + lines)
    got = _claude_json(prompt)
    if got is None:
        return None
    rows = []
    for g in got:
        if not isinstance(g, dict):
            continue
        try:
            r = results[int(g.get("i"))]
        except (TypeError, ValueError, IndexError):
            continue
        name = str(g.get("name", "")).strip()
        if not name:
            continue
        rows.append({"name": name, "title": str(g.get("title", "")).strip(), "company": str(g.get("company", "")).strip(),
                     "url": r["link"], "label": r["title"][:110], "proof": r["title"] + " " + r["snippet"], "date": ""})
    return rows


def claude_author_from_page(text, url, icp_summary=""):
    """The author of an article page, if they fit the ICP. Short AI read."""
    fit = f"Only if they could fit this: {icp_summary.strip()[:300]}. " if icp_summary else ""
    prompt = (f"This is the text of an article page ({url}). Who wrote it? {fit}Only a named founder, owner, executive or senior "
              "leader at a company; not a journalist, staff writer, editor or consultant. title is their job title only. "
              'Return only a JSON array with at most one {"name","title","company","date"} (date YYYY-MM-DD or ""). [] if none.\n\nPAGE\n'
              + text[:7000])
    got = _claude_json(prompt, 400, 60)
    if not got:
        return got
    g = got[0] if isinstance(got[0], dict) else {}
    name = str(g.get("name", "")).strip()
    if not name:
        return []
    return [{"name": name, "title": str(g.get("title", "")).strip(), "company": str(g.get("company", "")).strip(),
             "url": url, "date": str(g.get("date", "")).strip()[:10], "proof": ""}]


PRESENCE_SKIP = ("facebook.com", "twitter.com", "x.com", "instagram.com", "wikipedia.org", "reddit.com", "indeed.com",
                 "glassdoor.com", "zoominfo.com", "crunchbase.com", "rocketreach.co")


def find_presence(kind, query, icp_summary="", pages=3, skip_urls=None):
    """People who build a presence: guests found through Google, LinkedIn posters and article authors.
    Returns (rows, cost in dollars) or (None, 0) without the keys."""
    hits = serper_search(query)
    if hits is None:
        return None, 0
    skip = skip_urls if skip_urls is not None else set()
    blocked = PRESENCE_SKIP if kind != "media" else tuple(x for x in PRESENCE_SKIP if x not in ("instagram.com", "x.com", "twitter.com"))
    hits = [h for h in hits if h["link"] not in skip and not any(j in h["link"] for j in blocked)]
    skip.update(h["link"] for h in hits)
    cost = 0.001
    if kind in ("guest", "linkedin", "media"):
        rows = claude_people_from_snippets(hits, kind, icp_summary)
        return (rows if rows is not None else None), cost + 0.003
    picks = [h for h in hits if "linkedin.com" not in h["link"] and "youtube.com" not in h["link"]][:pages]

    def one(h):
        try:
            txt = page_text(h["link"])
        except SourceError:
            return []
        if len(txt) < 600:
            return []
        got = claude_author_from_page(txt, h["link"], icp_summary) or []
        for r in got:
            r["label"] = h["title"][:110]
            r["proof"] = txt
        return got

    from concurrent.futures import ThreadPoolExecutor
    rows = []
    with ThreadPoolExecutor(max_workers=3) as pool:
        for got in pool.map(one, picks):
            rows += got
    return rows, cost + 0.004 * len(picks)


# ---------------------------------------------------------------- jobs

COUNTRY_NAMES = {"us": "United States", "gb": "United Kingdom", "ca": "Canada", "au": "Australia",
                 "ae": "United Arab Emirates", "ie": "Ireland", "de": "Germany", "nl": "Netherlands",
                 "in": "India", "sg": "Singapore"}


def _first(d, *keys):
    for k in keys:
        v = d.get(k)
        if v:
            return v
    return ""


def apify_run(actor, body, token, log=None, max_minutes=None):
    """Start the scraper, wait for it to finish, then read its results. Big pulls take longer than the
    5 minute limit of Apify's one-call endpoint, so this starts the run and checks back every 15 seconds."""
    q = "token=" + urllib.parse.quote(token)
    max_minutes = float(max_minutes or os.environ.get("APIFY_MAX_MINUTES", "30"))
    run = fetch_json(f"https://api.apify.com/v2/acts/{actor}/runs?{q}", data=body, timeout=60).get("data") or {}
    run_id, ds = run.get("id"), run.get("defaultDatasetId")
    if not run_id:
        raise SourceError("Apify did not start the run")
    started, status, last_note = time.time(), run.get("status", "READY"), 0
    while status in ("READY", "RUNNING"):
        if time.time() - started > max_minutes * 60:
            fetch_json(f"https://api.apify.com/v2/actor-runs/{run_id}/abort?{q}", data={}, timeout=30)
            if log:
                log(f"Apify still running after {max_minutes:g} minutes, stopped it and kept what it found")
            break
        time.sleep(0 if FIXTURE_DIR else 15)
        info = fetch_json(f"https://api.apify.com/v2/actor-runs/{run_id}?{q}", timeout=30).get("data") or {}
        status, ds = info.get("status", status), info.get("defaultDatasetId") or ds
        if log and time.time() - last_note > 120:
            last_note = time.time()
            n = (info.get("stats") or {}).get("outputItems") or ""
            log(f"Apify still pulling job ads ({int(time.time() - started) // 60} min{', ' + str(n) + ' so far' if n else ''})")
    if status not in ("SUCCEEDED", "RUNNING", "READY", "ABORTED", "TIMED-OUT") and log:
        log(f"Apify run ended as {status}, keeping whatever it found")
    items = fetch_json(f"https://api.apify.com/v2/datasets/{ds}/items?clean=true&format=json&{q}", timeout=120)
    return items if isinstance(items, list) else []


def apify_jobs(keywords, countries, max_per_search=100, max_usd=2.0, log=None, locations=None):
    """LinkedIn job ads through Apify (paid). locations: places to search instead of whole countries, such as
    "Texas, United States", so a later round reaches ads a country wide search cut off."""
    token = os.environ.get("APIFY_TOKEN")
    if not token:
        return None
    actor = os.environ.get("APIFY_ACTOR", "om_kh~linkedin-jobs-scraper").replace("/", "~")
    body = {
        "keywords": keywords,
        "locations": locations or [COUNTRY_NAMES.get(c, c) for c in countries],
        "datePosted": "pastWeek",
        "maxJobsPerSearch": int(max_per_search),
        "includeCompany": True,
        "includeDetails": False,
        "maxTotalChargeUsd": float(max_usd),
    }
    items = apify_run(actor, body, token, log)
    jobs = []
    for j in items if isinstance(items, list) else []:
        jobs.append({
            "source": "LinkedIn",
            "title": _first(j, "title", "jobTitle"),
            "company": _first(j, "companyName", "company"),
            "website": _first(j, "companyWebsite", "companyDomain"),
            "linkedin": _first(j, "companyUrl", "companyLinkedinUrl"),
            "url": _first(j, "jobUrl", "link", "url"),
            "location": _first(j, "location"),
            "date": str(_first(j, "postedDate", "postedAt"))[:10],
            "employees": _first(j, "companyEmployeesCount", "companySize", "employeeCount"),
            "industry": _first(j, "companyIndustry", "industry", "industries"),
            "about": _first(j, "companyDescription", "companyAbout"),
            "hq": _first(j, "companyLocation", "companyHeadquarters", "companyHq"),
        })
    return jobs


def adzuna_jobs(keywords, countries, per_page=50, max_days=14):
    app_id, app_key = os.environ.get("ADZUNA_APP_ID"), os.environ.get("ADZUNA_APP_KEY")
    if not (app_id and app_key):
        return None
    jobs = []
    for c in countries:
        for kw in keywords:
            q = urllib.parse.urlencode({"app_id": app_id, "app_key": app_key, "what_phrase": kw,
                                        "results_per_page": per_page, "max_days_old": max_days,
                                        "content-type": "application/json"})
            data = fetch_json(f"https://api.adzuna.com/v1/api/jobs/{c}/search/1?{q}")
            for j in data.get("results", []):
                jobs.append({
                    "source": "Adzuna",
                    "title": j.get("title", ""),
                    "company": (j.get("company") or {}).get("display_name", ""),
                    "website": "", "linkedin": "",
                    "url": j.get("redirect_url", ""),
                    "location": (j.get("location") or {}).get("display_name", ""),
                    "date": (j.get("created") or "")[:10],
                    "employees": "", "industry": "", "about": "", "hq": "",
                })
    return jobs


def reed_jobs(keywords, countries, per_kw=100):
    """UK jobs from Reed (free key). Only runs when gb is one of the countries. None if no key."""
    key = os.environ.get("REED_API_KEY")
    if not key or "gb" not in countries:
        return None
    auth = "Basic " + base64.b64encode(f"{key}:".encode()).decode()
    jobs = []
    for kw in keywords:
        q = urllib.parse.urlencode({"keywords": kw, "resultsToTake": min(100, per_kw)})
        data = fetch_json(f"https://www.reed.co.uk/api/1.0/search?{q}", headers={"Authorization": auth})
        for j in data.get("results", []):
            jobs.append({"source": "Reed", "title": j.get("jobTitle", ""), "company": j.get("employerName", ""),
                         "website": "", "linkedin": "", "url": j.get("jobUrl", ""), "location": j.get("locationName", ""),
                         "date": _uk_date(j.get("date", "")), "employees": "", "industry": "", "about": "", "hq": ""})
    return jobs


def _uk_date(s):
    m = re.match(r"(\d{2})/(\d{2})/(\d{4})", s or "")
    return f"{m.group(3)}-{m.group(2)}-{m.group(1)}" if m else ""


def careers_page_jobs(slug):
    """Open roles straight from a company's own careers page on Greenhouse, Lever or Ashby. Free, no key.
    slug looks like greenhouse:acme, lever:acme or ashby:acme. A bare name is tried on all three."""
    kinds = [slug.split(":", 1)] if ":" in slug else [["greenhouse", slug], ["lever", slug], ["ashby", slug]]
    for kind, name in kinds:
        name = name.strip()
        try:
            if kind == "greenhouse":
                data = fetch_json(f"https://boards-api.greenhouse.io/v1/boards/{name}/jobs")
                rows = [{"title": j.get("title", ""), "url": j.get("absolute_url", ""),
                         "location": (j.get("location") or {}).get("name", ""), "date": (j.get("updated_at") or "")[:10]}
                        for j in data.get("jobs", [])]
            elif kind == "lever":
                data = fetch_json(f"https://api.lever.co/v0/postings/{name}?mode=json")
                rows = [{"title": j.get("text", ""), "url": j.get("hostedUrl", ""),
                         "location": (j.get("categories") or {}).get("location", ""),
                         "date": time.strftime("%Y-%m-%d", time.gmtime((j.get("createdAt") or 0) / 1000))} for j in data]
            elif kind == "ashby":
                data = fetch_json(f"https://api.ashbyhq.com/posting-api/job-board/{name}")
                rows = [{"title": j.get("title", ""), "url": j.get("jobUrl", ""), "location": j.get("location", ""),
                         "date": (j.get("publishedAt") or "")[:10]} for j in data.get("jobs", [])]
            else:
                continue
        except (SourceError, ValueError, AttributeError):
            continue
        company = name.replace("-", " ").title()
        return [{"source": f"{kind.title()} careers page", "company": company, "website": "", "linkedin": "",
                 "employees": "", "industry": "", "about": "", "hq": "", **r} for r in rows]
    return []


# ---------------------------------------------------------------- company websites

_META = re.compile(r'<meta[^>]+(?:name|property)=["\'](?:description|og:description)["\'][^>]*content=["\']([^"\']*)', re.I)
_META2 = re.compile(r'<meta[^>]+content=["\']([^"\']*)["\'][^>]*(?:name|property)=["\'](?:description|og:description)', re.I)


def fetch_site(domain):
    """Homepage of a company: {domain, title, about, text}. Raises SourceError if it cannot be read."""
    last = None
    for url in (f"https://{domain}", f"https://www.{domain}"):
        try:
            raw = fetch(url, timeout=10).decode("utf-8", "replace")
        except SourceError as e:
            last = e
            continue
        html = re.sub(r"(?is)<(script|style|noscript|svg)[^>]*>.*?</\1>", " ", raw)
        t = re.search(r"(?is)<title[^>]*>(.*?)</title>", html)
        m = _META.search(html) or _META2.search(html)
        return {"domain": domain, "title": clean_html(t.group(1))[:160] if t else "",
                "about": clean_html(m.group(1))[:300] if m else "", "text": clean_html(html)[:8000]}
    raise last or SourceError(domain)


# ---------------------------------------------------------------- Instantly (API v2)

INSTANTLY = "https://api.instantly.ai/api/v2"


def instantly_add_lead(api_key, campaign_id, lead, full=False):
    """lead: {email, first_name, last_name, company_name, website, custom_variables}. Returns the created lead id.
    custom_variables carries the written email ({"subject", "email_body"}) that the campaign template drops in."""
    body = {"campaign": campaign_id, "email": lead["email"],
            "first_name": lead.get("first_name", ""), "last_name": lead.get("last_name", ""),
            "company_name": lead.get("company_name", ""), "website": lead.get("website", ""),
            "skip_if_in_workspace": lead.get("skip_if_in_workspace", True)}
    if lead.get("custom_variables"):
        body["custom_variables"] = lead["custom_variables"]
    data = fetch_json(f"{INSTANTLY}/leads", data=body, headers={"Authorization": f"Bearer {api_key}"})
    return data if full else data.get("id", "")


def instantly_list_leads(api_key, campaign_id, max_pages=50):
    """Every lead in a campaign: list of {email, first_name, last_name, company_name, website}."""
    out, cursor = [], None
    for _ in range(max_pages):
        body = {"campaign": campaign_id, "limit": 100}
        if cursor:
            body["starting_after"] = cursor
        data = fetch_json(f"{INSTANTLY}/leads/list", data=body, headers={"Authorization": f"Bearer {api_key}"})
        items = data.get("items", [])
        for it in items:
            out.append({k: it.get(k, "") for k in ("email", "first_name", "last_name", "company_name", "website")})
        cursor = data.get("next_starting_after")
        if not cursor or not items:
            break
    return out


# ---------------------------------------------------------------- Prospeo (first in the email waterfall)

class ProspeoStop(SourceError):
    """Prospeo cannot be used for the rest of this run (no credits, bad key, rate limit)."""


PROSPEO_GATE = __import__("threading").BoundedSemaphore(int(os.environ.get("PROSPEO_AT_ONCE", "2")))


def prospeo_person(full_name, domain="", company=""):
    """Verified email by name and company. Charged only when an email is found. Returns the same shape as _amf_out."""
    key = os.environ.get("PROSPEO_API_KEY")
    if not key:
        return None
    data = {"full_name": full_name}
    if domain:
        data["company_website"] = domain
    if company:
        data["company_name"] = company
    body = {"only_verified_email": True, "data": data}
    url = "https://api.prospeo.io/enrich-person"
    if FIXTURE_DIR:
        d = json.loads(_fixture(url).decode())
    else:
        d = None
        for wait in (2, 5, 10, 20, None):  # a rate limit means slow down, not stop: wait and try again
            req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                         headers={"X-KEY": key, "Content-Type": "application/json", "User-Agent": UA})
            try:
                with PROSPEO_GATE, urllib.request.urlopen(req, timeout=60) as r:
                    d = json.loads(r.read().decode("utf-8", "replace"))
                break
            except urllib.error.HTTPError as e:
                if e.code == 429:
                    if wait is None:
                        raise SourceError("Prospeo busy (rate limit)") from e
                    try:
                        wait = max(wait, int(e.headers.get("Retry-After") or 0))
                    except ValueError:
                        pass
                    time.sleep(wait)
                    continue
                try:
                    d = json.loads(e.read().decode("utf-8", "replace"))
                except Exception:  # noqa: BLE001
                    raise SourceError(f"Prospeo HTTP {e.code}") from e
                break
            except Exception as e:  # noqa: BLE001
                raise SourceError(f"Prospeo: {e}") from e
    if d.get("error"):
        code = d.get("error_code", "")
        if code in ("NO_MATCH", "INVALID_DATAPOINTS"):
            return {"email": "", "status": "not_found", "name": full_name, "title": "", "linkedin": "", "category": ""}
        if code in ("INSUFFICIENT_CREDITS", "INVALID_API_KEY"):
            raise ProspeoStop(f"Prospeo: {code.replace('_', ' ').lower()}")
        raise SourceError(f"Prospeo: {code or 'error'}")
    person = d.get("person") or {}
    em = person.get("email") or {}
    email = em.get("email", "") if (em.get("status") or "").upper() == "VERIFIED" else ""
    return {"email": email.lower(), "status": (em.get("status") or "").lower(), "name": person.get("full_name") or full_name,
            "title": person.get("current_job_title", ""), "linkedin": person.get("linkedin_url", ""), "category": ""}


# ---------------------------------------------------------------- Anymailfinder (v5.1)

AMF = "https://api.anymailfinder.com/v5.1"


def amf_person(full_name, domain="", company=""):
    key = os.environ.get("ANYMAILFINDER_API_KEY")
    if not key:
        raise SourceError("ANYMAILFINDER_API_KEY is not set in Render")
    body = {"full_name": full_name}
    if domain:
        body["domain"] = domain
    else:
        body["company_name"] = company
    d = fetch_json(f"{AMF}/find-email/person", data=body, headers={"Authorization": key}, timeout=180)
    return _amf_out(d, full_name)


def amf_decision_maker(category, domain="", company=""):
    key = os.environ.get("ANYMAILFINDER_API_KEY")
    if not key:
        raise SourceError("ANYMAILFINDER_API_KEY is not set in Render")
    body = {"decision_maker_category": [category]}
    if domain:
        body["domain"] = domain
    else:
        body["company_name"] = company
    d = fetch_json(f"{AMF}/find-email/decision-maker", data=body, headers={"Authorization": key}, timeout=180)
    return _amf_out(d, "", category)


def _amf_out(d, name="", category=""):
    email = d.get("valid_email") or (d.get("email") if d.get("email_status") == "valid" else "")
    return {"email": (email or "").lower(), "status": d.get("email_status", ""),
            "name": d.get("person_full_name") or name, "title": d.get("person_job_title", ""),
            "linkedin": d.get("person_linkedin_url", ""), "category": category}


# ---------------------------------------------------------------- optional Claude guest extraction

def claude_extract(episodes):
    """episodes: list of {title, desc}. Returns list aligned by index of {name,title,company} or None."""
    key = os.environ.get("ANTHROPIC_API_KEY")
    if not key or not episodes:
        return None
    model = os.environ.get("ANTHROPIC_MODEL", "claude-haiku-5-5")
    lines = [f"{i}. TITLE: {e['title']} | DESC: {e['desc'][:300]}" for i, e in enumerate(episodes)]
    prompt = ("For each podcast episode below, name the GUEST (not the host) if one is clearly named. "
              "Return only a JSON array of objects {\"i\": number, \"name\": string, \"title\": string, \"company\": string}. "
              "Use empty strings when unknown. Skip episodes with no named guest.\n\n" + "\n".join(lines))
    data = fetch_json("https://api.anthropic.com/v1/messages",
                      data={"model": model, "max_tokens": 4000, "messages": [{"role": "user", "content": prompt}]},
                      headers={"x-api-key": key, "anthropic-version": "2023-06-01"}, timeout=90)
    text = "".join(b.get("text", "") for b in data.get("content", []) if b.get("type") == "text")
    m = re.search(r"\[.*\]", text, re.S)
    if not m:
        return None
    out = [None] * len(episodes)
    for row in json.loads(m.group(0)):
        i = row.get("i")
        if isinstance(i, int) and 0 <= i < len(episodes) and row.get("name"):
            out[i] = {"name": row["name"].strip(), "title": (row.get("title") or "").strip(),
                      "company": (row.get("company") or "").strip()}
    return out


def claude_icp(client_name, site_text, notes):
    """Draft a podcast guest ICP for a client from its website text and notes."""
    key = os.environ.get("ANTHROPIC_API_KEY")
    if not key:
        raise SourceError("ANTHROPIC_API_KEY is not set")
    model = os.environ.get("ANTHROPIC_MODEL", "claude-haiku-5-5")
    prompt = f"""{client_name} runs a B2B podcast to meet its buyers and partners as guests. Draft the ICP for finding guests.
Return only JSON with these keys:
"summary": one plain sentence on who they sell to,
"countries": two letter lowercase country codes they sell into,
"industries": 8 to 15 lowercase words or short phrases that appear on a buyer's website,
"titles": 8 to 15 lowercase job titles of the people who buy,
"podcast_topics": 8 to 10 lowercase podcast topics those buyers would be guests on,
"hiring_roles": 6 to 10 lowercase job titles a company would hire that this client's product or service replaces or supports,
"exclude": lowercase words that mark a company as a competitor, agency or not a fit,
"min_employees": number or 0, "max_employees": number or 0.
Use plain words, no hyphens.

WEBSITE:
{site_text[:5000]}

NOTES FROM THE TEAM:
{notes}"""
    data = fetch_json("https://api.anthropic.com/v1/messages",
                      data={"model": model, "max_tokens": 4000, "messages": [{"role": "user", "content": prompt}]},
                      headers={"x-api-key": key, "anthropic-version": "2023-06-01"}, timeout=90)
    text = "".join(b.get("text", "") for b in data.get("content", []) if b.get("type") == "text")
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        raise SourceError("The AI did not return an ICP")
    raw = json.loads(m.group(0))
    out = {}
    for k in ("countries", "industries", "titles", "podcast_topics", "hiring_roles", "exclude"):
        v = raw.get(k) or []
        out[k] = [str(x).strip().lower().replace("-", " ") for x in v if str(x).strip()][:20]
    out["summary"] = str(raw.get("summary", ""))[:400].replace("-", " ")
    for k in ("min_employees", "max_employees"):
        try:
            out[k] = max(0, int(raw.get(k) or 0))
        except (TypeError, ValueError):
            out[k] = 0
    return out


def claude_find_speakers(topic, countries, months=6, max_searches=5, angle="conferences, summits, chapter events, webinars and panels", skip_events=None, icp_summary=""):
    """Claude searches the web for events on a topic and lists their named speakers with the page that names them.
    Returns a list of {name, title, company, website, event, date, url}. Every row is checked against its page later."""
    key = os.environ.get("ANTHROPIC_API_KEY")
    if not key:
        return None
    model = os.environ.get("ANTHROPIC_SEARCH_MODEL", os.environ.get("ANTHROPIC_MODEL", "claude-haiku-5-5"))
    where = ", ".join(COUNTRY_NAMES.get(c, c) for c in countries) or "anywhere"
    fit = ""
    if icp_summary:
        fit = ("\nWe only want speakers who fit this: " + icp_summary.strip()[:400] +
               "\nPick events where those people speak, and list only speakers who are founders, owners, CEOs or senior leaders "
               "at companies like that. Leave out academics, government staff, journalists, investors, consultants and staff of very large corporations.\n")
    skip = ""
    if skip_events:
        skip = "\nAlready covered, so find different events: " + "; ".join(sorted(skip_events)[:60]) + "\n"
    prompt = f"""Search the web for {angle} about "{topic}" in {where},
held in the last {months} months or coming up in the next {months} months, whose pages list named speakers.
From the pages you actually read, list the speakers. Only include a person if their name appears on the page you give.
Never guess a name, title, company or link.
Return only a JSON array of objects with these keys:
"name", "title", "company", "website" (the speaker's company website if the page shows it, else ""),
"event" (event name), "date" (YYYY-MM-DD or ""), "url" (the page that names the speaker).
Up to 60 speakers. Leave out organisers and sponsors who are not speaking.{skip}{fit}"""
    data = fetch_json("https://api.anthropic.com/v1/messages",
                      data={"model": model, "max_tokens": 6000,
                            "tools": [{"type": "web_search_20250305", "name": "web_search", "max_uses": int(max_searches)}],
                            "messages": [{"role": "user", "content": prompt}]},
                      headers={"x-api-key": key, "anthropic-version": "2023-06-01"}, timeout=240)
    text = "".join(b.get("text", "") for b in data.get("content", []) if b.get("type") == "text")
    m = re.search(r"\[\s*\{.*\}\s*\]", text, re.S)
    if not m:
        return []
    try:
        rows = json.loads(m.group(0))
    except ValueError:
        return []
    out = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        name, url = str(r.get("name", "")).strip(), str(r.get("url", "")).strip()
        if name and url.startswith("http"):
            out.append({"name": name, "title": str(r.get("title", "")).strip(), "company": str(r.get("company", "")).strip(),
                        "website": str(r.get("website", "")).strip(), "event": str(r.get("event", "")).strip(),
                        "date": str(r.get("date", "")).strip()[:10], "url": url})
    return out


# ---------------------------------------------------------------- cheap event search: Google results plus a short AI read

SHORT_ANGLE = {"industry conferences and summits": "conference speakers", "association and chapter events, meetups and roundtables": "chapter event speakers",
               "webinars and virtual summits": "webinar speakers", "trade shows and expos with speaker lineups": "expo speakers",
               "panels and fireside chats": "panel speakers", "investor, accelerator and university events with speakers": "summit panelists",
               "awards events and keynote lineups": "keynote speakers", "local business events and breakfast briefings": "business breakfast speakers",
               "user conferences and customer events run by software companies": "user conference speakers",
               "leadership forums and executive dinners": "leadership forum speakers", "podcast and media live events": "live event speakers",
               "virtual roundtables and online masterclasses": "roundtable speakers"}


def serper_search(query, num=10):
    """Google results through Serper: [{title, link, snippet}]. About $0.001 a search. None without a key."""
    key = os.environ.get("SERPER_API_KEY")
    if not key:
        return None
    d = fetch_json("https://google.serper.dev/search", data={"q": query, "num": num},
                   headers={"X-API-KEY": key, "Content-Type": "application/json"}, timeout=30)
    return [{"title": r.get("title", ""), "link": r.get("link", ""), "snippet": r.get("snippet", "")}
            for r in d.get("organic", []) if r.get("link", "").startswith("http")]


def claude_names_from_page(text, url, icp_summary=""):
    """A short, cheap AI read of one event page: the named speakers on it, filtered to the ICP. No web search."""
    key = os.environ.get("ANTHROPIC_API_KEY")
    if not key or not text:
        return []
    model = os.environ.get("ANTHROPIC_MODEL", "claude-haiku-5-5")
    fit = f"Only list speakers who could fit this: {icp_summary.strip()[:300]}. " if icp_summary else ""
    prompt = (f"This is the text of an event page ({url}). List the named speakers on it. {fit}"
              "Only founders, owners, CEOs or senior leaders; leave out academics, government, journalists, investors, consultants, "
              "very large corporations, organisers and sponsors. Only names that appear in the text. "
              'Return only a JSON array of {"name","title","company","event","date"} (date YYYY-MM-DD or ""). [] if none.\n\nPAGE\n'
              + text[:9000])
    data = fetch_json("https://api.anthropic.com/v1/messages",
                      data={"model": model, "max_tokens": 4000, "messages": [{"role": "user", "content": prompt}]},
                      headers={"x-api-key": key, "anthropic-version": "2023-06-01"}, timeout=90)
    out = "".join(b.get("text", "") for b in data.get("content", []) if b.get("type") == "text")
    m = re.search(r"\[.*\]", out, re.S)
    try:
        rows = json.loads(m.group(0)) if m else []
    except ValueError:
        rows = []
    return [{"name": str(r.get("name", "")).strip(), "title": str(r.get("title", "")).strip(),
             "company": str(r.get("company", "")).strip(), "website": "", "event": str(r.get("event", "")).strip(),
             "date": str(r.get("date", "")).strip()[:10], "url": url}
            for r in rows if isinstance(r, dict) and str(r.get("name", "")).strip()]


def cheap_find_speakers(topic, countries, angle, place="", icp_summary="", pages=4, skip_urls=None, query=None):
    """Event speakers found the cheap way: one Google search, then the top event pages read for names.
    Returns (rows, pages_read). Pages already read in this run are skipped."""
    year = time.strftime("%Y")
    where = place or ", ".join(COUNTRY_NAMES.get(c, c) for c in countries)
    q = f'"{topic}" {SHORT_ANGLE.get(angle, "speakers")} {where} {year}'
    q = query or q
    hits = serper_search(q) or []
    skip = skip_urls if skip_urls is not None else set()
    junk = ("linkedin.com", "youtube.com", "facebook.com", "twitter.com", "x.com", "instagram.com", "wikipedia.org", "reddit.com")
    picks = []
    for h in hits:
        if len(picks) >= pages:
            break
        u = h["link"]
        if u in skip or any(j in u for j in junk):
            continue
        skip.add(u)
        picks.append(h)

    def one(h):
        try:
            txt = page_text(h["link"])
        except SourceError:
            return None
        if len(txt) < 400 or "speaker" not in txt.lower():
            return None
        page_event = re.split(r"\s+[|\-–—:]\s+", h.get("title") or "")[0].strip()[:90]
        out = []
        for r in claude_names_from_page(txt, h["link"], icp_summary):
            if not r["event"] or r["event"].strip().lower() in ("event", "events", "speakers", "agenda"):
                r["event"] = page_event or r["event"]
            out.append(r)
        return out

    from concurrent.futures import ThreadPoolExecutor
    rows, read = [], 0
    with ThreadPoolExecutor(max_workers=4) as pool:  # the pages of one search are read at the same time
        for got in pool.map(one, picks):
            if got is not None:
                read += 1
                rows += got
    return rows, read


_PAGE_CACHE = {}


def page_text(url):
    """Plain text of any web page, for checking a speaker's name is really on it. Kept briefly so a page is fetched once."""
    if url in _PAGE_CACHE:
        return _PAGE_CACHE[url]
    if len(_PAGE_CACHE) > 150:
        _PAGE_CACHE.clear()
    _PAGE_CACHE[url] = _page_text(url)
    return _PAGE_CACHE[url]


def _page_text(url):
    raw = fetch(url, timeout=15, max_bytes=2 * 1024 * 1024).decode("utf-8", "replace")
    raw = re.sub(r"(?is)<(script|style|noscript|svg)[^>]*>.*?</\1>", " ", raw)
    return clean_html(raw)[:60000]


def claude_judge(icp_summary, titles, companies, segments=False, examples=None):
    """One AI read of up to 10 companies against the client's ICP. Returns a list in the same order:
    {"employees": int or 0, "deal": "large|medium|small|consumer", "fit": 0 to 10, "note": short reason}."""
    key = os.environ.get("ANTHROPIC_API_KEY")
    if not key:
        return None
    model = os.environ.get("ANTHROPIC_MODEL", "claude-haiku-5-5")
    blocks = []
    for i, c in enumerate(companies):
        blocks.append(f"[{i}] {c['person']} | {c['title']} | {c['company']} | {c['domain']}\n{c['text'][:1200]}")
    TYPE_KEY = """
"type": one of these, judged strictly:
  "partner" ONLY if the company is one of the partner types in the ICP above: makes one piece of the industrial
        stack (sensors, instruments, valves, I/O, controllers, RTUs, telemetry radios, edge hardware, pumps, panels),
        is a regional automation distributor or rep, a SCADA or controls integrator, an engineering firm with a SCADA
        or controls practice, or builds software or AI that works on SCADA data or that operators use alongside it
        (maintenance and work orders, field operations, connected worker, GIS and asset management, oil and gas
        ticketing and dispatch). The client wants hardware, software, integrators, distributors and resellers alike,
        so keep it broad: any maker of equipment that sits on water, wastewater, oil and gas or agriculture sites
        (sensors, acoustic or sewer monitoring tools, treatment skids and package plants, generators, metering,
        drones with sensors) is a partner too, because SitePro can be bundled with or sold alongside their kit;
  "buyer" if it would use the client's product itself (a water or wastewater utility, water district, irrigation
        district, oil and gas producer, midstream or drilling operator running remote sites);
  "competitor" ONLY if its main product is SCADA or HMI software, or a remote monitoring or operations platform that
        a customer would buy instead of the client's (for example a cloud SCADA for water or oil and gas sites), or it is
        a national giant (Siemens, Rockwell, Schneider, Emerson, Honeywell, GE Vernova, AVEVA). A hardware maker
        (sensors, radios, gateways, controllers, meters) that also offers an app, portal or cloud to view its own
        devices is a "partner", not a competitor. So are integrators that set up SCADA for customers, and companies
        like the ones the client picked. When unsure between partner and competitor, choose partner;
  "neither" for everything else: software for unrelated fields (HR, accounting, marketing, factory floor tools
        with no link to remote sites), investors, consultants with no engineering, and products not used in
        industrial, water or oil and gas operations."""
    ex = ""
    if segments and examples:
        names = [re.sub(r"\s*\([^)]*\)\s*$", "", x).strip() for x in examples][:60]
        ex = "\nCOMPANIES THE CLIENT PICKED AS IDEAL PARTNERS (a company like these is a strong partner): " + "; ".join(names)
    who = ("We look for podcast guests whose companies would make good PARTNERS for this client. Only partners count;"
           " we label buyers and competitors so they can be left out.\nCLIENT'S ICP") if segments else "We look for podcast guests who are buyers for this client.\nCLIENT'S IDEAL BUYER"
    prompt = f"""{who}: {icp_summary}{ex}
TITLES THEY WANT: {", ".join(titles[:15])}

For each company below, judge from its website text; where there is none, use the company name if you know it. Be strict and use the whole 0 to 10 range.
Return only a JSON array, one object per company in order, with keys:
"employees": your best estimate of staff numbers as a whole number (0 if no idea),
"deal": "large" if it sells to businesses with deals likely $50k+ a year or a long sales cycle to senior buyers,
        "medium" for mid sized business deals, "small" for self serve or low price business tools, "consumer" if it sells to the public,
"fit": 0 to 10, {"how strong a partner this company would be: how clearly it is one of the partner types and how much it looks like the companies the client picked (a buyer is scored on how good a customer it would be, a competitor or neither is 3 or under)" if segments else "how well this person and company match the client's ideal buyer"},
"note": under 15 words on why, plain words.{TYPE_KEY if segments else ""}

{chr(10).join(blocks)}"""
    data = fetch_json("https://api.anthropic.com/v1/messages",
                      data={"model": model, "max_tokens": 4000, "messages": [{"role": "user", "content": prompt}]},
                      headers={"x-api-key": key, "anthropic-version": "2023-06-01"}, timeout=90)
    text = "".join(b.get("text", "") for b in data.get("content", []) if b.get("type") == "text")
    m = re.search(r"\[.*\]", text, re.S)
    if not m:
        return []
    try:
        rows = json.loads(m.group(0))
    except ValueError:
        return []
    out = []
    for r in rows[:len(companies)]:
        r = r if isinstance(r, dict) else {}
        try:
            emp = int(float(r.get("employees") or 0))
        except (TypeError, ValueError):
            emp = 0
        try:
            fit = max(0.0, min(10.0, float(r.get("fit") or 0)))
        except (TypeError, ValueError):
            fit = 0.0
        deal = str(r.get("deal") or "").lower()
        out.append({"employees": emp, "deal": deal if deal in ("large", "medium", "small", "consumer") else "",
                    "fit": fit, "note": str(r.get("note") or "")[:140],
                    "type": t if (t := str(r.get("type") or "").lower()) in ("partner", "buyer", "competitor", "neither") else ""})
    return out


# ------------------------------------------------------------ cheapest email step: guess the address, then verify it

def email_guesses(full_name, domain):
    """The usual work email patterns for a name at a domain, most common first."""
    import unicodedata
    name = unicodedata.normalize("NFKD", full_name).encode("ascii", "ignore").decode().lower()
    name = re.sub(r"\b(dr|mr|mrs|ms|prof|jr|sr|ii|iii|phd|mba|cpa)\b\.?", " ", name)
    parts = [re.sub(r"[^a-z]", "", p) for p in name.replace("-", " ").split()]
    parts = [p for p in parts if p]
    domain = (domain or "").lower().strip().removeprefix("www.")
    if len(parts) < 2 or "." not in domain:
        return []
    f, l = parts[0], parts[-1]
    pats = [f"{f}@", f"{f}.{l}@", f"{f}{l}@", f"{f[0]}{l}@", f"{f[0]}.{l}@", f"{f}{l[0]}@", f"{l}@", f"{f}_{l}@"]
    return list(dict.fromkeys(p + domain for p in pats))


def verify_guesses(people, log=None):
    """people: {key: [guesses]}. Verifies every guess in one Apify run (MillionVerifier, about $1 per 1,000
    clear answers, catch all and unknown are free). Returns {key: email} only where exactly one guess is confirmed
    and the domain is not catch all, so nothing here is a coin flip."""
    token = os.environ.get("APIFY_TOKEN")
    if not token or not people:
        return {}
    actor = os.environ.get("APIFY_VERIFY_ACTOR", "account56~email-verifier")
    emails = sorted({e for g in people.values() for e in g})
    items = apify_run(actor, {"emails": emails}, token, log, max_minutes=15)
    res = {}
    for it in items:
        e = str(it.get("email", "")).lower()
        if e:
            res[e] = (str(it.get("result", "")).lower(), str(it.get("quality", "")).lower(), bool(it.get("role")))
    out = {}
    for key, guesses in people.items():
        rs = [(e, res.get(e)) for e in guesses]
        if any(r and r[0] == "catch_all" for _, r in rs):
            continue  # the domain accepts anything, so a guess cannot be proven
        good = [e for e, r in rs if r and r[0] == "ok" and r[1] != "bad" and not r[2]]
        if len(good) == 1:
            out[key] = good[0]
    return out


# ------------------------------------------------------------ writing each person's invite

PARTS_RULES = """You write the personal parts of a podcast invite email. The rest of the email is fixed and written by the host.
Use only the facts below. Never invent a fact, a quote, a number or an opinion the person did not give.

Return only JSON with these keys:
"topic": 2 to 7 words naming the specific thing you are referencing, for the subject line "A podcast invite + <topic>". For example "your Enterprise Thought Leadership episode", "your talk at SaaStr", "your move from Oracle to founder". Never about hiring, a job ad or a role they are filling.
"experience_line": one short sentence, under 25 words, on something specific from their own experience (a past company, a move they made, something they built or said). Use their background facts first. Only if there are none, use the episode, talk or what their company does. Example: "We noticed your years of product work at Google and Shopify, and how you now run operations at Ema."
"why_line": one short sentence, under 25 words, on why that is exactly why we want them on the show. It starts a new paragraph, so it must read on its own. Example: "That is exactly why we want you on the show, since your piece argues AI projects live or die on how the work is redesigned."
Both written as the host, first person plural is fine. Warm and genuine, never gushing. Two separate sentences, never joined into one long one.
"angles": two or three things we would love them to talk about, as one short phrase list joined with commas and "and", fitting their work. No full stop at the end.

NEVER mention or hint at, anywhere: hiring, job ads, open roles, vacancies, recruiting or growing the team; a data breach, cyber attack, ransomware, security incident, outage, lawsuit or layoffs; a podcast that stopped, paused or went quiet; funding trouble; or how we found them (searches, news, lists, directories). Never write "I noticed you", "I saw you are hiring" or anything that sounds like we have been watching them.
Rules: plain everyday words, short. No links. No hyphens, en dashes or em dashes. No buzzwords. Never use "stood out", "caught my eye", "reach out", "leverage" or "synergy". Never use their company name in the topic."""


# words that must never reach an invite (dg, 1 Jan 2027: "it cant say anything about I noted you hiring, or you had a breach")
BANNED_IN_INVITE = re.compile(r"\b(hiring|hire[sd]?|hires|recruit\w*|job ads?|jobs?|vacanc\w*|open roles?|openings?|headcount|"
                              r"breach\w*|ransomware|hack(ed|ers?|ing)?|cyber ?attacks?|attacks?|incidents?|outages?|"
                              r"lawsuits?|layoffs?|laid off|gone quiet|went quiet|paused the show|stopped the show|noticed you)\b", re.I)


def invite_is_clean(parts):
    """True when none of the written parts mention anything in BANNED_IN_INVITE."""
    return not any(BANNED_IN_INVITE.search(str(v or "")) for v in (parts or {}).values())


def clean_background(items):
    """Drop research facts about hiring, breaches, attacks and the like, so the writer never sees them."""
    return [x for x in (items or []) if not BANNED_IN_INVITE.search(str(x))]


def claude_write_parts(facts):
    """The AI written parts of one invite: {"topic", "personal_line", "angles"}. None without an AI key.
    Tries twice, and says what came back if it still is not usable, so a failure can be diagnosed."""
    key = os.environ.get("ANTHROPIC_API_KEY")
    if not key:
        return None
    model = os.environ.get("ANTHROPIC_WRITER_MODEL", os.environ.get("ANTHROPIC_MODEL", "claude-haiku-5-5"))
    lines = "\n".join(f"{k}: {v}" for k, v in facts.items() if v)
    ask = (PARTS_RULES + "\n\nIf the facts are thin, still fill every key from their title and company. "
           "Always answer, never ask for more information.\n\nFACTS\n" + lines +
           '\n\nReply with the JSON object only, starting with { and ending with }.')
    last = ""
    for attempt in range(2):
        data = fetch_json("https://api.anthropic.com/v1/messages",
                          data={"model": model, "max_tokens": 4000 if attempt == 0 else 8000,
                                "messages": [{"role": "user", "content": ask}]},
                          headers={"x-api-key": key, "anthropic-version": "2023-06-01"}, timeout=90)
        text = "".join(b.get("text", "") for b in data.get("content", []) if b.get("type") == "text")
        last = text or f"(no text, stop reason {data.get('stop_reason')})"
        parts = _parse_parts(text)
        if parts and invite_is_clean(parts):
            return parts
        if parts:  # it wrote about something banned: ask again, naming the rule
            last = "(mentioned a banned subject)"
            ask += ("\n\nYour last answer mentioned hiring, a job, a breach, an attack or similar. That is never allowed. "
                    "Write it again about their own experience and work only.")
    if parts and not invite_is_clean(parts):
        return {k: ("" if BANNED_IN_INVITE.search(str(v or "")) else v) for k, v in parts.items()}
    raise SourceError("The writer did not return the personal lines. It said: " + last.strip()[:200])


def _parse_parts(text):
    """Pull topic, personal_line and angles out of the reply, JSON first, then labelled lines."""
    text = re.sub(r"```(?:json)?", "", text or "")
    m = re.search(r"\{.*\}", text, re.S)
    out = {}
    if m:
        try:
            out = json.loads(m.group(0))
        except ValueError:
            out = {}
    if not isinstance(out, dict) or not (out.get("experience_line") or out.get("personal_line")):
        out = {}
        for k in ("topic", "experience_line", "why_line", "personal_line", "angles"):
            mm = re.search(rf'"?{k}"?\s*[:=]\s*"?(.+?)"?\s*(?:,\s*)?(?:\n|$)', text, re.I)
            if mm:
                out[k] = mm.group(1).strip().strip('"')
    exp, why = clean_invite(str(out.get("experience_line", ""))), clean_invite(str(out.get("why_line", "")))
    personal = "\n\n".join(x for x in (exp, why) if x) or clean_invite(str(out.get("personal_line", "")))
    parts = {"topic": clean_invite(str(out.get("topic", ""))), "personal_line": personal,
             "angles": clean_invite(str(out.get("angles", "")))}
    return parts if parts["personal_line"] else None


def claude_research_person(name, title, company, domain=""):
    """A quick web read on one person: up to five short, checkable facts about their career and work.
    Only facts tied to this person at this company, so a namesake never gets mixed in. Returns a list of strings."""
    key = os.environ.get("ANTHROPIC_API_KEY")
    if not key or not name:
        return []
    model = os.environ.get("ANTHROPIC_SEARCH_MODEL", os.environ.get("ANTHROPIC_MODEL", "claude-haiku-5-5"))
    prompt = f"""Search the web for {name}, {title or "a leader"} at {company or domain}{f" ({domain})" if domain else ""}.
Look for their LinkedIn summary, company bio, interviews, talks and articles.
Return only a JSON array of up to five short facts about their career and work: past companies and roles, things they built or led,
milestones, awards, a view they are known for. Plain words, one fact per string, no dashes.
Only include a fact if the source is clearly about this same person at this company. If unsure, leave it out. If nothing, return []."""
    data = fetch_json("https://api.anthropic.com/v1/messages",
                      data={"model": model, "max_tokens": 4000,
                            "tools": [{"type": "web_search_20250305", "name": "web_search",
                                       "max_uses": max(1, int(os.environ.get("RESEARCH_SEARCHES", "3")))}],
                            "messages": [{"role": "user", "content": prompt}]},
                      headers={"x-api-key": key, "anthropic-version": "2023-06-01"}, timeout=120)
    text = "".join(b.get("text", "") for b in data.get("content", []) if b.get("type") == "text")
    m = re.search(r"\[.*\]", text, re.S)
    if not m:
        return []
    try:
        rows = json.loads(m.group(0))
    except ValueError:
        return []
    return [clean_invite(str(x))[:200] for x in rows if isinstance(x, str) and x.strip()][:5]


def fill_template(template, values):
    """Swap {placeholders} for values. Unknown or empty ones are removed, then spacing is tidied."""
    out = re.sub(r"\{(\w+)\}", lambda m: str(values.get(m.group(1), "") or ""), template or "")
    out = re.sub(r"[ \t]+([,.?!])", r"\1", out)
    out = re.sub(r"[ \t]{2,}", " ", out)
    out = re.sub(r"[ \t]+\n", "\n", out)
    out = re.sub(r"\n{3,}", "\n\n", out)
    return out.strip()


def clean_invite(t, body=False):
    """House rules the model might slip on: no dashes, no links, tidy spacing."""
    t = t.replace("\u2014", ", ").replace("\u2013", " to ").replace(" - ", ", ")
    t = re.sub(r"(?<=\w)-(?=\w)", " ", t)
    t = re.sub(r"https?://\S+|www\.\S+", "", t)
    t = re.sub(r"[ \t]+", " ", t)
    t = re.sub(r" ,", ",", t)
    if body:
        t = re.sub(r"\n{3,}", "\n\n", t)
    return t.strip()


def invite_html(body):
    """The body as HTML the way Instantly's own editor writes it: one <div> per line and an empty line
    (<div><br></div>) between paragraphs, so the gaps show in Instantly and in every inbox.
    Apostrophes and quotes are left as they are."""
    import html as _h
    blocks = [b for b in body.split("\n\n") if b.strip()]
    out = []
    for b in blocks:
        if out:
            out.append("<div><br></div>")
        out += ["<div>" + (_h.escape(line, quote=False) or "<br>") + "</div>" for line in b.strip().split("\n")]
    return "".join(out)


# ---------------------------------------------------------------- balances, for low credit reminders

def _first_number(d, words):
    """The first number in a nested reply whose key contains one of the words."""
    if isinstance(d, dict):
        for k, v in d.items():
            if isinstance(v, (int, float)) and not isinstance(v, bool) and any(w in k.lower() for w in words):
                return v
        for v in d.values():
            n = _first_number(v, words)
            if n is not None:
                return n
    return None


def balances():
    """What is left on each paid account. Free calls. Returns {service: {"left", "unit", "note"}}; a failed check is skipped."""
    out = {}
    tok = os.environ.get("APIFY_TOKEN")
    if tok:
        try:
            d = fetch_json(f"https://api.apify.com/v2/users/me/limits?token={urllib.parse.quote(tok)}", timeout=20).get("data") or {}
            cap = (d.get("limits") or {}).get("maxMonthlyUsageUsd")
            used = (d.get("current") or {}).get("monthlyUsageUsd")
            if cap is not None and used is not None:
                out["Apify"] = {"left": round(cap - used, 2), "unit": "usd", "note": f"${used:.2f} of ${cap:.2f} used this month"}
        except Exception:  # noqa: BLE001
            pass
    key = os.environ.get("ANYMAILFINDER_API_KEY")
    if key:
        try:
            d = fetch_json(f"{AMF}/account", headers={"Authorization": key}, timeout=20)
            n = _first_number(d, ("credit",))
            if n is not None:
                out["Anymailfinder"] = {"left": n, "unit": "credits", "note": f"{n:,.0f} credits left"}
        except Exception:  # noqa: BLE001
            pass
    key = os.environ.get("PROSPEO_API_KEY") if os.environ.get("USE_PROSPEO", "0") == "1" else ""
    if key:
        try:
            d = fetch_json("https://api.prospeo.io/account-information", headers={"X-KEY": key}, timeout=20)
            n = _first_number(d, ("remaining",))
            if n is not None:
                days = _first_number(d, ("renewal",))
                out["Prospeo"] = {"left": n, "unit": "credits",
                                  "note": f"{n:,.0f} credits left" + (f", renews in {days:.0f} days" if days is not None else "")}
        except Exception:  # noqa: BLE001
            pass
    return out


# ------------------------------------------------------------ companies lane: find companies in the ICP from lists

def claude_company_queries(icp_summary, examples, places, avoid, n=30, like=None):
    """Google searches that turn up companies in the ICP: their own websites, and pages that list many of them
    (directories, member lists, exhibitor lists, integrator programmes). Cheap AI call, returns a list of strings."""
    ex = "; ".join(re.sub(r"\s*\([^)]*\)\s*$", "", x).strip() for x in (examples or [])[:40])
    likes = "; ".join(re.sub(r"\s*\([^)]*\)\s*$", "", x).strip() for x in (like or [])[:20])
    prompt = (f"We need to find many companies that match this ideal profile:\n{icp_summary[:1800]}\n"
              + (f"MOST OF ALL find companies like these, which said yes to working with the client: {likes}. Work out "
                 "what they have in common (what they make or do, size, market, region) and search for more of exactly that.\n"
                 if likes else "")
              + (f"Examples of ideal companies: {ex}\n" if ex else "")
              + (f"Places to cover: {', '.join(places[:30])}\n" if places else "")
              + f"Write {n} Google searches, each 3 to 9 words, that would return either the websites of such companies or "
              "pages listing many of them: association member directories, certified integrator or partner programme "
              "directories, distributor and rep lists, trade show exhibitor lists, 'top companies' lists. Mix company "
              "types and places so each search finds different companies. No quotes needed. "
              + (f"Do not repeat these: {'; '.join(avoid[-80:])}. " if avoid else "")
              + "Return only a JSON array of strings.")
    for attempt in range(2):
        try:
            got = _claude_json(prompt, max_tokens=3000)
        except SourceError:
            got = None
        qs = [str(x).strip() for x in (got or []) if isinstance(x, str) and len(str(x).strip()) > 5]
        if qs:
            return qs[:n]
    return fallback_company_queries(icp_summary, places, avoid, n)


PARTNER_KINDS = ["SCADA integrator", "controls system integrator", "industrial automation distributor",
                 "automation manufacturers rep", "telemetry radio manufacturer", "RTU manufacturer", "level sensor manufacturer",
                 "flow meter manufacturer", "pump control panel builder", "industrial IoT gateway maker",
                 "water treatment equipment manufacturer", "oilfield automation company", "engineering firm SCADA",
                 "CMMS software water utilities", "GIS asset management software utilities", "oil and gas field software"]


def fallback_company_queries(icp_summary, places, avoid, n=30):
    """When the AI cannot write searches, build plain ones from partner types and places, skipping ones already used."""
    if "scada" not in (icp_summary or "").lower():
        return []  # these plain searches are written for SitePro style partners only
    used = {a.lower() for a in (avoid or [])}
    out = []
    for p in (places or ["Texas", "Oklahoma", "New Mexico", "Colorado", "Kansas", "Louisiana", "Arizona"]):
        for k in PARTNER_KINDS:
            q = f"{k} {p}"
            if q.lower() not in used:
                out.append(q)
    import random
    random.shuffle(out)
    return out[:n]


def claude_companies_from_results(results, icp_summary):
    """One cheap AI read of Google results: which are a single company's own site that could fit, and which are
    pages listing many companies. Returns [{"i", "kind": "company"|"list", "company"}]."""
    if not results:
        return []
    lines = "\n".join(f"[{i}] {r['title']} | {r['link']} | {r['snippet'][:200]}" for i, r in enumerate(results))
    prompt = ("These are Google results. We want companies matching this profile: " + icp_summary[:900] + "\n"
              "For each result, say kind \"company\" if it is the own website of one company that could match (give its name), "
              "kind \"list\" if the page lists many companies that could match (a directory, member list, exhibitor list, "
              "partner programme or ranking), or leave it out (news, jobs, social media, marketplaces, very large corporations). "
              'Return only a JSON array of {"i","kind","company"}.\n\n' + lines)
    got = _claude_json(prompt, max_tokens=3000)
    out = []
    for g in got or []:
        if not isinstance(g, dict):
            continue
        try:
            i = int(g.get("i"))
            results[i]
        except (TypeError, ValueError, IndexError):
            continue
        k = str(g.get("kind", "")).lower()
        if k in ("company", "list"):
            out.append({"i": i, "kind": k, "company": str(g.get("company") or "").strip()})
    return out


def claude_companies_from_page(text, url, icp_summary):
    """Companies listed on a directory or exhibitor page, with their website where the page gives it."""
    if not text:
        return []
    prompt = (f"This is the text of a page listing companies ({url}). List the companies on it that could match this profile: "
              f"{icp_summary[:700]}\nGive each company's own website if the page shows it, else an empty string. Leave out the "
              "page's own organisation, sponsors that are very large corporations, and anything not a company. "
              'Return only a JSON array of {"company","website"}, at most 80.\n\n' + text[:20000])
    got = _claude_json(prompt, max_tokens=4000, timeout=120)
    return [{"company": str(g.get("company") or "").strip(), "website": str(g.get("website") or "").strip()}
            for g in got or [] if isinstance(g, dict) and g.get("company")]


def serper_find_website(company):
    """The likely own website of a company, from one cheap Google search on its name."""
    try:
        res = serper_search(f"{company} official site", 5) or []
    except SourceError:
        return ""
    for r in res:
        d = r["link"].split("/")[2].lower().replace("www.", "")
        if not any(b in d for b in NOT_COMPANY_SITES):
            return d
    return ""


NOT_COMPANY_SITES = ("linkedin.", "facebook.", "twitter.", "x.com", "youtube.", "instagram.", "wikipedia.", "yelp.",
                     "indeed.", "glassdoor.", "zoominfo.", "crunchbase.", "bloomberg.", "bbb.org", "mapquest.", "yellowpages.",
                     "manta.com", "dnb.com", "thomasnet.", "reddit.", "amazon.", "google.", "apple.com", "medium.com",
                     "prnewswire.", "businesswire.", "globenewswire.", "ziprecruiter.", "rocketreach.", "apollo.io",
                     "signalhire.", "craft.co", "owler.", "cbinsights.", "pitchbook.", "g2.com", "capterra.", "clutch.co",
                     "eventbrite.", "spokeo.", "opencorporates.", "bizapedia.")
