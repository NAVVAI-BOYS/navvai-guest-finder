"""Navvai Guest Finder: one site, many clients. Finds podcast guests and companies hiring, keeps the record, pushes to Instantly."""
import calendar
import datetime as dt
import copy
import csv
import hmac
import io
import json
import os
import re
import secrets
import threading
import time

from flask import Flask, Response, jsonify, request, send_from_directory, session

import alerts
import enrich
import lanes
import sources
import store
from store import load, new_id, norm, norm_company, norm_domain, now, save

# accept the LeadRadar style key name too
if os.environ.get("AMF_API_KEY") and not os.environ.get("ANYMAILFINDER_API_KEY"):
    os.environ["ANYMAILFINDER_API_KEY"] = os.environ["AMF_API_KEY"]

app = Flask(__name__, static_folder="static", static_url_path="/static")
app.secret_key = os.environ.get("SECRET_KEY") or secrets.token_hex(16)
app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax",
                  PERMANENT_SESSION_LIFETIME=60 * 60 * 24 * 30)
ADMIN_KEY = os.environ.get("ADMIN_KEY", "")
FREE_MAIL = {"gmail.com", "googlemail.com", "yahoo.com", "hotmail.com", "outlook.com", "icloud.com", "aol.com", "live.com", "me.com", "proton.me", "protonmail.com"}
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[a-z]{2,}$", re.I)
RUNS = {}  # client_id -> {"running": bool, "log": [...], "started": str}; side(client_id) for email jobs


def side(cid):
    """The slot for email jobs (find, write, rescore), so they can run while a search runs for the same client."""
    return cid + "~side"


def side_busy(cid):
    return RUNS.get(side(cid), {}).get("running")
LANES = ("podcast", "hiring")  # the podcast lane holds podcast guests and event speakers
PERSON_LANES = ("podcast", "speakers")  # one named person per lead; hiring leads are companies

# ------------------------------------------------------------------ seed clients

BLANK_ICP = {
    "summary": "", "countries": ["us"], "industries": [], "titles": [], "podcast_topics": [], "hiring_roles": [],
    "exclude": [], "exclude_hiring": ["recruitment", "recruiting", "staffing", "talent solutions", "headhunter"],
    "min_shows": 1, "lookback_days": 1095, "max_shows": 300, "min_employees": 0, "max_employees": 0,
    "max_jobs_per_search": 100, "max_usd": 2, "host_names": [], "auto_daily": False, "weekly_goal_podcast": 500, "weekly_goal_hiring": 500, "max_search_usd": 8, "watch_companies": [],
    "target_podcast": 100, "target_hiring": 100, "min_score": 7, "event_topics": [], "target_companies": [],
    "event_months": 6, "needs_approval": False,
    "invite_show": "", "invite_sender": "", "invite_guests": "", "invite_ask": "Open to a quick call next week?",
    "custom_emails": False, "research_people": True, "invite_subject": "A podcast invite + {topic}", "invite_template": "",
    "invite_subject_hiring": "A podcast invite + {topic}", "invite_template_hiring": "",
}

# the fixed part of every invite; the AI only fills {personal_line}, {angles} and {topic}
DEFAULT_TEMPLATE = """Greetings {first_name},

We'd love to have you participate on our podcast. {personal_line}

We've been having discussions with senior leaders throughout the technology and financial services space, including guests from JPMorgan Chase, Plug and Play Tech Center, and Copado, with more to come.

The channel has now reached over 120,000 views, and the audience is still growing week by week. It would be wonderful to have you on the show to share your perspective and experience with our audience.

Aside from being a fun conversation, it could be a great chance for some online visibility.

Shall I send some more information?

Looking forward to hearing back from you!

P.S There is no investment needed to be on the podcast. It is 100% Free.

Sincerely,
{sender}
Co Founder, Navvai"""
OLD_POD_TEMPLATE = """Hi {first_name},

We'd love to have you on {show}. {personal_line}

We've been having discussions with senior leaders throughout the technology and financial services space, including guests from JPMorgan Chase, Plug and Play Tech Center and Copado, with more to come.

The channel has now reached over 120,000 views, and the audience is still growing week by week. It would be wonderful to have you on the show to talk about {angles}.

Open to a quick call next week?

{sender}"""
# hiring leads get their own email: same voice, never a word about the job ad
DEFAULT_HIRING_TEMPLATE = """Hi {first_name}

We'd love to have you participate on our podcast. {personal_line}

We've been having discussions with senior leaders throughout the technology and financial services space, including guests from JPMorgan Chase, Plug and Play Tech Center, and Copado, with more to come.

The channel has now reached over 120,000 views, and the audience is still growing week by week. It would be wonderful to have you on the show to talk about {angles}.

Aside from being a fun conversation, it puts your story in front of the senior leaders who buy what you sell.

Shall I send some more information?

Looking forward to hearing back from you!

Sincerely,
{sender}
Co Founder, Navvai"""
OLD_HIRING_TEMPLATE_2 = """Greetings {first_name}

We'd love to have you participate on our podcast. {personal_line}

We've been having discussions with senior leaders throughout the technology and financial services space, including guests from JPMorgan Chase, Plug and Play Tech Center, and Copado, with more to come.

The channel has now reached over 120,000 views, and the audience is still growing week by week. It would be wonderful to have you on the show to share your perspective and experience with our audience.

Aside from being a fun conversation, it could be a great chance for some online visibility.

Shall I send some more information?

Looking forward to hearing back from you!

P.S There is no investment needed to be on the podcast. It is 100% Free.

Sincerely,
{sender}
Co Founder, Navvai"""
OLD_HIRING_TEMPLATE = """Greetings {first_name}

We'd love to have you participate on our podcast. {personal_line}

We've been having discussions with senior leaders throughout the technology and financial services space, including guests from JPMorgan Chase, Plug and Play Tech Center, and Copado, with more to come.

The channel has now reached over 120,000 views, and the audience is still growing week by week. It would be wonderful to have you on the show to share your perspective and experience with our audience.

Aside from being a fun conversation, it could be a great chance for some online visibility.

Shall I send some more information?

Sincerely,
{sender}
Co Founder, Navvai"""
PLACEHOLDERS = ["first_name", "show", "sender", "topic", "personal_line", "angles"]

# what each seeded client's invites say, filled in once for clients saved before this existed
INVITE_DEFAULTS = {
    "navvai": {"invite_show": "The Navvai Shift", "invite_sender": "Josh Miller", "invite_template": DEFAULT_TEMPLATE},
    "tradegauge": {"invite_show": "The Add-Back", "invite_sender": "Darnel Green",
                   "invite_guests": "Recent guests include senior leaders from JPMorgan Chase, Quilter and EisnerAmper, "
                                    "and the channel has passed 120,000 views."},
    "protected harbor": {"invite_show": "The Infrastructure Edge"},
    "skyrelis": {"invite_show": "The Agent Control Room"},
}

TG_EXCLUDE = ["law firm", "attorney", "solicitor", "recruit", "staffing", "software vendor",
              # clients, held firms and firms dg is already talking to
              "eisneramper", "redpath", "sun business valuations", "aprio", "coker group",
              "knav", "baker newman noyes", "miller cooper", "ghj", "c&c cpa", "treewalk", "sc&h", "acuvance",
              "moore north america", "cpamerica", "viking mergers", "tko miller", "criticalpoint", "crr advisors"]
# firms dg opened back up on 22 Dec 2026 (taken out of earlier versions of the list)
TG_REOPENED = ["cherry bekaert", "cbiz", "crowe mackay"]
# people dg is already talking to: never found again, at any firm with the same name
TG_PEOPLE = [{"name": "Maria Pearman", "company": "CBIZ"}, {"name": "Erin Mickels", "company": "CLA"},
             {"name": "Shalini Chandran", "company": "MNP"}, {"name": "Summer Weinhardt"}, {"name": "Chett Campbell"},
             {"name": "Aaron Clayton"}, {"name": "Chase McClung"}]
# known by first name only, so matched on first name plus firm
TG_FIRST_NAMES = [("shilpa", "pkf")]


# firms dg is talking to (22 Dec 2026): nobody at them is found or emailed. Matched on the lead's firm name (whole
# words) or email domain only, never on talk or episode text, so short names like EY and CLA stay safe
TG_FIRMS_OFF = {
    "Miller Cooper": (["miller cooper", "millercooper"], ["millercooper.com"]),
    "CLA": (["cla", "claconnect", "cliftonlarsonallen", "clifton larson allen", "cla meridian"], ["claconnect.com", "meridianib.com"]),
    "SC&H": (["sc h", "sc&h", "sch group", "sc h group", "sc h capital"], ["schgroup.com"]),
    "BMF": (["bmf", "bober markey fedorovich"], ["bmf.cpa"]),
    "Viking": (["viking mergers", "viking m a", "viking"], ["vikingmergers.com"]),
    "GHJ": (["ghj"], ["ghjadvisors.com", "ghjcpa.com"]),
    "Blue River": (["blue river financial", "blue river"], ["goblueriver.com"]),
    "Treewalk": (["treewalk"], ["treewalkcpa.com", "treewalk.com"]),
    "TobinLeff": (["tobinleff", "tobin leff"], ["tobinleff.com"]),
    "Murphy Business": (["murphy business"], ["murphybusiness.com"]),
    "Socorro Partners": (["socorro partners", "socorro"], ["socorropartners.com"]),
    "EY": (["ey", "ernst young", "ernst and young", "ernst & young"], ["ey.com"]),
    "Baker Newman Noyes": (["baker newman noyes", "bnn"], ["bnncpa.com"]),
    "Aprio": (["aprio"], ["aprio.com"]),
    "Citrin Cooperman": (["citrin cooperman", "citrincooperman"], ["citrincooperman.com"]),
    "EisnerAmper": (["eisneramper", "eisner amper"], ["eisneramper.com"]),
}


def tg_firm_off(company, domain=""):
    """The off limits firm this company or domain belongs to, or ''."""
    comp = " " + norm(company or "") + " "
    dom = (domain or "").lower().strip()
    for firm, (words, doms) in TG_FIRMS_OFF.items():
        if any(" " + norm(w) + " " in comp for w in words if norm(w)):
            return firm
        if dom and any(dom == d or dom.endswith("." + d) for d in doms):
            return firm
    return ""


def excluded_person(cname, r):
    """TradeGauge only: anyone at a firm dg is talking to, and people known only by first name and firm, such as
    Shilpa at PKF O'Connor Davies."""
    if (cname or "").strip().lower() != "tradegauge":
        return False
    if tg_firm_off(r.get("company"), r.get("domain")):
        return True
    if r.get("lane") not in PERSON_LANES:
        return False
    first = (norm(r.get("name")) or " ").split()[0] if norm(r.get("name")) else ""
    comp = (r.get("company") or "").lower()
    return any(first == f and c in comp for f, c in TG_FIRST_NAMES)

TG_PRESETS = {
    "cpa": {
        "label": "CPA firms",
        "summary": ("Partners and practice leaders at US and Canadian CPA and accounting firms with 30 or more staff, no upper size "
                    "limit (large national firms are welcome), who speak, write or post in public: transaction advisory, quality of "
                    "earnings, due diligence, valuation, M&A tax, exit planning and advisory leaders, plus managing partners at firms "
                    "with no deal team that refer QoE work out today. TradeGauge builds the QoE workbook in 48 hours and the firm "
                    "issues it under its own letterhead."),
        "countries": ["us", "ca"],
        "industries": ["accounting", "cpa firm", "certified public accountants", "chartered professional accountants",
                       "transaction advisory", "quality of earnings", "due diligence", "advisory services", "m&a tax"],
        "titles": ["partner", "managing partner", "principal", "shareholder", "managing director", "director", "practice leader",
                   "transaction advisory", "quality of earnings", "due diligence", "head of advisory", "advisory partner",
                   "valuation partner", "ceo"],
        "podcast_topics": ["quality of earnings", "sba qoe rule", "selling a business", "buy side due diligence",
                           "transaction advisory", "m&a tax", "exit planning", "business valuation", "succession planning",
                           "cpa firm advisory"],
        "event_topics": ["cpa society conference", "transaction advisory", "m&a for cpas", "exit planning", "acg", "xpx",
                         "business valuation conference"],
        "hiring_roles": ["quality of earnings", "transaction advisory", "financial due diligence", "due diligence senior",
                         "deal advisory", "qoe manager"],
        "exclude": TG_EXCLUDE, "min_employees": 30, "max_employees": 0,
        "event_names": ["AICPA ENGAGE", "AICPA Forensic and Valuation Services Conference", "AICPA Advanced Accounting and Auditing",
                        "ACG DealMAX", "ACG InterGrowth", "XPX Exit Planning Exchange", "Exit Planning Institute Summit",
                        "AM&AA Summer Conference", "AM&AA Winter Conference", "M&A Source Conference", "NACVA Annual Conference",
                        "CalCPA conference", "NYSSCPA conference", "TXCPA conference", "FICPA conference", "Illinois CPA Society conference",
                        "PICPA conference", "MACPA conference", "NCACPA conference", "GSCPA conference", "OSCPA conference",
                        "VSCPA conference", "MNCPA conference", "Michigan Association of CPAs conference", "Ohio Society of CPAs conference",
                        "Colorado Society of CPAs conference", "Washington Society of CPAs conference", "Massachusetts Society of CPAs conference",
                        "New Jersey Society of CPAs conference", "Indiana CPA Society conference", "Missouri Society of CPAs conference",
                        "CPA Canada conference", "CPA Ontario conference", "Accounting Today conference", "Transaction Advisory Summit",
                        "Leading Edge Alliance conference", "BDO Alliance conference", "PrimeGlobal conference", "Allinial Global conference",
                        "NAGGL Annual Conference", "Coleman SBA conference", "Axial webinar", "Divestopedia webinar"],
        "lookalike_seeds": ["SC&H Group (schgroup.com)", "Miller Cooper (millercooper.com)",
                            "Baker Newman Noyes (bnncpa.com)", "GHJ (ghjadvisors.com)"],
    },
    "valuation": {
        "label": "Valuation firms",
        "event_names": ["NACVA Annual Conference", "NACVA Business Valuation and Financial Litigation Super Conference",
                        "American Society of Appraisers Business Valuation Conference", "ASA International Appraisers Conference",
                        "AICPA Forensic and Valuation Services Conference", "CBV Institute Business Valuation Conference",
                        "BVR webinar business valuation", "Business Valuation Resources conference", "NAGGL Annual Conference",
                        "NAGGL Fall Conference", "Coleman SBA conference", "SBA lending conference speakers", "NAGGL regional SBA conference",
                        "Exit Planning Institute Summit", "XPX Exit Planning Exchange", "ESOP Association Annual Conference",
                        "NCEO Employee Ownership Conference", "M&A Source Conference", "IBBA Conference", "AM&AA Summer Conference",
                        "ACG DealMAX", "ValuSource conference", "BVR Divorce valuation conference", "Women in Valuation conference"],
        "summary": ("Independent business valuation firms in the US and Canada with 10 or more staff, no upper size limit, like Sun Business Valuations "
                    "(New Jersey, about 120 QoEs a year), that value operating businesses for business sales and acquisitions, "
                    "SBA lending, shareholder buyouts, buy sell agreements, ESOPs and exit planning. Their clients and lenders ask "
                    "them for quality of earnings, and many have no QoE team, so TradeGauge lets them say yes under their own name. "
                    "Target the founder, CEO, president, managing director, managing partner, principal or head of valuation. "
                    "Not real estate, equipment or personal property appraisers."),
        "countries": ["us", "ca"],
        "industries": ["business valuation", "valuation services", "valuation firm", "business appraisal", "sba valuation",
                       "esop valuation", "valuation advisory", "exit planning", "certified valuation analyst"],
        "titles": ["founder", "owner", "ceo", "president", "managing director", "managing partner", "principal", "partner",
                   "head of valuation", "director of valuation", "valuation partner", "senior managing director"],
        "podcast_topics": ["business valuation", "sba business valuation", "what is my business worth", "esop valuation",
                           "exit planning valuation", "quality of earnings", "valuing a small business"],
        "event_topics": ["nacva", "american society of appraisers business valuation", "aicpa forensic and valuation",
                         "naggl sba lending", "exit planning institute", "business valuation conference"],
        "hiring_roles": ["business valuation analyst", "valuation manager", "valuation associate", "quality of earnings",
                         "financial due diligence"],
        "exclude": TG_EXCLUDE + ["real estate appraisal", "real estate appraiser", "residential appraisal",
                                 "equipment appraisal", "personal property appraisal"],
        "min_employees": 10, "max_employees": 0,
        "lookalike_seeds": ["Sun Business Valuations (sunbusinessvaluations.com)"],
    },
}

TG_SUMMARY = ("CPA, accounting and valuation firms in the US and Canada that can issue a quality of earnings report under their own "
              "name, 30 or more staff with no upper limit: CPA firms and independent business valuation firms like Sun Business Valuations. "
              "Pick CPA firms or Valuation firms before a run.")

# what a run learns for one ICP, kept with that ICP so CPA and valuation runs never share it
PRESET_STATE = ("source_map", "found_companies", "company_queries_used")


def tradegauge_presets_v1():
    """TradeGauge: two hard coded ICPs, CPA firms and valuation firms, picked with a button before each run."""
    data = load()
    if data.get("tradegauge_presets_v5") == 1:
        return
    for c in data["clients"].values():
        if c["name"].strip().lower() == "tradegauge":
            icp = c["icp"]
            old = icp.get("presets") or {}
            icp["presets"] = {k: {**copy.deepcopy(v), **{x: old[k][x] for x in PRESET_STATE if x in old.get(k, {})}}
                              for k, v in TG_PRESETS.items()}
            icp["summary"] = TG_SUMMARY
            icp["countries"] = ["us", "ca"]
            icp["min_employees"] = 30
            icp["max_employees"] = 0
            icp["exclude"] = list(dict.fromkeys([x for x in (icp.get("exclude") or []) if x not in TG_REOPENED] + TG_EXCLUDE))
    data["tradegauge_presets_v5"] = 1
    save()


def tradegauge_people_v1():
    """Put the TradeGauge people dg is already talking to on the contacted list, once. Runs after start up, since
    the contacted list code sits further down this file."""
    data = load()
    if data.get("tradegauge_people_v1") == 1:
        return
    for c in data["clients"].values():
        if c["name"].strip().lower() == "tradegauge":
            add_contacted(c["id"], TG_PEOPLE, "dg: already talking to")
    data = load()
    data["tradegauge_people_v1"] = 1
    save()


SEEDS = [
    {"name": "Navvai", "icp": {
        "summary": "Established US B2B firms selling $50k+ deals to a small group of senior buyers, with a leader willing to be the face.",
        "countries": ["us"],
        "industries": ["software", "saas", "cybersecurity", "security", "technology", "it services", "automation", "data",
                       "telecom", "engineering", "healthcare", "fintech", "financial services", "manufacturing", "logistics"],
        "titles": ["ceo", "founder", "co founder", "president", "cro", "chief revenue officer", "cmo",
                   "chief marketing officer", "coo", "managing director", "chief executive officer"],
        "podcast_topics": ["b2b sales leadership", "b2b growth", "saas founder", "enterprise technology leadership",
                           "cybersecurity leadership", "revenue leadership", "manufacturing leadership",
                           "logistics technology", "healthtech leadership", "fintech founders"],
        "hiring_roles": ["head of marketing", "demand generation", "head of partnerships", "partnerships manager",
                         "content marketing manager", "podcast producer", "field marketing", "head of growth",
                         "brand manager", "business development director", "head of content", "content director",
                         "content strategist", "content lead", "social media manager", "video producer",
                         "communications manager", "thought leadership", "editorial director"],
        "exclude": ["agency", "staffing", "recruitment", "m&a advisor", "mergers and acquisitions", "business broker"],
        "host_names": ["Darnel Green", "Joshua Miller", "Damarie Campbell"],
    }},
    {"name": "TradeGauge", "icp": {
        "summary": "Lenders, CPA firms, M&A firms, private equity and independent sponsors in the lower middle market. Firms with 30+ staff.",
        "countries": ["us", "ca", "gb"],
        "industries": ["accounting", "cpa", "m&a", "mergers", "private equity", "sba", "lending", "bank",
                       "transaction advisory", "business brokerage", "independent sponsor"],
        "titles": ["managing director", "partner", "managing partner", "ceo", "founder", "president", "principal",
                   "director", "practice leader", "svp", "head of"],
        "podcast_topics": ["quality of earnings", "m&a lower middle market", "sba lending", "business brokers",
                           "private equity lower middle market", "transaction advisory", "exit planning",
                           "independent sponsor", "search fund"],
        "hiring_roles": ["quality of earnings", "transaction advisory", "due diligence manager", "financial due diligence",
                         "qoe senior", "deal advisory"],
        "exclude": ["law firm", "attorney", "solicitor"],
        "min_employees": 30,
        "host_names": ["Darnel Green", "Jeff Cree"],
    }},
    {"name": "Protected Harbor", "icp": {
        "summary": "US healthcare, SaaS and logistics companies (about 25 to 500 staff) with a business critical application. Tech leaders only, no CEOs. Show: The Infrastructure Edge.",
        "countries": ["us"],
        "industries": ["healthcare", "health system", "hospital", "healthtech", "medical", "clinical", "telehealth", "saas",
                       "software", "logistics", "supply chain", "cloud"],
        "titles": ["cto", "cio", "ciso", "chief technology officer", "chief information officer",
                   "chief information security officer", "vp engineering", "vp of engineering", "head of engineering",
                   "head of devops", "director of it", "it director", "head of it", "head of infrastructure",
                   "director of infrastructure", "founder", "co founder"],
        "podcast_topics": ["healthcare it leadership", "healthcare cio", "saas cto", "devops leadership",
                           "healthcare cybersecurity", "it infrastructure leadership", "business continuity",
                           "cloud infrastructure", "logistics technology", "healthtech cto"],
        "hiring_roles": ["devops engineer", "site reliability engineer", "it manager", "systems administrator",
                         "cloud engineer", "infrastructure engineer", "it director", "network engineer",
                         "head of it", "security engineer"],
        "exclude": ["managed service provider", "msp", "staffing", "recruitment", "agency"],
        "min_employees": 25, "max_employees": 500,
    }},
    {"name": "SitePro", "icp": {
        "summary": "Channel partners: hardware and sensor businesses strong in their niche but weak on SCADA, who would bundle or refer SitePro's platform. Oil and gas, water, utilities, agriculture.",
        "countries": ["us", "ca"],
        "industries": ["industrial iot", "iot", "sensor", "sensors", "instrumentation", "scada", "telemetry", "oil and gas",
                       "water", "wastewater", "utilities", "flow", "automation", "agriculture", "smart city", "energy"],
        "titles": ["ceo", "founder", "co founder", "president", "owner", "vp sales", "vp of sales",
                   "vp business development", "head of partnerships", "director of partnerships", "cto",
                   "vp engineering", "general manager"],
        "podcast_topics": ["industrial iot", "scada", "oil and gas technology", "water utility technology",
                           "industrial automation", "iot sensors", "smart water", "ag tech", "digital oilfield",
                           "critical infrastructure cybersecurity"],
        "hiring_roles": ["scada engineer", "controls engineer", "automation engineer", "iot software engineer",
                         "telemetry engineer", "channel partner manager", "partnerships manager"],
        "exclude": ["staffing", "recruitment", "agency"],
        "min_employees": 10, "max_employees": 1000,
        "host_names": ["Dustin Brown"],
    }},
    {"name": "Skyrelis", "icp": {
        "summary": "North American companies running AI agents in production: AI native B2B SaaS (20 to 200 staff, CTO and CPO first) and mid size enterprise (200 to 2,000 staff, platform and security leads, CISO, CIO, CTO). Show: The Agent Control Room.",
        "countries": ["us", "ca"],
        "industries": ["ai", "artificial intelligence", "agents", "agentic", "llm", "saas", "software", "platform",
                       "enterprise", "fintech", "healthcare", "insurance"],
        "titles": ["cto", "cpo", "ciso", "cio", "chief technology officer", "chief product officer",
                   "chief information security officer", "chief information officer", "vp engineering",
                   "vp of engineering", "head of platform", "head of ai", "vp of ai", "head of security",
                   "director of platform engineering", "founder", "co founder"],
        "podcast_topics": ["ai agents", "agentic ai", "ai security", "llm in production", "ai in the enterprise",
                           "cto ai strategy", "platform engineering", "ai native startups", "mlops", "ciso ai"],
        "hiring_roles": ["ai engineer", "ai platform engineer", "machine learning engineer", "llm engineer",
                         "agent engineer", "head of ai", "ai security engineer", "applied ai engineer"],
        "exclude": ["staffing", "recruitment", "agency"],
        "min_employees": 20, "max_employees": 2000,
        "host_names": ["Jaz Lin"],
    }},
]


def loosen_existing():
    """Once: move saved clients onto the loose settings, so the score does the filtering, not the settings."""
    data = load()
    if data.get("loose_v") == 1:
        return
    for c in data["clients"].values():
        i = c["icp"]
        if int(i.get("min_shows") or 1) > 1:
            i["min_shows"] = 1
        i["lookback_days"] = max(int(i.get("lookback_days") or 0), 365)
        i["max_shows"] = max(int(i.get("max_shows") or 0), 300)
    data["loose_v"] = 1
    save()


def add_invite_defaults():
    data = load()
    if data.get("invite_v") == 1:
        return
    for c in data["clients"].values():
        for k, v in BLANK_ICP.items():
            if k.startswith("invite_") or k == "custom_emails":
                c["icp"].setdefault(k, v)
        for k, v in INVITE_DEFAULTS.get(c["name"].strip().lower(), {}).items():
            if not c["icp"].get(k):
                c["icp"][k] = v
    data["invite_v"] = 1
    save()


def add_templates():
    data = load()
    if data.get("template_v") == 1:
        return
    for c in data["clients"].values():
        c["icp"].setdefault("invite_subject", "A podcast invite + {topic}")
        if not c["icp"].get("invite_template"):
            c["icp"]["invite_template"] = DEFAULT_TEMPLATE
    data["template_v"] = 1
    save()


def add_hiring_templates():
    data = load()
    if data.get("hiring_template_v") == 1:
        return
    for c in data["clients"].values():
        c["icp"].setdefault("invite_subject_hiring", "A podcast invite + {topic}")
        if not c["icp"].get("invite_template_hiring"):
            c["icp"]["invite_template_hiring"] = DEFAULT_HIRING_TEMPLATE
    data["hiring_template_v"] = 1
    save()


def update_hiring_template():
    """Clients still on the first hiring email get the full house version; edited ones are left alone."""
    data = load()
    if data.get("hiring_template_v2") == 1:
        return
    for c in data["clients"].values():
        if c["icp"].get("invite_template_hiring", "").strip() in ("", OLD_HIRING_TEMPLATE.strip()):
            c["icp"]["invite_template_hiring"] = DEFAULT_HIRING_TEMPLATE
    data["hiring_template_v2"] = 1
    save()


def set_house_templates():
    """The two house emails, signed by Josh Miller for Navvai. Other clients get them only if still on an old default."""
    data = load()
    if data.get("template_v3") == 1:
        return
    old_pod = {OLD_POD_TEMPLATE.strip(), ""}
    old_hire = {OLD_HIRING_TEMPLATE.strip(), OLD_HIRING_TEMPLATE_2.strip(), ""}
    for c in data["clients"].values():
        icp = c["icp"]
        if c["name"].strip().lower() == "navvai":
            icp.update(invite_template=DEFAULT_TEMPLATE, invite_template_hiring=DEFAULT_HIRING_TEMPLATE, invite_sender="Josh Miller",
                       invite_subject="A podcast invite + {topic}", invite_subject_hiring="A podcast invite + {topic}")
            continue
        if icp.get("invite_template", "").strip() in old_pod:
            icp["invite_template"] = DEFAULT_TEMPLATE
        if icp.get("invite_template_hiring", "").strip() in old_hire:
            icp["invite_template_hiring"] = DEFAULT_HIRING_TEMPLATE
    data["template_v3"] = 1
    save()


NAVVAI_SEND_TO_ME = "58246acf-da42-4c32-a7cc-706df3df94c2"


def set_send_to_me():
    data = load()
    if data.get("send_to_me_v1") == 1:
        return
    for c in data["clients"].values():
        if c["name"].strip().lower() == "navvai" and not c.setdefault("instantly", {}).get("test_campaign"):
            c["instantly"]["test_campaign"] = NAVVAI_SEND_TO_ME
    data["send_to_me_v1"] = 1
    save()


NAVVAI_LEAD_TEST = "ce964527-65f9-41ea-b37a-e943286f5407"


SITEPRO_ICP_V2 = {
 "summary": "SitePro channel partners: US companies excellent at one piece of the industrial stack (sensors, I/O, controllers, RTUs, telemetry radios, edge hardware, pumps and panels), regional automation distributors and reps, SCADA and controls integrators, and software or AI companies next to SCADA data, that do not sell their own SCADA or cloud platform. Water, wastewater and oil and gas first, then agriculture and industrial. Extra weight on TX, NM, OK, CO, KS, AZ, LA, Mountain West and Plains. Not national giants like Siemens, Rockwell, Schneider, Emerson, Graybar, WESCO, AECOM or Jacobs.",
 "countries": [
  "us"
 ],
 "industries": [
  "scada",
  "telemetry",
  "remote monitoring",
  "instrumentation",
  "industrial automation",
  "automation",
  "controls",
  "plc",
  "rtu",
  "remote i/o",
  "modbus",
  "mqtt",
  "opc ua",
  "iiot",
  "industrial iot",
  "sensors",
  "sensor",
  "flow measurement",
  "level measurement",
  "pumps",
  "lift station",
  "control panels",
  "water",
  "wastewater",
  "water utility",
  "rural water",
  "oil and gas",
  "oilfield",
  "midstream",
  "produced water",
  "pipeline",
  "irrigation",
  "agriculture",
  "edge computing",
  "industrial networking",
  "industrial radios",
  "cellular",
  "ignition",
  "vtscada",
  "node-red",
  "system integrator",
  "systems integrator",
  "distributor",
  "manufacturer's representative",
  "utilities"
 ],
 "titles": [
  "founder",
  "co founder",
  "owner",
  "ceo",
  "president",
  "general manager",
  "principal",
  "vp sales",
  "vp of sales",
  "director of sales",
  "vp business development",
  "director of business development",
  "channel",
  "partner program manager",
  "vp product",
  "director of product",
  "product manager",
  "vp engineering",
  "director of engineering",
  "cto",
  "chief technology officer",
  "managing partner"
 ],
 "podcast_topics": [
  "scada",
  "industrial automation",
  "water utility operations",
  "wastewater technology",
  "water industry",
  "oil and gas automation",
  "digital oilfield",
  "industrial iot",
  "iiot edge computing",
  "system integrators",
  "controls engineering",
  "remote monitoring telemetry",
  "rural water",
  "produced water",
  "ag tech irrigation"
 ],
 "event_topics": [
  "water and wastewater technology (AWWA ACE, WEFTEC, state rural water associations)",
  "oil and gas automation and SCADA",
  "industrial automation and IIoT (ISA, Automate, Inductive Automation ICC)",
  "SCADA and controls system integrators",
  "utility technology and remote monitoring",
  "produced water and midstream operations"
 ],
 "hiring_roles": [
  "scada engineer",
  "controls engineer",
  "automation engineer",
  "scada technician",
  "instrumentation technician",
  "automation sales",
  "inside sales automation",
  "channel sales manager",
  "partner manager",
  "business development industrial"
 ],
 "exclude": [
  "staffing",
  "recruitment",
  "siemens",
  "rockwell automation",
  "schneider electric",
  "emerson",
  "honeywell",
  "graybar",
  "wesco",
  "aecom",
  "jacobs engineering",
  "ge vernova",
  "aveva"
 ],
 "min_employees": 5,
 "max_employees": 2000,
 "target_companies": [
  "Acromag (acromag.com)",
  "Dataforth Corporation (dataforth.com)",
  "FreeWave Technologies (freewave.com)",
  "XetaWave (xetawave.com)",
  "Impact Automation (Process Control Solutions / Kiser Controls / Durkin / FS&C) (impact-automation.com)",
  "Industrial Networking Solutions (INS) (industrialnetworking.com)",
  "Instrumentation and Controls (IAC) (instandcontrols.com)",
  "RUST Automation & Controls (rustco.com)",
  "Slater Controls (slatercontrols.com)",
  "Vector Controls and Automation Group (vectorcag.com)",
  "Antaira Technologies (antaira.com)",
  "Moore Industries-International (miinet.com)",
  "ProSoft Technology (prosoft-technology.com)",
  "Butler & Land Inc. (butlerandland.com)",
  "A.W. Schultz Inc. (awschultz.com)",
  "Kessler-Ellis Products (KEP) (kep.com)",
  "APG (Automation Products Group, Inc.) (apgsensors.com)",
  "Connection Technology Center (CTC) (ctconline.com)",
  "NOSHOK (noshok.com)",
  "WINSYSTEMS (winsystems.com)",
  "A-Tech Inc. (atech-inc.com)",
  "Heartland Controls (heartland-controls.com)",
  "Petro-Chem Equipment Company (PCE) (pcebr.com)",
  "The Eads Company",
  "Electric Supply Source (ESS) (electricsupplysource.com)",
  "AMESA (formerly Composabl) (amesa.com)",
  "Electro-Chemical Devices (ECD) (ecdi.com)",
  "Fox Thermal (foxthermal.com)",
  "Hoffer Flow Controls (hofferflow.com)",
  "L&J Technologies (ljtechnologies.com)",
  "LabJack Corporation (labjack.com)",
  "Levelese (levelese.com)",
  "Maple Systems (maplesystems.com)",
  "Sage Metering (sagemetering.com)",
  "SignalFire Wireless Telemetry (signal-fire.com)",
  "Smith & Loveless (smithandloveless.com)",
  "Edge Controls LLC (edgecontrols.com)",
  "Process Control Dynamics (PCD) (pcdsales.com)",
  "Aces Automation (acesautomation.com)",
  "BLOC Design-Build (KSA Engineers) (blocdesign.com)",
  "DeCesaro Integration Services (DIS) (disscada.com)",
  "Matador Instrument and Electrical (matadoriande.com)",
  "SKM Engineering (skmeng.com)",
  "Supertech Automation (supertechautomation.com)",
  "Techneaux Technology Services (techneaux.com)",
  "MPulse Software (mpulsesoftware.com)",
  "Banner Engineering (bannerengineering.com)",
  "Barksdale Control Products (barksdale.com)",
  "Beacon EmbeddedWorks (Logic PD) (beaconembedded.com)",
  "Critical Link (criticallink.com)",
  "DeZURIK (dezurik.com)",
  "Digi International (digi.com)",
  "OleumTech Corporation (oleumtech.com)",
  "Premio Inc. (premioinc.com)",
  "Pyxis Lab (pyxis-lab.com)",
  "Rajant Corporation (rajant.com)",
  "Red Lion Controls (redlion.net)",
  "Barr-Thorp Electric Co.",
  "CPI Automation & Control Solutions (cpidenver.com)",
  "Galco Industrial Electronics (galco.com)",
  "Goble Sampson Associates (goblesampson.com)",
  "HB Systems Inc. (hbsystemsinc.com)",
  "KGM (Kimball Gas Measurement) (kgmgas.com)",
  "Automation & Electronics (autoelect.com)",
  "Control Networks Plus (controlnetworksplus.com)",
  "Global Process Automation LLC (global-business.net)",
  "Industrial Control Systems (ICS Joplin) (indconsys.com)",
  "Integrity Control Services (ICS) (ics-tx.com)",
  "Kasa Companies / Konnection (konnection.com)",
  "NexGrade Engineering (nexgrade.com)",
  "PLC Construction Inc (plcconstruction.com)",
  "Prime Controls, LP (prime-controls.com)",
  "Revere Control Systems (reverecontrol.com)",
  "Southern Integrated Solutions & Consulting (SISC) (southernisc.com)",
  "Tamaki Control (tamakicontrol.com)",
  "Texas Automation Systems (TAS) (txautosys.com)",
  "Augmentir (augmentir.ai)",
  "Flow Software (flow-software.com)",
  "Black Label Services (blsoil.com)",
  "Samuel Engineering (samuelengineering.com)",
  "Sync Automation (syncautomation.com)",
  "TMT Solutions (tmtsolutionproviders.com)",
  "Baird, Gilroy & Dixon LLC (BGD) (bgdeng.com)",
  "Brown Engineers (brownengineers.net)",
  "Control Systems Engineering (controlsystemseng.com)",
  "HOA Solutions (hoa-solutionsinc.com)",
  "Huffman Engineering (huffmaneng.com)",
  "LongArm Engineering LLC (longarmeng.com)",
  "MWControls LLC (mwcontrolsllc.com)",
  "Diamond Maps (Benjamin A. Hill, Inc.) (diamondmaps.com)",
  "Engage Mobilize (engagemobilize.com)",
  "FieldEquip (fieldequip.com)",
  "Waterly (waterly.com)",
  "AllMax Software (allmaxsoftware.com)",
  "Aquasight (aquasight.io)",
  "ASTERRA (asterra.io)",
  "Corso Systems (corsosystems.com)",
  "eWorkOrders (eworkorders.com)",
  "Kyvis Labs (kyvislabs.com)"
 ]
}


def sitepro_icp_v2():
    """SitePro's channel partner ICP and Top 100 target companies, from their brief of 16 Oct 2026.
    Keeps their host names and anything set for invites; replaces the finding and scoring settings."""
    data = load()
    if data.get("sitepro_icp_v2") == 1:
        return
    for c in data["clients"].values():
        if c["name"].strip().lower() == "sitepro":
            c["icp"].update(SITEPRO_ICP_V2)
    data["sitepro_icp_v2"] = 1
    save()


PH_ICP_V2 = {
    "summary": "Protected Harbor's three lanes, from their ICP brief of June 2026. SaaS: growing software companies with a business critical application, about 25 to 500 staff. Healthcare: healthcare SaaS, medical practices, urgent care groups, radiology and healthcare services, about 50 to 1,000 staff. Logistics: logistics providers, warehouse operators, fulfilment, freight brokerage and supply chain, about 50 to 1,500 staff. Tech leaders who own uptime, security and infrastructure, no CEOs. Pain: downtime, ransomware, rising cloud costs, thin DevOps or IT cover. Not MSPs or hosting providers, who compete with Protected Harbor. Show: The Infrastructure Edge.",
    "countries": ["us"],
    "industries": [
        "saas", "software", "b2b software", "cloud", "platform", "devops",
        "healthcare", "healthtech", "health tech", "healthcare it", "medical", "medical practice", "urgent care",
        "radiology", "imaging", "telehealth", "ehr", "revenue cycle", "medical billing", "healthcare services",
        "physician group", "dental", "behavioral health", "clinic",
        "logistics", "warehouse", "warehousing", "fulfillment", "fulfilment", "3pl", "freight", "freight brokerage",
        "trucking", "supply chain", "distribution", "transportation"],
    "titles": [
        "cto", "chief technology officer", "cio", "chief information officer", "ciso",
        "chief information security officer", "vp engineering", "vp of engineering", "head of engineering",
        "director of devops", "head of devops", "devops manager", "director of engineering", "it director",
        "director of it", "head of it", "vp of it", "vp it", "infrastructure director", "director of infrastructure",
        "head of infrastructure", "founder", "co founder"],
    "podcast_topics": [
        "saas cto", "devops leadership", "site reliability engineering", "cloud cost optimization",
        "healthcare it leadership", "healthcare cio", "healthcare cybersecurity", "hipaa compliance",
        "ransomware healthcare", "telehealth technology", "radiology it", "logistics technology",
        "supply chain technology", "warehouse technology", "business continuity disaster recovery", "zero trust security"],
    "event_topics": [
        "healthcare IT and CIO events (HIMSS, CHIME, state HIMSS chapters, MGMA)",
        "healthcare cybersecurity and HIPAA compliance",
        "SaaS engineering, DevOps and cloud infrastructure (DevOpsDays, SREcon, KubeCon, AWS Summits)",
        "cloud cost and FinOps",
        "logistics and supply chain technology (Manifest, MODEX, ProMat, CSCMP)",
        "disaster recovery, business continuity and zero trust security"],
    "hiring_roles": [
        "devops engineer", "site reliability engineer", "cloud engineer", "infrastructure engineer",
        "systems administrator", "network engineer", "it manager", "it director", "head of it",
        "security engineer", "information security manager", "hipaa compliance", "database administrator"],
    "exclude": [
        "managed service provider", "msp", "managed it services", "it support services", "hosting provider",
        "data center provider", "colocation", "staffing", "recruitment", "agency",
        "amazon web services", "microsoft", "google cloud", "oracle"],
    "min_employees": 25, "max_employees": 1500,
}


def ph_icp_v2():
    """Protected Harbor's SaaS, healthcare and logistics ICP, from their brief of June 2026.
    Keeps their host names and anything set for invites; replaces the finding and scoring settings."""
    data = load()
    if data.get("ph_icp_v2") == 1:
        return
    for c in data["clients"].values():
        if c["name"].strip().lower() == "protected harbor":
            c["icp"].update(copy.deepcopy(PH_ICP_V2))
    data["ph_icp_v2"] = 1
    save()


SKYRELIS_ICP_V2 = {
    "summary": "Skyrelis (Jaz Lin) buyers, from her ICP briefs and the 2 Dec 2026 call: companies of 20 to 300 staff (best 20 to 50) that "
               "sell AI agents, or a platform to build them, to enterprise or regulated customers who each want their own rules. "
               "Three types: (A) AI and data consultancies, integrators and agencies turning client work into a product; "
               "(B) US vendors whose agents act for enterprise customers in healthcare, insurance, finance, customer service and procurement; "
               "(C) companies from Canada, the UK and Europe, India, South America and Asia entering the US market. "
               "Product in market with paying or pilot customers, seed to Series B. Agents that take actions, not chat only. "
               "Invite the CEO, CTO, VP Engineering or head of product, not CISOs or AI and ML titles. "
               "Not a fit: pure service firms with no product, chatbot or copilot only, very large firms with platform teams, "
               "anyone selling agent governance or security, and agent frameworks (partners, not buyers). Show: The Agent Control Room.",
    "countries": ["us", "ca", "gb", "in", "sg"],
    "industries": ["ai agents", "ai agent", "agentic", "agentic ai", "autonomous agents", "llm", "generative ai", "genai",
                   "conversational ai", "ai platform", "agent platform", "ai assistant", "ai automation", "ai native",
                   "artificial intelligence", "machine learning", "saas", "enterprise software", "b2b software", "platform",
                   "ai consultancy", "ai consulting", "data consultancy", "system integrator", "ai agency",
                   "healthcare", "insurance", "insurtech", "financial services", "fintech", "customer service",
                   "customer experience", "contact center", "procurement", "regtech", "legal tech"],
    "titles": ["ceo", "chief executive officer", "founder", "co founder", "president", "cto", "chief technology officer",
               "vp engineering", "vp of engineering", "head of engineering", "svp engineering", "director of engineering",
               "cpo", "chief product officer", "vp product", "vp of product", "head of product", "managing director",
               "general manager"],
    "podcast_topics": ["ai agents in production", "agentic ai enterprise", "enterprise ai adoption", "ai product leadership",
                       "saas cto", "ai startup founder", "llm applications", "conversational ai", "ai in healthcare",
                       "insurtech ai", "fintech ai", "customer service ai", "ai consultancy", "ai trust and transparency",
                       "scaling saas into the us market"],
    "event_topics": ["AI agents and agentic AI conferences (AI Engineer World's Fair, agentic AI summits)",
                     "enterprise AI and LLMs in production",
                     "SaaS founder, CTO and product leader events (SaaStr, product and engineering leadership summits)",
                     "AI in healthcare, insurance and financial services",
                     "international tech companies entering the US market (trade missions, US expansion programmes)",
                     "AI consultancies and system integrators building AI products"],
    "hiring_roles": ["forward deployed engineer", "solutions engineer", "ai engineer", "applied ai engineer",
                     "platform engineer", "enterprise account executive", "head of us sales", "us country manager",
                     "vp engineering", "head of product", "security compliance manager", "soc 2",
                     "customer success engineer", "implementation engineer"],
    "exclude": ["staffing", "recruitment", "superblocks", "vectara", "zbrain", "crewai", "composio", "llamaindex",
                "voiceflow", "botpress", "ai governance platform", "agent security platform", "ai security platform",
                "guardrails platform", "microsoft", "google", "amazon", "salesforce", "ibm", "oracle", "accenture",
                "deloitte"],
    "min_employees": 20, "max_employees": 300,
}



def fix_exclude_v1():
    """One time (dg, 30 Dec 2026): leads held at 2 out of 10 only because their website named a big company on the
    exclude list (an integration with Salesforce, Microsoft or Google) get their real score back. The score is the
    sum of its parts, still held down by the ICP read where that applied. Leads where the word is in the company
    name, domain or title stay ruled out."""
    data = load()
    if data.get("fix_exclude_v1"):
        return
    fixed, by = 0, {}
    for cid, leads in data["leads"].items():
        c = data["clients"].get(cid) or {}
        icp = c.get("icp") or {}
        name = c.get("name", cid)
        for l in leads.values():
            rs = copy.deepcopy(l.get("score_reasons") or [])
            changed = False
            # country: a US state on the lead beats a guess from the website text
            for r in rs:
                if r.get("label") == "Country" and "outside your countries" in str(r.get("note", "")):
                    hq = (l.get("hq") or "").strip().lower()
                    last = hq.split(",")[-1].strip()
                    cc = "us" if (last in enrich.US_STATES or hq in enrich.US_STATES) else \
                         "ca" if (last in enrich.CA_PROVINCES or hq in enrich.CA_PROVINCES) else ""
                    if cc and cc in (icp.get("countries") or []):
                        r["points"] = r.get("max") or r.get("points")
                        r["note"] = f"Based in {cc.upper()}"
                        changed = True
            # seniority: titles that now match (spelled out forms, and any senior title for partner led clients)
            for r in rs:
                if r.get("label") == "Seniority" and "is not one of your titles" in str(r.get("note", "")) \
                        and enrich.title_ok(l.get("title", ""), icp):
                    r["points"] = r.get("max") or r.get("points")
                    r["note"] = f"{l.get('title', '')}, a title you want"
                    changed = True
            ro = [r for r in rs if r.get("label") == "Ruled out" and str(r.get("note", "")).startswith("Mentions ")]
            if ro:
                hits = [w.strip() for w in ro[0]["note"][len("Mentions "):].split(",") if w.strip()]
                who = enrich.norm(" ".join([l.get("company", ""), l.get("domain", ""), l.get("title", ""),
                                            l.get("what_they_do") or "", l.get("industry") or ""]))
                if any((" " + enrich.norm(w) + " ") in (" " + who + " ") for w in hits):
                    continue
                rs = [r for r in rs if r is not ro[0]]
                changed = True
            if not changed:
                continue
            if any(r.get("label") not in ("Held down by the ICP match",) and not r.get("max") for r in rs):
                continue  # other caps apply (buyer, competitor, target list); leave these for a full rescore
            total = round(sum(float(r.get("points") or 0) for r in rs if r.get("max")), 1)
            rs = [r for r in rs if r.get("label") != "Held down by the ICP match"]
            fit = None
            for r in rs:
                m = re.search(r"\(AI: ([\d.]+)/10\)", str(r.get("note", "")))
                if m and r.get("label") in ("Matches the ICP", "Fits as a partner"):
                    fit = float(m.group(1))
            if fit is not None and total > fit + 1.5:
                total = round(fit + 1.5, 1)
                rs.append({"label": "Held down by the ICP match", "points": 0, "max": 0,
                           "note": f"The ICP read is {fit:g}/10, so the score cannot go above {total:g}"})
            total = min(10.0, total)
            l["score_reasons"] = rs
            l["score"] = total
            l["band"] = ("Excellent fit" if total >= 9 else "Strong fit" if total >= 8 else "Good fit" if total >= 7
                         else "Possible fit" if total >= 6 else "Below 6")
            fixed += 1
            by[name] = by.get(name, 0) + 1
    data["fix_exclude_v1"] = 1
    data["fix_exclude_v1_report"] = ", ".join(f"{k}: {v}" for k, v in sorted(by.items())) or "none"
    save()
    print(f"FIX EXCLUDE: {fixed} leads rescored", flush=True)

def sitepro_skip_public():
    """SitePro looks for channel partners: utilities, cities and other public bodies are its customers, so they are not scored."""
    data = load()
    if data.get("sitepro_public_v1") == 1:
        return
    for c in data["clients"].values():
        if c["name"].strip().lower() == "sitepro":
            c["icp"]["skip_public_sector"] = True
    data["sitepro_public_v1"] = 1
    save()


SITEPRO_V3 = {
    "summary": "Companies that fit SitePro and could work with them, found through podcasts, events and posts. They do not need to "
               "partner with SitePro already: that is what the conversation with Dustin is for. FIRST PRIORITY, potential partners: "
               "US companies excellent at one piece of the industrial stack (sensors, I/O, controllers, RTUs, telemetry radios, edge "
               "hardware, pumps and panels), regional automation distributors and reps, SCADA and controls integrators, engineering "
               "firms with a SCADA practice, and software or AI companies next to SCADA data, that do not sell their own SCADA or "
               "cloud platform. That software includes tools operators use alongside SCADA: maintenance and work orders, field "
               "operations, connected worker, GIS and asset management, and oil and gas ticketing and dispatch. Hardware, software, "
               "integrators, distributors and resellers all count (Dustin, 23 Oct 2026), so keep it broad. SECOND, potential buyers: water and wastewater utilities, rural water systems, irrigation districts, "
               "and oil and gas producers and midstream operators that run remote sites. Water, wastewater and oil and gas first, "
               "then agriculture and industrial. Extra weight on TX, NM, OK, CO, KS, AZ, LA, Mountain West and Plains. Not "
               "competitors: anyone selling their own SCADA or remote monitoring platform, and national giants like Siemens, "
               "Rockwell, Schneider, Emerson, Honeywell, GE Vernova and AVEVA.",
    "min_score": 6, "skip_public_sector": False, "segments": True,
}
SITEPRO_V5_SUMMARY = (
    "Channel partners for SitePro, found through podcasts, events and posts. They do not need to partner with SitePro "
    "already: that is what the conversation with Dustin is for. Partners only, not buyers. Keep it broad: hardware, "
    "software, integrators, distributors and resellers all count (Dustin, 23 Oct 2026). US companies excellent at one "
    "piece of the industrial stack (sensors, instruments, valves, I/O, controllers, RTUs, telemetry radios, edge hardware, "
    "pumps and panels), regional automation distributors and reps, SCADA and controls integrators, engineering firms with "
    "a SCADA practice, and software or AI companies next to SCADA data or used alongside it (maintenance and work orders, "
    "field operations, connected worker, GIS and asset management, oil and gas ticketing and dispatch). Companies like the "
    "ones on Dustin's Top 100 list are the model. Their markets: water and wastewater, oil and gas, then agriculture and "
    "industrial. Extra weight on TX, NM, OK, CO, KS, AZ, LA, Mountain West and Plains. Left out: utilities and operators "
    "(buyers, not partners), anyone selling their own SCADA or remote monitoring platform, and national giants like "
    "Siemens, Rockwell, Schneider, Emerson, Honeywell, GE Vernova and AVEVA.")
SITEPRO_BUYER_ONLY_TITLES = {"scada manager", "director of utilities", "utilities director", "public works director",
                             "superintendent", "plant manager", "production manager", "water director"}
SITEPRO_BUYER_TITLES = ["general manager", "director of operations", "operations manager", "vp operations", "vp of operations",
                        "scada manager", "director of utilities", "utilities director", "public works director",
                        "superintendent", "plant manager", "production manager", "water director", "chief operating officer", "coo"]
SITEPRO_BUYER_INDUSTRIES = ["water utility", "wastewater utility", "rural water", "water district", "irrigation district",
                            "oil and gas producer", "exploration and production", "midstream", "produced water", "municipal water"]


def sitepro_icp_v3():
    """SitePro: score 6 and up, potential buyers (utilities and operators) in as well as potential partners, partners first."""
    data = load()
    if data.get("sitepro_icp_v3") == 1:
        return
    for c in data["clients"].values():
        if c["name"].strip().lower() == "sitepro":
            i = c["icp"]
            i.update(SITEPRO_V3)
            i["titles"] = list(dict.fromkeys((i.get("titles") or []) + SITEPRO_BUYER_TITLES))
            i["industries"] = list(dict.fromkeys((i.get("industries") or []) + SITEPRO_BUYER_INDUSTRIES))
            i.pop("source_map", None)  # map again now buyers are in
    data["sitepro_icp_v3"] = 1
    save()


SITEPRO_PLACES = ["Texas", "New Mexico", "Oklahoma", "Colorado", "Kansas", "Arizona", "Louisiana", "Wyoming", "Utah",
                  "North Dakota", "Montana", "Nebraska"]


NAVVAI_ROLE_TIERS = {
    "content": ["content marketing manager", "podcast producer", "head of content", "content director", "content strategist",
                "content lead", "social media manager", "video producer", "communications manager", "thought leadership",
                "editorial director", "brand manager"],
    "pipeline": ["head of marketing", "demand generation", "head of partnerships", "partnerships manager", "field marketing",
                 "head of growth", "business development director"],
}
NAVVAI_CONTENT_ROLES = ["head of content", "content director", "content strategist", "content lead",
                        "social media manager", "video producer", "communications manager", "thought leadership",
                        "editorial director"]


def navvai_content_roles_v1():
    """Navvai sells content as well: companies hiring a content lead are a sign they want it done."""
    data = load()
    if data.get("navvai_content_roles_v1") == 1:
        return
    for c in data["clients"].values():
        if c["name"].strip().lower() == "navvai":
            c["icp"]["hiring_roles"] = list(dict.fromkeys((c["icp"].get("hiring_roles") or []) + NAVVAI_CONTENT_ROLES))
    data["navvai_content_roles_v1"] = 1
    save()


def navvai_role_tiers_v1():
    """Navvai: rank companies hiring for content and pipeline roles at once above the rest."""
    data = load()
    if data.get("navvai_role_tiers_v1") == 1:
        return
    for c in data["clients"].values():
        if c["name"].strip().lower() == "navvai":
            c["icp"]["role_tiers"] = copy.deepcopy(NAVVAI_ROLE_TIERS)
    data["navvai_role_tiers_v1"] = 1
    save()


def sitepro_icp_v4():
    """Dustin's 23 Oct call: hardware, software, integrators, distributors and resellers all count as partners,
    including software operators use alongside SCADA. Updates only the summary."""
    data = load()
    if data.get("sitepro_icp_v4") == 1:
        return
    for c in data["clients"].values():
        if c["name"].strip().lower() == "sitepro":
            c["icp"]["summary"] = SITEPRO_V3["summary"]
    data["sitepro_icp_v4"] = 1
    save()


def sitepro_partners_only_v5():
    """SitePro: partners only (D, 7 Dec 2026). Buyers drop out like competitors, and the buyer only titles and
    industries stop steering the search. Utilities and public bodies are skipped before anything is paid for."""
    data = load()
    if data.get("sitepro_partners_only_v5") == 1:
        return
    for c in data["clients"].values():
        if c["name"].strip().lower() == "sitepro":
            icp = c["icp"]
            icp["summary"] = SITEPRO_V5_SUMMARY
            icp["titles"] = [t for t in icp.get("titles") or [] if t not in SITEPRO_BUYER_ONLY_TITLES]
            icp["industries"] = [x for x in icp.get("industries") or []
                                 if x not in SITEPRO_BUYER_INDUSTRIES or x == "produced water"]
            icp["skip_public_sector"] = True
            icp["partners_only"] = True
            icp.pop("source_map", None)  # map the shows and events again for partners only
    data["sitepro_partners_only_v5"] = 1
    save()


def sitepro_seed_v1():
    """Diamond Maps, from Dustin's Top 100, said yes (D, 7 Dec 2026): the first company to find lookalikes of."""
    data = load()
    if data.get("sitepro_seed_v1") == 1:
        return
    for c in data["clients"].values():
        if c["name"].strip().lower() == "sitepro":
            seeds = list(c["icp"].get("lookalike_seeds") or [])
            if not any("diamond maps" in s.lower() for s in seeds):
                seeds.append("Diamond Maps (diamondmaps.com)")
            c["icp"]["lookalike_seeds"] = seeds
    data["sitepro_seed_v1"] = 1
    save()


def company_invite_two_v1():
    """Companies found today were set to invite four people. Back to two (CEO and sales or partnerships), with any
    speaker at the company as the third (D, 7 Dec 2026)."""
    data = load()
    if data.get("company_invite_two_v1") == 1:
        return
    for leads in data.get("leads", {}).values():
        for l in leads.values():
            if l.get("source") == "companies" and l.get("invite") == ["ceo", "sales", "marketing", "operations"]:
                l["invite"] = ["ceo", "sales"]
    for pools in data.get("pool", {}).values():
        for l in pools.get("hiring", []) or []:
            if l.get("source") == "companies" and l.get("invite") == ["ceo", "sales", "marketing", "operations"]:
                l["invite"] = ["ceo", "sales"]
    data["company_invite_two_v1"] = 1
    save()


def media_reach_v1():
    """Look back three years for podcast guests on every client (D, 7 Dec 2026): someone on a show two years ago is
    still a person who puts themselves out there."""
    data = load()
    if data.get("media_reach_v1") == 1:
        return
    for c in data["clients"].values():
        c["icp"]["lookback_days"] = max(int(c["icp"].get("lookback_days") or 0), 1095)
    data["media_reach_v1"] = 1
    save()


def sitepro_segments_v1():
    """Tag every SitePro lead found before the partner and buyer split, from what is already stored (no new reads)."""
    data = load()
    if data.get("sitepro_segments_v1") == 1:
        return
    for cid, c in data.get("clients", {}).items():
        if not (c.get("icp") or {}).get("segments"):
            continue
        for l in data["leads"].get(cid, {}).values():
            if l.get("lane") == "podcast" and l.get("segment") in (None, ""):
                l["segment"] = enrich.segment(l, None)
    data["sitepro_segments_v1"] = 1
    save()


def sitepro_places_v1():
    """SitePro's deeper hiring rounds search its home states first."""
    data = load()
    if data.get("sitepro_places_v1") == 1:
        return
    for c in data["clients"].values():
        if c["name"].strip().lower() == "sitepro":
            c["icp"]["hiring_places"] = list(SITEPRO_PLACES)
    data["sitepro_places_v1"] = 1
    save()


def skyrelis_icp_v2():
    """Skyrelis's ICP from Jaz's briefs and the 2 Dec 2026 call. Keeps her host name and invite settings."""
    data = load()
    if data.get("skyrelis_icp_v2") == 1:
        return
    for c in data["clients"].values():
        if c["name"].strip().lower() == "skyrelis":
            c["icp"].update(copy.deepcopy(SKYRELIS_ICP_V2))
            c["icp"].pop("source_map", None)  # map again for the new ICP
    data["skyrelis_icp_v2"] = 1
    save()


def sitepro_approval_on():
    """SitePro wants to see and approve every person before anyone is contacted."""
    data = load()
    if data.get("sitepro_approval_v1") == 1:
        return
    for c in data["clients"].values():
        if c["name"].strip().lower() == "sitepro":
            c["icp"]["needs_approval"] = True
            c["icp"]["skip_public_sector"] = True
    data["sitepro_approval_v1"] = 1
    save()


def navvai_exclude_consultancies():
    """Small consultancies and fractional services are not Navvai's buyers: rule them out when scoring."""
    data = load()
    if data.get("navvai_exclude_v1") == 1:
        return
    add = ["fractional", "consulting firm", "boutique consulting", "advisory services", "consultancy services"]
    for c in data["clients"].values():
        if c["name"].strip().lower() == "navvai":
            ex = c["icp"].setdefault("exclude", [])
            ex += [a for a in add if a not in ex]
    data["navvai_exclude_v1"] = 1
    save()


def lower_search_cap():
    """Event search cap per run down from $20 to $8, for clients still on the old default."""
    data = load()
    if data.get("cap_v2") == 1:
        return
    for c in data["clients"].values():
        if float(c["icp"].get("max_search_usd") or 20) == 20:
            c["icp"]["max_search_usd"] = 8
    data["cap_v2"] = 1
    save()


def navvai_custom_on():
    """Navvai sends a written email per person, so custom emails is on."""
    data = load()
    if data.get("navvai_custom_v1") == 1:
        return
    for c in data["clients"].values():
        if c["name"].strip().lower() == "navvai":
            c["icp"]["custom_emails"] = True
    data["navvai_custom_v1"] = 1
    save()


def set_lead_test():
    """Navvai's paused test campaign, where real leads go to check how their emails fill in, without sending."""
    data = load()
    if data.get("lead_test_v1") == 1:
        return
    for c in data["clients"].values():
        if c["name"].strip().lower() == "navvai" and not c.setdefault("instantly", {}).get("lead_test_campaign"):
            c["instantly"]["lead_test_campaign"] = NAVVAI_LEAD_TEST
    data["lead_test_v1"] = 1
    save()


def plain_subjects():
    """Subject is simply "A podcast invite" unless someone set their own wording."""
    data = load()
    if data.get("subject_v2") == 1:
        return
    for c in data["clients"].values():
        for f in ("invite_subject", "invite_subject_hiring"):
            if c["icp"].get(f, "").strip() in ("", "A podcast invite + {topic}"):
                c["icp"][f] = "A podcast invite"
    data["subject_v2"] = 1
    save()


def topic_subjects():
    """Back to the personalised subject, "A podcast invite + {topic}", unless someone set their own wording."""
    data = load()
    if data.get("subject_v3") == 1:
        return
    for c in data["clients"].values():
        for f in ("invite_subject", "invite_subject_hiring"):
            if c["icp"].get(f, "").strip() in ("", "A podcast invite"):
                c["icp"][f] = "A podcast invite + {topic}"
    data["subject_v3"] = 1
    save()


def seed():
    data = load()
    if data["clients"]:
        loosen_existing()
        add_invite_defaults()
        add_templates()
        add_hiring_templates()
        update_hiring_template()
        set_house_templates()
        set_send_to_me()
        plain_subjects()
        topic_subjects()
        set_lead_test()
        navvai_custom_on()
        lower_search_cap()
        navvai_exclude_consultancies()
        sitepro_icp_v2()
        ph_icp_v2()
        sitepro_approval_on()
        skyrelis_icp_v2()
        sitepro_skip_public()
        sitepro_icp_v3()
        sitepro_places_v1()
        sitepro_segments_v1()
        try:
            fix_exclude_v1()
        except Exception as e:  # noqa: BLE001
            print(f"fix_exclude_v1 error: {e}", flush=True)
        sitepro_icp_v4()
        sitepro_partners_only_v5()
        media_reach_v1()
        sitepro_seed_v1()
        company_invite_two_v1()
        navvai_content_roles_v1()
        navvai_role_tiers_v1()
        tradegauge_presets_v1()
        return
    for s in SEEDS:
        cid = new_id()
        icp = copy.deepcopy(BLANK_ICP)
        icp.update(s["icp"])
        if s["name"].lower() == "sitepro":
            icp.update(SITEPRO_ICP_V2)
        if s["name"].lower() == "protected harbor":
            icp.update(copy.deepcopy(PH_ICP_V2))
        if s["name"].lower() == "sitepro":
            icp["needs_approval"] = True
            icp.update(SITEPRO_V3)
            icp["hiring_places"] = list(SITEPRO_PLACES)
            icp["titles"] = list(dict.fromkeys((icp.get("titles") or []) + SITEPRO_BUYER_TITLES))
            icp["industries"] = list(dict.fromkeys((icp.get("industries") or []) + SITEPRO_BUYER_INDUSTRIES))
            icp["summary"] = SITEPRO_V5_SUMMARY
            icp["titles"] = [t for t in icp["titles"] if t not in SITEPRO_BUYER_ONLY_TITLES]
            icp["industries"] = [x for x in icp["industries"] if x not in SITEPRO_BUYER_INDUSTRIES or x == "produced water"]
            icp["skip_public_sector"] = True
            icp["partners_only"] = True
            icp["lookalike_seeds"] = ["Diamond Maps (diamondmaps.com)"]
        if s["name"].lower() == "skyrelis":
            icp.update(copy.deepcopy(SKYRELIS_ICP_V2))
        if s["name"].lower() == "navvai":
            icp["role_tiers"] = copy.deepcopy(NAVVAI_ROLE_TIERS)
        icp.update(INVITE_DEFAULTS.get(s["name"].lower(), {}))
        icp["invite_template"] = icp.get("invite_template") or DEFAULT_TEMPLATE
        icp["invite_template_hiring"] = icp.get("invite_template_hiring") or DEFAULT_HIRING_TEMPLATE
        data["clients"][cid] = {"id": cid, "name": s["name"], "icp": icp, "created": now(),
                                "instantly": {"api_key": "", "podcast_campaign": "", "hiring_campaign": ""},
                                "last_run": ""}
        data["leads"][cid] = {}
        data["contacted"][cid] = []
        data["runs"][cid] = []
    data["loose_v"] = 1
    data["sitepro_icp_v2"] = data["ph_icp_v2"] = data["sitepro_approval_v1"] = data["skyrelis_icp_v2"] = data["sitepro_public_v1"] = data["sitepro_icp_v3"] = data["sitepro_places_v1"] = data["navvai_content_roles_v1"] = data["navvai_role_tiers_v1"] = data["sitepro_segments_v1"] = data["sitepro_icp_v4"] = data["sitepro_partners_only_v5"] = data["media_reach_v1"] = data["sitepro_seed_v1"] = 1
    save()
    tradegauge_presets_v1()


seed()

# ------------------------------------------------------------------ auth


@app.before_request
def guard():
    if request.path.startswith("/api/") and not ADMIN_KEY and os.environ.get("ALLOW_OPEN") != "1":
        return jsonify(error="Set ADMIN_KEY in Render before using the site"), 503
    if request.path.startswith("/api/") and request.path not in ("/api/login", "/api/me"):
        if ADMIN_KEY and not session.get("ok"):
            return jsonify(error="Please log in"), 401


# ------------------------------------------------------------------ reply briefs

def hook_token():
    """The secret part of the reply webhook address, so only Instantly can post to it."""
    import hashlib
    seed = os.environ.get("HOOK_SECRET") or ADMIN_KEY or app.secret_key or "guest-finder"
    return hashlib.sha256(("instantly-replies:" + str(seed)).encode()).hexdigest()[:24]


def lead_kind(l):
    if l.get("lane") == "hiring":
        return "Hiring company"
    if l.get("shows") and l.get("events"):
        return "Podcast guest and event speaker"
    return "Event speaker" if l.get("events") else "Podcast guest"


def find_by_email(email):
    """(client id, client, lead, contact) for an email, across every client. Falls back to the same company domain."""
    email = (email or "").strip().lower()
    dom = email.split("@", 1)[1] if "@" in email else ""
    data = load()
    by_domain = None
    for cid, leads in data["leads"].items():
        for l in leads.values():
            for p in l.get("contacts", []):
                if (p.get("email") or "").lower() == email:
                    return cid, data["clients"].get(cid), l, p
            if dom and not by_domain and dom == (l.get("domain") or "").lower() and dom not in FREE_MAIL:
                by_domain = (cid, data["clients"].get(cid), l, (l.get("contacts") or [None])[0])
    return by_domain or (None, None, None, None)


def reply_brief(email, reply_text, campaign):
    """Subject, html and text of the email that tells you who just replied and why they were picked."""
    import html as _h
    cid, c, l, p = find_by_email(email)
    lines = []
    if not l:
        rec = None
        for k, lst in load()["contacted"].items():
            rec = next((e for e in lst if (e.get("email") or "") == email.lower()), None)
            if rec:
                break
        subj = f"Reply from {email}"
        lines.append(("Who", email))
        lines.append(("In the app", "Not found in the lead lists"
                      + (f". On the contacted record from {rec.get('source')} ({rec.get('date', '')[:10]})" if rec else "")))
    else:
        name = (p or {}).get("name") or l.get("name") or ""
        kind = lead_kind(l)
        subj = f"Reply: {name or l.get('company')}{', ' + l['company'] if name and l.get('company') else ''} ({kind})"
        lines.append(("Who", ", ".join(x for x in [name, (p or {}).get("title") or l.get("title"), l.get("company")] if x)))
        lines.append(("Email", email + ("" if (p or {}).get("email", "").lower() == email.lower() else
                                        f" (a colleague of {(p or {}).get('email', '')}, who we emailed)")))
        lines.append(("Type", kind + (f" for {c['name']}" if c else "")))
        ev = (l.get("evidence") or [])
        if l.get("lane") == "hiring":
            lines.append(("Hiring for", (l.get("hiring_for") or "Not recorded")
                          + (f", {l['open_roles']} roles open" if (l.get("open_roles") or 0) > 1 else "")))
            if ev:
                lines.append(("Job ad", ev[0].get("url", "")))
        else:
            why = [f"guest on {l['shows']} show{'s' if l['shows'] != 1 else ''}" if l.get("shows") else "",
                   f"speaking at {l['events']} event{'s' if l['events'] != 1 else ''}" if l.get("events") else ""]
            lines.append(("Found because", " and ".join(x for x in why if x) or "Not recorded"))
            for e in ev[:3]:
                lines.append(("", f"{e.get('label', '')} {e.get('url', '')}".strip()))
        if l.get("what_they_do"):
            lines.append(("What they do", l["what_they_do"]))
        facts = [x for x in [l.get("employees") and f"{l['employees']} staff", l.get("industry"), l.get("hq"),
                             l.get("domain")] if x]
        if facts:
            lines.append(("Company", ", ".join(str(x) for x in facts)))
        if isinstance(l.get("score"), (int, float)):
            lines.append(("Score", f"{l['score']:.1f}/10, {l.get('band', '')}"))
        bg = (p or {}).get("background") or []
        if bg:
            lines.append(("Background", "; ".join(bg[:5])))
        d = (p or {}).get("draft") or {}
        if d:
            lines.append(("We sent", d.get("subject", "")))
            lines.append(("", d.get("body", "")))
        if cid:
            l["replied"] = now()
            save()
    if reply_text:
        lines.insert(1, ("Their reply", reply_text.strip()[:1500]))
    if campaign:
        lines.append(("Campaign", campaign))
    text = "\n\n".join(f"{k}: {v}" if k else v for k, v in lines)
    html = "".join(f"<p>{'<b>' + _h.escape(k) + ':</b> ' if k else ''}{_h.escape(str(v)).replace(chr(10), '<br>')}</p>"
                   for k, v in lines)
    return subj, html, text


@app.post("/hooks/instantly/<token>")
def instantly_reply_hook(token):
    """Instantly calls this when a lead replies. It emails you who they are, why they were found and what we sent."""
    if not hmac.compare_digest(token, hook_token()):
        return jsonify(error="Unknown hook"), 404
    body = request.get_json(silent=True) or {}
    event = str(body.get("event_type") or body.get("event") or "").lower()
    if event and ("auto" in event or "reply" not in event):
        return jsonify(ignored=event)
    email = body.get("lead_email") or body.get("email") or (body.get("lead") or {}).get("email") or ""
    if "@" not in str(email):
        return jsonify(error="No lead email in the payload"), 400
    reply = body.get("reply_text") or body.get("reply_text_snippet") or body.get("reply_snippet") or ""
    camp = body.get("campaign_name") or body.get("campaign_id") or ""
    subj, html, text = reply_brief(email, reply, camp)
    try:
        alerts.send_mail(subj, html, text)
    except RuntimeError as e:
        return jsonify(error=str(e)), 502
    return jsonify(ok=True)


@app.post("/api/reply-brief")
def reply_brief_test():
    """Send yourself the brief for an email now, to see what a reply alert looks like."""
    email = ((request.get_json(silent=True) or {}).get("email") or "").strip()
    if "@" not in email:
        return jsonify(error="Paste an email address"), 400
    subj, html, text = reply_brief(email, "", "")
    try:
        to = alerts.send_mail(subj, html, text)
    except RuntimeError as e:
        return jsonify(error=str(e)), 400
    return jsonify(sent_to=to, subject=subj)


@app.get("/api/hook-url")
def hook_url():
    return jsonify(url=request.host_url.rstrip("/").replace("http://", "https://") + f"/hooks/instantly/{hook_token()}")


@app.post("/api/login")
def login():
    key = (request.get_json(silent=True) or {}).get("key", "")
    if not ADMIN_KEY or hmac.compare_digest(key, ADMIN_KEY):
        session.permanent = True
        session["ok"] = True
        return jsonify(ok=True)
    return jsonify(error="That key is not right"), 401


@app.post("/api/logout")
def logout():
    session.clear()
    return jsonify(ok=True)


@app.get("/api/me")
def me():
    return jsonify(logged_in=bool(session.get("ok")) or not ADMIN_KEY, open=not ADMIN_KEY)


# ------------------------------------------------------------------ helpers

class ClientNotFound(Exception):
    pass


def client_or_404(cid):
    c = load()["clients"].get(cid)
    if not c:
        raise ClientNotFound(cid)
    return c


@app.errorhandler(ClientNotFound)
def not_found(_):
    return jsonify(error="Client not found"), 404


@app.errorhandler(Exception)
def api_error(e):
    """Any other failure in an API call says what actually went wrong, instead of a blank error page.
    (A missing key used to be reported as "Client not found", which hid the real problem.)"""
    from werkzeug.exceptions import HTTPException
    if isinstance(e, HTTPException):
        return e
    app.logger.exception("API error")
    return jsonify(error=f"Something broke: {type(e).__name__} {str(e)[:200]}"), 500


def public_client(c):
    inst = c.get("instantly", {})
    key = inst.get("api_key") or ""
    leads = load()["leads"].get(c["id"], {})
    counts = {}
    for l in leads.values():
        # companies found in bulk share the hiring list, but get their own count for their own card
        lane = "companies" if l.get("source") == "companies" else l["lane"]
        st = tab_of(l)
        counts.setdefault(lane, {}).setdefault(st, 0)
        counts[lane][st] += 1
        if lane == "podcast" and ("Speaker hiring" in (l.get("signal"), l.get("group"))
                                  or ((c.get("icp") or {}).get("partners_only") and l.get("segment") == "partner")):
            # the Speaker hiring tab: the same people as the podcast list, shown on their own
            counts.setdefault("speakerhiring", {}).setdefault(st, 0)
            counts["speakerhiring"][st] += 1
        if l.get("signal_kind"):
            counts.setdefault("signals", {}).setdefault(st, 0)
            counts["signals"][st] += 1
    rel = relevant_signals(c)
    return {"signals": [k for k in signals_for(c) if k in rel], "signal_kinds": {k: lanes.SIGNALS[k][0] for k in rel},
            "id": c["id"], "name": c["name"], "icp": c["icp"], "last_run": c.get("last_run", ""), "website": c.get("website", ""),
            "instantly": {"has_key": bool(key) or bool(os.environ.get("INSTANTLY_API_KEY")),
                          "key_hint": ("..." + key[-4:]) if key else ("from Render" if os.environ.get("INSTANTLY_API_KEY") else ""),
                          "podcast_campaign": inst.get("podcast_campaign", ""),
                          "hiring_campaign": inst.get("hiring_campaign", ""),
                          "test_campaign": inst.get("test_campaign", ""), "test_email": inst.get("test_email", ""),
                          "lead_test_campaign": inst.get("lead_test_campaign", "")},
            "counts": counts, "contacted": len(load()["contacted"].get(c["id"], [])),
            "running": RUNS.get(c["id"], {}).get("running", False), "side_running": bool(side_busy(c["id"]))}


def contacted_index(cid):
    idx = {"email": set(), "name": set(), "company": set(), "domain": set()}
    for e in load()["contacted"].get(cid, []):
        for k in idx:
            if e.get(k):
                idx[k].add(e[k])
    return idx


def is_contacted(lead, idx):
    if lead["lane"] in PERSON_LANES:
        return norm(lead["name"]) in idx["name"]
    return (norm_company(lead["company"]) in idx["company"]) or (bool(lead.get("domain")) and lead["domain"] in idx["domain"])


def add_contacted(cid, entries, source):
    data = load()
    lst = data["contacted"].setdefault(cid, [])
    idx = contacted_index(cid)
    added = 0
    for e in entries:
        rec = {"email": (e.get("email") or "").lower().strip(), "name": norm(e.get("name")),
               "company": norm_company(e.get("company")), "domain": norm_domain(e.get("domain")),
               "source": source, "date": now()}
        if rec["email"] and not rec["domain"]:
            d = rec["email"].split("@")[-1]
            if d not in FREE_MAIL:
                rec["domain"] = d
        if not any(rec.values()):
            continue
        if (rec["email"] and rec["email"] in idx["email"]) or (not rec["email"] and rec["name"] and rec["name"] in idx["name"]):
            continue
        lst.append(rec)
        for k in ("email", "name", "company", "domain"):
            if rec[k]:
                idx[k].add(rec[k])
        added += 1
    # leads that now match the record leave the "new" pile
    for l in data["leads"].get(cid, {}).values():
        if l["status"] == "new" and is_contacted(l, idx):
            l["status"] = "contacted"
    return added


# ------------------------------------------------------------------ clients

@app.get("/api/state")
def state():
    data = load()
    return jsonify(clients=[public_client(c) for c in sorted(data["clients"].values(), key=lambda c: c["created"])],
                   storage=store.storage_state(),
                   sources={"apify": bool(os.environ.get("APIFY_TOKEN")),
                            "adzuna": bool(os.environ.get("ADZUNA_APP_ID") and os.environ.get("ADZUNA_APP_KEY")),
                            "ai": bool(os.environ.get("ANTHROPIC_API_KEY")),
                            "podcastindex": bool(os.environ.get("PODCASTINDEX_KEY") and os.environ.get("PODCASTINDEX_SECRET")),
                            "youtube": bool(os.environ.get("YOUTUBE_API_KEY")),
                            "serper": bool(os.environ.get("SERPER_API_KEY")),
                            "reed": bool(os.environ.get("REED_API_KEY")),
                            "emails": bool(os.environ.get("ANYMAILFINDER_API_KEY") or os.environ.get("PROSPEO_API_KEY")),
                            "prospeo": bool(os.environ.get("PROSPEO_API_KEY")),
                            "apple": True},
                   alerts=[a for a in data.get("alerts", []) if not a.get("cleared")],
                   alerts_email=bool(os.environ.get("RESEND_API_KEY") and os.environ.get("ALERT_EMAIL")),
                   search_spend={"spent": load().get("spend", {}).get(time.strftime("%Y-%m"), 0),
                                 "cap": float(os.environ.get("MONTHLY_SEARCH_BUDGET_USD", "150"))})


@app.post("/api/alerts/<aid>/clear")
def clear_alert(aid):
    for a in load().get("alerts", []):
        if a["id"] == aid:
            a["cleared"] = True
    save()
    return jsonify(ok=True)


@app.post("/api/clients")
def create_client():
    body = request.get_json(silent=True) or {}
    name = (body.get("name") or "").strip()
    if not name:
        return jsonify(error="Give the client a name"), 400
    data = load()
    icp = copy.deepcopy(BLANK_ICP)
    tpl = data["clients"].get(body.get("template") or "")
    if tpl:
        icp.update(copy.deepcopy(tpl["icp"]))
        icp["host_names"] = []
        icp["auto_daily"] = False
    drafted, note = False, ""
    if body.get("website") or body.get("notes"):
        got, note = draft_icp(name, body.get("website"), body.get("notes"))
        if got:
            icp.update({k: v for k, v in got.items() if v not in ("", [], None) or k.endswith("employees")})
            icp["host_names"] = []
            drafted = True
    cid = new_id()
    data["clients"][cid] = {"id": cid, "name": name, "icp": icp, "created": now(), "website": norm_domain(body.get("website", "")),
                            "instantly": {"api_key": "", "podcast_campaign": "", "hiring_campaign": ""}, "last_run": ""}
    data["leads"][cid], data["contacted"][cid], data["runs"][cid] = {}, [], []
    save()
    return jsonify({**public_client(data["clients"][cid]), "drafted": drafted, "draft_note": note})


LIST_FIELDS = ["countries", "industries", "titles", "podcast_topics", "hiring_roles", "exclude", "exclude_hiring", "host_names",
               "watch_companies", "event_topics", "target_companies"]
NUM_FIELDS = ["min_shows", "lookback_days", "max_shows", "min_employees", "max_employees", "max_jobs_per_search", "max_usd",
              "target_podcast", "target_hiring", "min_score", "event_months", "max_search_usd", "weekly_goal_podcast", "weekly_goal_hiring"]


@app.put("/api/clients/<cid>")
def update_client(cid):
    c = client_or_404(cid)
    body = request.get_json(silent=True) or {}
    if body.get("name"):
        c["name"] = body["name"].strip()
    icp = body.get("icp") or {}
    for f in LIST_FIELDS:
        if f in icp:
            v = icp[f]
            if isinstance(v, str):
                v = [x.strip() for x in re.split(r"\n" if f == "target_companies" else r"[\n,]", v) if x.strip()]
            c["icp"][f] = [x.lower() if f == "countries" else x for x in v]
    for f in NUM_FIELDS:
        if f in icp:
            try:
                c["icp"][f] = float(icp[f]) if f in ("max_usd", "min_score") else int(icp[f])
                if f == "min_score" and not 6 <= c["icp"][f] <= 10:
                    return jsonify(error="The lowest score to keep must be between 6 and 10"), 400
                if f.startswith("target_") and c["icp"][f] not in AMOUNTS:
                    return jsonify(error="Pick 20, 50, 100, 250, 500 or 1000"), 400
            except (TypeError, ValueError):
                return jsonify(error=f"{f.replace('_', ' ')} must be a number"), 400
    if "summary" in icp:
        c["icp"]["summary"] = str(icp["summary"])[:600]
    if "auto_daily" in icp:
        c["icp"]["auto_daily"] = bool(icp["auto_daily"])
    if "custom_emails" in icp:
        c["icp"]["custom_emails"] = bool(icp["custom_emails"])
    if "needs_approval" in icp:
        c["icp"]["needs_approval"] = bool(icp["needs_approval"])
    if "research_people" in icp:
        c["icp"]["research_people"] = bool(icp["research_people"])
    for f in ("invite_show", "invite_sender", "invite_guests", "invite_ask", "invite_subject", "invite_subject_hiring"):
        if f in icp:
            c["icp"][f] = str(icp[f]).strip()[:400]
    for f in ("invite_template", "invite_template_hiring"):
        if f in icp:
            c["icp"][f] = str(icp[f]).replace("\r\n", "\n").strip()[:4000]
    inst = body.get("instantly") or {}
    for f in ("podcast_campaign", "hiring_campaign", "test_campaign", "test_email", "lead_test_campaign"):
        if f in inst:
            c["instantly"][f] = inst[f].strip()
    if inst.get("api_key"):
        c["instantly"]["api_key"] = inst["api_key"].strip()
    if inst.get("clear_key"):
        c["instantly"]["api_key"] = ""
    save()
    return jsonify(public_client(c))


def draft_icp(name, website, notes):
    """Returns (icp dict, error text). Reads the website and asks Claude for an ICP."""
    if not os.environ.get("ANTHROPIC_API_KEY"):
        return None, "Add ANTHROPIC_API_KEY in Render to draft an ICP from a website"
    site_text = ""
    dom = norm_domain(website or "")
    if dom:
        try:
            site = sources.fetch_site(dom)
            site_text = f"{site['title']}\n{site['about']}\n{site['text'][:5000]}"
        except sources.SourceError as e:
            return None, f"Could not read {dom}: {str(e)[:120]}"
    notes = str(notes or "")[:4000]
    if not (site_text or notes):
        return None, "Give a website, some notes, or both"
    try:
        return sources.claude_icp(name, site_text, notes), ""
    except sources.SourceError as e:
        alerts.check("Anthropic", e)
        return None, str(e)[:200]


@app.post("/api/clients/<cid>/prefill")
def prefill(cid):
    """Draft an ICP from the client's website and any notes. Returns a suggestion; nothing is saved until Save."""
    c = client_or_404(cid)
    body = request.get_json(silent=True) or {}
    icp, err = draft_icp(c["name"], body.get("website"), body.get("notes"))
    if err:
        return jsonify(error=err), 400
    return jsonify(icp=icp)


@app.delete("/api/clients/<cid>")
def delete_client(cid):
    client_or_404(cid)
    data = load()
    for k in ("clients", "leads", "contacted", "runs"):
        data[k].pop(cid, None)
    save()
    return jsonify(ok=True)


# ------------------------------------------------------------------ runs

AMOUNTS = (20, 50, 100, 250, 500, 1000)


def target_for(icp, lane):
    try:
        return max(1, int(icp.get(f"target_{lane}") or 100))
    except (TypeError, ValueError):
        return 100


class Wallet:
    """Monthly AI search spend across every client. Stops all event searching once the month's budget is used."""
    def __init__(self):
        self.cap = float(os.environ.get("MONTHLY_SEARCH_BUDGET_USD", "150"))

    def _month(self):
        return load().setdefault("spend", {}).setdefault(time.strftime("%Y-%m"), 0.0)

    def ok(self, cost):
        if self._month() + cost <= self.cap:
            return True
        alerts.raise_alert("Search budget", f"this month's ${self.cap:g} event search budget is used up. "
                           "Raise MONTHLY_SEARCH_BUDGET_USD in Render to keep searching")
        return False

    def add(self, cost):
        data = load()
        m = time.strftime("%Y-%m")
        spend = data.setdefault("spend", {})  # the right hand side runs first, so make sure the key exists before reading it
        spend[m] = round(spend.get(m, 0.0) + cost, 2)
        save()


def save_progress(cid, people, floor, want, run_id, is_new):
    """Write the best new people found so far, so a restart mid run loses nothing."""
    data = load()
    leads = data["leads"].setdefault(cid, {})
    good = sorted([p for p in people if is_new(p) and p.get("score", 0) >= floor], key=lambda p: p["score"], reverse=True)
    for p in good[:want]:
        if p["key"] in leads and leads[p["key"]].get("run_id") != run_id:
            continue
        leads[p["key"]] = {**p, "status": "new", "first_seen": leads.get(p["key"], {}).get("first_seen") or now(),
                           "updated": now(), "notes": "", "run_id": run_id}
    save()


def keep_source_map(cid, icp):
    """Keep a newly made map of where the client's people show up, so the next month of runs reuse it."""
    if not icp.pop("_source_map_new", None) or not icp.get("source_map"):
        return
    home = preset_home(cid, icp)
    if home is not None:
        home["source_map"] = icp["source_map"]
        save()


def hiring_until_target(cid, icp, log, already_good=0, pool_keys=()):
    """Hiring search that keeps going until it has enough good fits, like the podcast search: round 1 is the normal pull,
    then deeper LinkedIn pulls, first country wide and then place by place, scoring as it goes. Stops at the target,
    at the spend limit for job ads, or when two rounds in a row add almost nothing."""
    want = target_for(icp, "hiring")
    floor = float(icp.get("min_score") or 7)
    # companies waiting in the pool are already counted in already_good, so a new pull that finds them again
    # must not count them twice (that made a run think it had 72 good fits when it had 56)
    leads_now = set(load()["leads"].get(cid, {}).keys()) | set(pool_keys)
    idx = contacted_index(cid)
    per_round_usd = float(icp.get("max_usd") or 2)
    cap = float(os.environ.get("HIRING_MAX_USD", "6"))
    if cid in HIRING_CAP_OVERRIDE:  # the daily run's small Apify budget (dg, 30 Dec 2026)
        cap = HIRING_CAP_OVERRIDE[cid]
        per_round_usd = min(per_round_usd, cap)
        icp["max_usd"] = per_round_usd  # icp is this run's own copy, so the client's saved setting is untouched
    seen, out = set(), []
    good = already_good
    places = lanes.hiring_places(icp)
    plan = [{"free": True}, {"free": False, "per_search": 150, "locations": None}]
    step = max(1, int(os.environ.get("HIRING_PLACES_PER_ROUND", "4")))
    for i in range(0, len(places), step):
        plan.append({"free": False, "per_search": 60, "locations": places[i:i + step]})
    spent, dry = 0.0, 0
    ads_total, good_from_ads = 0, 0
    yield_per_ad = 0.0
    for n, p in enumerate(plan, 1):
        if RUNS.get(cid, {}).get("stop"):
            log("Hiring: stopped by you")
            break
        if n > 1 and spent >= cap:
            log(f"Hiring: stopped at the job ad spend limit of about ${cap:g} for this run")
            break
        if n > 1 and yield_per_ad:
            # size the round to what is still needed, from how many good fits each ad gave so far, plus a margin:
            # a fixed 150 per role pulled 1,458 ads and took 26 minutes when 41 more were needed
            n_roles = max(1, len(icp.get("hiring_roles") or []))
            n_where = len(p["locations"] or icp.get("countries") or ["us"])
            ads = (want - good) / yield_per_ad * 1.4
            p["per_search"] = int(min(p["per_search"], max(20, ads / (n_roles * n_where))))
        if n > 1:
            where = "across the country" if not p["locations"] else "in " + ", ".join(x.split(",")[0] for x in p["locations"])
            log(f"Hiring round {n}: {good} of {want} good fits so far, pulling up to {p['per_search']} more LinkedIn ads per role {where}")
        got = lanes.run_hiring(icp, log) if p["free"] else lanes.run_hiring(icp, log, p["per_search"], p["locations"], free=False)
        # Apify charges per ad pulled (about $1 per 1,000 on the default actor), never more than the round's ceiling
        spent += min(per_round_usd, lanes.LAST_PAID_ADS[0] * float(os.environ.get("APIFY_USD_PER_AD", "0.001")))
        new = [r for r in got if r["key"] not in seen]
        seen.update(r["key"] for r in new)
        out += new
        fresh = [r for r in new if r["key"] not in leads_now and not is_contacted(r, idx) and "score" not in r]
        if fresh:
            enrich.enrich(fresh, icp, log)
        added = sum(1 for r in new if r["key"] not in leads_now and not is_contacted(r, idx) and r.get("score", 0) >= floor)
        good += added
        if lanes.LAST_PAID_ADS[0]:
            ads_total += lanes.LAST_PAID_ADS[0]
            good_from_ads += added
            yield_per_ad = good_from_ads / ads_total if good_from_ads else 0.0
        log(f"Hiring round {n}: {added} new good fits, {good} of {want} so far, about ${spent:.2f} on job ads")
        if good >= want:
            break
        if ads_total >= 150 and good_from_ads and ads_total / good_from_ads > 150:
            log(f"Hiring: {ads_total} job ads gave only {good_from_ads} good {'fit' if good_from_ads == 1 else 'fits'}, "
                "so a bigger pull would take a long time for very few more. Stopping here")
            break
        if ads_total >= 100 and good_from_ads == 0:
            # 29 Dec 2026: 219 valuation ads gave no good fits, then the next round pulled 150 more per role for 12+
            # minutes. Ads that give nothing will not start giving at a bigger scale, so stop before the slow round
            log(f"Hiring: {ads_total} job ads gave no good fits, so stopping before the bigger, slower pull. "
                "These roles mostly sit at firms outside the ICP; the nightly runs find these firms another way")
            break
        dry = dry + 1 if added < 2 else 0
        if dry >= 2:
            log("Hiring: two rounds in a row added almost no good fits, so the job ads for these roles have run dry")
            break
    if good < want:
        log(f"Hiring: {good} of {want}. To find more, add hiring roles or places, or raise HIRING_MAX_USD in Render")
    HIRING_SPENT[cid] = spent
    return out


def counts_toward(r, icp):
    """Partner led clients (SitePro) count only potential partners toward the target, so a run keeps looking for
    partners instead of filling up on buyers. Buyers found on the way are still kept."""
    return r.get("segment") == "partner" if icp.get("segments") else True


def add_seeds(cid, names, preset=None):
    """Companies the client said yes to (or that we picked as models): later companies runs and the AI fit check
    look for more like them. Kept per client, newest last."""
    with store._lock:
        data = load()
        c = data["clients"].get(cid)
        if not c:
            return
        home = ((c["icp"].get("presets") or {}).get(preset) if preset else None) or c["icp"]
        seeds = list(home.get("lookalike_seeds") or [])
        low = {re.sub(r"\s*\([^)]*\)\s*$", "", s).strip().lower() for s in seeds}
        for n in names:
            if n and re.sub(r"\s*\([^)]*\)\s*$", "", n).strip().lower() not in low:
                seeds.append(n)
        home["lookalike_seeds"] = seeds[-100:]
        save()


def companies_until_target(cid, icp, log, already_good=0, pool_keys=()):
    """Companies lane: rounds of AI written Google searches over company websites, directories and exhibitor lists,
    scoring each company against the ICP, until enough good fits, the round limit, or two dry rounds."""
    want = target_for(icp, "hiring")
    floor = float(icp.get("min_score") or 7)
    data = load()
    leads_now = data["leads"].get(cid, {})
    idx = contacted_index(cid)
    seen = {l.get("domain") for l in leads_now.values() if l.get("domain")} | {k[2:] for k in pool_keys if k.startswith("c:")}
    sig = icp.get("_signals")
    qkey = "signal_queries_used" if sig else "company_queries_used"
    used = list((preset_home(cid, icp) or {}).get(qkey) or [])
    good, dry, out = already_good, 0, []
    rounds = int(os.environ.get("SIGNAL_MAX_ROUNDS", "6") if sig else os.environ.get("COMPANY_MAX_ROUNDS", "15"))
    for n in range(1, rounds + 1):
        if RUNS.get(cid, {}).get("stop"):
            log("Companies: stopped by you")
            break
        log(f"Companies round {n}: {good} of {want} good fits so far")
        got = lanes.run_signals(icp, log, sig, used, seen) if sig else lanes.run_companies(icp, log, used, seen)
        seen.update(r["domain"] for r in got)
        fresh = [r for r in got if not is_contacted(r, idx)]
        if fresh:
            enrich.enrich(fresh, icp, log)
        added = sum(1 for r in fresh if r.get("score", 0) >= floor and counts_toward(r, icp))
        out += fresh
        good += added
        log(f"Companies round {n}: {added} new good fits, {good} of {want} so far")
        if good >= want:
            break
        dry = dry + 1 if added < 2 else 0
        if dry >= 3:
            log("Companies: three rounds in a row added almost no good fits, so stopping here")
            break
    with store._lock:
        d2 = load()
        home = preset_home(cid, icp)
        if home is not None:
            home[qkey] = used[-400:]
            # the good companies also feed the podcast search, so speakers at them are found and put first
            names = [f"{r['company']} ({r['domain']})" for r in out if r.get("score", 0) >= floor and counts_toward(r, icp)]
            home["found_companies"] = list(dict.fromkeys((home.get("found_companies") or []) + names))[-600:]
            save()
    if good < want:
        log(f"Companies: {good} of {want}. Run again later for more: each run writes new searches")
    return out


def find_until_target(cid, icp, people, log, run_id=None):
    """Score the podcast guests, then keep searching events round after round until enough new people
    score at or above the floor. Stops early only for a real reason, and says which."""
    want = target_for(icp, "podcast")
    floor = float(icp.get("min_score") or 7)
    # a fixed list of who was already there before this run: the progress saves below add this run's people
    # to the store, and they must keep counting as new or the search never reaches the target
    leads_now = {k for k, l in load()["leads"].get(cid, {}).items() if not run_id or l.get("run_id") != run_id}
    idx = contacted_index(cid)

    def is_new(r):
        return r["key"] not in leads_now and not is_contacted(r, idx)

    def score_and_count():
        lanes.prefilter_people([p for p in people if is_new(p)], icp, log)
        todo = [p for p in people if is_new(p) and "score" not in p]
        enrich.enrich(todo, icp, log)
        return sum(1 for p in people if is_new(p) and p.get("score", 0) >= floor and counts_toward(p, icp))

    good = score_and_count()
    log(f"Podcast guests: {good} new people at {floor:g}+ of the {want} wanted"
        + (". Now searching events for the rest" if good < want else ", so no event search was needed"))
    search = lanes.SpeakerSearch(icp, log, icp.get("host_names"), Wallet())
    RUNS.setdefault(cid, {})["search"] = search
    if run_id:
        save_progress(cid, people, floor, want, run_id, is_new)
    start_good = good
    max_cpl = float(os.environ.get("EVENT_MAX_COST_PER_LEAD", "1.5"))
    while good < want:
        if RUNS.get(cid, {}).get("stop"):
            log(f"Stopped by you at {good} of {want}. Everyone found so far is kept")
            break
        if search.round >= 3:
            got_here = good - start_good
            if search.spent / max(got_here, 0.5) > max_cpl:
                log(f"Stopped the event search at {good} of {want}: it found {got_here} people who fit for ${search.spent:.2f}, "
                    f"more than ${max_cpl:g} each, so it is not worth spending more today. "
                    "To get more fits, tighten the event topics in ICP and settings")
                break
        try:
            batch = search.next_round()
        except Exception as e:  # noqa: BLE001
            # one bad search result must not lose the people already found: end the event search, finish the run
            import traceback
            traceback.print_exc()
            log(f"Event and media search hit an error and stopped ({type(e).__name__}: {e}). Keeping everyone found so far")
            break
        if batch is None:
            log(f"Stopped searching at {good} of {want}: {search.stopped}")
            break
        lanes.merge_people(people, batch)
        good = score_and_count()
        if run_id:
            save_progress(cid, people, floor, want, run_id, is_new)
        log(f"{good} of {want} new people at {floor:g}+ so far (saved)")
    return people


def preset_home(cid, icp):
    """Where this run's learned state lives in the client record: the chosen ICP, or the client's own."""
    c = load()["clients"].get(cid) or {}
    p = icp.get("_preset")
    return (c.get("icp", {}).get("presets") or {}).get(p) if p else c.get("icp")


def do_run(cid, which, amount=None, like=None, preset=None, signals=None):
    """amount: one number for every lane, or {"podcast": n, "hiring": n}. signals: a companies run that looks for
    these buying signals (lanes.SIGNALS) instead of plain ICP matches."""
    run_id = new_id()
    RUNS[cid] = {"running": True, "log": [], "started": now(), "run_id": run_id}
    log_lines = RUNS[cid]["log"]
    chain_speakers = "companies" in which and "podcast" not in which  # dg, 30 Dec 2026: see the end of this run

    last_keep = [0.0]

    def log(msg):
        log_lines.append(f"{time.strftime('%H:%M:%S')} {msg}")
        print(f"RUN {cid} {msg}", flush=True)
        # keep the log so far about every 30 seconds, so a run cut short by a restart still leaves a trail
        if time.time() - last_keep[0] > 30:
            last_keep[0] = time.time()
            try:
                keep_full_log(cid, run_id, which, log_lines, partial=True)
            except Exception:  # noqa: BLE001
                pass

    found = {lane: 0 for lane in LANES}
    new_count = {lane: 0 for lane in LANES}
    try:
        c = client_or_404(cid)
        icp = dict(c["icp"])
        presets = icp.pop("presets", None) or {}
        pre = presets.get(preset) if preset else None
        if pre:
            icp.update({k: copy.deepcopy(v) for k, v in pre.items() if k != "label"})
            for k in PRESET_STATE:
                icp[k] = copy.deepcopy(pre.get(k) or ({} if k == "source_map" else []))
            icp["_preset"] = preset
            log(f"Using the {pre['label']} ICP")
        group = pre["label"] if pre else ""
        if signals:
            icp["_signals"] = [k for k in signals if k in lanes.SIGNALS]
            log("Signals: looking for " + ", ".join(lanes.SIGNALS[k][0].lower() for k in icp["_signals"]))
        if isinstance(amount, dict):
            for lane, n in amount.items():
                icp[f"target_{'hiring' if lane in ('companies', 'signals') else lane}"] = n
        elif amount:
            for lane in LANES:
                icp[f"target_{lane}"] = amount
        if like:
            # "find lookalikes": search for companies like these first, and remember them as examples for later runs
            icp["lookalike_of"] = like
            add_seeds(cid, like, icp.get("_preset"))
            log("Companies: looking for companies like " + ", ".join(re.sub(r"\s*\([^)]*\)\s*$", "", x) for x in like[:8])
                + (f" and {len(like) - 8} more" if len(like) > 8 else ""))
        results = []
        start_leads = load()["leads"].get(cid, {})
        start_idx = contacted_index(cid)
        floor0 = float(icp.get("min_score") or 7)
        pk = lambda lane: lane + (f":{preset}" if pre else "")  # noqa: E731  each ICP keeps its own waiting list
        pooled = {lane: pool_take(cid, pk(lane), start_idx, start_leads) for lane in LANES}
        if "podcast" in which:
            pool_p = pooled["podcast"]
            ready = sum(1 for r in pool_p if r.get("score", 0) >= floor0 and counts_toward(r, icp))
            if ready >= target_for(icp, "podcast"):
                log(f"Podcast guests: {ready} good fits are waiting from earlier runs, enough for this run, so no new search was needed")
                people = pool_p
            else:
                if pool_p:
                    log(f"Podcast guests: {len(pool_p)} waiting from earlier runs ({ready} already good fits). Searching for the rest")
                log("Podcast guests: searching shows")
                people = lanes.run_podcast(icp, log, icp.get("host_names"))
                import gc
                gc.collect()  # the episode text read for this search is no longer needed
                have = {p["key"] for p in people}
                people += [r for r in pool_p if r["key"] not in have]
            results += find_until_target(cid, icp, people, log, run_id)
            keep_source_map(cid, icp)
            RUNS[cid]["t_podcast"] = time.time()
        if "companies" in which and not RUNS.get(cid, {}).get("stop"):
            pool_h = [r for r in pooled["hiring"] if r.get("source") == "companies"]
            if icp.get("_signals"):
                pool_h = [r for r in pool_h if r.get("signal_kind") in icp["_signals"]]  # only companies with a signal count
            ready = sum(1 for r in pool_h if r.get("score", 0) >= floor0 and counts_toward(r, icp))
            if ready >= target_for(icp, "hiring"):
                log(f"Companies: {ready} good fits are waiting from earlier runs, enough for this run")
                results += pool_h
            else:
                if pool_h:
                    log(f"Companies: {len(pool_h)} waiting from earlier runs ({ready} already good fits). Searching for the rest")
                got_c = companies_until_target(cid, icp, log, ready, {r["key"] for r in pool_h})
                have = {r["key"] for r in got_c}
                results += got_c + [r for r in pool_h if r["key"] not in have]
        if "hiring" in which and not RUNS.get(cid, {}).get("stop"):
            pool_h = [r for r in pooled["hiring"] if r.get("source") != "companies"]
            ready = sum(1 for r in pool_h if r.get("score", 0) >= floor0)
            if ready >= target_for(icp, "hiring"):
                log(f"Hiring: {ready} good fits are waiting from earlier runs, enough for this run, so no job ads were pulled")
                results += pool_h
            else:
                if pool_h:
                    log(f"Hiring: {len(pool_h)} companies waiting from earlier runs ({ready} already good fits). Pulling job ads for the rest")
                log("Hiring: pulling job ads")
                got_h = hiring_until_target(cid, icp, log, ready, {r["key"] for r in pool_h})
                have = {r["key"] for r in got_h}
                results += got_h + [r for r in pool_h if r["key"] not in have]
        comp_run = "companies" in which
        if comp_run:
            which = [w for w in which if w != "companies"] + ["hiring"]  # companies are kept in the hiring list
        data = load()
        leads = data["leads"].setdefault(cid, {})
        idx = contacted_index(cid)
        target = {lane: target_for(icp, lane) for lane in LANES}
        held_back = {lane: 0 for lane in LANES}
        leftovers = {lane: [] for lane in LANES}
        # score: fresh candidates (up to 3x the target) get their website read and an ICP score,
        # then each lane is ordered best score first so the target keeps the strongest fits
        ordered = []
        for lane in LANES:
            lane_rows = [r for r in results if r["lane"] == lane]
            if not lane_rows:
                continue
            mine = lambda r: leads.get(r["key"], {}).get("run_id") == run_id  # saved earlier in this same run
            all_fresh = [r for r in lane_rows if (r["key"] not in leads or mine(r)) and not is_contacted(r, idx)]
            all_fresh.sort(key=lambda r: r.get("score", -1), reverse=True)  # already scored, best first
            fresh = all_fresh[: target[lane] * 4]
            beyond = all_fresh[target[lane] * 4:]  # not scored this run; they come back on the next one
            held_back[lane] += len(beyond)
            leftovers[lane] += beyond
            rest = [r for r in lane_rows if (r["key"] in leads and not mine(r)) or is_contacted(r, idx)]
            for r in rest:
                old = leads.get(r["key"]) or {}
                for k in ("score", "band", "score_reasons", "what_they_do", "website", "domain"):
                    if old.get(k) and not r.get(k):
                        r[k] = old[k]
            needs = [r for r in fresh if "score" not in r] + [r for r in rest if "score" not in r]
            enrich.enrich(needs, icp, log)
            floor = float(icp.get("min_score") or 7)
            below = [r for r in fresh if r.get("score", 0) < floor]
            if below:
                n_b = len(below)
                noun = {"podcast": ("person", "people"),
                        "hiring": ("company", "companies")}[lane][0 if n_b == 1 else 1]
                log(f"{n_b} {noun} scored under {floor:g} out of 10 and {'was' if n_b == 1 else 'were'} left out")
            # potential partners first (SitePro), then companies hiring for content and pipeline at once (Navvai), then score
            fresh = sorted([r for r in fresh if r.get("score", 0) >= floor], reverse=True,
                           key=lambda r: (r.get("segment") == "partner", lanes.MIX_RANK.get(r.get("role_mix") or "", 2),
                                          r["score"]))
            ordered += rest + fresh
        new_keys = []
        for r in ordered:
            if excluded_person(c["name"], r):
                continue
            if group:
                r["group"] = group
            found[r["lane"]] += 1
            old = leads.get(r["key"])
            if old and old.get("run_id") == run_id:
                old = None  # saved as progress during this run, still counts as new
            if not old and not is_contacted(r, idx) and new_count[r["lane"]] >= target[r["lane"]]:
                held_back[r["lane"]] += 1
                leftovers[r["lane"]].append(r)
                if leads.get(r["key"], {}).get("run_id") == run_id:
                    del leads[r["key"]]
                continue
            if old:
                status = old["status"]
                r["first_seen"] = old.get("first_seen", now())
                r["notes"] = old.get("notes", "")
                # keep what other jobs added (emails found, drafts, approvals) and update the same record in place,
                # so an email job running alongside this search does not lose its work
                for k, v in old.items():
                    r.setdefault(k, v)
                r["status"] = status
                r["updated"] = now()
                r.pop("run_id", None)
                old.update(r)
                continue
            else:
                status = "contacted" if is_contacted(r, idx) else "new"
                r["first_seen"] = now()
                if status == "new":
                    if counts_toward(r, c["icp"]):
                        new_count[r["lane"]] += 1
                    new_keys.append(r["key"])
            r["status"] = status
            r["updated"] = now()
            leads[r["key"]] = r
        kept = {r["key"] for r in ordered if leads.get(r["key"]) is r}
        for k in [k for k, l in leads.items() if l.get("run_id") == run_id and k not in kept]:
            del leads[k]  # progress saves that the final pick replaced with better people
        for lane in LANES:
            if lane in which:
                rows = [r for r in leftovers[lane] if r["key"] not in leads]
                if lane == "hiring":
                    # hiring and companies runs share this pool: keep what the other kind left waiting
                    other = [r for r in pooled["hiring"] if (r.get("source") == "companies") != comp_run and r["key"] not in leads]
                    rows += other
                pool_put(cid, pk(lane), rows)
        c["last_run"] = now()
        data["runs"][cid] = [x for x in data["runs"].get(cid, []) if x.get("run_id") != run_id]
        data["runs"].setdefault(cid, []).insert(0, {"date": now(), "lanes": which, "found": found, "new": new_count,
                                                    "log": log_lines[-40:], "run_id": run_id})
        data["runs"][cid] = data["runs"][cid][:30]
        save()
        for lane, label, more in (("podcast", "podcast guests and speakers", "add podcast or event topics, add countries or look back further"),
                                  ("hiring", "companies in the ICP" if comp_run else "hiring companies",
                                   "run again later, each run writes new searches" if comp_run else "add hiring roles or countries")):
            if lane not in which:
                continue
            if new_count[lane] < target[lane]:
                log(f"{label.capitalize()}: {new_count[lane]} new of the {target[lane]} wanted. To find more, {more}")
            else:
                log(f"{label.capitalize()}: hit the target of {target[lane]} new"
                    + (f" ({held_back[lane]} more kept waiting for the next run, at no extra cost)" if held_back[lane] else ""))
        for run_rec in data["runs"][cid][:1]:
            run_rec["target"] = target
        names = {"podcast": "podcast guests and speakers", "hiring": "companies"}
        if c["icp"].get("segments"):
            new_rows = [leads[k] for k in new_keys if k in leads]
            np_ = sum(1 for r in new_rows if r.get("segment") == "partner")
            nb_ = sum(1 for r in new_rows if r.get("segment") == "buyer")
            log(f"Of the new people: {np_} potential partners (listed first), {nb_} potential buyers such as utilities "
                f"and operators, {len(new_rows) - np_ - nb_} not sure, check before approving")
        if "hiring" in which:
            new_rows = [leads[k] for k in new_keys if k in leads and leads[k]["lane"] == "hiring"]
            if any(r.get("role_mix") for r in new_rows):
                mix = {m: sum(1 for r in new_rows if r.get("role_mix") == m) for m in ("both", "pipeline", "content")}
                log(f"Of the new companies: {mix['both']} hiring for content and pipeline (listed first), "
                    f"{mix['pipeline']} pipeline only, {mix['content']} content only")
        if "podcast" in which and c["icp"].get("hiring_roles"):
            pk = [k for k in new_keys if k in leads and leads[k]["lane"] == "podcast"]
            if pk:
                threading.Thread(target=auto_check_hiring, args=(cid, pk), daemon=True).start()
                log(f"Checking the careers pages of {len(pk)} new {'speaker' if len(pk) == 1 else 'speakers'}' companies for live jobs in the background. "
                    "Matches move to the Speaker hiring tab")
        log("Done. New: " + ", ".join(f"{new_count[l]} {names[l]}" for l in LANES if l in which))
    except Exception as e:  # noqa: BLE001
        import traceback
        traceback.print_exc()
        log(f"Run stopped by an error ({type(e).__name__}: {e}). People saved before it are still in the list")
    finally:
        try:
            run_summary(cid, which, new_count, log)
            keep_full_log(cid, run_id, which, log_lines)
        except Exception as e:  # noqa: BLE001
            print(f"summary error: {e}", flush=True)
        RUNS[cid]["running"] = False
        # Speaker hiring in one press (dg, 30 Dec 2026): a companies run goes straight on to a podcast and speaker run.
        # That run searches every show for people at the companies just found (newest first), then checks each
        # speaker's careers page, so the speakers at hiring companies land in the Speaker hiring tab.
        if chain_speakers and new_count.get("hiring") and not RUNS.get(cid, {}).get("stop") \
                and os.environ.get("CHAIN_SPEAKERS", "1") != "0":
            log_lines.append(f"{time.strftime('%H:%M:%S')} Next: looking for podcast guests and speakers at these "
                             f"{new_count['hiring']} companies and checking who is hiring. This starts now as its own run")
            threading.Thread(target=do_run, args=(cid, ["podcast"], amount, None, preset), daemon=True).start()


POOL_DAYS = 30


def pool_take(cid, lane, idx, leads):
    """People or companies kept from earlier runs that are still new. Old entries drop off after 30 days."""
    data = load()
    pool = data.setdefault("pool", {}).setdefault(cid, {}).get(lane, [])
    cutoff = time.time() - POOL_DAYS * 86400
    keep = []
    for r in pool:
        try:
            t = calendar.timegm(time.strptime(r.get("pooled", now()), "%Y-%m-%dT%H:%M:%SZ"))
        except ValueError:
            t = time.time()
        if t >= cutoff and r["key"] not in leads and not is_contacted(r, idx):
            keep.append(r)
    return keep


def pool_put(cid, lane, rows):
    """Keep the leftovers of a run (good fits over the target, and anyone not scored yet) for the next run."""
    data = load()
    by = {r["key"]: r for r in rows}
    data.setdefault("pool", {}).setdefault(cid, {})[lane] = [
        {**{k: v for k, v in r.items() if k not in ("status", "run_id")}, "pooled": r.get("pooled") or now()}
        for r in list(by.values())[:int(os.environ.get("POOL_MAX", "1500"))]]
    save()


def run_summary(cid, which, new_count, log):
    """One line on time and spend, so every run can be compared."""
    r = RUNS.get(cid, {})
    t0 = calendar.timegm(time.strptime(r["started"], "%Y-%m-%dT%H:%M:%SZ")) if r.get("started") else time.time()
    mins = (time.time() - t0) / 60
    search = r.get("search")
    spent = search.spent if search else 0.0
    rounds = search.round if search else 0
    parts = [f"took {mins:.1f} min"]
    if "podcast" in which:
        if r.get("t_podcast"):
            parts.append(f"podcast lane {(r['t_podcast'] - t0) / 60:.1f} min")
        parts.append(f"event search {rounds} rounds, ${spent:.2f}")
        if new_count.get("podcast"):
            parts.append(f"${spent / new_count['podcast']:.2f} event spend per new person")
    parts.append("new: " + ", ".join(f"{n} {l}" for l, n in new_count.items() if l in which))
    log("Summary: " + "; ".join(parts) + ". AI reading and scoring add a few cents a person on top")


def keep_full_log(cid, run_id, which, lines, partial=False):
    """Keep the whole log of the run, including stopped ones, for the run log link. partial: the run is still going."""
    data = load()
    runs = data["runs"].setdefault(cid, [])
    rec = next((x for x in runs if x.get("run_id") == run_id), None)
    if not rec:
        rec = {"date": now(), "lanes": which, "run_id": run_id, "stopped": True}
        runs.insert(0, rec)
    rec["partial"] = bool(partial)
    rec["full_log"] = list(lines)[-600:]
    data["runs"][cid] = runs[:30]
    save()


def mark_cut_short_runs():
    """At start up: a run still marked as in progress was cut short by the restart (a deploy or a crash). Say so in its log."""
    data = load()
    changed = False
    for runs in data.get("runs", {}).values():
        for r in runs:
            if r.get("partial"):
                r["partial"] = False
                r["stopped"] = True
                r.setdefault("full_log", []).append(
                    "The app restarted during this run (a deploy, or the server ran out of memory), so the run stopped here. "
                    "Everyone scored 7+ up to the last save was kept. Run it again to carry on, the leftovers come back first")
                changed = True
    if changed:
        save()


def logs_token():
    import hashlib
    seed = os.environ.get("HOOK_SECRET") or ADMIN_KEY or app.secret_key or "guest-finder"
    return hashlib.sha256(("run-logs:" + str(seed)).encode()).hexdigest()[:24]


@app.get("/logs/<token>")
def run_logs(token):
    """The last runs' full logs as plain text, at a private address, so they can be shared to check speed and cost."""
    if not hmac.compare_digest(token, logs_token()):
        return Response("Not found", status=404)
    data = load()
    rows = []
    for cid, runs in data.get("runs", {}).items():
        name = data["clients"].get(cid, {}).get("name", cid)
        for r in runs[:5]:
            rows.append((r.get("date", ""), name, r))
    rows.sort(key=lambda x: x[0], reverse=True)
    out = []
    for date, name, r in rows[:int(request.args.get("n", "6"))]:
        out.append(f"===== {name} | {date} | lanes {', '.join(r.get('lanes') or [])} | new {r.get('new', {})}"
                   + (" | still running" if r.get("partial") and RUNS.get(cid, {}).get("running")
                      else " | stopped" if r.get("stopped") else ""))
        out += r.get("full_log") or r.get("log") or []
        out.append("")
    return Response("\n".join(out) or "No runs yet", mimetype="text/plain")


def lookup_token():
    import hashlib
    seed = os.environ.get("HOOK_SECRET") or ADMIN_KEY or app.secret_key or "guest-finder"
    return hashlib.sha256(("lead-lookup:" + str(seed)).encode()).hexdigest()[:24]


LOOKUP_STATUS = {"new": "New, not sent yet", "awaiting": "Waiting for client approval", "approved": "Client approved, not sent yet",
                 "ready": "Email written, not sent yet", "no_email": "No email found", "contacted": "Sent",
                 "exported": "Exported", "skipped": "Skipped"}


_DEAL_TITLE = re.compile(r"transaction|\btas\b|diligence|quality of earnings|\bqoe\b|m ?& ?a\b|merger|acquisition|valuation|\bdeals?\b|"
                         r"corporate finance|capital markets|financial advisory|investment banking|restructur|\bexit|buy ?side|sell ?side|private equity", re.I)
_JUNIOR_TITLE = re.compile(r"analyst|\bassociate\b(?!.*(partner|director))|\bstaff\b|intern|coordinator|assistant", re.I)


def _is_deal_title(t):
    return bool(t) and bool(_DEAL_TITLE.search(t)) and not _JUNIOR_TITLE.search(t)


def _firm_count_key(company):
    c = re.sub(r"\(.*?\)", " ", (company or "").lower()).replace("&", " ")
    c = re.sub(r"\b(llp|llc|pllc|ps|pc|cpas?|inc|ltd|co|company|group|advisors?|advisory|and|the|us|usa)\b", " ", c)
    return re.sub(r"[^a-z0-9]", "", c)


@app.get("/seen/<token>")
def seen_list(token):
    """Everyone a client already has, and every page they were found on, as plain text at the same private address as
    the lookup. The scheduled lead runs read it once at the start, so they skip known people and pages already read."""
    if not hmac.compare_digest(token, lookup_token()):
        return Response("Not found", status=404)
    want = (request.args.get("client") or "").strip().lower()
    data = load()
    cids = [cid for cid, c in data["clients"].items() if not want or c["name"].strip().lower() == want]
    if not cids:
        return Response("No client by that name", status=404, mimetype="text/plain")
    names, pages, firms = {}, set(), {}
    for cid in cids:
        for l in data["leads"].get(cid, {}).values():
            if l.get("lane") in PERSON_LANES and l.get("name"):
                names.setdefault(norm(l["name"]), " | ".join([l["name"], l.get("company", "") or "no firm",
                    l.get("title", "") or "no title", "added " + ((l.get("first_seen") or "")[:10] or "unknown")]))
                fk = _firm_count_key(l.get("company", ""))
                if fk:
                    fc = firms.setdefault(fk, {"name": l.get("company", ""), "all": 0, "deal": 0, "since29": 0})
                    fc["all"] += 1
                    fc["deal"] += 1 if _is_deal_title(l.get("title", "")) else 0
                    fc["since29"] += 1 if (l.get("first_seen") or "") >= "2026-12-29" else 0
            for ev in l.get("evidence") or []:
                if ev.get("url"):
                    pages.add(ev["url"].split("#")[0])
        for e in data["contacted"].get(cid, []):
            if e.get("name"):
                names.setdefault(e["name"], e["name"] + (f" | {e['company']}" if e.get("company") else ""))
    # people already leads for another client: one person never gets two podcast invites from us
    for ocid, leads in data["leads"].items():
        if ocid in cids:
            continue
        oname = data["clients"].get(ocid, {}).get("name", "")
        for l in leads.values():
            if l.get("lane") in PERSON_LANES and l.get("name"):
                names.setdefault(norm(l["name"]), f"{l['name']} | {l.get('company', '')} | lead for {oname}".replace(" |  |", " |"))
    out = [f"NAMES ALREADY IN THE GUEST FINDER (THIS CLIENT OR ANOTHER) OR CONTACTED ({len(names)}), one per line as "
           "name | firm | title | added date (this client's leads), or name | firm (contacted), or name | firm | lead for another client:"]
    out += sorted(names.values(), key=str.lower)
    out += ["", f"FIRM COUNTS FOR THIS CLIENT ({len(firms)} firms), one per line as firm | people in total | deal people "
            "(title shows TAS, due diligence, QoE, M&A, valuation or transaction work) | added since 29 December 2026:"]
    out += [f"{f['name']} | {f['all']} | {f['deal']} | {f['since29']}" for f in sorted(firms.values(), key=lambda f: (-f["all"], f["name"].lower()))]
    out += ["", f"SOURCE PAGES ALREADY READ ({len(pages)}):"] + sorted(pages)
    return Response("\n".join(out), mimetype="text/plain")


@app.get("/lookup/<token>")
def lead_lookup(token):
    """Is this person or company already in the guest finder, for any client? Plain text at a private address,
    so Claude can check before a fit check or call sheet: what they are, which client, status, score and where we found them."""
    if not hmac.compare_digest(token, lookup_token()):
        return Response("Not found", status=404)
    qs = [q.strip().lower() for q in re.split(r"[;\n]", request.args.get("q") or "") if len(q.strip()) >= 2]
    if not qs:
        return Response("Add ?q= with a name, company, website or email. Separate several with ;", mimetype="text/plain")
    data = load()
    out = []
    for q in qs:
        dom = q.split("@", 1)[1] if "@" in q else ""
        q_dom = norm_domain(q) if "." in q and " " not in q else ""
        hits = []
        for cid, leads in data["leads"].items():
            cname = data["clients"].get(cid, {}).get("name", cid)
            for l in leads.values():
                hay = [l.get("name", ""), l.get("company", ""), l.get("domain", ""), l.get("website", "")]
                hay += [p.get(k, "") for p in l.get("contacts", []) for k in ("email", "name")]
                hay = [str(h).lower() for h in hay if h]
                ldom = (l.get("domain") or "").lower()
                if any(q in h for h in hay) or (dom and dom == ldom) or (q_dom and q_dom == ldom):
                    hits.append((cname, l, cid))
        hits.sort(key=lambda x: -(x[1].get("score") or 0))
        out.append(f"=== {q}: {len(hits)} {'match' if len(hits) == 1 else 'matches'} in the guest finder")
        for cname, l, lcid in hits[:15]:
            kind = ("Lookalike company" if l.get("source") == "companies" else lead_kind(l))
            if l.get("name"):
                who = l["name"] + (f", {l['title']}" if l.get("title") else "") + (f" at {l['company']}" if l.get("company") else "")
            else:
                who = l.get("company") or l.get("domain") or ""
            bits = [f"Client: {cname}", kind, who + (f" ({l['domain']})" if l.get("domain") else ""),
                    "Status: " + LOOKUP_STATUS.get(l.get("status"), l.get("status") or "")
                    + (f" on {l['sent'][:10]}" if isinstance(l.get("sent"), str) else "")]
            if l.get("score") is not None:
                why_s = "; ".join(f"{r.get('label')} {r.get('points')}/{r.get('max')}: {r.get('note')}"
                                  if r.get("max") else f"{r.get('label')}: {r.get('note')}"
                                  for r in (l.get("score_reasons") or [])[:10])
                bits.append(f"Score {round(l['score'], 1)} of 10" + (f" (why: {why_s})" if why_s else ""))
            if l.get("first_seen"):
                bits.append(f"Found {l['first_seen'][:10]}")
            if l.get("replied"):
                bits.append("Replied")
            if l.get("approval"):
                bits.append("Client approval: " + l["approval"])
            sig = _buying_signal(l)
            if sig and sig != "No buying signal":
                ev = l.get("signal_event") or ""
                if not ev and (l.get("fit_note") or "").lower().startswith("signal:"):
                    ev = l["fit_note"].split(".", 1)[0][7:].strip()
                bits.append(f"BUYING SIGNAL: {sig}" + (f" ({ev})" if ev and ev.lower() != sig.lower() else "")
                            + ". Internal only: use it on the call, never say how we know")
            if l.get("fit_note"):
                bits.append("Fit note: " + l["fit_note"][:300])
            if l.get("hiring_for"):
                bits.append(f"Hiring for {l['hiring_for']}")
            if l.get("group"):
                bits.append(f"Group: {l['group']}")
            why = why_line(dict(l, company="", title=""), data["clients"].get(lcid, {}).get("icp", {}), "")
            if why and l.get("lane") in PERSON_LANES:
                bits.append("Where: " + why.rstrip("."))
            emails = [p.get("email") for p in l.get("contacts", []) if p.get("email")]
            if emails:
                bits.append("Emails: " + ", ".join(emails[:4]))
            out.append(" | ".join(bits))
        sent = []
        for cid, lst in data.get("contacted", {}).items():
            cname = data["clients"].get(cid, {}).get("name", cid)
            for e in lst:
                hay = " ".join(str(e.get(k, "")) for k in ("email", "name", "company", "domain")).lower()
                if q in hay or (dom and dom == e.get("domain")) or (q_dom and q_dom == e.get("domain")):
                    sent.append(f"Already contacted for {cname}: " + ", ".join(str(e[k]) for k in ("name", "email", "company")
                                                                         if e.get(k)) + f" ({e.get('source', '')}, {str(e.get('date', ''))[:10]})")
        out += sent[:10]
        if not hits and not sent:
            out.append("Not in the guest finder and never contacted")
        out.append("")
    return Response("\n".join(out), mimetype="text/plain")


@app.get("/api/lookup-url")
def lookup_url():
    return jsonify(url=request.host_url.rstrip("/").replace("http://", "https://") + f"/lookup/{lookup_token()}")


# ------------------------------------------------------------------ import leads found outside the app

def import_token():
    """The secret part of the import address, so only dg's scheduled lead runs can post to it."""
    import hashlib
    seed = os.environ.get("HOOK_SECRET") or ADMIN_KEY or app.secret_key or "guest-finder"
    return hashlib.sha256(("lead-import:" + str(seed)).encode()).hexdigest()[:24]


def _engagement_kind(label):
    t = (label or "").lower()
    if any(w in t for w in ("podcast", "episode")):
        return "guest"
    if any(w in t for w in ("article", "piece", "blog", "column", "newsletter", "white paper", "byline", "journal", "post")):
        return "article"
    return "event"


def slice_of(file_name):
    """The run's slice from a scheduled run's file name: 2026-12-28_PH_Podcasts.csv gives Podcasts."""
    base = re.sub(r"\.(csv|xlsx)$", "", os.path.basename(file_name or ""), flags=re.I)
    parts = [x for x in base.split("_") if x]
    if len(parts) >= 3 and re.match(r"20\d\d-\d\d-\d\d$", parts[0]):
        return " ".join(parts[2:])[:40]
    return ""


def import_rows(cid, rows, source_name):
    """Turn rows from a lead file (the scheduled TradeGauge runs, or any CSV with a name and firm) into podcast lane
    leads for this client, so they go through Find emails, Write emails and Send like everyone else.
    Anyone already in the guest finder at the same firm, for any client, or already contacted, is left out."""
    data = load()
    leads = data["leads"].setdefault(cid, {})
    idx = contacted_index(cid)
    known = {}
    for ls in data["leads"].values():
        for l in ls.values():
            if l.get("lane") in PERSON_LANES and l.get("name"):
                known.setdefault(norm(l["name"]), []).append((norm_company(l.get("company", "")), norm_domain(l.get("domain", ""))))
    skipped = {"already in the guest finder": 0, "already contacted": 0, "no name or firm": 0, "duplicate in file": 0}
    added, seen = [], set()
    today = time.strftime("%Y-%m-%d")
    for raw in rows:
        first = _col(raw, "first_name", "firstname")
        last = _col(raw, "last_name", "lastname")
        name = _col(raw, "full_name", "name") or f"{first} {last}".strip()
        company = _col(raw, "firm", "company", "company_name")
        domain = norm_domain(_col(raw, "domain", "website", "company_domain"))
        if not name or not (company or domain):
            skipped["no name or firm"] += 1
            continue
        key = "p:" + norm(name)
        if key in seen:
            skipped["duplicate in file"] += 1
            continue
        seen.add(key)
        same_firm = [h for h in known.get(norm(name), [])
                     if (not h[0] and not h[1]) or (company and h[0] == norm_company(company)) or (domain and h[1] == domain)]
        old = leads.get(key)
        if old and old.get("source") == "import" and old.get("status") == "uploaded":
            # the same person imported again: fill in what the new file adds (talk, podcast, opening line, email)
            # and keep what was there, including any score or written email
            eng = _col(raw, "engagement", "engagement_name")
            if eng and not old.get("evidence"):
                topic, date, url = _col(raw, "topic", "talk_topic"), _col(raw, "engagement_date"), _col(raw, "source_url", "source")
                label = eng + (f" on {topic}" if topic and topic.lower() not in eng.lower() else "")
                kind = _engagement_kind(label)
                old["evidence"] = [{"label": label, "url": url, "date": date, "kind": kind}]
                old["last_seen"] = date
                old["shows"], old["events"], old["posts"] = int(kind == "guest"), int(kind == "event"), int(kind == "article")
            for f, cols in (("opening_line", ("opening_line",)), ("send_after", ("send_after",)), ("recency", ("recency",)),
                            ("title", ("title",)), ("domain", ("domain", "website"))):
                v = _col(raw, *cols)
                if v and not old.get(f):
                    old[f] = norm_domain(v) if f == "domain" else v
            email = _col(raw, "email", "email_address", "work_email").lower()
            if email and "@" in email and not any(p.get("email") for p in old.get("contacts", [])):
                old["contacts"] = [{"email": email, "name": old["name"], "title": old.get("title", ""), "provider": "Imported"}]
            if _col(raw, "recontact").lower() in ("yes", "y", "true", "1"):
                old["recontact"] = True
            old["updated"] = now()
            skipped["updated, already uploaded"] = skipped.get("updated, already uploaded", 0) + 1
            continue
        if key in leads or same_firm:
            skipped["already in the guest finder"] += 1
            continue
        if norm(name) in idx["name"] or excluded_person(data["clients"][cid]["name"], {"lane": "podcast", "name": name, "company": company, "domain": domain}):
            skipped["already contacted"] += 1
            continue
        eng = _col(raw, "engagement", "engagement_name")
        topic = _col(raw, "topic", "talk_topic")
        date = _col(raw, "engagement_date")
        url = _col(raw, "source_url", "source")
        label = eng + (f" on {topic}" if topic and topic.lower() not in eng.lower() else "")
        kind = _engagement_kind(label)
        lead = {
            "lane": "podcast", "key": key, "source": "import", "name": name, "title": _col(raw, "title"),
            "company": company, "domain": domain,
            "shows": 1 if eng and kind == "guest" else 0, "events": 1 if eng and kind == "event" else 0,
            "posts": 1 if eng and kind == "article" else 0, "last_seen": date,
            "evidence": [{"label": label, "url": url, "date": date, "kind": kind}] if eng else [],
            "checks": {"title": "imported"}, "score": 7.0,
            "opening_line": _col(raw, "opening_line"), "send_after": _col(raw, "send_after"),
            "country": _col(raw, "country"), "hq": _col(raw, "state_or_province", "hq", "state"),
            "firm_type": _col(raw, "firm_type"), "firm_size": _col(raw, "firm_size"), "est_staff": _col(raw, "est_staff"),
            "recency": _col(raw, "recency"),
            # where the lead came from; the job ad stays here and never reaches the email writer
            "imported": {"group": _col(raw, "group"), "file": source_name, "date": today, "slice": slice_of(source_name),
                         "job_title": _col(raw, "job_title"), "job_url": _col(raw, "job_url"), "job_posted": _col(raw, "job_posted")},
            # why the run picked them: shown on the card, never written into the email
            "signal": _col(raw, "signal") or (_col(raw, "group") if _col(raw, "group") in ("Speaker hiring", "Hiring") else ""),
            "fit_note": _col(raw, "fit_note"),
            **signal_from_note(_col(raw, "fit_note")),
            # imports wait in Uploaded: scored, emails found and written there, then moved to Ready to send by hand
            "status": "uploaded", "first_seen": now(), "updated": now(), "notes": "",
        }
        if (data["clients"][cid].get("icp") or {}).get("needs_approval"):
            lead["status"] = "new"  # clients who approve every person (SitePro): into New, ready for Send all for approval
        g = lead["imported"]["group"].lower()
        if g and data["clients"][cid]["name"].strip().lower() == "tradegauge":
            lead["group"] = ("Valuation firms" if "valuation" in g or lead["firm_type"].lower() == "valuation"
                             else "Lenders" if "lender" in g else "CPA firms")
        elif g:
            lead["group"] = lead["imported"]["group"].strip()[:40]  # other clients: the file's own group, e.g. a run's slice
        # a file that already has a good email (e.g. an old Instantly export) skips Find emails and its credits
        email = _col(raw, "email", "email_address", "work_email").lower()
        if email and "@" in email and email not in idx["email"]:
            lead["contacts"] = [{"email": email, "name": name, "title": lead["title"], "provider": "Imported"}]
        # people emailed before from another campaign: Instantly must not skip them as already in the workspace
        if _col(raw, "recontact").lower() in ("yes", "y", "true", "1"):
            lead["recontact"] = True
        leads[key] = lead
        known.setdefault(norm(name), []).append((norm_company(company), domain))
        added.append(lead)
    save()
    if added:
        threading.Thread(target=score_uploaded, args=(cid, [l["key"] for l in added]), daemon=True).start()
        threading.Thread(target=auto_check_hiring, args=(cid, [l["key"] for l in added]), daemon=True).start()
    return {"added": len(added), "skipped": skipped,
            "preview": [{"name": l["name"], "title": l["title"], "company": l["company"], "group": l["imported"]["group"]}
                        for l in added[:8]]}


_MONTHS = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}


def _sortable_date(v):
    """Turn the dates leads carry ("2026-11-05", "5 Nov 2026", "November 2026", "2026") into YYYY-MM-DD for sorting."""
    v = str(v or "").strip().lower()
    m = re.search(r"(20\d\d)-(\d\d)(?:-(\d\d))?", v)
    if m:
        return f"{m.group(1)}-{m.group(2)}-{m.group(3) or '01'}"
    y = re.search(r"\b(20\d\d)\b", v)
    if not y:
        return ""
    mon = next((n for k, n in _MONTHS.items() if re.search(r"\b" + k, v)), 1)
    d = re.search(r"\b(\d{1,2})(?:st|nd|rd|th)?\b(?!\d)", v.replace(y.group(1), ""))
    return f"{y.group(1)}-{mon:02d}-{int(d.group(1)) if d and int(d.group(1)) <= 31 else 1:02d}"


def recency_key(l):
    """Most recent first: the day we found them, then the date of their talk, episode or post, then score."""
    ev = max([_sortable_date(e.get("date")) for e in (l.get("evidence") or [])] + [_sortable_date(l.get("last_seen"))])
    return ((l.get("first_seen") or "")[:10], ev, l.get("score") or 0)


def tab_of(l):
    """Which list a lead shows in: uploads from earlier campaigns (recontacts) get their own Past contacts tab,
    apart from the scheduled runs' uploads."""
    if l["status"] == "new" and l.get("source") == "import" and (l.get("imported") or {}).get("slice"):
        # clients who approve every person (SitePro) get run leads in New; show them with the other run leads
        # (dg, 30 Dec 2026). Their status stays new, so Send all for approval still picks them up
        return "runs"
    if l["status"] == "uploaded":
        if l.get("recontact"):
            return "past"
        # the nightly scheduled runs name their files DATE_CLIENT_SLICE.csv, so their leads carry a slice;
        # lists uploaded by hand (CSVs, earlier campaigns) do not, and stay in Uploaded (dg, 29 Dec 2026)
        if l.get("source") == "import" and (l.get("imported") or {}).get("slice"):
            return "runs"
    return l["status"]


def score_uploaded(cid, keys):
    """Score freshly imported leads against the client's ICP, in the background, in batches of 200."""
    for i in range(0, len(keys), 200):
        while RUNS.get(side(cid), {}).get("running"):
            time.sleep(20)  # wait for any email job on this client to finish
        do_rescore(cid, "podcast", keys[i:i + 200])
        auto_skip_low(cid, keys[i:i + 200])


# Off by default (28 Dec 2026): the nightly runs already check every row against the ICP, and the app's own score
# skipped strong Skyrelis leads (Eudia, Spellbook, Ironclad) at 2 out of 10. Set AUTO_SKIP_UNDER in Render to turn it on.
AUTO_SKIP_UNDER = float(os.environ.get("AUTO_SKIP_UNDER", "0"))


def signal_from_group_v1():
    """Older run files put "Speaker hiring" or "Hiring" in Group instead of Signal. Copy it to Signal so the
    Speaker hiring filter finds them (29 Dec 2026)."""
    data = load()
    n = 0
    for leads in data["leads"].values():
        for l in leads.values():
            g = l.get("group") or (l.get("imported") or {}).get("group") or ""
            if not l.get("signal") and g in ("Speaker hiring", "Hiring"):
                l["signal"] = g
                n += 1
    if n:
        save()
        print(f"SIGNAL copied from Group on {n} leads", flush=True)


def restore_auto_skipped_v1():
    """Put every import the auto skip moved to Skipped back into Uploaded (or New for clients who approve)."""
    data = load()
    if data.get("restore_auto_skipped_v1") == 1:
        return
    for cid, leads in data.get("leads", {}).items():
        approve = bool((data["clients"].get(cid, {}).get("icp") or {}).get("needs_approval"))
        for l in leads.values():
            if l.get("status") == "skipped" and "on import" in (l.get("skip_reason") or ""):
                l["status"] = "new" if approve else "uploaded"
                l.pop("skip_reason", None)
    data["restore_auto_skipped_v1"] = 1
    save()


def auto_skip_low(cid, keys):
    """Imports that score under 4 move straight to Skipped, so Uploaded only holds people worth reading."""
    leads = load()["leads"].get(cid, {})
    if not os.environ.get("ANTHROPIC_API_KEY"):
        return 0  # scores without the AI judgment run low, so they are not a fair reason to skip anyone
    scored = [leads[k]["score"] for k in keys if k in leads and isinstance(leads[k].get("score"), (int, float))]
    if len(scored) >= 10 and sum(x < AUTO_SKIP_UNDER for x in scored) > 0.8 * len(scored):
        return 0  # almost the whole file under 4 means the scoring went wrong (AI out of credit), not the leads
    if AUTO_SKIP_UNDER <= 0:
        return 0
    n = 0
    for k in keys:
        l = leads.get(k)
        if l and l["status"] in ("uploaded", "new") and l.get("source") == "import" \
                and isinstance(l.get("score"), (int, float)) and l["score"] < AUTO_SKIP_UNDER \
                and l.get("ai_read"):  # never skip on a rules only score, e.g. when Anthropic is out of credit
            l["status"], l["updated"] = "skipped", now()
            l["skip_reason"] = f"Scored {l['score']:.1f} on import, under {AUTO_SKIP_UNDER:g}"
            n += 1
    if n:
        save()
    return n


def _rows_from_request():
    """Rows from a JSON body ({"rows": [...]}), a CSV body, or an uploaded CSV file."""
    f = request.files.get("file")
    if f:
        return list(csv.DictReader(io.StringIO(f.read().decode("utf-8-sig", "replace")))), f.filename
    body = request.get_json(silent=True)
    if isinstance(body, dict) and isinstance(body.get("rows"), list):
        return [r for r in body["rows"] if isinstance(r, dict)], body.get("file") or "posted rows"
    text = request.get_data(as_text=True) or ""
    return list(csv.DictReader(io.StringIO(text.lstrip("\ufeff")))), request.args.get("file") or "posted CSV"


@app.post("/import/<token>")
def import_hook(token):
    """Private address the scheduled lead runs post to: POST a CSV or {"rows": [...]} with ?client=TradeGauge."""
    if not hmac.compare_digest(token, import_token()):
        return Response("Not found", status=404)
    want = (request.args.get("client") or (request.get_json(silent=True) or {}).get("client") or "").strip().lower()
    cid = next((k for k, c in load()["clients"].items() if c.get("name", "").lower() == want), None)
    if not cid:
        return jsonify(error="Add ?client= with the client's name as it shows in the guest finder"), 400
    rows, name = _rows_from_request()
    if not rows:
        return jsonify(error="No rows found. Send a CSV or a JSON body with a rows list"), 400
    cname = load()["clients"][cid]["name"]
    try:
        store.archive_import(cname, name, rows)  # kept as sent, so the file can be loaded again in one press
    except Exception as e:  # noqa: BLE001
        print(f"IMPORT archive failed: {e}", flush=True)
    out = import_rows(cid, rows, name)
    saved = store.save()
    return jsonify(client=cname, saved=bool(saved),
                   **({"warning": "Leads were added but NOT saved to disk. Tell dg: they will be lost on the next deploy"}
                      if not saved else {}), **out)


@app.post("/api/clients/<cid>/reimport")
def reimport_archive(cid):
    """Load every lead file the nightly runs ever sent for this client again. People already in the app are
    skipped as usual, so this only brings back what is missing."""
    c = client_or_404(cid)
    files = store.archived_imports(c["name"])
    if not files:
        return jsonify(error="No saved lead files for this client yet. Files are kept from this update on"), 400
    added, skipped = 0, 0
    for f in files:
        r = import_rows(cid, f.get("rows") or [], f.get("file") or "saved file")
        added += r["added"]
        skipped += sum(r["skipped"].values())
    return jsonify(files=len(files), added=added, skipped=skipped, saved=bool(store.save()))


@app.post("/api/clients/<cid>/import")
def import_upload(cid):
    client_or_404(cid)
    rows, name = _rows_from_request()
    if not rows:
        return jsonify(error="Choose a CSV lead file"), 400
    return jsonify(**import_rows(cid, rows, name))


@app.get("/api/import-url")
def import_url():
    return jsonify(url=request.host_url.rstrip("/").replace("http://", "https://") + f"/import/{import_token()}")


@app.get("/api/logs-url")
def logs_url():
    return jsonify(url=request.host_url.rstrip("/").replace("http://", "https://") + f"/logs/{logs_token()}")


@app.post("/api/clients/<cid>/run")
def run(cid):
    client_or_404(cid)
    which = (request.get_json(silent=True) or {}).get("lanes") or list(LANES)
    which = [w for w in which if w in LANES or w == "companies"]
    if "companies" in which and "hiring" in which:
        return jsonify(error="Run hiring companies and companies in the ICP one at a time"), 400
    body = request.get_json(silent=True) or {}
    amount = body.get("amounts") or body.get("amount")
    if amount is not None:
        vals = amount.values() if isinstance(amount, dict) else [amount]
        try:
            vals = [int(v) for v in vals]
        except (TypeError, ValueError):
            vals = [0]
        if any(v not in AMOUNTS for v in vals):
            return jsonify(error="Pick 20, 50, 100, 250, 500 or 1000"), 400
        amount = {k: int(v) for k, v in amount.items() if k in LANES or k in ("companies", "signals")} if isinstance(amount, dict) else int(amount)
    like = [str(x).strip() for x in (body.get("like") or []) if str(x).strip()][:40]
    if like:
        which = ["companies"]
    rel = relevant_signals(client_or_404(cid))
    signals = [k for k in (body.get("signals") or []) if k in lanes.SIGNALS and k in rel]
    if body.get("signals") is not None:
        if not signals:
            return jsonify(error="Tick at least one signal"), 400
        which = ["companies"]
        if isinstance(amount, dict) and "signals" in (body.get("amounts") or {}):
            amount = {"companies": int(body["amounts"]["signals"])}
        with store._lock:  # remember the ticks, so the daily run looks for the same signals
            load()["clients"][cid]["icp"]["signals"] = signals
            save()
    preset = body.get("preset") or None
    presets = client_or_404(cid)["icp"].get("presets") or {}
    if presets and preset not in presets:
        return jsonify(error="Pick " + " or ".join(p["label"] for p in presets.values()) + " first"), 400
    if RUNS.get(cid, {}).get("running"):
        return jsonify(error="A run is already going for this client"), 409
    t = threading.Thread(target=do_run, args=(cid, which, amount, like, preset, signals or None), daemon=True)
    t.start()
    return jsonify(started=True)


@app.get("/api/clients/<cid>/run")
def run_status(cid):
    client_or_404(cid)
    r = RUNS.get(cid, {"running": False, "log": []})
    sd = RUNS.get(side(cid), {"running": False, "log": []})
    return jsonify(running=r["running"], log=r["log"][-60:], side_running=sd["running"], side_log=sd["log"][-30:],
                   history=load()["runs"].get(cid, [])[:10])


def new_last_7_days(cid):
    """New leads first seen in the last 7 days, per lane."""
    cut = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 7 * 86400))
    out = {lane: 0 for lane in LANES}
    for l in load()["leads"].get(cid, {}).values():
        if l.get("lane") in out and (l.get("first_seen") or "") >= cut:
            out[l["lane"]] += 1
    return out


def daily_amounts(c):
    """Each day's amount: a seventh of the weekly goal, plus catch up if the last 7 days fell short."""
    got = new_last_7_days(c["id"])
    out = {}
    for lane in LANES:
        goal = int(c["icp"].get(f"weekly_goal_{lane}") or 0)
        if goal <= 0:
            out[lane] = target_for(c["icp"], lane)
            continue
        daily_max = int(os.environ.get("DAILY_MAX", "150"))
        out[lane] = min(daily_max, max(-(-goal // 7), min(goal, goal - got[lane])))
    return out


def daily_loop():
    while True:
        time.sleep(int(os.environ.get("AUTO_CHECK_SECONDS", "1800")))
        try:
            for c in list(load()["clients"].values()):
                if not c["icp"].get("auto_daily") or RUNS.get(c["id"], {}).get("running"):
                    continue
                last = c.get("last_run") or ""
                if not last or time.time() - calendar.timegm(time.strptime(last, "%Y-%m-%dT%H:%M:%SZ")) > 86400:
                    presets = list((c["icp"].get("presets") or {}).keys())
                    # a client with several ICPs takes turns, one ICP a day
                    do_run(c["id"], list(LANES), daily_amounts(c),
                           preset=presets[int(time.time() // 86400) % len(presets)] if presets else None)
        except Exception as e:  # noqa: BLE001
            print(f"AUTO loop error: {e}", flush=True)


# what counts as running low, before anything actually runs out
LOW = {"Apify": float(os.environ.get("LOW_APIFY_USD", "5")),
       "Anymailfinder": float(os.environ.get("LOW_ANYMAILFINDER_CREDITS", "200")),
       "Prospeo": float(os.environ.get("LOW_PROSPEO_CREDITS", "100"))}
WHAT_FOR = {"Apify": "the LinkedIn job search for hiring companies",
            "Anymailfinder": "finding emails when the cheaper checks miss, and every hiring decision maker",
            "Prospeo": "the second email lookup, before Anymailfinder (only when USE_PROSPEO is on)"}


def check_balances():
    """Raise a running low alert (shown on the site and emailed) for any account under its line. Clears it after a top up."""
    got = sources.balances()
    for svc, b in got.items():
        line = LOW.get(svc)
        if line is None:
            continue
        b["low"] = b["left"] < line
        if b["low"]:
            left = f"${b['left']:.2f}" if b["unit"] == "usd" else f"{b['left']:,.0f} credits"
            alerts.raise_alert(svc, f"running low, {left} left ({b['note']}). It is used for {WHAT_FOR[svc]}. Top up soon.")
        else:
            alerts.clear_low(svc)
    data = load()
    data["balances"] = {"checked": now(), **got}
    save()
    return got


def balance_loop():
    time.sleep(60)
    while True:
        try:
            check_balances()
        except Exception as e:  # noqa: BLE001
            print(f"Balance check error: {e}", flush=True)
        time.sleep(int(os.environ.get("BALANCE_CHECK_SECONDS", "21600")))


@app.post("/api/balances/check")
def balances_now():
    got = check_balances()
    return jsonify(balances=got, low=LOW, checked=now())


@app.get("/api/balances")
def balances_get():
    b = load().get("balances") or {}
    return jsonify(balances={k: v for k, v in b.items() if k != "checked"}, checked=b.get("checked", ""), low=LOW)


mark_cut_short_runs()

if os.environ.get("AUTO_RUNS", "1") == "1":
    threading.Thread(target=daily_loop, daemon=True).start()
    threading.Thread(target=balance_loop, daemon=True).start()

# ------------------------------------------------------------------ leads


@app.post("/api/clients/<cid>/stop")
def stop_run(cid):
    """Ask the run to stop after the step it is on. What it found so far is kept."""
    client_or_404(cid)
    r = RUNS.get(cid)
    if not r or not r.get("running"):
        return jsonify(error="Nothing is running"), 400
    r["stop"] = True
    r["log"].append(f"{time.strftime('%H:%M:%S')} Stopping after this step. Everything found so far is kept")
    return jsonify(ok=True)


@app.get("/api/clients/<cid>/leads")
def get_leads(cid):
    client_or_404(cid)
    lane = request.args.get("lane", "podcast")
    status = request.args.get("status", "new")
    rows = [l for l in load()["leads"].get(cid, {}).values() if l["lane"] == lane and (status == "all" or tab_of(l) == status)]
    if status in ("uploaded", "past", "runs"):
        rows.sort(key=recency_key, reverse=True)  # newest first, so the score filters keep the freshest on top
    else:
        rows.sort(key=lambda x: (x.get("score", 0), x.get("shows", 0) or x.get("open_roles", 0)), reverse=True)
    return jsonify(leads=rows)


@app.get("/api/clients/<cid>/search")
def search_leads(cid):
    """Find a lead by email, name, company or website across both lanes and every status, for working out
    who a reply came from. Also checks the contacted record for people sent before the app kept them."""
    client_or_404(cid)
    q = (request.args.get("q") or "").strip().lower()
    if len(q) < 2:
        return jsonify(leads=[], other=[])
    dom = q.split("@", 1)[1] if "@" in q else ""

    def hit(l):
        hay = [l.get("name", ""), l.get("company", ""), l.get("domain", ""), l.get("website", ""), l.get("title", "")]
        for p in l.get("contacts", []):
            hay += [p.get("email", ""), p.get("name", "")]
        hay = [str(h).lower() for h in hay if h]
        return any(q in h for h in hay) or (dom and dom == (l.get("domain") or "").lower())

    rows = [l for l in load()["leads"].get(cid, {}).values() if hit(l)]
    exact = lambda l: any(p.get("email", "").lower() == q for p in l.get("contacts", []))
    rows.sort(key=lambda l: (not exact(l), -(l.get("score") or 0)))
    found = {p.get("email", "").lower() for l in rows for p in l.get("contacts", [])}
    other = [e for e in load()["contacted"].get(cid, [])
             if q in " ".join(str(e.get(k, "")) for k in ("email", "name", "company", "domain")).lower()
             and (e.get("email") or "").lower() not in found][:20]
    return jsonify(leads=rows[:50], other=other)


@app.post("/api/clients/<cid>/leads/status")
def set_status(cid):
    client_or_404(cid)
    body = request.get_json(silent=True) or {}
    status = body.get("status")
    if status not in ("new", "skipped", "exported", "contacted", "ready", "no_email", "awaiting", "approved"):
        return jsonify(error="Unknown status"), 400
    leads = load()["leads"].get(cid, {})
    n = 0
    for k in body.get("keys", []):
        if k in leads:
            leads[k]["status"] = status
            if status == "new":
                leads[k].pop("approval", None)  # back to New means undecided again, so it can be sent for approval
            n += 1
    save()
    return jsonify(updated=n)


def split_name(full):
    parts = (full or "").split()
    return (parts[0] if parts else ""), (" ".join(parts[1:]) if len(parts) > 1 else "")


def csv_response(rows, header, filename):
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(header)
    for r in rows:
        w.writerow([r.get(h, "") for h in header])
    return Response(buf.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": f'attachment; filename="{filename}"'})


@app.post("/api/clients/<cid>/export")
def export(cid):
    c = client_or_404(cid)
    body = request.get_json(silent=True) or request.form
    lane = body.get("lane", "podcast")
    keys = body.get("keys") or []
    if isinstance(keys, str):
        keys = [k for k in keys.split(",") if k]
    leads = load()["leads"].get(cid, {})
    picked = [leads[k] for k in keys if k in leads and leads[k]["lane"] == lane] if keys else \
        [l for l in leads.values() if l["lane"] == lane and l["status"] == "new"]
    rows = []
    for l in picked:
        if lane in PERSON_LANES:
            first, last = split_name(l["name"])
            rows.append({"full_name": l["name"], "first_name": first, "last_name": last, "company_name": l["company"],
                         "domain": l.get("domain", ""), "title": l["title"], "icp_score": l.get("score", ""),
                         "fit": l.get("band", ""), "what_they_do": l.get("what_they_do", ""), "shows": l.get("shows", ""),
                         "type": SEGMENT_LABEL.get(l.get("segment") or "", "") if c["icp"].get("segments") else "",
                         "proof": l["evidence"][0]["url"] if l["evidence"] else "", "lead_key": l["key"]})
        else:
            for cat in l.get("invite", ["ceo"]):
                rows.append({"company_name": l["company"], "domain": l.get("domain", ""),
                             "decision_maker_category": cat, "icp_score": l.get("score", ""), "fit": l.get("band", ""),
                             "what_they_do": l.get("what_they_do", ""), "hiring_for": l.get("hiring_for", ""),
                             "proof": l["evidence"][0]["url"] if l["evidence"] else "", "lead_key": l["key"]})
        l["status"] = "exported"
        l["exported"] = now()
    save()
    header = (["full_name", "first_name", "last_name", "company_name", "domain", "title", "type", "icp_score", "fit",
               "what_they_do", "shows", "proof", "lead_key"]
              if lane in PERSON_LANES else ["company_name", "domain", "decision_maker_category", "icp_score", "fit", "what_they_do",
                                         "hiring_for", "proof", "lead_key"])
    safe = re.sub(r"[^A-Za-z0-9]+", "_", c["name"]).strip("_")
    return csv_response(rows, header, f"{safe}_{'Podcast_Guests' if lane == 'podcast' else 'Hiring'}_{time.strftime('%Y-%m-%d')}.csv")


# ------------------------------------------------------------------ client approval sheet: the client sees and approves every person

SEGMENT_LABEL = {"partner": "Potential partner", "buyer": "Potential buyer, not a channel partner",
                 "": "Not sure, check before approving", "unsure": "Not sure, check before approving",
                 "neither": "Not a partner type", "competitor": "Competitor"}
APPROVE_YES = {"yes", "y", "approve", "approved", "ok", "go", "true", "1", "x"}
APPROVE_NO = {"no", "n", "reject", "rejected", "decline", "declined", "skip", "false", "0"}


def _show_of(label):
    return (label or "").split(":", 1)[0].strip()


def why_line(l, icp, client_name=""):
    """One plain sentence a client can read: why this person or company is on the list."""
    bits = []
    ev = l.get("evidence") or []
    if l["lane"] in PERSON_LANES:
        if l.get("title") and l.get("company"):
            bits.append(f"{l['title']} at {l['company']}")
        elif l.get("company"):
            bits.append(f"Works at {l['company']}")
        shows = list(dict.fromkeys(_show_of(e["label"]) for e in ev
                                   if e.get("kind") in (None, "", "guest") and _show_of(e.get("label"))
                                   and not e.get("label", "").startswith(("Guest spot", "LinkedIn", "Article", "Media"))))
        events = list(dict.fromkeys(e["label"].replace(" (page not checked)", "") for e in ev if e.get("kind") == "event"))
        spots = [e for e in ev if (e.get("label") or "").startswith("Guest spot")]
        posts = [e for e in ev if e.get("kind") in ("linkedin", "article")]
        media = [e for e in ev if e.get("kind") == "media"]
        if media:
            bits.append("Featured in " + (media[0].get("label") or "videos, webinars or social posts").split(" | ")[0][:80]
                        + (f" plus {len(media) - 1} more" if len(media) > 1 else ""))
        if shows:
            more = len(shows) - 2
            bits.append("Guest on " + " and ".join(shows[:2]) + (f" plus {more} more {'show' if more == 1 else 'shows'}" if more > 0 else ""))
        elif spots:
            bits.append("Has done podcast or interview guest spots")
        if events:
            more = len(events) - 2
            bits.append("Speaking at " + " and ".join(events[:2]) + (f" plus {more} more" if more > 0 else ""))
        if posts:
            kinds = {e.get("kind") for e in posts}
            bits.append("Writes " + ("articles and posts" if len(kinds) == 2 else "articles" if "article" in kinds else "LinkedIn posts")
                        + " about the field")
    else:
        if l.get("hiring_for"):
            bits.append(f"Hiring for {l['hiring_for']}, a sign the area is growing")
        if l.get("role_mix") == "both":
            bits.append("Hiring for content and pipeline roles at the same time")
        if l.get("open_roles"):
            bits.append(f"{l['open_roles']} open {'role' if l['open_roles'] == 1 else 'roles'} right now")
    t = enrich.target_match(l, icp)
    if t:
        bits.append(f"On {client_name + chr(39) + 's' if client_name else 'the'} target company list")
    return ". ".join(b.strip().rstrip(".") for b in bits if b) + ("." if bits else "")


def approval_rows(cid, lane, keys):
    """The leads for an approval sheet. lane "all" takes people and companies together, in one file."""
    c = client_or_404(cid)
    icp = c["icp"]
    leads = load()["leads"].get(cid, {})
    floor = float(icp.get("min_score") or 7)
    in_lane = (lambda l: True) if lane == "all" else (lambda l: l["lane"] == lane)
    if keys:
        picked = [leads[k] for k in keys if k in leads and in_lane(leads[k])]
    else:
        picked = [l for l in leads.values() if in_lane(l) and l["status"] == "new" and (l.get("score") or 0) >= floor]
    picked.sort(key=lambda l: (l.get("segment") == "partner", lanes.MIX_RANK.get(l.get("role_mix") or "", 2),
                               l.get("score") or 0), reverse=True)
    return c, picked


def approval_split(c, picked):
    """Split the picked leads into what goes in the sheet, what is approved already (on the client's own
    target list, so obviously approved) and what is left out (not a partner type for a partners only client)."""
    icp = c["icp"]
    sheet, on_list, left_out = [], [], []
    for l in picked:
        seg = l.get("segment") or ""
        if icp.get("segments") and (seg in ("competitor", "neither") or (seg == "buyer" and icp.get("partners_only"))):
            left_out.append(l)
        elif enrich.target_match(l, icp):
            on_list.append(l)
        else:
            sheet.append(l)
    # the same person found twice at one company (Lauren and Loren Guy, Jeff Scott and Jeff N. Scott)
    seen, out = set(), []
    for l in sheet:
        if l["lane"] in PERSON_LANES and l.get("name"):
            k = ((l.get("domain") or l.get("company") or "").lower(), l["name"].split()[-1].lower())
            if k in seen:
                continue
            seen.add(k)
        out.append(l)
    return out, on_list, left_out


ROLE_WHY = {"ceo": "CEO: runs the company and can say yes to a partnership",
            "sales": "Sales or partnerships lead: owns channel and partner deals",
            "marketing": "Marketing lead: owns co-marketing and joint content like the show",
            "operations": "Operations lead: knows their sites and kit day to day",
            "engineering": "Engineering lead: owns product and integrations",
            "it": "IT lead: owns systems and integrations", "finance": "Finance lead", "hr": "People lead"}


def icp_reason(l):
    """The AI's one line on why the company fits the ICP, without the score in brackets."""
    for r in l.get("score_reasons") or []:
        if r.get("label") in ("Fits as a partner", "Matches the ICP") and r.get("note"):
            return re.sub(r"\s*\(AI: [^)]*\)\s*$", "", r["note"]).strip()
    return ""


def person_role_why(title):
    t = (title or "").lower()
    if re.search(r"\b(ceo|founder|owner|president|managing director|general manager|chief executive)\b", t):
        return "Runs the company, so can decide on a partnership"
    if re.search(r"partner|channel|alliance|business development|\bsales\b|revenue|commercial", t):
        return "Owns partnerships, channel or sales, the team a partnership runs through"
    if re.search(r"cto|technology|engineer|product|r&d|technical", t):
        return "Owns product and technology, key for a technical partnership"
    if re.search(r"marketing|cmo|brand|communications", t):
        return "Runs marketing, the team behind co-marketing and joint content"
    if re.search(r"operations|coo|field|service", t):
        return "Runs operations, close to the sites and kit day to day"
    return "A senior person there who already speaks publicly, a warm way into the company"


ROLE_SHORT = {"ceo": "CEO", "sales": "sales or partnerships lead", "marketing": "marketing lead", "operations": "operations lead",
              "engineering": "engineering lead", "it": "IT lead", "finance": "finance lead", "hr": "people lead"}


def _and(xs):
    xs = [x for x in xs if x]
    return xs[0] if len(xs) == 1 else ", ".join(xs[:-1]) + " and " + xs[-1] if xs else ""


def _cap(t):
    return t[:1].upper() + t[1:]


def build_approval_xlsx(c, picked):
    """One sheet for the client, the house layout: section 1 is people who have been on podcasts, at events or
    in the media, section 2 is companies. No scores (they sway the decision), no blank cells, strongest first."""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.worksheet.datavalidation import DataValidation
    icp = c["icp"]
    partners = bool(icp.get("segments"))
    people = sorted([l for l in picked if l["lane"] in PERSON_LANES], key=lambda l: -(l.get("score") or 0))
    cos = sorted([l for l in picked if l["lane"] not in PERSON_LANES], key=lambda l: -(l.get("score") or 0))
    lookalike = all(l.get("source") == "companies" for l in cos)
    fit_default = "Matches the partner profile" if partners else "Matches your ideal customer profile"
    speakers = {}
    for x in load()["leads"].get(c["id"], {}).values():
        if x.get("lane") in PERSON_LANES and x.get("domain") and x.get("name"):
            where = why_line(dict(x, company="", title=""), icp, "").rstrip(".")
            speakers.setdefault(x["domain"], []).append(f"{x['name']}" + (f", {x['title']}" if x.get("title") else "")
                                                        + (f" ({where})" if where else ""))

    def proof(l):
        links = [e.get("url", "") for e in (l.get("evidence") or []) if e.get("url")][:3]
        return "\n".join(links) or ("Their own website" if l.get("domain") else "Found through search")

    def common(l):
        site = l.get("domain") or l.get("website") or "Not found yet"
        fits = icp_reason(l) or l.get("what_they_do") or fit_default
        does = l.get("what_they_do") or fits
        return site, does, fits

    head = ["Approve (Yes or No)", "Your notes", "Lead type", "Name", "Title", "Company", "Website",
            "What the company does", "Why the company fits", "Why this person or company", "Who we would invite and why",
            "Speakers at this company", "Proof (where we found them)", "Found on", "Ref"]
    rows_p, rows_c = [], []
    for l in people:
        site, does, fits = common(l)
        co = l.get("company") or "Not found yet"
        rows_p.append(["", "", "Podcast, event or media guest", l.get("name") or "Not found yet",
                       l.get("title") or f"Speaker for {co}", co, site, does, fits,
                       person_role_why(l.get("title")) + ". " + why_line(l, icp, c["name"]),
                       "Invite this person directly", "They are the speaker", proof(l),
                       (l.get("first_seen") or "")[:10] or "Not recorded", l["key"]])
    for l in cos:
        site, does, fits = common(l)
        roles = l.get("invite") or ["ceo"]
        rows_c.append(["", "", "Lookalike company" if l.get("source") == "companies" else "Hiring company",
                       "Named when we look up emails", _cap(_and([ROLE_SHORT.get(x, x) for x in roles])),
                       l.get("company") or site, site, does, fits,
                       why_line(l, icp, c["name"]) or ("Looks like the companies on your list" if l.get("source") == "companies"
                                                        else "Matches what you are looking for"),
                       "\n".join(ROLE_WHY.get(x, x) for x in roles),
                       "\n".join(speakers.get(l.get("domain") or "", [])[:4]) or "None found yet", proof(l),
                       (l.get("first_seen") or "")[:10] or "Not recorded", l["key"]])

    wb = Workbook()
    ws = wb.active
    ws.title = "For approval"
    ws.append(head)
    navy, yellow, gold = (PatternFill("solid", fgColor=x) for x in ("16233B", "FFF4CC", "B08C3D"))
    for cell in ws[1]:
        cell.font, cell.fill = Font(bold=True, color="FFFFFF"), navy
        cell.alignment = Alignment(wrap_text=True, vertical="center")
    ws.row_dimensions[1].height = 32
    who = "potential partner" if partners else "potential guest or customer"
    banners, answer_ranges = [], []
    if rows_p:
        ws.append([f"SECTION 1: PEOPLE WHO HAVE BEEN ON PODCASTS, AT EVENTS OR IN THE MEDIA. We are targeting them because they "
                   f"already speak publicly about this field, so they are the warmest way into a {who}. "
                   "'Why this person or company' shows where they appeared."])
        banners.append(ws.max_row)
        for r in rows_p:
            ws.append(r)
        answer_ranges.append((banners[-1] + 1, ws.max_row))
    if rows_c:
        n = 2 if rows_p else 1
        if lookalike:
            what = ("LOOKALIKE COMPANIES THAT WOULD MAKE GOOD PARTNERS" if partners else "LOOKALIKE COMPANIES THAT FIT YOUR PROFILE")
            why = "They look like the companies on your list."
        else:
            what = "COMPANIES THAT FIT YOUR PROFILE"
            why = "They match what you are looking for, and many are growing right now."
        ws.append([f"SECTION {n}: {what}. {why} We would invite the people under 'Who we would invite and why', plus any speaker there."])
        banners.append(ws.max_row)
        for r in rows_c:
            ws.append(r)
        answer_ranges.append((banners[-1] + 1, ws.max_row))
    for i in range(2, ws.max_row + 1):
        if i in banners:
            ws.merge_cells(start_row=i, start_column=1, end_row=i, end_column=len(head) - 1)
            ws.cell(i, 1).fill = gold
            ws.cell(i, 1).font = Font(bold=True, color="FFFFFF", size=12)
            ws.cell(i, 1).alignment = Alignment(wrap_text=True, vertical="center")
            ws.row_dimensions[i].height = 36
            continue
        for j in range(1, len(head) + 1):
            ws.cell(i, j).alignment = Alignment(wrap_text=True, vertical="top")
        ws.cell(i, 1).fill = yellow
        ws.cell(i, 2).fill = yellow
        u = str(ws.cell(i, 13).value or "").split("\n")[0]
        if u.startswith("http"):
            ws.cell(i, 13).hyperlink = u
            ws.cell(i, 13).font = Font(color="1F4E99", underline="single")
    for i, w in enumerate([14, 26, 20, 22, 26, 26, 24, 42, 42, 48, 42, 36, 40, 12, 8], 1):
        ws.column_dimensions[chr(64 + i)].width = w
    ws.column_dimensions["O"].hidden = True
    ws.freeze_panes = "D2"
    if answer_ranges:
        dv = DataValidation(type="list", formula1='"Yes,No"', allow_blank=True)
        dv.error, dv.errorTitle = "Please choose Yes or No", "Approve"
        ws.add_data_validation(dv)
        for a, b in answer_ranges:
            dv.add(f"A{a}:A{b}")

    how = wb.create_sheet("How to use", 0)
    lines = [f"{c['name']}: {'potential partners' if partners else 'people and companies'} for approval", ""]
    parts = []
    if rows_p:
        parts.append(f"{len(rows_p)} {'person' if len(rows_p) == 1 else 'people'} who have been on podcasts, spoken at events or appeared in the media")
    if rows_c:
        parts.append(f"{len(rows_c)} {'company' if len(rows_c) == 1 else 'companies'} that fit {'the partner profile' if partners else 'your profile'}")
    lines.append(", followed by ".join(parts) + ".")
    if partners:
        lines.append("Everyone here is a potential partner. No buyers or competitors.")
    if icp.get("target_companies"):
        lines.append("Companies already on your own target list are left out, as you have already approved them.")
    lines += ["",
              "1. Read each row. 'Why the company fits' says why the company matches what you are looking for. 'Why this person "
              "or company' says why we chose them and where they have appeared, such as a podcast, event or video.",
              "2. Type Yes or No in the first column, or pick it from the dropdown. Blank means not decided yet.",
              "3. Add anything we should know in 'Your notes', such as a better contact or a company you already work with.",
              "4. Send the file back as it is, with the columns in place. Nobody is contacted until you approve them, "
              "and anyone marked No is never contacted.", "",
              "People rows: we invite that person directly. Company rows: we invite the people listed under 'Who we would "
              "invite and why', plus any speaker there.",
              "Within each section, the strongest matches come first."]
    for line in lines:
        how.append([line])
    how["A1"].font = Font(bold=True, size=14, color="16233B")
    how.column_dimensions["A"].width = 140
    for row in how.iter_rows():
        row[0].alignment = Alignment(wrap_text=True)
    wb.active = 1
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


@app.post("/api/clients/<cid>/approval/export")
def approval_export(cid):
    body = request.get_json(silent=True) or request.form
    lane = body.get("lane", "podcast")
    keys = body.get("keys") or []
    if isinstance(keys, str):
        keys = [k for k in keys.split(",") if k]
    c, picked = approval_rows(cid, lane, keys)
    sheet, on_list, left_out = approval_split(c, picked)
    stamp = now()
    for l in on_list:  # on the client's own list: approved already, so they never need to see them again
        l["approval"] = "yes"
        l["approval_answered"] = stamp
        if l["status"] in ("new", "exported", "awaiting"):
            l["status"] = "approved"
    if not sheet:
        save()
        if on_list:
            return jsonify(error=f"Nothing to send: {len(on_list)} on {c['name']}'s own list were approved straight away"), 400
        return jsonify(error="Nothing to send for approval. Pick leads, or run a search first"), 400
    blob = build_approval_xlsx(c, sheet)
    for l in sheet:
        if l["status"] in ("new", "exported", "awaiting"):
            l["status"] = "awaiting"
        l["approval_sent"] = stamp
    save()
    safe = re.sub(r"[^A-Za-z0-9]+", "_", c["name"]).strip("_")
    kind = "People_and_Companies" if lane == "all" else "Guests" if lane in PERSON_LANES else "Companies"
    name = f"{safe}_{kind}_for_approval_{time.strftime('%Y-%m-%d')}.xlsx"
    return Response(blob, mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f'attachment; filename="{name}"', "X-Count": str(len(sheet)),
                             "X-On-List": str(len(on_list)), "X-Left-Out": str(len(left_out))})


def _read_sheet(f):
    """Rows of an uploaded approval sheet as dicts, from Excel or CSV."""
    name = (f.filename or "").lower()
    raw = f.read()
    if name.endswith((".xlsx", ".xlsm")):
        from openpyxl import load_workbook
        wb = load_workbook(io.BytesIO(raw), data_only=True, read_only=True)
        ws = wb["For approval"] if "For approval" in wb.sheetnames else wb.worksheets[0]
        rows = [["" if v is None else str(v).strip() for v in r] for r in ws.iter_rows(values_only=True)]
    else:
        rows = list(csv.reader(io.StringIO(raw.decode("utf-8-sig", "replace"))))
    head_i = next((i for i, r in enumerate(rows[:10]) if any(str(x).strip().lower() == "ref" for x in r)), None)
    if head_i is None:
        raise ValueError("This does not look like an approval sheet from the app: the hidden Ref column is missing")
    head = [str(x).strip().lower() for x in rows[head_i]]
    return [dict(zip(head, r)) for r in rows[head_i + 1:] if any(str(x).strip() for x in r)]


@app.post("/api/clients/<cid>/approval/upload")
def approval_upload(cid):
    c = client_or_404(cid)
    f = request.files.get("file")
    if not f:
        return jsonify(error="Choose the approval sheet the client sent back"), 400
    try:
        rows = _read_sheet(f)
    except Exception as e:  # noqa: BLE001
        return jsonify(error=f"Could not read that file: {e}"), 400
    data = load()
    leads = data["leads"].get(cid, {})
    out = {"approved": 0, "declined": 0, "undecided": 0, "notes": 0, "unknown": 0}
    no_list, yes_cos = [], []
    for r in rows:
        key = (r.get("ref") or "").strip()
        if not key:
            continue
        l = leads.get(key)
        if not l:
            out["unknown"] += 1
            continue
        ans = (r.get("approve (yes or no)") or r.get("approve") or "").strip().lower()
        note = (r.get("your notes") or r.get("notes") or "").strip()
        if note:
            l["client_notes"] = note
            out["notes"] += 1
        if ans in APPROVE_YES:
            if l.get("company"):
                yes_cos.append(f"{l['company']} ({l['domain']})" if l.get("domain") else l["company"])
            l["approval"] = "yes"
            if l["status"] in ("awaiting", "new", "exported", "skipped"):
                l["status"] = "approved"
            out["approved"] += 1
        elif ans in APPROVE_NO:
            l["approval"] = "no"
            l["status"] = "skipped"
            out["declined"] += 1
            no_list.append({"name": l.get("name", ""), "company": l.get("company", ""), "domain": l.get("domain", ""),
                            "email": ""})
        else:
            out["undecided"] += 1
            # no answer yet: the client has the sheet, so it waits for them (also fixes leads moved back to New by mistake)
            if l["status"] in ("new", "exported"):
                l["status"] = "awaiting"
                l["approval_sent"] = l.get("approval_sent") or now()
                l.pop("approval", None)
            continue
        l["approval_answered"] = now()
    save()
    if yes_cos:
        add_seeds(cid, list(dict.fromkeys(yes_cos)))  # what they approve teaches the next companies run
    if no_list:
        # the client said no: they are never found or contacted again
        add_contacted(cid, no_list, f"{c['name']} said no on the approval sheet")
    return jsonify(**out)


# ------------------------------------------------------------------ upload emails back, push to Instantly

def _col(row, *names):
    low = {k.lower().strip().replace(" ", "_"): v for k, v in row.items() if k}
    for n in names:
        if low.get(n):
            return low[n].strip()
    return ""


@app.post("/api/clients/<cid>/upload")
def upload(cid):
    client_or_404(cid)
    lane = request.form.get("lane", "podcast")
    f = request.files.get("file")
    if not f:
        return jsonify(error="Choose a CSV file"), 400
    text = f.read().decode("utf-8-sig", "replace")
    reader = csv.DictReader(io.StringIO(text))
    idx = contacted_index(cid)
    leads = load()["leads"].get(cid, {})
    rows, skipped = [], {"no valid email": 0, "already contacted": 0, "duplicate in file": 0}
    seen = set()
    for raw in reader:
        email = _col(raw, "email", "email_address", "work_email", "valid_email", "person_email").lower()
        if not EMAIL_RE.match(email):
            skipped["no valid email"] += 1
            continue
        if email in seen:
            skipped["duplicate in file"] += 1
            continue
        seen.add(email)
        if email in idx["email"]:
            skipped["already contacted"] += 1
            continue
        full = _col(raw, "full_name", "person_full_name", "name")
        first = _col(raw, "first_name", "person_first_name", "firstname") or split_name(full)[0]
        last = _col(raw, "last_name", "person_last_name", "lastname") or split_name(full)[1]
        key = _col(raw, "lead_key")
        lead = leads.get(key, {})
        rows.append({"email": email, "first_name": first, "last_name": last,
                     "full_name": full or f"{first} {last}".strip(),
                     "company_name": _col(raw, "company_name", "company") or lead.get("company", ""),
                     "website": _col(raw, "domain", "website", "company_domain") or lead.get("domain", ""),
                     "lead_key": key})
    batch = {"id": new_id(), "lane": lane, "file": f.filename, "rows": rows, "skipped": skipped,
             "created": now(), "pushed": None}
    data = load()
    data.setdefault("batches", {}).setdefault(cid, []).insert(0, batch)
    data["batches"][cid] = data["batches"][cid][:20]
    save()
    return jsonify(batch={k: v for k, v in batch.items() if k != "rows"}, ready=len(rows),
                   preview=rows[:8])


@app.get("/api/clients/<cid>/batches")
def batches(cid):
    client_or_404(cid)
    out = []
    for b in load().get("batches", {}).get(cid, []):
        out.append({k: v for k, v in b.items() if k != "rows"} | {"ready": len(b["rows"])})
    return jsonify(batches=out)


@app.post("/api/clients/<cid>/batches/<bid>/delete")
def batch_delete(cid, bid):
    client_or_404(cid)
    data = load()
    bl = data.get("batches", {}).get(cid, [])
    keep = [b for b in bl if b["id"] != bid]
    if len(keep) == len(bl):
        return jsonify(error="Upload not found"), 404
    data["batches"][cid] = keep
    save()
    return jsonify(ok=True)


@app.post("/api/clients/<cid>/push")
def push(cid):
    c = client_or_404(cid)
    bid = (request.get_json(silent=True) or {}).get("batch_id")
    batch = next((b for b in load().get("batches", {}).get(cid, []) if b["id"] == bid), None)
    if not batch:
        return jsonify(error="Upload not found"), 404
    if batch.get("pushed"):
        return jsonify(error="This upload was already sent to Instantly"), 409
    key = c["instantly"].get("api_key") or os.environ.get("INSTANTLY_API_KEY", "")
    campaign = c["instantly"].get(f"{batch['lane']}_campaign", "")
    if not key or not campaign:
        return jsonify(error=f"Add the Instantly API key and the {batch['lane']} campaign ID in this client's settings first"), 400
    idx = contacted_index(cid)
    sent, failed, dupes = 0, [], 0
    done = []
    for r in batch["rows"]:
        if r["email"] in idx["email"]:
            dupes += 1
            continue
        try:
            sources.instantly_add_lead(key, campaign, r)
            sent += 1
            idx["email"].add(r["email"])
            done.append({"email": r["email"], "name": r["full_name"], "company": r["company_name"],
                         "domain": r["website"]})
        except sources.SourceError as e:
            failed.append({"email": r["email"], "error": str(e)[:160]})
            if alerts.check("Instantly", e):
                break
            if len(failed) >= 5 and sent == 0:
                break  # key or campaign is wrong; stop rather than fail 500 times
    add_contacted(cid, done, f"Instantly {batch['lane']} campaign")
    leads = load()["leads"].get(cid, {})
    for r in batch["rows"]:
        if r["lead_key"] in leads and any(d["email"] == r["email"] for d in done):
            leads[r["lead_key"]]["status"] = "contacted"
    batch["pushed"] = {"date": now(), "sent": sent, "failed": len(failed), "already_there": dupes}
    save()
    return jsonify(sent=sent, failed=failed, already_there=dupes)


# ------------------------------------------------------------------ find emails and send, inside the app

def _pick(cid, lane, keys, statuses):
    leads = load()["leads"].get(cid, {})
    if keys:
        return [leads[k] for k in keys if k in leads and leads[k]["lane"] == lane]
    rows = [l for l in leads.values() if l["lane"] == lane and l["status"] in statuses]
    return sorted(rows, key=lambda l: l.get("score", 0), reverse=True)


class AmfStop(Exception):
    pass


def approval_on(cid):
    """When the client approves every person, only approved leads get emails found or sent."""
    c = load()["clients"].get(cid) or {}
    return bool((c.get("icp") or {}).get("needs_approval"))


def do_find_emails(cid, lane, keys):
    RUNS[side(cid)] = {"running": True, "log": [], "started": now()}
    lines = RUNS[side(cid)]["log"]

    def log(m):
        lines.append(f"{time.strftime('%H:%M:%S')} {m}")

    try:
        rows = _pick(cid, lane, keys, ("approved",) if approval_on(cid) else ("new", "exported", "approved"))
        if approval_on(cid):
            held = [l for l in rows if l.get("approval") != "yes"]
            rows = [l for l in rows if l.get("approval") == "yes"]
            if held:
                log(f"Left out {plural_s(len(held), 'lead')} the client has not approved yet, so no credits were used on them")
        # people the search running right now saved part way are not final yet (it may swap them for better ones)
        live = RUNS.get(cid, {}).get("run_id") if RUNS.get(cid, {}).get("running") else None
        if live:
            provisional = [l for l in rows if l.get("run_id") == live]
            rows = [l for l in rows if l.get("run_id") != live]
            if provisional:
                log(f"Left out {plural_s(len(provisional), 'lead')} the search running now has not finalised yet")
        # never spend credits twice: a lead that already has an email, or was already sent, is left alone
        has = [l for l in rows if any(p.get("email") for p in l.get("contacts", [])) or l.get("status") == "contacted"]
        rows = [l for l in rows if l not in has]
        parked = [l for l in rows if (l.get("domain_check") or {}).get("code") == "parked"]
        if parked:
            rows = [l for l in rows if l not in parked]
            log(f"Left out {plural_s(len(parked), 'lead')} whose website is parked or for sale, so no credits were used. "
                "Fix the domain on the lead, or skip them")
        if has:
            log(f"Skipped {plural_s(len(has), 'lead')} that already {'has' if len(has) == 1 else 'have'} an email, so no credits were used on "
                + ("it" if len(has) == 1 else "them"))
        if not rows:
            log("Nothing to look up")
            return
        # Anymailfinder only by default: it finds nearly everything, so the cheaper steps mostly added cost.
        # Set USE_PROSPEO=1 or GUESS_EMAILS=1 in Render to bring them back.
        use_prospeo = lane in PERSON_LANES and bool(os.environ.get("PROSPEO_API_KEY")) and os.environ.get("USE_PROSPEO", "0") == "1"
        has_amf = bool(os.environ.get("ANYMAILFINDER_API_KEY"))
        log(f"Finding emails for {len(rows)} {dict(podcast='guests', speakers='speakers', hiring='companies')[lane]} with "
            + ("the cheapest first: pattern check, then Prospeo, then Anymailfinder as the last resort"
               if lane in PERSON_LANES and os.environ.get("APIFY_TOKEN") and os.environ.get("GUESS_EMAILS", "0") == "1" and use_prospeo and has_amf else
               "Prospeo first, then Anymailfinder for any it misses" if use_prospeo and has_amf else
               "Prospeo" if use_prospeo else "Anymailfinder"))
        idx = contacted_index(cid)
        tally = {"Verified guess": 0, "Prospeo": 0, "Anymailfinder": 0}
        guessed = {}
        if lane in PERSON_LANES and os.environ.get("APIFY_TOKEN") and os.environ.get("GUESS_EMAILS", "0") == "1":
            wants = {l["key"]: sources.email_guesses(l["name"], l.get("domain") or l.get("website") or "") for l in rows}
            wants = {k: v for k, v in wants.items() if v}
            if wants:
                log(f"Step 1, cheapest: checking the usual email patterns for {len(wants)} people "
                    f"({sum(len(v) for v in wants.values())} checks, about ${sum(len(v) for v in wants.values()) / 1000:.2f})")
                try:
                    guessed = sources.verify_guesses(wants, log)
                except sources.SourceError as e:
                    log(f"Email check failed, going straight to the paid finders: {str(e)[:120]}")
                    alerts.check("Apify", e)
                log(f"Step 1 confirmed {len(guessed)} of {len(wants)}. The rest go to "
                    + ("Prospeo, then Anymailfinder as the last resort" if use_prospeo else "Anymailfinder"))
        stop = {"prospeo": None}
        busy = {"n": 0}

        def amf(fn, *a):
            try:
                return fn(*a)
            except sources.SourceError as e:
                if alerts.check("Anymailfinder", e):
                    stop["amf"] = True
                    raise AmfStop() from e
                raise

        # speakers (podcast, event, media) at each company, by website, with their titles in lower case
        spk_titles = {}
        for x in load()["leads"].get(cid, {}).values():
            if x.get("lane") in PERSON_LANES and x.get("domain"):
                spk_titles.setdefault(x["domain"].lower(), []).append((x.get("title") or "").lower())
        def one(l):
            found = []
            if lane in PERSON_LANES:
                if l["key"] in guessed:
                    return [{"email": guessed[l["key"]], "status": "valid", "name": l["name"], "title": l.get("title", ""),
                             "linkedin": "", "category": "", "provider": "Verified guess"}]
                r = None
                if use_prospeo and not stop["prospeo"]:
                    try:
                        r = sources.prospeo_person(l["name"], l.get("domain", ""), l.get("company", ""))
                    except sources.ProspeoStop as e:
                        stop["prospeo"] = str(e)
                        alerts.check("Prospeo", e) or alerts.raise_alert("Prospeo", str(e).replace("Prospeo: ", ""))
                        r = None
                    except sources.SourceError as e:
                        busy["n"] += 1 if "busy" in str(e) else 0
                        r = None
                    if r and r["email"]:
                        r["provider"] = "Prospeo"
                if (not r or not r["email"]) and has_amf:
                    if stop.get("amf"):
                        return None  # not looked up; the lead keeps its status
                    r = amf(sources.amf_person, l["name"], l.get("domain", ""), l.get("company", ""))
                    r["provider"] = "Anymailfinder"
                if r and r["email"]:
                    found.append({**r, "name": l["name"], "title": l.get("title") or r["title"]})
            else:
                cats = list(l.get("invite") or ["ceo"])[:5]
                if l.get("source") == "companies":
                    # a speaker at the company who already holds one of these roles covers it: no second lookup
                    for t in spk_titles.get((l.get("domain") or "").lower(), []):
                        if "ceo" in cats and re.search(r"\b(ceo|chief executive|founder|owner|president)\b", t):
                            cats.remove("ceo")
                        if "sales" in cats and re.search(r"partner|channel|alliance|business development|\bsales\b", t):
                            cats.remove("sales")
                for cat in cats:
                    if stop.get("amf"):
                        return None if not found else found
                    r = amf(sources.amf_decision_maker, cat, l.get("domain", ""), l.get("company", ""))
                    r["provider"] = "Anymailfinder"
                    if r["email"] and all(r["email"] != f["email"] for f in found):
                        found.append(r)
            return found

        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=5) as pool:
            futs = {l["key"]: pool.submit(one, l) for l in rows}
        got = skipped = untouched = 0
        for l in rows:
            try:
                contacts = futs[l["key"]].result()
            except AmfStop:
                untouched += 1
                continue
            except sources.SourceError as e:
                log(f"{l.get('name') or l['company']}: {str(e)[:120]}")
                continue
            if contacts is None:
                untouched += 1
                continue
            for c in contacts:
                tally[c.get("provider", "Anymailfinder")] = tally.get(c.get("provider", "Anymailfinder"), 0) + 1
            fresh = [c for c in contacts if c["email"] not in idx["email"]]
            skipped += len(contacts) - len(fresh)
            # an invite written before the email was found moves onto the person it was written for
            early = next((p.get("draft") for p in l.get("contacts", []) if not p.get("email") and p.get("draft")), None)
            if early and fresh:
                same = [c for c in fresh if norm(c.get("name", "")) == norm(l.get("name", ""))] or fresh[:1]
                if not same[0].get("draft"):
                    same[0]["draft"] = early
            l["contacts"] = fresh
            if l["status"] != "uploaded" or not fresh:
                l["status"] = "ready" if fresh else "no_email"  # uploads with a new email stay in Uploaded for review
            got += 1 if fresh else 0
        save()
        if busy["n"]:
            log(f"Prospeo was busy for {busy['n']} {'lead' if busy['n'] == 1 else 'leads'} even after waiting, so Anymailfinder looked those up")
        if stop["prospeo"]:
            log(f"{stop['prospeo']}, so Anymailfinder was used for the rest")
        if stop.get("amf"):
            log(f"Anymailfinder is out of credits or rejected the key, so {untouched} leads were not looked up and stay as they were")
        if lane in PERSON_LANES and (use_prospeo or tally.get("Verified guess")):
            log(f"Emails found: {tally.get('Verified guess', 0)} by pattern check (cheapest), {tally.get('Prospeo', 0)} by Prospeo, "
                f"{tally.get('Anymailfinder', 0)} by Anymailfinder (last resort)")
        log(f"Done. {got} of {len(rows)} have a verified email and are ready to send"
            + (f". {skipped} emails were already on the contacted record and were left off" if skipped else ""))
        new_ready = [l["key"] for l in rows if l.get("status") == "ready" and l.get("contacts")]
        icp = load()["clients"][cid]["icp"]
        if new_ready and os.environ.get("ANTHROPIC_API_KEY"):
            log(f"Now writing the emails for those {len(new_ready)}")
            write_emails_into(cid, lane, new_ready, log)
            if not icp.get("custom_emails"):
                log("Custom emails is off for this client, so Send to Instantly will not use these written emails. "
                    "Turn it on in ICP and settings, under Invite emails")
        elif new_ready:
            log("Add ANTHROPIC_API_KEY in Render to have the emails written automatically")
    except Exception as e:  # noqa: BLE001
        log(f"Stopped: {e}")
    finally:
        RUNS[side(cid)]["running"] = False


@app.post("/api/clients/<cid>/find-emails")
def find_emails(cid):
    client_or_404(cid)
    body = request.get_json(silent=True) or {}
    lane = body.get("lane", "podcast")
    if side_busy(cid):
        return jsonify(error="Already finding or writing emails for this client. Wait for it to finish"), 409
    if not os.environ.get("ANYMAILFINDER_API_KEY") and not (lane in PERSON_LANES and os.environ.get("PROSPEO_API_KEY")
                                                             and os.environ.get("USE_PROSPEO", "0") == "1"):
        return jsonify(error="Add ANYMAILFINDER_API_KEY in Render to find emails here"), 400
    threading.Thread(target=do_find_emails, args=(cid, lane, body.get("keys") or []), daemon=True).start()
    return jsonify(started=True)


def hiring_theme(role):
    """The area a company is investing in, said as a topic rather than a job: Head of Marketing becomes marketing and growth."""
    r = (role or "").lower()
    for words, theme in ((("marketing", "brand", "content", "demand", "growth", "seo", "social"), "marketing and growth"),
                         (("sales", "revenue", "business development", "account executive", "partnership"), "sales and revenue growth"),
                         (("customer success", "account manager"), "keeping and growing customers"),
                         (("product",), "product and growth"),
                         (("operations", "coo"), "scaling operations as they grow")):
        if any(w in r for w in words):
            return theme
    return "how the company is growing"


def invite_facts(c, l, p):
    """Everything the writer may use for one person. Only what we found, so nothing gets invented."""
    icp = c["icp"]
    first, _ = split_name(p.get("name", "") or l.get("name", ""))
    ev = l.get("evidence") or []
    avoid = ""
    if l.get("source") == "companies":
        # found on a list or directory: the hook is their own experience and what their company does
        found = "; ".join(x for x in (l.get("industry"), l.get("hq") and f"based in {l.get('hq')}") if x)
        avoid = ("directories, member or exhibitor lists, searches, or how we found them. Lead with their own experience "
                 "and what their company does")
    elif l["lane"] == "hiring":
        # we found them through a job ad, but the email must never say so: the hook is the company and their role
        found = "; ".join(x for x in (l.get("industry"), l.get("hq") and f"based in {l.get('hq')}") if x)
        theme = hiring_theme(l.get("hiring_for", ""))
        avoid = ("hiring, recruiting, job ads, open roles, vacancies, new hires, building or growing the team, or how we found them. "
                 "Lead with their own experience and story. Where it fits naturally, the angles can touch on "
                 f"{theme}, as one topic among others, never the whole email, so nobody feels it is only about growth")
    else:
        found = "; ".join(f"{e.get('label')}" + (f" ({e.get('date')})" if e.get("date") else "") for e in ev[:3])
        kinds = [k for k, n in (("podcast guest", l.get("shows")), ("event speaker", l.get("events"))) if n]
        found = ("Seen as " + " and ".join(kinds) + ": " if kinds else "") + found
        if sources.BANNED_IN_INVITE.search(found):
            found = "; ".join(f"{e.get('label')}" for e in ev[:3] if not sources.BANNED_IN_INVITE.search(e.get("label") or ""))
    return {
        "show": icp.get("invite_show"), "sender": icp.get("invite_sender"),
        "guest line": icp.get("invite_guests"), "ask": icp.get("invite_ask") or "Open to a quick call next week?",
        "first_name": first, "their title": p.get("title") or l.get("title"), "their company": l.get("company"),
        "what the company does": l.get("what_they_do") or (l.get("about") or "")[:300],
        "why we found them": found,
        "our note on them": (l.get("opening_line") if l.get("source") == "import" and
                             not sources.BANNED_IN_INVITE.search(l.get("opening_line") or "") else ""),
        "who the show is for": icp.get("summary"),
        "never mention": avoid,
    }


# rough dollars for one person's web read (about $0.015 a search plus reading the results), counted in the monthly search budget
RESEARCH_COST = round(0.015 * max(1, int(os.environ.get("RESEARCH_SEARCHES", "3"))) + 0.005, 3)


STANDARD_PARTS = {"topic": "", "personal_line": "", "angles": ""}


def drop_empty_angles(t):
    """With no angles, the sentence just ends: "to have you on the show to talk about {angles}." becomes "to have you on the show." """
    t = re.sub(r"[ \t]+(?:to\s+(?:talk|chat|speak)\s+(?:about|on)|about|on|around)\s+\{angles\}", "", t)
    return t.replace("{angles}", "")


def build_invite(icp, l, p, subject_t=None, body_t=None, parts=None):
    """The host's fixed template with the AI written personal parts dropped in. Returns {"subject", "body"} or None.
    With parts given (the standard fallback), no AI is called at all."""
    facts = invite_facts({"icp": icp}, l, p)
    if parts is not None:
        values = {"first_name": facts["first_name"] or "there", "show": icp.get("invite_show", ""),
                  "sender": icp.get("invite_sender", ""), **parts}
        hire = l.get("lane") == "hiring"
        subj = icp.get("invite_subject_hiring" if hire else "invite_subject") or "A podcast invite"
        if not parts.get("topic"):
            subj = re.sub(r"\s*\+\s*\{topic\}", "", subj) or "A podcast invite"
        tmpl = (icp.get("invite_template_hiring") if hire else None) or icp.get("invite_template") or DEFAULT_TEMPLATE
        if not parts.get("angles"):
            tmpl = drop_empty_angles(tmpl)
        return {"subject": sources.fill_template(subj, values), "body": sources.fill_template(tmpl, values)}
    if icp.get("research_people", True):
        name = p.get("name") or l.get("name")
        bg = p.get("background")
        if bg is None:
            try:
                bg = sources.claude_research_person(name, p.get("title") or l.get("title"), l.get("company"), l.get("domain"))
            except sources.SourceError:
                bg = []
            p["background"] = bg  # kept, so a rewrite or preview does not pay for the same research twice
            Wallet().add(RESEARCH_COST)
        facts["their background"] = "; ".join(sources.clean_background(bg))
    parts = sources.claude_write_parts(facts)
    if parts is None:
        return None
    values = {"first_name": facts["first_name"] or "there", "show": icp.get("invite_show", ""),
              "sender": icp.get("invite_sender", ""), **parts}
    hire = l.get("lane") == "hiring"
    subj = icp.get("invite_subject_hiring" if hire else "invite_subject") or icp.get("invite_subject") or "A podcast invite"
    tmpl = (icp.get("invite_template_hiring") if hire else None) or icp.get("invite_template") or DEFAULT_TEMPLATE
    return {"subject": sources.fill_template(subject_t if subject_t is not None else subj, values),
            "body": sources.fill_template(body_t if body_t is not None else tmpl, values)}


@app.post("/api/clients/<cid>/preview-email")
def preview_email(cid):
    """Write one real email from the template in the settings box, unsaved, so the host sees the finished thing."""
    c = client_or_404(cid)
    body = request.get_json(silent=True) or {}
    if not os.environ.get("ANTHROPIC_API_KEY"):
        return jsonify(error="Add ANTHROPIC_API_KEY in Render to preview emails"), 400
    icp = {**c["icp"], **{k: body[k] for k in ("invite_show", "invite_sender") if body.get(k)}}
    leads = [l for l in load()["leads"].get(cid, {}).values() if l["lane"] == body.get("lane", "podcast")]
    if not leads:
        return jsonify(error="Find some leads first, then the preview uses one of them"), 400
    if body.get("lane") == "hiring":
        # a hiring email goes to a named person, so only companies whose people have been found can be previewed
        leads = [l for l in leads if l.get("contacts")]
        if not leads:
            return jsonify(error="Press Find emails on a few hiring companies first, so the preview knows who the email is to"), 400
    pick = sorted(leads, key=lambda l: (bool(l.get("contacts")), l.get("score", 0)), reverse=True)
    skip = int(body.get("n") or 0) % len(pick)
    l = pick[skip]
    p = (l.get("contacts") or [{"name": l.get("name", ""), "title": l.get("title", ""), "email": ""}])[0]
    try:
        d = build_invite(icp, l, p, body.get("invite_subject"), body.get("invite_template"))
    except sources.SourceError as e:
        return jsonify(error=str(e)), 502
    save()
    return jsonify(lead=(p.get("name") or l.get("name") or "") + (f", {l.get('company')}" if l.get("company") else ""),
                   subject=d["subject"], body=d["body"], background=p.get("background") or [])


def plural_s(n, word):
    return f"{n} {word}" + ("" if n == 1 else "s")


def do_write_emails(cid, lane, keys):
    RUNS[side(cid)] = {"running": True, "log": [], "started": now()}
    lines = RUNS[side(cid)]["log"]

    def log(m):
        lines.append(f"{time.strftime('%H:%M:%S')} {m}")

    try:
        write_emails_into(cid, lane, keys, log)
    except Exception as e:  # noqa: BLE001
        log(f"Stopped: {e}")
    finally:
        RUNS[side(cid)]["running"] = False


def write_emails_into(cid, lane, keys, log):
    """Write the invite for each chosen lead, logging to the run already open."""
    if True:
        c = load()["clients"][cid]
        # writing is harmless, so sent leads can be drafted too, to preview the wording
        rows = _pick(cid, lane, keys, ("ready",))
        # an upload can be written before its email is found: the invite is kept on a stand in contact and moved
        # onto the real one when Find emails runs, so D can write a batch first and pay for emails second
        for l in rows:
            if not l.get("contacts") and l["status"] == "uploaded" and l.get("name"):
                l["contacts"] = [{"email": "", "name": l["name"], "title": l.get("title", ""), "provider": "Pending"}]
        rows = [l for l in rows if l.get("contacts") and l["status"] in ("ready", "contacted", "uploaded")]
        # only people with no email written yet, or still on the standard one, so nothing is paid for twice
        # and an edited email is never overwritten
        jobs = [(l, p) for l in rows for p in l["contacts"]
                if not p.get("draft") or (p["draft"].get("fallback") and not p["draft"].get("edited"))]
        kept = sum(1 for l in rows for p in l["contacts"] if p.get("draft")) - sum(1 for _, p in jobs if p.get("draft"))
        if kept:
            log(f"Left {plural_s(kept, 'email')} already written as they are")
        log(f"Writing {plural_s(len(jobs), 'email')} for {c['icp'].get('invite_show')} in "
            f"{c['icp'].get('invite_sender')}'s voice")

        def one(job):
            return job, build_invite(c["icp"], job[0], job[1])

        from concurrent.futures import ThreadPoolExecutor
        done = failed = 0
        with ThreadPoolExecutor(max_workers=4) as pool:
            futs = [pool.submit(one, j) for j in jobs]
            futs_who = {id(f): (j[1].get("name") or j[0].get("name") or j[0].get("company") or "one lead") for f, j in zip(futs, jobs)}
            futs_job = {id(f): j for f, j in zip(futs, jobs)}
            for f in futs:
                try:
                    (l, p), d = f.result()
                except sources.SourceError as e:
                    l, p = futs_job[id(f)]
                    who = futs_who.get(id(f), "one lead")
                    if alerts.check("Anthropic", e):
                        log("The Anthropic account is out of credit, so writing stopped")
                        break
                    # never leave someone without an email: fall back to the standard version with no personal line
                    p["draft"] = {**build_invite(c["icp"], l, p, parts=STANDARD_PARTS), "written": now(), "fallback": True}
                    failed += 1
                    log(f"Used the standard email for {who}, the personal line could not be written ({str(e)[:160]})")
                    continue
                if d is None:
                    log("Add ANTHROPIC_API_KEY in Render to write emails")
                    break
                p["draft"] = {**d, "written": now()}
                done += 1
        save()
        log(f"Done. {plural_s(done, 'personal email')} written" + (f", {failed} on the standard email. Tick those and press Write emails to try the personal version again" if failed else "")
            + ". Read them on each lead card before sending")


def do_rescore(cid, lane, keys):
    RUNS[side(cid)] = {"running": True, "log": [], "started": now()}
    lines = RUNS[side(cid)]["log"]

    def log(m):
        lines.append(f"{time.strftime('%H:%M:%S')} {m}")

    try:
        c = load()["clients"][cid]
        rows = [l for l in _pick(cid, lane, keys, ("new", "ready", "no_email", "awaiting", "approved"))
                if l["status"] in ("new", "ready", "no_email", "awaiting", "approved", "uploaded")]
        log(f"Rescoring {plural_s(len(rows), 'lead')} with the current scoring and ICP")
        before = {l["key"]: l.get("score") for l in rows}
        for l in rows:
            for k in ("score", "band", "score_reasons"):
                l.pop(k, None)
        enrich.enrich(rows, c["icp"], log)
        save()
        moved = sum(1 for l in rows if before.get(l["key"]) != l.get("score"))
        floor = float(c["icp"].get("min_score") or 7)
        under = sum(1 for l in rows if l.get("score", 0) < floor)
        if c["icp"].get("segments"):
            seg = [l.get("segment") or "unsure" for l in rows if l.get("lane") == "podcast"]
            log(f"Types: {seg.count('partner')} potential partners, {seg.count('buyer')} buyers, "
                f"{seg.count('competitor')} competitors and {seg.count('neither')} not a partner type (both now under 6), "
                f"{seg.count('unsure')} the AI could not place")
        log(f"Done. {moved} {'score' if moved == 1 else 'scores'} changed" + (f", {under} now under your floor of {floor:g}, so you can skip them" if under else ""))
    except Exception as e:  # noqa: BLE001
        log(f"Stopped: {e}")
    finally:
        RUNS[side(cid)]["running"] = False


@app.post("/api/clients/<cid>/leads/delete-uploaded")
def delete_uploaded(cid):
    """Delete uploaded leads (the ticked ones, or every upload when all is true), so a file can be imported again.
    Only leads still in Uploaded can be deleted; anything moved on or sent is kept."""
    client_or_404(cid)
    body = request.get_json(silent=True) or {}
    keys, every = body.get("keys") or [], bool(body.get("all"))
    if not keys and not every:
        return jsonify(error="Tick the uploads to delete first"), 400
    if RUNS.get(side(cid), {}).get("running"):
        return jsonify(error="Wait for the scoring or email job on this client to finish first"), 409
    data = load()
    leads = data["leads"].get(cid, {})
    tab = body.get("tab") or "uploaded"
    gone = [k for k, l in leads.items() if l["status"] == "uploaded" and ((every and tab_of(l) == tab) or k in keys)]
    for k in gone:
        del leads[k]
    save()
    return jsonify(deleted=len(gone))


@app.post("/api/clients/<cid>/leads/to-ready")
def uploads_to_ready(cid):
    """Move reviewed uploads to Ready to send. Only leads with an email can move; the rest stay in Uploaded."""
    client_or_404(cid)
    keys = (request.get_json(silent=True) or {}).get("keys") or []
    if not keys:
        return jsonify(error="Tick the uploaded leads you are happy with first"), 400
    data = load()
    leads = data["leads"].get(cid, {})
    moved = no_email = 0
    for k in keys:
        l = leads.get(k)
        if not l or l["status"] != "uploaded":
            continue
        if any(p.get("email") for p in l.get("contacts", [])):
            l["status"], l["updated"] = "ready", now()
            moved += 1
        else:
            no_email += 1
    save()
    return jsonify(moved=moved, no_email=no_email)


@app.post("/api/clients/<cid>/leads/reopen")
def reopen_leads(cid):
    """Put sent, exported or skipped leads back into the flow, and take them off the contacted list so they can be sent again.
    Leads with an email go to Ready to send, the rest to New."""
    client_or_404(cid)
    keys = (request.get_json(silent=True) or {}).get("keys") or []
    if not keys:
        return jsonify(error="Select the leads to move back first"), 400
    data = load()
    leads = data["leads"].get(cid, {})
    emails, names, moved = set(), set(), 0
    for k in keys:
        l = leads.get(k)
        if not l or l["status"] not in ("contacted", "exported", "skipped", "no_email", "awaiting", "approved"):
            continue
        has_email = any(p.get("email") for p in l.get("contacts", []))
        l["status"] = "ready" if has_email else "new"
        l["updated"] = now()
        emails.update((p.get("email") or "").lower() for p in l.get("contacts", []) if p.get("email"))
        if l["lane"] in PERSON_LANES:
            names.add(norm(l.get("name")))
        moved += 1
    before = len(data["contacted"].get(cid, []))
    data["contacted"][cid] = [e for e in data["contacted"].get(cid, [])
                              if not (e.get("email") and e["email"] in emails) and not (not e.get("email") and e.get("name") in names)]
    save()
    return jsonify(moved=moved, uncontacted=before - len(data["contacted"][cid]))


@app.post("/api/clients/<cid>/rescore")
def rescore(cid):
    client_or_404(cid)
    body = request.get_json(silent=True) or {}
    if side_busy(cid):
        return jsonify(error="Already finding or writing emails for this client. Wait for it to finish"), 409
    threading.Thread(target=do_rescore, args=(cid, body.get("lane", "podcast"), body.get("keys") or []), daemon=True).start()
    return jsonify(started=True)


@app.post("/api/clients/<cid>/write-emails")
def write_emails(cid):
    c = client_or_404(cid)
    body = request.get_json(silent=True) or {}
    if side_busy(cid):
        return jsonify(error="Already finding or writing emails for this client. Wait for it to finish"), 409
    if not os.environ.get("ANTHROPIC_API_KEY"):
        return jsonify(error="Add ANTHROPIC_API_KEY in Render to write emails"), 400
    if not c["icp"].get("invite_show") or not c["icp"].get("invite_sender"):
        return jsonify(error="Add the show name and the sender's name in ICP and settings, under Invite emails"), 400
    threading.Thread(target=do_write_emails, args=(cid, body.get("lane", "podcast"), body.get("keys") or []), daemon=True).start()
    return jsonify(started=True)


def do_prepare(cid, lane, keys):
    """Prepare a batch in one press: find the emails, then write the invite for everyone with an email.
    Nothing is sent: the batch stays where it is for D to read, then Move to Ready to send."""
    do_find_emails(cid, lane, keys)
    run = RUNS[side(cid)]
    run["running"] = True
    lines = run["log"]

    def log(m):
        lines.append(f"{time.strftime('%H:%M:%S')} {m}")

    try:
        leads = load()["leads"].get(cid, {})
        got = [k for k in keys if k in leads and leads[k]["status"] in ("uploaded", "ready")
               and any(p.get("email") for p in leads[k].get("contacts", []))]
        if got and os.environ.get("ANTHROPIC_API_KEY"):
            log(f"Now writing the emails for the {plural_s(len(got), 'lead')} with an email")
            write_emails_into(cid, lane, got, log)
        elif not got:
            log("No emails found in this batch, so nothing to write")
        log(f"Prepared {plural_s(len(got), 'lead')}. Nothing was sent: read the emails, then press Move to Ready to send")
    except Exception as e:  # noqa: BLE001
        log(f"Stopped: {e}")
    finally:
        run["running"] = False


def _ats_slugs(l):
    """Names to try on Greenhouse, Lever and Ashby for this lead's company: acme from acme.com, plus the company name
    squashed (Acme Health -> acmehealth) and hyphenated (acme-health)."""
    out = []
    d = norm_domain(l.get("domain") or "")
    if d:
        out.append(d.split(".")[0])
    name = re.sub(r"[^a-z0-9 ]", "", (l.get("company") or "").lower()).strip()
    for w in (" inc", " llc", " ltd", " corp", " co", " group", " technologies", " technology"):
        if name.endswith(w):
            name = name[: -len(w)].strip()
    if name:
        out += [name.replace(" ", ""), name.replace(" ", "-")]
    seen = []
    for x in out:
        if x and x not in seen:
            seen.append(x)
    return seen[:3]


def _check_hiring_core(cid, keys, log):
    import concurrent.futures as cf
    c = load()["clients"][cid]
    roles = (c.get("icp") or {}).get("hiring_roles") or []
    if not roles:
        log("No hiring roles set for this client. Add them in ICP and settings, under hiring roles")
        return
    leads = load()["leads"].get(cid, {})
    rows = [leads[k] for k in keys if k in leads and leads[k].get("lane") == "podcast"
            and "Speaker hiring" not in (leads[k].get("signal"), leads[k].get("group"))]
    log(f"Checking the careers pages of {len(rows)} {'company' if len(rows) == 1 else 'companies'} for {', '.join(roles[:6])}")
    cache = {}

    def check(l):
        for slug in _ats_slugs(l):
            if slug not in cache:
                try:
                    cache[slug] = sources.careers_page_jobs(slug)
                except Exception:  # noqa: BLE001
                    cache[slug] = []
            jobs = [j for j in cache[slug] if lanes.role_match(j.get("title", ""), roles) and lanes._within(j.get("date", ""), 45)]
            if jobs:
                return jobs[0]
            if cache[slug]:
                return None  # found their careers page, nothing that counts
        return None

    hits = 0
    with cf.ThreadPoolExecutor(8) as pool:
        for l, job in zip(rows, pool.map(check, rows)):
            if not job:
                continue
            l["signal"] = "Speaker hiring"
            imp = l.setdefault("imported", {})
            imp["job_title"], imp["job_url"], imp["job_posted"] = job.get("title", ""), job.get("url", ""), job.get("date", "")
            l["updated"] = now()
            hits += 1
            log(f"{l.get('name', '')} at {l.get('company', '')}: hiring a {job.get('title', '')}")
    store.save()
    log(f"Done. {plural_s(hits, 'speaker')} now Speaker hiring, out of {len(rows)} checked. Companies not on "
        "Greenhouse, Lever or Ashby cannot be checked this way; the nightly runs check those")
    return hits


def auto_check_hiring(cid, keys):
    """Runs on its own after every import and every in-app search, so no speaker at a hiring company is missed."""
    try:
        if not keys or not ((load()["clients"].get(cid) or {}).get("icp") or {}).get("hiring_roles"):
            return
        _check_hiring_core(cid, keys, lambda m: print("HIRING CHECK " + m, flush=True))
    except Exception as e:  # noqa: BLE001
        print(f"HIRING CHECK failed: {e}", flush=True)


def do_check_hiring(cid, keys):
    """For speakers already in the list, look on their company's own careers page (Greenhouse, Lever or Ashby, free)
    for a live job in the client's hiring roles posted in the last 45 days. A match makes them Speaker hiring.
    The job is shown on the card only and never reaches the email."""
    import concurrent.futures as cf
    RUNS[side(cid)] = {"running": True, "log": [], "started": now()}
    lines = RUNS[side(cid)]["log"]

    def log(m):
        lines.append(f"{time.strftime('%H:%M:%S')} {m}")

    try:
        _check_hiring_core(cid, keys, log)
    except Exception as e:  # noqa: BLE001
        log(f"Stopped: {e}")
    finally:
        RUNS[side(cid)]["running"] = False


@app.post("/api/clients/<cid>/check-hiring")
def check_hiring(cid):
    client_or_404(cid)
    keys = (request.get_json(silent=True) or {}).get("keys") or []
    if not keys:
        return jsonify(error="No speakers to check in this list"), 400
    if side_busy(cid):
        return jsonify(error="Already working on this client. Wait for it to finish"), 409
    threading.Thread(target=do_check_hiring, args=(cid, keys[:300]), daemon=True).start()
    return jsonify(started=True, count=min(len(keys), 300))


@app.post("/api/clients/<cid>/prepare")
def prepare(cid):
    c = client_or_404(cid)
    body = request.get_json(silent=True) or {}
    keys = body.get("keys") or []
    if not keys:
        return jsonify(error="Nothing left to prepare in this list"), 400
    if side_busy(cid):
        return jsonify(error="Already finding or writing emails for this client. Wait for it to finish"), 409
    if not os.environ.get("ANYMAILFINDER_API_KEY"):
        return jsonify(error="Add ANYMAILFINDER_API_KEY in Render to find emails here"), 400
    if not c["icp"].get("invite_show") or not c["icp"].get("invite_sender"):
        return jsonify(error="Add the show name and the sender's name in ICP and settings, under Invite emails"), 400
    threading.Thread(target=do_prepare, args=(cid, body.get("lane", "podcast"), keys), daemon=True).start()
    return jsonify(started=True, count=len(keys))


def _show_name(l):
    ev = (l.get("evidence") or [{}])[0]
    lab = (ev.get("label") or "").split(": ")[0]
    lab = re.split(r"\s+on\s+", lab, maxsplit=1)[0].strip()
    return lab[:80]


def _slice_name(l):
    imp = l.get("imported") or {}
    if l.get("source") == "import":
        return imp.get("slice") or imp.get("group") or "Uploaded file"
    return {"hiring": "App search: hiring", "companies": "App search: companies"}.get(l.get("source") if l.get("source") == "companies" else l.get("lane"), "App search: podcasts and speakers")


def signal_from_note(note):
    """Nightly scheduled runs write a buying signal at the start of the fit note ("Signal: Raised funding, Dec 2026.").
    Read it back into the same fields the Signals lane uses, so results can be compared signal by signal."""
    m = re.match(r"\s*signal:\s*([^,.]+)", note or "", re.I)
    if not m:
        return {}
    said = enrich.norm(m.group(1))
    best = None
    for k, v in lanes.SIGNALS.items():  # the exact signal name first
        lab = enrich.norm(v[0])
        if said == lab or said.startswith(lab) or (len(said) > 8 and lab.startswith(said)):
            return {"signal_kind": k, "signal_label": v[0]}
    said = re.sub(r"\bmarketing\b", "mktg", said)
    if "grant" in said:
        return {"signal_kind": "water_grants", "signal_label": lanes.SIGNALS["water_grants"][0]}
    if "mktg" in said or re.search(r"\b(cmo|cro|head of sales|vp sales)\b", said):
        return {"signal_kind": "new_gtm_leader", "signal_label": lanes.SIGNALS["new_gtm_leader"][0]}
    for k, v in lanes.SIGNALS.items():
        lab = enrich.norm(v[0])
        if said == lab or lab.startswith(said) or said.startswith(lab) or \
                (k == "rollup" and "roll" in said) or (k == "quiet_podcast" and "podcast" in said) or \
                (k == "new_market" and ("market" in said or "office" in said)) or (k == "tradeshow" and ("trade" in said or "exhibit" in said)) or \
                (k == "acquisition" and ("bought" in said or "acqui" in said)) or (k == "launch" and "launch" in said) or \
                (k == "funding" and ("fund" in said or "raised" in said)) or (k == "breach" and "breach" in said) or \
                (k == "deal_hiring" and "deal work" in said) or (k == "deal_services" and "deal services" in said) or \
                (k == "new_gtm_leader" and ("marketing" in said or "sales" in said)) or \
                (k == "new_ai_leader" and " ai" in " " + said) or (k == "new_tech_leader" and ("technology leader" in said or "cio" in said or "cto" in said or "ciso" in said)) or \
                (k == "ehr_move" and ("records" in said or "ehr" in said or "epic" in said)) or \
                (k == "partner_programme" and ("partner" in said or "integrator list" in said)) or (k == "water_grants" and "grant" in said):
            best = k
            break
    return {"signal_kind": best, "signal_label": lanes.SIGNALS[best][0]} if best else {}


def _buying_signal(l):
    if l.get("signal_kind") in lanes.SIGNALS:
        return lanes.SIGNALS[l["signal_kind"]][0]
    lab = (signal_from_note(l.get("fit_note")) or {}).get("signal_label")
    if lab:
        return lab
    # Hiring leads sit in the same table, so every signal's reply rate can be compared side by side.
    if "Speaker hiring" in (l.get("signal"), l.get("group")):
        return "Speaker hiring"
    if l.get("signal") == "Hiring" or l.get("lane") == "hiring" or l.get("source") == "hiring":
        return "Hiring"
    return "No buying signal"


def source_results(cid, since=""):
    """Found, skipped, sent and replied for each run slice and each show or event, so the runs can lean into what gets yeses."""
    leads = [l for l in load()["leads"].get(cid, {}).values() if (l.get("first_seen") or "") >= since]

    def tally(keyf, min_sent=0):
        t = {}
        for l in leads:
            k = keyf(l)
            if not k:
                continue
            r = t.setdefault(k, {"name": k, "found": 0, "skipped": 0, "sent": 0, "replied": 0, "scores": []})
            r["found"] += 1
            r["skipped"] += l["status"] == "skipped"
            sent = l["status"] == "contacted" or bool(l.get("sent"))
            r["sent"] += sent
            r["replied"] += bool(sent and l.get("replied"))
            if isinstance(l.get("score"), (int, float)):
                r["scores"].append(l["score"])
        out = []
        for r in t.values():
            sc = r.pop("scores")
            r["avg_score"] = round(sum(sc) / len(sc), 1) if sc else None
            r["reply_rate"] = round(100 * r["replied"] / r["sent"]) if r["sent"] else None
            if r["sent"] >= min_sent:
                out.append(r)
        return sorted(out, key=lambda r: (-(r["reply_rate"] or 0), -r["sent"], -r["found"]))

    return {"slices": tally(_slice_name), "shows": tally(_show_name)[:40],
            "signals": tally(lambda l: l.get("signal") or ("Hiring" if l.get("lane") == "hiring" else "Speaker only")),
            "buying": tally(_buying_signal)}


@app.get("/api/clients/<cid>/source-results")
def source_results_route(cid):
    client_or_404(cid)
    return jsonify(**source_results(cid))


def _lists_summary(leads):
    """How many leads sit in each list right now (all time, every lane), and what the Uploaded list is made of."""
    tabs, up = {}, {}
    for l in leads.values():
        t = tab_of(l)
        tabs[t] = tabs.get(t, 0) + 1
        if t == "uploaded":
            imp = l.get("imported") or {}
            k = (f"file {imp.get('file') or 'unnamed'}" if l.get("source") == "import" else f"found in the app ({l.get('lane')})") \
                + f", first seen {(l.get('first_seen') or '')[:7] or 'unknown'}"
            up[k] = up.get(k, 0) + 1
    names = {"new": "New", "runs": "Scheduled runs", "uploaded": "Uploaded", "past": "Past contacts"}
    head = "Lists now: " + ", ".join(f"{names.get(k, k)} {v}" for k, v in sorted(tabs.items(), key=lambda x: -x[1]))
    if up:
        head += "\nUploaded is made of: " + " / ".join(f"{k}: {v}" for k, v in sorted(up.items(), key=lambda x: -x[1])[:15])
    return head


@app.get("/review/<token>")
def weekly_review(token):
    """The week's leads for one client as plain text, for the Sunday quality check: every lead found in the last
    N days with its slice, signal, score, status and fit note, then the results by slice and show."""
    if not hmac.compare_digest(token, lookup_token()):
        return Response("Not found", status=404)
    want = (request.args.get("client") or "").strip().lower()
    days = max(1, min(60, int(request.args.get("days") or 7)))
    data = load()
    cid = next((k for k, c in data["clients"].items() if c["name"].strip().lower() == want), None)
    if not cid:
        return Response("Clients: " + ", ".join(c["name"] for c in data["clients"].values()), status=404, mimetype="text/plain")
    since = time.strftime("%Y-%m-%d", time.gmtime(time.time() - days * 86400))
    rows = sorted([l for l in data["leads"].get(cid, {}).values() if (l.get("first_seen") or "") >= since],
                  key=lambda l: l.get("first_seen") or "", reverse=True)
    ss = store.SAVE_STATE
    out = [f"{data['clients'][cid]['name']}: {len(rows)} leads found since {since}",
           f"Storage: last saved to disk {ss['last_ok'] or 'not since this start'}"
           + ("\nReconcile: " + " / ".join((data.get("reconcile_v1") or {}).get("report")
                                           or [("running" if RECONCILE_STATE["running"] else "not run yet")
                                               + (" (last try FAILED: " + RECONCILE_STATE["error"].strip().splitlines()[-1][:200] + ")"
                                                  if RECONCILE_STATE["error"] else "")]))
           + (f", {ss['fails']} failed saves in a row ({ss['last_error'][:120]})" if ss["fails"] else "")
           + ("\nPast contacts: " + data["tg_past_contacts_v1_report"] if data.get("tg_past_contacts_v1_report") else "")
           + ("\nRun slices: " + data["tg_run_slices_v1_report"] if data.get("tg_run_slices_v1_report") else "")
           + ("\nToo big: " + data["ph_too_big_v1_report"] if data.get("ph_too_big_v1_report") else "")
           + ("\nExclude fix (scores given back): " + data["fix_exclude_v1_report"] if data.get("fix_exclude_v1_report") else "")
           + ("\nSignal check of current leads:\n" + data["signal_check_v1_report"] if data.get("signal_check_v1_report") else "")
           + "\nDaily companies run (" + f"{DAILY_COMPANIES_N} each from {DAILY_COMPANIES_HOUR}:00 London): "
           + (((data.get("daily_companies") or {}).get("last") or "not run yet") + ", "
              + (" / ".join((data.get("daily_companies") or {}).get("report") or []) or "running"))
           + "\nApify this month (daily hiring runs, budget $" + f"{DAILY_APIFY_MONTH_USD:g}): $"
           + f"{float((data.get('daily_apify') or {}).get('spent') or 0):.2f}"
           + "\n" + _lists_summary(data["leads"].get(cid, {}))
           + "\nSpeaker hiring check of older leads: " + (" / ".join((data.get("hiring_backfill_v1") or {}).get("report") or []) or ("running" if BG.get("backfill") and BG["backfill"].is_alive() else "not done yet"))
           + "\nJob re-check: " + (lambda j: f"{j['date'][:10]}, {j.get('checked', 0)} checked, {j.get('dropped', 0)} lost the tag" if j else "not done yet")(data.get("job_recheck")), "",
           "found | slice | group | signal | score | status | title | company | domain | domain check | engagement | fit note"]
    for l in rows:
        dc = l.get("domain_check") or {}
        out.append(" | ".join(str(x) for x in (
            (l.get("first_seen") or "")[:10], _slice_name(l), l.get("group", ""), l.get("signal", ""),
            "" if l.get("score") is None else round(l["score"], 1),
            LOOKUP_STATUS.get(l["status"], l["status"]) + (f" ({l['skip_reason']})" if l.get("skip_reason") else ""),
            l.get("title", ""), l.get("company", ""), l.get("domain", ""), dc.get("code", ""),
            _show_name(l), l.get("fit_note", ""))))
    res = source_results(cid)
    for part, title in (("slices", "RESULTS BY SLICE (all time)"), ("signals", "RESULTS BY SIGNAL (all time)"),
                        ("buying", "RESULTS BY BUYING SIGNAL (all time)"),
                        ("shows", "RESULTS BY SHOW OR EVENT (all time, top 40)")):
        out += ["", title, "name | found | skipped | sent | replied | reply rate | average score"]
        out += [f"{r['name']} | {r['found']} | {r['skipped']} | {r['sent']} | {r['replied']} | "
                f"{'' if r['reply_rate'] is None else str(r['reply_rate']) + '%'} | {r['avg_score'] or ''}" for r in res[part]]
    return Response("\n".join(out), mimetype="text/plain")


@app.post("/api/clients/<cid>/draft")
def save_draft(cid):
    client_or_404(cid)
    body = request.get_json(silent=True) or {}
    l = load()["leads"].get(cid, {}).get(body.get("key", ""))
    if not l:
        return jsonify(error="Lead not found"), 404
    for p in l.get("contacts", []):
        if p["email"] == body.get("email"):
            subject = sources.clean_invite(str(body.get("subject", "")))
            text = sources.clean_invite(str(body.get("body", "")), body=True)
            if not subject or not text:
                return jsonify(error="The subject and the email both need something in them"), 400
            p["draft"] = {"subject": subject, "body": text, "written": now(), "edited": True}
            save()
            return jsonify(ok=True, draft=p["draft"])
    return jsonify(error="That email is not on this lead"), 404


@app.post("/api/clients/<cid>/draft/test")
def test_draft(cid):
    """Email one written invite to yourself, exactly as it would look, before any prospect gets it."""
    client_or_404(cid)
    body = request.get_json(silent=True) or {}
    l = load()["leads"].get(cid, {}).get(body.get("key", ""))
    p = next((x for x in (l or {}).get("contacts", []) if x["email"] == body.get("email")), None)
    if not p or not p.get("draft"):
        return jsonify(error="Write this email first"), 400
    try:
        to = alerts.send_test(p["draft"]["subject"], sources.invite_html(p["draft"]["body"]), p["draft"]["body"])
    except RuntimeError as e:
        return jsonify(error=str(e)), 400
    return jsonify(sent_to=to)


@app.post("/api/clients/<cid>/draft/test-instantly")
def test_draft_instantly(cid):
    """Put you in the Send to me campaign carrying this person's written email, so Instantly sends it to you
    from the real sending account. A fresh plus address each time, so Instantly never skips it as a repeat."""
    c = client_or_404(cid)
    body = request.get_json(silent=True) or {}
    inst = c["instantly"]
    key = inst.get("api_key") or os.environ.get("INSTANTLY_API_KEY", "")
    if not key:
        return jsonify(error="Add the Instantly API key first"), 400
    test_email = (inst.get("test_email") or os.environ.get("ALERT_EMAIL", "").split(",")[0]).strip()
    if not inst.get("test_campaign") or "@" not in test_email:
        return jsonify(error="Add the Send to me campaign ID and your email in ICP and settings, under Instantly"), 400
    l = load()["leads"].get(cid, {}).get(body.get("key", ""))
    p = next((x for x in (l or {}).get("contacts", []) if x["email"] == body.get("email")), None)
    if not p or not p.get("draft"):
        return jsonify(error="Write this email first"), 400
    user, dom = test_email.split("@", 1)
    addr = f"{user.split('+')[0]}+test{int(time.time())}@{dom}"
    first, last = split_name(p.get("name", ""))
    try:
        sources.instantly_add_lead(key, inst["test_campaign"], {
            "email": addr, "first_name": first, "last_name": last, "skip_if_in_workspace": False,
            "custom_variables": {"subject": p["draft"]["subject"], "email_body": sources.invite_html(p["draft"]["body"])}})
    except sources.SourceError as e:
        return jsonify(error=f"Instantly said: {str(e)[:200]}"), 502
    return jsonify(sent_to=addr)


@app.post("/api/clients/<cid>/send-test")
def send_test_campaign(cid):
    """Send the ticked leads' written emails to you, through the Send to me campaign, so they arrive from the real
    sending account. Each one goes to a fresh plus address (you+test...@) so Instantly never skips it.
    Nothing goes to the leads, and they stay where they are."""
    c = client_or_404(cid)
    body = request.get_json(silent=True) or {}
    inst = c.get("instantly", {})
    key = inst.get("api_key") or os.environ.get("INSTANTLY_API_KEY", "")
    test_email = (inst.get("test_email") or os.environ.get("ALERT_EMAIL", "").split(",")[0]).strip()
    if not key or not inst.get("test_campaign") or "@" not in test_email:
        return jsonify(error="Add the Instantly API key, the Send to me campaign ID and your email in ICP and settings, under Instantly"), 400
    keys = body.get("keys") or []
    if not keys:
        return jsonify(error="Tick the leads you want sent to you first"), 400
    user, dom = test_email.split("@", 1)
    user = user.split("+")[0]
    leads = load()["leads"].get(cid, {})
    sent, failed, unwritten, n = 0, [], 0, 0
    stamp = int(time.time())
    for k in keys:
        l = leads.get(k)
        if not l:
            continue
        for p in l.get("contacts", []):
            if not p.get("draft"):
                unwritten += 1
                continue
            n += 1
            first, last = split_name(p.get("name", ""))
            try:
                sources.instantly_add_lead(key, inst["test_campaign"], {
                    "email": f"{user}+test{stamp}{n}@{dom}", "first_name": first, "last_name": last,
                    "skip_if_in_workspace": False,
                    "custom_variables": {"subject": p["draft"]["subject"], "email_body": sources.invite_html(p["draft"]["body"])}})
                sent += 1
            except sources.SourceError as e:
                failed.append({"email": p["email"], "error": str(e)[:160]})
                if len(failed) >= 3 and not sent:
                    break
    return jsonify(sent=sent, failed=failed, not_written=unwritten, to=f"{user}@{dom}")


@app.post("/api/clients/<cid>/send")
def send_ready(cid):
    c = client_or_404(cid)
    body = request.get_json(silent=True) or {}
    lane = body.get("lane", "podcast")
    key = c["instantly"].get("api_key") or os.environ.get("INSTANTLY_API_KEY", "")
    campaign = c["instantly"].get(f"{lane}_campaign", "")
    if not key or not campaign:
        return jsonify(error=f"Add the Instantly API key and the {lane} campaign ID in this client's settings first"), 400
    rows = _pick(cid, lane, body.get("keys") or [], ("ready",))
    rows = [l for l in rows if l["status"] == "ready"]
    if c["icp"].get("needs_approval"):
        held = [l for l in rows if l.get("approval") != "yes"]
        rows = [l for l in rows if l.get("approval") == "yes"]
        if held and not rows:
            return jsonify(error=f"{c['name']} approves every person first, and none of these has been approved yet. "
                                 "Send them for approval, then upload the sheet they send back"), 400
    today = time.strftime("%Y-%m-%d")
    waiting = [l for l in rows if (l.get("send_after") or "") > today]  # talk not held yet: the email reads as after it
    rows = [l for l in rows if l not in waiting]
    if waiting and not rows:
        return jsonify(error=f"{plural_s(len(waiting), 'lead')} {'is' if len(waiting) == 1 else 'are'} waiting for a talk to happen. "
                             f"The first can go on {min(l['send_after'] for l in waiting)}"), 400
    custom = bool(c["icp"].get("custom_emails"))
    unwritten = []
    if custom:
        # the campaign template is just {{subject}} and {{email_body}}, so a lead with no written email would go out blank
        unwritten = [l for l in rows if any(not p.get("draft") for p in l.get("contacts", []))]
        rows = [l for l in rows if l not in unwritten]
        if not rows:
            return jsonify(error="Write the emails first. This client sends a written email per person, "
                                 "and none of the selected leads has one yet"), 400
    idx = contacted_index(cid)
    sent, failed, already, done, standard = 0, [], 0, [], 0
    for l in rows:
        ok_any = False
        for p in l.get("contacts", []):
            if p["email"] in idx["email"]:
                already += 1
                continue
            first, last = split_name(p.get("name", ""))
            extra = {}
            if custom:
                extra = {"custom_variables": {"subject": p["draft"]["subject"],
                                              "email_body": sources.invite_html(p["draft"]["body"])}}
            try:
                sources.instantly_add_lead(key, campaign, {"email": p["email"], "first_name": first, "last_name": last,
                                                           "company_name": l.get("company", ""), "website": l.get("domain", ""),
                                                           "skip_if_in_workspace": not l.get("recontact"), **extra})
            except sources.SourceError as e:
                failed.append({"email": p["email"], "error": str(e)[:160]})
                if alerts.check("Instantly", e):
                    break
                if len(failed) >= 5 and sent == 0:
                    break
                continue
            sent += 1
            if custom and p["draft"].get("fallback") and not p["draft"].get("edited"):
                standard += 1
            ok_any = True
            idx["email"].add(p["email"])
            done.append({"email": p["email"], "name": p.get("name", ""), "company": l.get("company", ""), "domain": l.get("domain", "")})
        if ok_any or (l.get("contacts") and all(p["email"] in idx["email"] for p in l["contacts"])):
            l["status"] = "contacted"
            l["sent"] = now()
        if len(failed) >= 5 and sent == 0:
            break
    add_contacted(cid, done, f"Instantly {lane} campaign")
    save()
    return jsonify(sent=sent, failed=failed, already_there=already, not_written=len(unwritten), standard=standard,
                   waiting=len(waiting))


# ------------------------------------------------------------------ contacted record

@app.get("/api/clients/<cid>/contacted")
def contacted(cid):
    client_or_404(cid)
    lst = load()["contacted"].get(cid, [])
    return jsonify(total=len(lst), recent=list(reversed(lst[-200:])))


@app.post("/api/clients/<cid>/contacted")
def add_contacted_route(cid):
    client_or_404(cid)
    entries = []
    if request.files.get("file"):
        text = request.files["file"].read().decode("utf-8-sig", "replace")
        for raw in csv.DictReader(io.StringIO(text)):
            entries.append({"email": _col(raw, "email", "email_address", "work_email"),
                            "name": _col(raw, "full_name", "name") or " ".join(x for x in [_col(raw, "first_name", "firstname"), _col(raw, "last_name", "lastname")] if x),
                            "company": _col(raw, "company_name", "company", "companyname"),
                            "domain": _col(raw, "domain", "website", "company_domain")})
    else:
        for line in ((request.get_json(silent=True) or {}).get("text") or "").splitlines():
            line = line.strip()
            if not line:
                continue
            if "@" in line:
                entries.append({"email": line})
            elif "." in line and " " not in line:
                entries.append({"domain": line})
            else:
                entries.append({"name": line})
    added = add_contacted(cid, entries, "added by hand")
    save()
    return jsonify(added=added, total=len(load()["contacted"].get(cid, [])))


@app.post("/api/clients/<cid>/contacted/sync")
def sync_instantly(cid):
    c = client_or_404(cid)
    key = c["instantly"].get("api_key") or os.environ.get("INSTANTLY_API_KEY", "")
    if not key:
        return jsonify(error="Add this client's Instantly API key first"), 400
    total, errors = 0, []
    for lane in LANES:
        camp = c["instantly"].get(f"{lane}_campaign")
        if not camp:
            continue
        try:
            got = sources.instantly_list_leads(key, camp)
        except sources.SourceError as e:
            errors.append(f"{lane}: {e}")
            continue
        total += add_contacted(cid, [{"email": g["email"], "name": f"{g['first_name']} {g['last_name']}".strip(),
                                      "company": g["company_name"], "domain": g["website"]} for g in got],
                               f"synced from Instantly {lane} campaign")
    save()
    return jsonify(added=total, errors=errors, total=len(load()["contacted"].get(cid, [])))


# dg, 29 Dec 2026: TradeGauge's old Instantly campaign lists move to Past contacts (emailed before, so the Instantly
# "already in workspace" skip must be off for them), and firms dg is already talking to (his 22 Dec list) go to Skipped.
TG_PAST_LISTS = {"cpa custom", "cpa firms", "cpa speakers", "cpa non speakers", "lenders"}
TG_IN_TALKS = [("Miller Cooper", ("miller cooper", "millercooper")), ("CLA", ("cla", "claconnect", "cliftonlarsonallen")),
               ("SC&H", ("sc h", "sch", "schgroup")), ("BMF", ("bmf",)), ("Viking", ("viking",)), ("GHJ", ("ghj",)),
               ("Blue River", ("blue river", "blueriver")), ("Treewalk", ("treewalk",)), ("TobinLeff", ("tobinleff", "tobin leff")),
               ("Murphy Business", ("murphy business", "murphybusiness")), ("Socorro Partners", ("socorro",)),
               ("EY", ("ey", "ernst young")), ("Baker Newman Noyes", ("baker newman noyes", "bnncpa")), ("Aprio", ("aprio",)),
               ("Citrin Cooperman", ("citrin cooperman", "citrincooperman")), ("EisnerAmper", ("eisneramper", "eisner amper", "eisner advisory"))]


def _in_talks_firm(l):
    name = " " + re.sub(r"[^a-z0-9]+", " ", (l.get("company") or "").lower().replace("&", " ")).strip() + " "
    dom = (l.get("domain") or "").lower().split(".")[0]
    for label, keys in TG_IN_TALKS:
        for k in keys:
            if name.startswith(" " + k + " ") or dom == k.replace(" ", ""):
                return label
    return ""


def tg_past_contacts_v1():
    data = load()
    if data.get("tg_past_contacts_v1") == 1:
        return
    moved = skipped = 0
    for cid, c in data["clients"].items():
        if c["name"].strip().lower() != "tradegauge":
            continue
        for l in data["leads"].get(cid, {}).values():
            if l.get("status") not in ("uploaded", "new"):
                continue
            imp = l.get("imported") or {}
            firm = _in_talks_firm(l)
            if firm:
                l["status"] = "skipped"
                l["skip_reason"] = f"already in talks with {firm} (dg, 22 Dec 2026)"
                skipped += 1
            elif l.get("status") == "uploaded" and l.get("source") == "import" and not imp.get("slice") \
                    and (imp.get("group") or "").strip().lower() in TG_PAST_LISTS:
                l["recontact"] = True
                moved += 1
    data["tg_past_contacts_v1"] = 1
    data["tg_past_contacts_v1_report"] = f"TradeGauge: {moved} leads from old Instantly campaigns moved to Past contacts, {skipped} at firms already in talks moved to Skipped"
    save()
    print("PAST CONTACTS", data["tg_past_contacts_v1_report"], flush=True)


def tg_run_slices_v1():
    """dg, 29 Dec 2026: some TradeGauge run files (the valuation slices) were not named DATE_CLIENT_SLICE.csv, so their
    leads had no slice and sat in Uploaded. Their Group column holds the slice name (ValuationUS, ValuationCA catchup),
    so copy it across and they show in Scheduled runs. The old campaign lists are left alone."""
    data = load()
    if data.get("tg_run_slices_v1") == 1:
        return
    n = 0
    for cid, c in data["clients"].items():
        if c["name"].strip().lower() != "tradegauge":
            continue
        for l in data["leads"].get(cid, {}).values():
            imp = l.get("imported") or {}
            g = (imp.get("group") or "").strip()
            if l.get("source") == "import" and not imp.get("slice") and not l.get("recontact") and g \
                    and g.lower() not in TG_PAST_LISTS:
                imp["slice"] = g[:40]
                l["imported"] = imp
                n += 1
    data["tg_run_slices_v1"] = 1
    data["tg_run_slices_v1_report"] = f"TradeGauge: {n} run leads with no slice moved to Scheduled runs"
    save()
    print("RUN SLICES", data["tg_run_slices_v1_report"], flush=True)


# dg, 30 Dec 2026: Protected Harbor only fits organisations that would hand their infrastructure to a partner of about
# 70 people. These large health systems, academic centres and big children's hospitals came in before that rule.
PH_TOO_BIG = {"archbold", "centracare", "community health network", "cone health", "children's hospital of philadelphia",
              "city of hope", "erlanger", "lee health", "riverside health", "houston methodist", "lcmc health", "mainehealth",
              "ochsner health", "rwjbarnabas health", "penn medicine", "montefiore einstein", "phoenix children's",
              "northeast georgia health system", "keck medicine of usc", "fred hutch cancer center", "sharp healthcare",
              "albany med health system", "summa health", "peacehealth", "dana farber cancer institute", "inova health",
              "uw medicine", "rady children's health", "scripps health", "endeavor health", "premier health", "covenant health",
              "quorum health", "multicare health system", "st. luke's health system", "fmol health", "main line health",
              "memorial health", "hackensack meridian health", "baptist health", "intermountain health", "st. joseph's health",
              "temple health", "medstar health", "st. luke's university health network", "newyork presbyterian",
              "rochester regional health", "sentara health", "corewell health", "baycare", "uw health", "university hospitals",
              "university of vermont health", "valleywise health", "bronson health", "monument health",
              "the university of tennessee medical center", "baptist health care", "carle health", "children's hospital colorado",
              "franciscan health", "children's national hospital", "care new england health system", "tampa general hospital",
              "roswell park comprehensive cancer center", "uc san diego health", "children's mercy", "christianacare",
              "ann and robert h. lurie children's hospital of chicago", "adventist healthcare", "luminis health"}


def ph_too_big_v1():
    data = load()
    if data.get("ph_too_big_v1") == 1:
        return
    n = 0
    for cid, c in data["clients"].items():
        if c["name"].strip().lower() != "protected harbor":
            continue
        for l in data["leads"].get(cid, {}).values():
            if l.get("status") in ("uploaded", "new") and (l.get("company") or "").strip().lower() in PH_TOO_BIG:
                l["status"], l["updated"] = "skipped", now()
                l["skip_reason"] = "Too big for Protected Harbor: large health system with its own IT (dg, 30 Dec 2026)"
                n += 1
    data["ph_too_big_v1"] = 1
    data["ph_too_big_v1_report"] = f"Protected Harbor: {n} leads at large health systems moved to Skipped"
    save()
    print("PH TOO BIG", data["ph_too_big_v1_report"], flush=True)


# ------------------------------------------------------------------ pages

@app.get("/healthz")
def healthz():
    return "ok"


tradegauge_people_v1()
restore_auto_skipped_v1()
signal_from_group_v1()
tg_past_contacts_v1()
tg_run_slices_v1()
ph_too_big_v1()


def reconcile_v1():
    """One time clean up after the 22 to 28 Dec 2026 save bug, which rolled the app back to 22 Dec:
    1. SitePro: the 471 leads on the 7 Dec approval sheet go back to Awaiting approval (they had fallen back to New).
    2. Every client with an Instantly campaign: anyone already in that campaign is marked Sent and added to Contacted,
       so nobody sent between 22 and 28 Dec is invited twice. Matched on email, or on name plus company domain.
    The report shows at the top of /review."""
    data = load()
    if data.get("reconcile_v1"):
        return
    report = []
    try:
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "sitepro_sent_for_approval.json")) as f:
            refs = json.load(f)
    except Exception:  # noqa: BLE001
        refs = []
    for cid, c in data["clients"].items():
        if c["name"].strip().lower() != "sitepro":
            continue
        leads = data["leads"].get(cid, {})
        n = 0
        for ref in refs:
            l = leads.get(ref)
            if l and l["status"] in ("new", "exported", "uploaded") and not l.get("approval"):
                l["status"] = "awaiting"
                l["approval_sent"] = l.get("approval_sent") or "2026-12-07T21:55:00Z"
                n += 1
        report.append(f"SitePro: {n} of {len(refs)} leads on the 7 Dec approval sheet put back in Awaiting approval")
    for cid, c in data["clients"].items():
        key = (c.get("instantly") or {}).get("api_key") or os.environ.get("INSTANTLY_API_KEY", "")
        camps = {v for k, v in (c.get("instantly") or {}).items() if k.endswith("_campaign") and v}
        if not key or not camps:
            continue
        got = []
        for camp in camps:
            try:
                got += sources.instantly_list_leads(key, camp, max_pages=300)
            except Exception as e:  # noqa: BLE001
                report.append(f"{c['name']}: could not read Instantly campaign {camp[:8]}: {str(e)[:120]}")
        if not got:
            continue
        try:
            marked, added = _reconcile_client(data, cid, got)
        except Exception as e:  # noqa: BLE001
            report.append(f"{c['name']}: could not match Instantly leads: {type(e).__name__} {str(e)[:120]}")
            continue
        report.append(f"{c['name']}: {len(got)} people in Instantly; {marked} leads marked Sent, {added} added to Contacted")
    data["reconcile_v1"] = {"date": now(), "report": report}
    save()
    print("RECONCILE " + " / ".join(report), flush=True)


def _reconcile_client(data, cid, got):
    if True:
        emails = {g["email"].lower() for g in got if g.get("email")}
        emails.discard("")
        name_dom = {(norm(f"{g.get('first_name') or ''} {g.get('last_name') or ''}"),
                     norm_domain(g.get("website") or (g.get("email") or "").split("@")[-1]))
                    for g in got if g.get("first_name")}
        marked = 0
        for l in data["leads"].get(cid, {}).values():
            if l.get("status") == "contacted":
                continue
            hit = any(((p or {}).get("email") or "").lower() in emails for p in (l.get("contacts") or []))
            if not hit and l.get("name"):
                hit = (norm(l["name"]), norm_domain(l.get("domain", ""))) in name_dom
            if hit:
                l["status"], l["sent"] = "contacted", l.get("sent") or now()
                l["restored_sent"] = "from Instantly after the Dec 2026 save bug"
                marked += 1
        data.setdefault("contacted", {})
        added = add_contacted(cid, [{"email": g.get("email") or "", "name": f"{g.get('first_name') or ''} {g.get('last_name') or ''}".strip(),
                                     "company": g.get("company_name") or "", "domain": g.get("website") or ""} for g in got],
                              "synced from Instantly after the Dec 2026 save bug")
        return marked, added


RECONCILE_STATE = {"running": False, "error": "", "started": ""}


def run_reconcile(force=False):
    """Runs reconcile_v1 once, recording any crash so /review shows it instead of failing silently."""
    import traceback
    if RECONCILE_STATE["running"]:
        return "already running"
    RECONCILE_STATE.update(running=True, error="", started=now())
    try:
        if force:
            load().pop("reconcile_v1", None)
        reconcile_v1()
        return "done"
    except Exception:  # noqa: BLE001
        RECONCILE_STATE["error"] = traceback.format_exc()[-1500:]
        print("RECONCILE FAILED " + RECONCILE_STATE["error"], flush=True)
        return "failed"
    finally:
        RECONCILE_STATE["running"] = False


@app.get("/reconcile/<token>")
def reconcile_route(token):
    """Private: run the Dec 2026 clean up now (in the background) and show its state."""
    if not hmac.compare_digest(token, lookup_token()):
        return Response("Not found", status=404)
    if request.args.get("run") == "1" and not RECONCILE_STATE["running"] and not load().get("reconcile_v1"):
        threading.Thread(target=run_reconcile, daemon=True).start()
        time.sleep(1)
    rep = (load().get("reconcile_v1") or {})
    lines = [f"running: {RECONCILE_STATE['running']} (started {RECONCILE_STATE['started'] or 'never'})",
             "report: " + (" / ".join(rep.get("report") or []) or "none yet"),
             "error: " + (RECONCILE_STATE["error"] or "none")]
    return Response("\n".join(lines), mimetype="text/plain")


# ------------------------------------------------------------------ background jobs, kept alive

def recheck_jobs(cid=None, log=print):
    """Weekly: a Speaker hiring lead keeps the tag only while its job still counts. The tag comes off when the job
    was posted more than 45 days ago, or its link now says the job is gone (404 or 410). Anything unclear (a blocked
    job board, no date) keeps the tag."""
    import concurrent.futures as cf
    data = load()
    today = dt.date.today()
    rows = []
    for c_id, leads in data["leads"].items():
        if cid and c_id != cid:
            continue
        for l in leads.values():
            if "Speaker hiring" in (l.get("signal"), l.get("group")) and l.get("status") != "contacted":
                rows.append(l)

    def gone(l):
        imp = l.get("imported") or {}
        d = _sortable_date(imp.get("job_posted"))
        if d:
            try:
                if (today - dt.date.fromisoformat(d)).days > 45:
                    return f"job posted {d}, over 45 days ago"
            except ValueError:
                pass
        url = imp.get("job_url") or ""
        if url.startswith("http") and "linkedin.com" not in url:
            try:
                sources.fetch(url, timeout=15, max_bytes=2000)
            except sources.SourceError as e:
                if re.search(r"HTTP Error (404|410)", str(e)):
                    return "the job link now says it is gone"
        return ""

    dropped = 0
    with cf.ThreadPoolExecutor(8) as pool:
        for l, why in zip(rows, pool.map(gone, rows)):
            if not why:
                continue
            l["signal"] = ""
            if l.get("group") == "Speaker hiring":
                l["group"] = (l.get("imported") or {}).get("slice") or ""
            l["job_closed"] = {"date": now(), "why": why}
            dropped += 1
    if dropped:
        save()
    log(f"Job re-check: {len(rows)} Speaker hiring leads checked, {dropped} lost the tag")
    return len(rows), dropped


def jobs_loop():
    while True:
        try:
            last = (load().get("job_recheck") or {}).get("date", "")
            if not last or (dt.datetime.utcnow() - dt.datetime.fromisoformat(last[:19])).days >= 7:
                checked, dropped = recheck_jobs()
                load()["job_recheck"] = {"date": now(), "checked": checked, "dropped": dropped}
                save()
        except Exception as e:  # noqa: BLE001
            print(f"JOB RECHECK failed: {e}", flush=True)
        time.sleep(6 * 3600)


def hiring_backfill_v1():
    """Once: run the careers page check over every speaker already in the app (they came in before the check
    existed), client by client, so no Speaker hiring lead already in Uploaded is missed (29 Dec 2026)."""
    data = load()
    if data.get("hiring_backfill_v1"):
        return
    report = []
    for cid, c in list(data["clients"].items()):
        if not (c.get("icp") or {}).get("hiring_roles"):
            continue
        keys = [k for k, l in data["leads"].get(cid, {}).items() if l.get("lane") == "podcast"
                and l.get("status") not in ("contacted", "skipped")
                and "Speaker hiring" not in (l.get("signal"), l.get("group"))]
        hits = 0
        for i in range(0, len(keys), 300):
            hits += _check_hiring_core(cid, keys[i:i + 300], lambda m: print("HIRING BACKFILL " + m, flush=True)) or 0
        report.append(f"{c['name']}: {hits} of {len(keys)}")
    data["hiring_backfill_v1"] = {"date": now(), "report": report}
    save()
    print("HIRING BACKFILL done " + " / ".join(report), flush=True)


BG = {}
BG_CHECKED = [0.0]


# dg, 30 Dec 2026: the companies lane, with its follow on speaker and hiring check, runs by itself once a day for
# 50 companies each for these clients, one client after another. DAILY_COMPANIES_HOUR is London time.
DAILY_COMPANIES = [x.strip() for x in os.environ.get("DAILY_COMPANIES", "Navvai,Protected Harbor,Skyrelis,SitePro").split(",") if x.strip()]
DAILY_COMPANIES_N = int(os.environ.get("DAILY_COMPANIES_N", "50"))
DAILY_COMPANIES_HOUR = int(os.environ.get("DAILY_COMPANIES_HOUR", "12"))
# Daily hiring run through Apify (dg, 30 Dec 2026): LinkedIn job ads for every daily client except TradeGauge,
# on a budget of about $20 a month for Apify, kept under with room to spare. Hiring runs first, then the companies
# run, which goes on to the speakers at both sets of companies and their careers pages (one speaker run a day).
DAILY_HIRING = [x.strip() for x in os.environ.get("DAILY_HIRING", "Navvai,Protected Harbor,Skyrelis,SitePro").split(",") if x.strip()]
DAILY_HIRING_N = int(os.environ.get("DAILY_HIRING_N", "30"))
DAILY_APIFY_MONTH_USD = float(os.environ.get("DAILY_APIFY_MONTH_USD", "15"))
# Daily signals run (dg, 1 Jan 2027): after the companies run, each client's chosen buying signals (funding, trade
# shows, acquisitions and so on, see lanes.SIGNALS), 20 good fit companies a day each, with the speakers there found.
DAILY_SIGNALS = [x.strip() for x in os.environ.get("DAILY_SIGNALS", "Navvai,Protected Harbor,Skyrelis,SitePro,TradeGauge").split(",") if x.strip()]
DAILY_SIGNALS_N = int(os.environ.get("DAILY_SIGNALS_N", "20"))
SIGNAL_DEFAULTS = {  # the signals that fit each client's ICP (dg, 1 Jan 2027: weak ones dropped, missing ones added)
    "navvai": ["quiet_podcast", "funding", "tradeshow", "new_market", "launch"],
    "protected harbor": ["breach", "acquisition", "new_tech_leader", "ehr_move", "funding", "new_market"],
    "skyrelis": ["launch", "funding", "new_market", "new_ai_leader"],
    "sitepro": ["rollup", "new_market", "partner_programme", "water_grants", "tradeshow", "launch"],
    "tradegauge": ["deal_hiring", "deal_services", "acquisition", "pe_backed_cpa"],
}
HIRING_CAP_OVERRIDE = {}
HIRING_SPENT = {}


def _london_now():
    try:
        from zoneinfo import ZoneInfo
        return dt.datetime.now(ZoneInfo("Europe/London"))
    except Exception:  # noqa: BLE001
        return dt.datetime.utcnow()


def _wait_idle(cid, settle=45, most=4 * 3600):
    """Wait until this client has no run going, including the speaker run a companies run starts after itself."""
    start = time.time()
    quiet = 0
    while time.time() - start < most:
        if RUNS.get(cid, {}).get("running") or RUNS.get(side(cid), {}).get("running"):
            quiet = 0
        else:
            quiet += 15
            if quiet >= settle:
                return
        time.sleep(15)


def daily_companies_loop():
    while True:
        try:
            ln = _london_now()
            today = ln.strftime("%Y-%m-%d")
            data = load()
            st = data.setdefault("daily_companies", {})
            if ln.hour >= DAILY_COMPANIES_HOUR and st.get("last") != today and DAILY_COMPANIES:
                st["last"] = today
                st["report"] = []
                save()
                names = {c["name"].strip().lower(): cid for cid, c in data["clients"].items()}
                every = list(dict.fromkeys(DAILY_COMPANIES + DAILY_SIGNALS))
                for nm in every:
                    cid = names.get(nm.lower())
                    if not cid:
                        st["report"].append(f"{nm}: no such client")
                        continue
                    _wait_idle(cid)
                    if nm not in DAILY_COMPANIES:  # signals only (TradeGauge)
                        note = daily_signals(cid, nm)
                        st = load().setdefault("daily_companies", {})
                        st.setdefault("report", []).append(f"{nm}: {note}")
                        save()
                        continue
                    hire_note = ""
                    partner_led = bool(((data["clients"].get(cid) or {}).get("icp") or {}).get("partners_only"))
                    if partner_led:
                        hire_note = "speaker partners, no hiring step, "
                    if nm.lower() in [h.lower() for h in DAILY_HIRING] and nm.lower() != "tradegauge" \
                            and os.environ.get("APIFY_TOKEN") and not partner_led:
                        month = ln.strftime("%Y-%m")
                        ap = load().setdefault("daily_apify", {})
                        if ap.get("month") != month:
                            ap.clear(); ap.update({"month": month, "spent": 0.0})
                        days_left = max(1, (calendar.monthrange(ln.year, ln.month)[1] - ln.day) + 1)
                        left = max(0.0, DAILY_APIFY_MONTH_USD - ap.get("spent", 0.0))
                        n_hire = max(1, len([h for h in DAILY_HIRING if h.lower() not in ("tradegauge", "sitepro")]))
                        budget = round(left / days_left / n_hire, 3)
                        if budget >= 0.03:
                            HIRING_CAP_OVERRIDE[cid] = budget
                            HIRING_SPENT.pop(cid, None)
                            print(f"DAILY HIRING {nm}: {DAILY_HIRING_N} companies, Apify up to ${budget}", flush=True)
                            try:
                                do_run(cid, ["hiring"], {"hiring": DAILY_HIRING_N})
                                time.sleep(20)
                                _wait_idle(cid)
                            finally:
                                HIRING_CAP_OVERRIDE.pop(cid, None)
                            used = float(HIRING_SPENT.get(cid) or 0)
                            ap = load().setdefault("daily_apify", {})
                            ap["spent"] = round(ap.get("spent", 0.0) + used, 3)
                            save()
                            runs_h = load()["runs"].get(cid, [])
                            newh = (runs_h[0].get("new") or {}).get("hiring", 0) if runs_h and "hiring" in (runs_h[0].get("lanes") or []) else 0
                            hire_note = f"{newh} hiring companies (Apify about ${used:.2f}), "
                        else:
                            hire_note = "hiring skipped, this month's Apify budget is used, "
                    print(f"DAILY COMPANIES {nm}: starting {DAILY_COMPANIES_N}", flush=True)
                    do_run(cid, ["companies"], {"companies": DAILY_COMPANIES_N})
                    time.sleep(20)
                    _wait_idle(cid)
                    runs = load()["runs"].get(cid, [])
                    last = [r for r in runs[:3]]
                    newc = sum((r.get("new") or {}).get("hiring", 0) for r in last if "hiring" in (r.get("lanes") or []))
                    newp = sum((r.get("new") or {}).get("podcast", 0) for r in last[:1] if "podcast" in (r.get("lanes") or []))
                    sig_note = daily_signals(cid, nm) if nm in DAILY_SIGNALS else ""
                    st = load().setdefault("daily_companies", {})
                    st.setdefault("report", []).append(f"{nm}: {hire_note}{newc} companies, {newp} speakers"
                                                       + (f", {sig_note}" if sig_note else ""))
                    save()
        except Exception as e:  # noqa: BLE001
            print(f"DAILY COMPANIES error: {e}", flush=True)
        time.sleep(600)


GENERAL_SIGNALS = ["funding", "tradeshow", "acquisition", "new_market", "launch"]


def relevant_signals(c):
    """Only the signals that fit this client's ICP show on its Signals card (dg, 1 Jan 2027): the client's own set,
    or the general five for a new client."""
    return SIGNAL_DEFAULTS.get((c.get("name") or "").strip().lower()) or GENERAL_SIGNALS


def signals_for(c):
    icp = c.get("icp") or {}
    return [k for k in (icp.get("signals") or SIGNAL_DEFAULTS.get(c.get("name", "").strip().lower()) or
                        ["funding", "acquisition", "new_market", "launch"]) if k in lanes.SIGNALS]


def daily_signals(cid, nm):
    """One signals run for a client in the daily run. Returns a short line for the report."""
    c = load()["clients"].get(cid) or {}
    kinds = [k for k in signals_for(c) if k in relevant_signals(c)]
    if not kinds or not os.environ.get("SERPER_API_KEY"):
        return "signals skipped (no news search key)"
    print(f"DAILY SIGNALS {nm}: {DAILY_SIGNALS_N}, {kinds}", flush=True)
    do_run(cid, ["companies"], {"companies": DAILY_SIGNALS_N}, signals=kinds)
    time.sleep(20)
    _wait_idle(cid)
    runs = load()["runs"].get(cid, [])
    sig_run = next((r for r in runs[:3] if "hiring" in (r.get("lanes") or [])), None)
    n = (sig_run.get("new") or {}).get("hiring", 0) if sig_run else 0
    return f"{n} signal companies"


# Signal check on leads already in the app (dg, 1 Jan 2027): every lead not yet sent is checked against the
# client's own signals. Free first (the Fit note of scheduled imports), then one news search and one AI read per
# company (about $0.002 a company), plus a free Apple Podcasts look for a quiet company show where that signal is on.
SIGNAL_CHECK = {}
SIGNAL_RECHECK_DAYS = 14
SIGNAL_CHECK_MAX = 2000


def _signal_window(kind):
    return 365 if lanes.SIGNALS[kind][3] == "qdr:y" else 120


def _quiet_show(company):
    from datetime import date, timedelta
    try:
        shows = sources.search_shows(company, "us", 10)
    except Exception:  # noqa: BLE001
        return None
    want = norm_company(company)
    old, dead = (date.today() - timedelta(days=60)).isoformat(), (date.today() - timedelta(days=730)).isoformat()
    for sh in shows:
        if want and want in norm_company(sh.get("author") or "") and sh.get("latest") and dead < sh["latest"] < old \
                and (sh.get("episodes") or 0) >= 5:
            return sh
    return None


def signal_check(cid, limit=SIGNAL_CHECK_MAX):
    """Label the client's leads that are not yet sent with a buying signal where one applies. Leads at the same
    company share the result. Runs in the background; SIGNAL_CHECK[cid] holds the progress."""
    from concurrent.futures import ThreadPoolExecutor
    from datetime import date
    st = SIGNAL_CHECK.setdefault(cid, {})
    st.update(running=True, started=now(), done=0, total=0, labelled=0, free=0, by={}, error="")
    try:
        data = load()
        c = data["clients"].get(cid) or {}
        leads = data["leads"].get(cid, {})
        kinds = [k for k in relevant_signals(c) if k in lanes.SIGNALS]
        news = {k: (lanes.SIGNALS[k][0], lanes.SIGNALS[k][1], _signal_window(k)) for k in kinds
                if lanes.SIGNALS[k][2] == "news"}
        open_ = [l for l in leads.values() if l.get("status") not in ("contacted", "skipped") and not l.get("sent")]
        for l in leads.values():  # free: the scheduled runs already put the signal in the Fit note, before any send
            if not l.get("signal_kind"):
                got = signal_from_note(l.get("fit_note"))
                if got and got["signal_kind"] in kinds:
                    l.update(got)
                    st["free"] += 1
                    st["by"][got["signal_label"]] = st["by"].get(got["signal_label"], 0) + 1
        cutoff = time.time() - SIGNAL_RECHECK_DAYS * 86400
        groups = {}
        for l in open_:
            if l.get("signal_kind") or (l.get("signal_checked_ts") or 0) > cutoff:
                continue
            company = (l.get("company") or "").strip()
            key = norm_domain(l.get("domain") or "") or norm_company(company)
            if key and company:
                groups.setdefault(key, []).append(l)
        todo = list(groups.items())[:limit]
        st["total"] = len(todo)
        today = date.today().isoformat()

        def check(item):
            _, ls = item
            company, domain = ls[0].get("company", ""), norm_domain(ls[0].get("domain") or "")
            hit = None
            if news and os.environ.get("SERPER_API_KEY"):
                try:
                    res = sources.serper_news(f'"{company}"', num=10, when="qdr:y") or []
                    got = sources.claude_company_signal(company, domain, res, news, today)
                    if got:
                        r = res[got["i"]]
                        hit = (got["kind"], got["event"] or r["title"][:120], r["link"], r.get("date", ""))
                except Exception as e:  # noqa: BLE001
                    print(f"SIGNAL CHECK {company}: {e}", flush=True)
            if not hit and "quiet_podcast" in kinds:
                sh = _quiet_show(company)
                if sh:
                    hit = ("quiet_podcast", f"Podcast {sh['name'][:60]} quiet since {sh['latest']}", sh.get("url", ""), sh["latest"])
            return ls, hit

        with ThreadPoolExecutor(max_workers=4) as pool:
            for ls, hit in pool.map(check, todo):
                ts = time.time()
                for l in ls:
                    l["signal_checked_ts"] = ts
                    if hit:
                        kind, event, url, when = hit
                        l.update(signal_kind=kind, signal_label=lanes.SIGNALS[kind][0], signal_event=event)
                        ev = l.setdefault("evidence", [])
                        if url and not any(e.get("url") == url for e in ev):
                            ev.append({"label": event[:120], "url": url, "date": when})
                if hit:
                    st["labelled"] += len(ls)
                    st["companies"] = st.get("companies", 0) + 1
                    lab = lanes.SIGNALS[hit[0]][0]
                    st["by"][lab] = st["by"].get(lab, 0) + len(ls)
                st["done"] += 1
                if st["done"] % 25 == 0:
                    save()
        save()
    except Exception as e:  # noqa: BLE001
        st["error"] = str(e)[:200]
        print(f"SIGNAL CHECK failed for {cid}: {e}", flush=True)
    finally:
        st["running"] = False
        st["finished"] = now()
    return st


def signal_check_report(st):
    by = ", ".join(f"{k} {v}" for k, v in sorted(st.get("by", {}).items(), key=lambda x: -x[1])) or "none"
    return (f"{st.get('free', 0) + st.get('labelled', 0)} leads labelled ({st.get('free', 0)} from notes, "
            f"{st.get('labelled', 0)} at {st.get('companies', 0)} companies from news) after checking {st.get('done', 0)} of {st.get('total', 0)} "
            f"companies. By signal: {by}")


def signal_check_all_v1():
    """One time after the deploy: check every client's current leads once, one client at a time."""
    data = load()
    if data.get("signal_check_v1"):
        return
    out = []
    for c in data["clients"].values():  # TradeGauge's new signal goes on even if its card was saved before (1 Jan 2027)
        sv = (c.get("icp") or {}).get("signals")
        if (c.get("name") or "").strip().lower() == "tradegauge" and isinstance(sv, list):
            sv[:] = [k for k in sv if k != "closed_deals"] + [k for k in ("pe_backed_cpa",) if k not in sv]
    for cid, c in list(data["clients"].items()):
        st = signal_check(cid)
        out.append(f"{c.get('name', cid)}: {signal_check_report(st)}")
    data = load()
    data["signal_check_v1"] = 1
    data["signal_check_v1_report"] = "\n".join(out)
    save()
    print("SIGNAL CHECK all done", flush=True)


@app.post("/api/clients/<cid>/signal-check")
def signal_check_start(cid):
    client_or_404(cid)
    if (SIGNAL_CHECK.get(cid) or {}).get("running"):
        return jsonify(started=False, **SIGNAL_CHECK[cid])
    threading.Thread(target=signal_check, args=(cid,), daemon=True).start()
    time.sleep(0.3)
    return jsonify(started=True, **SIGNAL_CHECK.get(cid, {}))


@app.get("/api/clients/<cid>/signal-check")
def signal_check_state(cid):
    client_or_404(cid)
    st = dict(SIGNAL_CHECK.get(cid) or {})
    if st:
        st["report"] = signal_check_report(st)
    return jsonify(st)


def ensure_background():
    """Keep the background jobs running: autosave and daily backup, the weekly job re-check and the one time clean
    up. Called at start and at most once a minute on visits, so a restart can never leave them off (on 29 Dec 2026
    the clean up did not start by itself after a restart)."""
    BG_CHECKED[0] = time.time()
    store.ensure_autosave()
    for name, target in (("jobs", jobs_loop), ("backfill", hiring_backfill_v1), ("daily", daily_companies_loop),
                         ("sigcheck", signal_check_all_v1)):
        t = BG.get(name)
        if name == "backfill" and (t is not None or load().get("hiring_backfill_v1")):
            continue  # runs once per start at most, and never again once done
        if name == "sigcheck" and (t is not None or load().get("signal_check_v1")):
            continue  # the one time signal check of current leads
        if t is None or not t.is_alive():
            BG[name] = threading.Thread(target=target, daemon=True)
            BG[name].start()
    if not load().get("reconcile_v1") and not RECONCILE_STATE["running"] and not RECONCILE_STATE["started"]:
        threading.Thread(target=run_reconcile, daemon=True).start()


@app.before_request
def keep_background_alive():
    if time.time() - BG_CHECKED[0] > 60:
        try:
            ensure_background()
        except Exception as e:  # noqa: BLE001
            print(f"BACKGROUND check failed: {e}", flush=True)


@app.post("/api/clients/<cid>/recheck-jobs")
def recheck_jobs_route(cid):
    client_or_404(cid)
    checked, dropped = recheck_jobs(cid)
    return jsonify(checked=checked, dropped=dropped)


threading.Thread(target=lambda: (time.sleep(20), ensure_background()), daemon=True).start()


TG_CAMPAIGN = "38cd45d7-3862-468a-a5cc-c66c777aea12"  # dg's TradeGauge Instantly campaign, set 22 Dec 2026


def tradegauge_instantly_v1():
    """TradeGauge sends both lanes to one Instantly campaign, with each person's written invite in {{subject}} and
    {{email_body}}. Set once; Settings can still change it afterwards."""
    data = load()
    if data.get("tradegauge_instantly_v1") == 1:
        return
    for c in data["clients"].values():
        if c["name"].strip().lower() == "tradegauge":
            c.setdefault("instantly", {})
            c["instantly"]["podcast_campaign"] = TG_CAMPAIGN
            c["instantly"]["hiring_campaign"] = TG_CAMPAIGN
            c["icp"]["custom_emails"] = True
    data["tradegauge_instantly_v1"] = 1
    save()


tradegauge_instantly_v1()


@app.get("/")
def index():
    return send_from_directory(app.static_folder, "index.html")


@app.get("/demo")
def demo_page():
    """A safe page to show clients (dg, 30 Dec 2026): the same app with made up leads. demo.js answers every call
    in the browser, and the real /api still needs the login, so no client or lead data can reach this page."""
    return send_from_directory(app.static_folder, "index.html")


if __name__ == "__main__":
    app.run(port=int(os.environ.get("PORT", 5000)), debug=False)
