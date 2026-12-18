"""The job finder: read-only requests to PUBLIC job boards. No AI, no logins, no applying.

It never applies, posts, or submits anything. It downloads public postings, keeps the ones
whose title and location fit your filters, and saves them to YOUR local database.

Two kinds of source:

Whole-board feeds (one GET returns every open posting):
  greenhouse  https://boards-api.greenhouse.io/v1/boards/<token>/jobs?content=true
  lever       https://api.lever.co/v0/postings/<token>?mode=json
  ashby       https://api.ashbyhq.com/posting-api/job-board/<token>
  gem         https://api.gem.com/job_board/v0/<token>/job_posts/
  rippling    https://api.rippling.com/platform/api/ats/v1/board/<token>/jobs

Search sites (big employers; we ask their own public search for each of "search_terms"):
  workday     POST https://<host>/wday/cxs/<tenant>/<site>/jobs   (the listing search the
              careers page itself sends; read-only), then GET one posting's details
  eightfold   GET  https://<host>/api/pcsx/search?domain=<domain>&query=...   (Microsoft, Qualcomm)
  amazon      GET  https://www.amazon.jobs/en/search.json?base_query=...
  apple       GET  https://jobs.apple.com/api/v1/CSRFToken, then the search POST the page sends
  google      GET  https://www.google.com/about/careers/applications/jobs/results?q=...
  jibe        GET  https://<host>/api/jobs?keywords=...   (AMD)

The only POSTs allowed are the job-listing searches above (see _READ_ONLY_POSTS). Postings
are only ever read; there is no apply, login or submit code anywhere in this module.

Which companies to check lives in <data dir>/targets.json (created with defaults on first run).
"""

import html
import http.cookiejar
import json
import re
import sqlite3
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import config

USER_AGENT = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) "
              "Chrome/131.0 Safari/537.36 career-engine/0.2 (personal job search; read-only)")
PAUSE_SECONDS = 1.0   # polite gap between companies
REQUEST_GAP = 0.6     # polite gap between requests to the same search site
RETRY_WAITS = (6, 20)  # back off when a site says 429 Too Many Requests

DEFAULT_SEARCH_TERMS = ["thermal", "mechanical", "hardware", "validation", "power", "reliability",
                        "cooling", "silicon", "test engineer", "systems engineer", "packaging", "npi",
                        "manufacturing", "data center", "robotics", "product engineer", "quality engineer"]

# Board tokens checked by hand on 2026-12-14 (first 18) and 2026-12-15 (the rest). Companies with
# no public, unauthenticated jobs source are listed in "not_found" so you know they were tried.
DEFAULT_TARGETS = {
    "_about": "Companies the job finder checks. board = greenhouse | lever | ashby | gem | rippling "
              "(whole-board feeds, need token) or workday (host, tenant, site) | eightfold (host, domain) "
              "| amazon | apple | google | jibe (host) (search sites: each of search_terms is searched). "
              "Optional per company: search_terms, max_per_term, location_queries. "
              "Set enabled to false to skip one. Edit freely, then run: career fetch-jobs",
    "companies": [
        # AI labs, AI hardware and robotics startups (whole-board feeds)
        {"company": "Anthropic", "board": "greenhouse", "token": "anthropic", "enabled": True},
        {"company": "OpenAI", "board": "ashby", "token": "openai", "enabled": True},
        {"company": "Figure", "board": "greenhouse", "token": "figureai", "enabled": True},
        {"company": "Cerebras", "board": "ashby", "token": "cerebras", "enabled": True},
        {"company": "SambaNova", "board": "greenhouse", "token": "sambanovasystems", "enabled": True},
        {"company": "Tenstorrent", "board": "greenhouse", "token": "tenstorrent", "enabled": True},
        {"company": "Lightmatter", "board": "greenhouse", "token": "lightmatter", "enabled": True},
        {"company": "Etched", "board": "ashby", "token": "etched", "enabled": True},
        {"company": "d-Matrix", "board": "ashby", "token": "d-matrix", "enabled": True},
        {"company": "Physical Intelligence", "board": "ashby", "token": "physicalintelligence", "enabled": True},
        {"company": "1X", "board": "ashby", "token": "1x", "enabled": True},
        {"company": "Apptronik", "board": "greenhouse", "token": "apptronik", "enabled": True},
        {"company": "Anduril", "board": "greenhouse", "token": "andurilindustries", "enabled": True},
        {"company": "Neuralink", "board": "greenhouse", "token": "neuralink", "enabled": True},
        {"company": "Matic Robots", "board": "ashby", "token": "maticrobots", "enabled": True},
        {"company": "Agility Robotics", "board": "greenhouse", "token": "agilityrobotics", "enabled": True},
        {"company": "Waymo", "board": "greenhouse", "token": "waymo", "enabled": True},
        {"company": "Zoox", "board": "lever", "token": "zoox", "enabled": True},
        {"company": "Groq", "board": "gem", "token": "groq", "enabled": True},
        {"company": "Positron", "board": "rippling", "token": "positron", "enabled": True},
        {"company": "MatX", "board": "ashby", "token": "matx", "enabled": True},
        {"company": "Normal Computing", "board": "ashby", "token": "normalcomputing", "enabled": True},
        {"company": "Extropic", "board": "ashby", "token": "extropic", "enabled": True},
        {"company": "Tensordyne (ex-Recogni)", "board": "greenhouse", "token": "tensordyne", "enabled": True},
        {"company": "Eliyan", "board": "lever", "token": "eliyan", "enabled": True},
        {"company": "Lambda", "board": "ashby", "token": "lambda", "enabled": True},
        {"company": "Crusoe", "board": "ashby", "token": "crusoe", "enabled": True},
        {"company": "CoreWeave", "board": "greenhouse", "token": "coreweave", "enabled": True},
        {"company": "Dexterity", "board": "lever", "token": "dexterity", "enabled": True},
        {"company": "The Bot Company", "board": "ashby", "token": "thebotcompany", "enabled": True},
        {"company": "Collaborative Robotics", "board": "ashby", "token": "cobot", "enabled": True},
        {"company": "Dyna Robotics", "board": "ashby", "token": "dyna-robotics", "enabled": True},
        {"company": "Field AI", "board": "lever", "token": "field-ai", "enabled": True},
        {"company": "Skydio", "board": "ashby", "token": "skydio", "enabled": True},
        {"company": "Nuro", "board": "greenhouse", "token": "nuro", "enabled": True},
        {"company": "Kodiak", "board": "greenhouse", "token": "kodiak", "enabled": True},
        {"company": "Applied Intuition", "board": "ashby", "token": "applied", "enabled": True},
        {"company": "Zipline", "board": "greenhouse", "token": "flyzipline", "enabled": True},
        {"company": "Hadrian", "board": "ashby", "token": "hadrian-automation", "enabled": True},
        {"company": "Persona AI", "board": "ashby", "token": "persona.ai", "enabled": True},
        {"company": "Boston Dynamics", "board": "workday", "host": "bostondynamics.wd1.myworkdayjobs.com",
         "tenant": "bostondynamics", "site": "Boston_Dynamics", "enabled": True},
        # Big tech and silicon / datacenter hardware (search sites)
        {"company": "NVIDIA", "board": "workday", "host": "nvidia.wd5.myworkdayjobs.com",
         "tenant": "nvidia", "site": "NVIDIAExternalCareerSite", "enabled": True},
        {"company": "Microsoft", "board": "eightfold", "host": "apply.careers.microsoft.com",
         "domain": "microsoft.com", "location_queries": ["Redmond, WA", "Mountain View, CA"],
         "max_per_term": 30, "enabled": True},
        {"company": "Qualcomm", "board": "eightfold", "host": "careers.qualcomm.com",
         "domain": "qualcomm.com", "location_queries": ["Santa Clara, CA", "Seattle, WA"],
         "max_per_term": 30, "enabled": True},
        {"company": "Amazon", "board": "amazon", "max_per_term": 200, "enabled": True},
        {"company": "Apple", "board": "apple", "enabled": True},
        {"company": "Google", "board": "google", "enabled": True},
        {"company": "AMD", "board": "jibe", "host": "careers.amd.com", "max_per_term": 100, "enabled": True},
        {"company": "Intel", "board": "workday", "host": "intel.wd1.myworkdayjobs.com",
         "tenant": "intel", "site": "External", "enabled": True},
        {"company": "Marvell", "board": "workday", "host": "marvell.wd1.myworkdayjobs.com",
         "tenant": "marvell", "site": "MarvellCareers", "enabled": True},
        {"company": "Broadcom", "board": "workday", "host": "broadcom.wd1.myworkdayjobs.com",
         "tenant": "broadcom", "site": "External_Career", "enabled": True},
        {"company": "Micron", "board": "workday", "host": "micron.wd1.myworkdayjobs.com",
         "tenant": "micron", "site": "External", "enabled": True},
        {"company": "HPE", "board": "workday", "host": "hpe.wd5.myworkdayjobs.com",
         "tenant": "hpe", "site": "Jobsathpe", "enabled": True},
        {"company": "Cisco", "board": "workday", "host": "cisco.wd5.myworkdayjobs.com",
         "tenant": "cisco", "site": "Cisco_Careers", "enabled": True},
        {"company": "Samsung (US)", "board": "workday", "host": "sec.wd3.myworkdayjobs.com",
         "tenant": "sec", "site": "Samsung_Careers", "enabled": True},
        {"company": "Analog Devices", "board": "workday", "host": "analogdevices.wd1.myworkdayjobs.com",
         "tenant": "analogdevices", "site": "External", "enabled": True},
        {"company": "Lam Research", "board": "eightfold", "host": "careers.lamresearch.com",
         "domain": "lamresearch.com", "max_per_term": 30, "enabled": True},
        {"company": "Applied Materials", "board": "eightfold", "host": "careers.appliedmaterials.com",
         "domain": "appliedmaterials.com", "max_per_term": 30, "enabled": True},
        {"company": "SiFive", "board": "workday", "host": "sifive.wd1.myworkdayjobs.com",
         "tenant": "sifive", "site": "sifivecareers", "enabled": True},
        {"company": "Logitech", "board": "workday", "host": "logitech.wd5.myworkdayjobs.com",
         "tenant": "logitech", "site": "Logitech", "enabled": True},
        {"company": "Western Digital", "board": "smartrecruiters", "token": "WesternDigital", "enabled": True},
        {"company": "Arista Networks", "board": "smartrecruiters", "token": "AristaNetworks", "enabled": True},
        {"company": "Rivian", "board": "jibe", "host": "careers.rivian.com", "max_per_term": 100, "enabled": True},
        {"company": "Joby Aviation", "board": "icims", "host": "careers-jobyaviation.icims.com", "enabled": True},
        {"company": "Astera Labs", "board": "greenhouse", "token": "asteralabs", "enabled": True},
        {"company": "Lucid Motors", "board": "greenhouse", "token": "lucidmotors", "enabled": True},
        {"company": "Formlabs", "board": "greenhouse", "token": "formlabs", "enabled": True},
        {"company": "Verkada", "board": "greenhouse", "token": "verkada", "enabled": True},
        {"company": "Oura", "board": "greenhouse", "token": "oura", "enabled": True},
        {"company": "Astranis", "board": "greenhouse", "token": "astranis", "enabled": True},
        {"company": "Motional", "board": "greenhouse", "token": "motional", "enabled": True},
        {"company": "Saronic", "board": "ashby", "token": "saronic", "enabled": True},
        {"company": "Whoop", "board": "ashby", "token": "whoop", "enabled": True},
        {"company": "Ouster", "board": "ashby", "token": "ouster", "enabled": True},
        # Startup sources (not one company each)
        {"company": "YC startups (public job pages)", "board": "ycombinator", "enabled": True},
        {"company": "HN Who's Hiring (latest month)", "board": "hackernews", "enabled": True},
    ],
    "not_found": ["Tesla / Optimus (careers API answers HTTP 403 to scripted requests; skipped, no bot-protection workaround)",
                  "Meta (careers search needs a browser session token)",
                  "Wellfound (Cloudflare Turnstile bot check; skipped)",
                  "Work at a Startup search (needs a YC account; the public ycombinator.com/jobs pages are used instead)",
                  "xAI (careers page now served by SpaceX's app, no public jobs feed found)",
                  "Supermicro, Ampere Computing (careers sites answer HTTP 403 to scripted requests)",
                  "Dell, Arm, KLA, Synaptics, Seagate, TI (no public listing endpoint found)",
                  "SiMa.ai (Jobvite board redirects to a script-rendered page)",
                  "Juniper (now listed under HPE, already covered)",
                  "Skild AI, Ayar Labs, Celestial AI, Aurora, Mythic, Enfabrica, Untether, Covariant, Rivos "
                  "(no public feed found; several were acquired)",
                  "Rain AI, Sanctuary AI (the 'rain' Ashby board is a different company; Sanctuary has no US roles)",
                  "No verified Workable or Recruitee hardware company yet (adapters ready; 'ampere' on Recruitee is a Dutch firm)"],
    # Wide first pass: anything plausibly hardware / mechanical / thermal / power / systems /
    # validation / test / reliability / silicon / NPI-manufacturing. The relevance tiers in
    # jobs.py (Strong / Possible / Stretch) then sort these against YOUR evidence.
    "title_include": ["hardware", "thermal", "mechanical", "systems engineer", "system engineer",
                      "validation", "test", "reliability", "power", "cooling", "packaging",
                      "product design", "npi", "mechatronic", "mechatronics", "thermomechanical",
                      "thermo-mechanical", "post-silicon", "bring-up", "bringup", "characterization",
                      "acoustic", "acoustics", "device", "devices", "silicon", "asic", "soc", "chip",
                      "data center", "datacenter", "server", "rack", "robotics", "robot", "humanoid",
                      "manufacturing", "quality", "product engineer", "product integrity", "integration",
                      "operations engineer", "process engineer", "materials", "electrical",
                      "electromechanical", "battery", "energy", "pcb", "board", "optical", "photonics",
                      "lab", "failure analysis", "heat", "fluid", "sustaining", "supplier", "assembly",
                      "actuator", "sensor", "design engineer", "systems design", "systems integration"],
    # Only clearly irrelevant categories. Matched as whole words, so list each form you mean.
    "title_exclude": ["software", "recruiter", "recruiting", "sales", "marketing", "counsel", "legal",
                      "intern", "internship", "new grad", "early career", "account executive",
                      "accounting", "finance", "financial", "frontend", "front end", "backend",
                      "full stack", "full-stack", "technician", "security engineer", "it systems",
                      "site reliability", "machine learning", "customer", "operating systems",
                      "data engineer", "visual merchant", "channel lead", "buyer", "sourcing",
                      "workplace", "physical security", "network", "student", "phd", "vice president",
                      "devops", "data scientist", "ios", "android"],
    "locations": ["seattle", "bellevue", "redmond", "kirkland", "wa", "san francisco",
                  "bay area", "palo alto", "mountain view", "sunnyvale", "santa clara", "san jose",
                  "menlo park", "redwood city", "foster city", "san mateo", "san carlos", "fremont",
                  "hayward", "oakland", "berkeley", "cupertino", "milpitas", "emeryville",
                  "burlingame", "los altos", "remote"],
    "max_age_days": 90,
    "search_terms": DEFAULT_SEARCH_TERMS,
    "max_per_term": 60,
}


def targets_path() -> Path:
    return config.data_dir() / "targets.json"


def load_targets(path: Path | None = None) -> dict:
    """Read targets.json, writing the defaults the first time."""
    path = path or targets_path()
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        path.write_text(json.dumps(DEFAULT_TARGETS, indent=2) + "\n")
    data = json.loads(path.read_text())
    return {**DEFAULT_TARGETS, **data}


# --- the network: GETs, plus the few read-only search POSTs careers pages send ----------------

_OPENER = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))

# A POST is allowed ONLY to these job-listing search endpoints. Anything else raises.
_READ_ONLY_POSTS = re.compile(r"^https://[\w.-]+\.myworkdayjobs\.com/wday/cxs/[\w-]+/[\w-]+/jobs$"
                              r"|^https://jobs\.apple\.com/api/v1/search$")


def _request(url: str, body: dict | None = None, headers: dict | None = None, timeout: float = 30):
    if body is not None and not _READ_ONLY_POSTS.match(url):
        raise ValueError(f"refusing to POST to {url}: only job-listing searches are allowed")
    h = {"User-Agent": USER_AGENT, "Accept": "application/json, text/html;q=0.9, */*;q=0.5",
         "Accept-Language": "en-US,en;q=0.9", **(headers or {})}
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        h["Content-Type"] = "application/json"
    for attempt in range(len(RETRY_WAITS) + 1):
        req = urllib.request.Request(url, data=data, headers=h, method="POST" if data else "GET")
        try:
            with _OPENER.open(req, timeout=timeout) as resp:
                return resp.read().decode("utf-8", "replace"), resp.headers
        except urllib.error.HTTPError as err:
            if err.code in (429, 503) and attempt < len(RETRY_WAITS):
                time.sleep(RETRY_WAITS[attempt])
                continue
            raise


def _get_json(url: str, timeout: float = 30):
    """One read-only HTTP GET that returns JSON."""
    return json.loads(_request(url, timeout=timeout)[0])


class Net:
    """Everything the adapters may do on the network. Tests swap in fakes (no network)."""

    def __init__(self, get_json=None, post_json=None, get_text=None, get_header=None,
                 gap: float = REQUEST_GAP):
        self._get_json = get_json or _get_json
        self._post_json = post_json or (lambda url, body, headers=None:
                                        json.loads(_request(url, body, headers)[0]))
        self._get_text = get_text or (lambda url: _request(url)[0])
        self._get_header = get_header or (lambda url, name: _request(url)[1].get(name))
        self.gap = gap
        self.calls = 0

    def _wait(self):
        if self.calls and self.gap:
            time.sleep(self.gap)
        self.calls += 1

    def get_json(self, url):
        self._wait()
        return self._get_json(url)

    def post_json(self, url, body, headers=None):
        if not _READ_ONLY_POSTS.match(url):
            raise ValueError(f"refusing to POST to {url}: only job-listing searches are allowed")
        self._wait()
        return self._post_json(url, body, headers)

    def get_text(self, url):
        self._wait()
        return self._get_text(url)

    def get_header(self, url, name):
        self._wait()
        return self._get_header(url, name)


def html_to_text(raw: str | None) -> str:
    """Strip tags from a posting's HTML (Greenhouse double-escapes it, hence two unescapes)."""
    if not raw:
        return ""
    text = html.unescape(raw)
    text = re.sub(r"(?i)<br\s*/?>|</p>|</li>|</h\d>|</div>", "\n", text)
    text = re.sub(r"(?i)<li[^>]*>", "• ", text)
    text = re.sub(r"<[^>]+>", "", text)
    text = html.unescape(text)
    text = re.sub(r"[ \t\xa0]+", " ", text)
    return re.sub(r"\n\s*\n+", "\n\n", text).strip()


def _iso(ts) -> str | None:
    """Board dates come as ISO strings or epoch milliseconds. Return YYYY-MM-DD."""
    if ts is None or ts == "":
        return None
    if isinstance(ts, (int, float)):
        return datetime.fromtimestamp(ts / 1000, tz=timezone.utc).strftime("%Y-%m-%d")
    return str(ts)[:10]


def _epoch_seconds(ts) -> str | None:
    if not ts:
        return None
    return datetime.fromtimestamp(int(ts), tz=timezone.utc).strftime("%Y-%m-%d")


def _text_date(text: str | None, fmt: str) -> str | None:
    try:
        return datetime.strptime((text or "").strip(), fmt).strftime("%Y-%m-%d")
    except ValueError:
        return None


def _workday_date(text: str | None, today: datetime | None = None) -> str | None:
    """Workday lists say 'Posted Today', 'Posted Yesterday', 'Posted 5 Days Ago', 'Posted 30+ Days Ago'."""
    t = (text or "").lower()
    if "today" in t:
        days = 0
    elif "yesterday" in t:
        days = 1
    else:
        m = re.search(r"(\d+)\+?\s*days?", t)
        if not m:
            return None
        days = int(m.group(1))
    return ((today or datetime.now(timezone.utc)) - timedelta(days=days)).strftime("%Y-%m-%d")


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


# --- whole-board feeds: one normaliser per board turns its JSON into our common shape ---------

def parse_greenhouse(data: dict, company: str) -> list[dict]:
    return [{
        "company": company, "source": "greenhouse", "external_id": str(j.get("id")),
        "title": (j.get("title") or "").strip(), "url": j.get("absolute_url"),
        "location": (j.get("location") or {}).get("name") or "",
        "posted_date": _iso(j.get("first_published") or j.get("updated_at")),
        "description": html_to_text(j.get("content")),
    } for j in data.get("jobs", [])]


def parse_lever(data: list, company: str) -> list[dict]:
    out = []
    for j in data:
        cats = j.get("categories") or {}
        parts = [j.get("descriptionPlain") or ""]
        for lst in j.get("lists") or []:
            parts.append(f"{lst.get('text', '')}\n{html_to_text(lst.get('content'))}")
        parts.append(j.get("additionalPlain") or "")
        location = ", ".join(cats.get("allLocations") or [cats.get("location") or ""])
        if j.get("workplaceType") == "remote":
            location += " (Remote)"
        out.append({
            "company": company, "source": "lever", "external_id": j.get("id"),
            "title": (j.get("text") or "").strip(), "url": j.get("hostedUrl"),
            "location": location, "posted_date": _iso(j.get("createdAt")),
            "description": "\n\n".join(p for p in parts if p).strip(),
        })
    return out


def parse_ashby(data: dict, company: str) -> list[dict]:
    out = []
    for j in data.get("jobs", []):
        if j.get("isListed") is False:
            continue
        locs = [j.get("location") or ""] + [s.get("location", "") for s in j.get("secondaryLocations") or []]
        location = "; ".join(l for l in locs if l)
        if j.get("isRemote") or j.get("workplaceType") == "Remote":
            location += " (Remote)"
        out.append({
            "company": company, "source": "ashby", "external_id": j.get("id"),
            "title": (j.get("title") or "").strip(), "url": j.get("jobUrl"),
            "location": location, "posted_date": _iso(j.get("publishedAt")),
            "description": j.get("descriptionPlain") or html_to_text(j.get("descriptionHtml")),
        })
    return out


def parse_gem(data: list, company: str) -> list[dict]:
    out = []
    for j in data:
        location = (j.get("location") or {}).get("name") or ""
        if (j.get("location_type") or "").lower() == "remote":
            location += " (Remote)"
        out.append({
            "company": company, "source": "gem", "external_id": str(j.get("id")),
            "title": (j.get("title") or "").strip(), "url": j.get("absolute_url"), "location": location,
            "posted_date": _iso(j.get("first_published_at") or j.get("updated_at")),
            "description": j.get("content_plain") or html_to_text(j.get("content")),
        })
    return out


def parse_rippling(data: list, company: str) -> list[dict]:
    return [{
        "company": company, "source": "rippling", "external_id": j.get("uuid"),
        "title": (j.get("name") or "").strip(), "url": j.get("url"),
        "location": (j.get("workLocation") or {}).get("label") or "",
        "posted_date": None, "description": "",
    } for j in data]


BOARDS = {
    "greenhouse": ("https://boards-api.greenhouse.io/v1/boards/{token}/jobs?content=true", parse_greenhouse),
    "lever": ("https://api.lever.co/v0/postings/{token}?mode=json", parse_lever),
    "ashby": ("https://api.ashbyhq.com/posting-api/job-board/{token}", parse_ashby),
    "gem": ("https://api.gem.com/job_board/v0/{token}/job_posts/", parse_gem),
    "rippling": ("https://api.rippling.com/platform/api/ats/v1/board/{token}/jobs", parse_rippling),
    "workable": ("https://apply.workable.com/api/v1/widget/accounts/{token}", None),
    "recruitee": ("https://{token}.recruitee.com/api/offers/", None),
}


# --- filtering -------------------------------------------------------------------------------

def _has(text: str, words: list[str]) -> bool:
    low = text.lower()
    return any(re.search(r"(?<![a-z])" + re.escape(w.lower()) + r"(?![a-z])", low) for w in words)


def title_ok(title: str, targets: dict) -> bool:
    return _has(title, targets["title_include"]) and not _has(title, targets["title_exclude"])


def location_ok(location: str, targets: dict) -> bool:
    return not targets.get("locations") or _has(location or "", targets["locations"])


def keep(posting: dict, targets: dict, today: datetime | None = None) -> bool:
    if not title_ok(posting["title"], targets) or not location_ok(posting["location"], targets):
        return False
    return _recent(posting, targets, today)


def _recent(posting: dict, targets: dict, today: datetime | None = None) -> bool:
    max_age = targets.get("max_age_days")
    if max_age and posting.get("posted_date"):
        today = today or datetime.now(timezone.utc)
        try:
            posted = datetime.strptime(posting["posted_date"], "%Y-%m-%d").replace(tzinfo=timezone.utc)
            if posted < today - timedelta(days=max_age):
                return False
        except ValueError:
            pass
    return True


# --- search sites: ask the site's own search for each term, newest-relevant first -------------

def _terms(c: dict, targets: dict) -> list[str]:
    return c.get("search_terms") or targets.get("search_terms") or DEFAULT_SEARCH_TERMS


def _cap(c: dict, targets: dict) -> int:
    return int(c.get("max_per_term") or targets.get("max_per_term") or 60)


def fetch_workday(c: dict, targets: dict, net: Net) -> list[dict]:
    host, tenant, site = c["host"], c["tenant"], c["site"]
    api = f"https://{host}/wday/cxs/{tenant}/{site}"
    seen: dict[str, dict] = {}
    for term in _terms(c, targets):
        offset, total = 0, None
        while offset < _cap(c, targets):
            data = net.post_json(f"{api}/jobs", {"appliedFacets": {}, "limit": 20, "offset": offset,
                                                 "searchText": term})
            if total is None:
                total = data.get("total") or 0  # Workday only reports the total on the first page
            rows = data.get("jobPostings") or []
            for j in rows:
                if j.get("externalPath"):
                    seen.setdefault(j["externalPath"], j)
            offset += 20
            if len(rows) < 20 or offset >= total:
                break
    out = []
    for path, j in seen.items():
        p = {"company": c["company"], "source": "workday", "external_id": path.rsplit("_", 1)[-1],
             "title": (j.get("title") or "").strip(), "url": f"https://{host}/en-US/{site}{path}",
             "location": j.get("locationsText") or "", "posted_date": _workday_date(j.get("postedOn") or next(
                 (b for b in j.get("bulletFields") or [] if "posted" in str(b).lower()), None)),
             "description": ""}
        multi = re.fullmatch(r"\d+ Locations", p["location"].strip())
        # Open the posting's detail only when it could be kept (fills in description and locations).
        if title_ok(p["title"], targets) and (multi or location_ok(p["location"], targets)):
            try:
                info = net.get_json(f"{api}{path}").get("jobPostingInfo") or {}
                locs = [info.get("location") or ""] + list(info.get("additionalLocations") or [])
                p["location"] = "; ".join(l for l in locs if l) or p["location"]
                p["posted_date"] = _iso(info.get("startDate")) or p["posted_date"]
                p["description"] = html_to_text(info.get("jobDescription"))
            except Exception:
                pass  # keep the list entry even if its detail page fails
        out.append(p)
    return out


def fetch_eightfold(c: dict, targets: dict, net: Net) -> list[dict]:
    host, domain = c["host"], c["domain"]
    seen: dict = {}
    for term in _terms(c, targets):
        for loc in c.get("location_queries") or [None]:
            start = 0
            while start < _cap(c, targets):
                q = {"domain": domain, "query": term, "start": start}
                if loc:
                    q["location"] = loc
                data = net.get_json(f"https://{host}/api/pcsx/search?" + urllib.parse.urlencode(q)).get("data") or {}
                rows = data.get("positions") or []
                for j in rows:
                    seen.setdefault(j.get("id"), j)
                start += len(rows)
                if not rows or start >= (data.get("count") or 0):
                    break
    out = []
    for pid, j in seen.items():
        location = "; ".join(j.get("standardizedLocations") or j.get("locations") or [])
        if (j.get("workLocationOption") or "").lower() == "remote":
            location += " (Remote)"
        p = {"company": c["company"], "source": "eightfold", "external_id": str(j.get("displayJobId") or pid),
             "title": (j.get("name") or "").strip(),
             "url": f"https://{host}{j.get('positionUrl') or f'/careers/job/{pid}'}",
             "location": location, "posted_date": _epoch_seconds(j.get("postedTs")), "description": ""}
        if keep(p, targets):
            try:
                q = urllib.parse.urlencode({"position_id": pid, "domain": domain, "hl": "en"})
                d = net.get_json(f"https://{host}/api/pcsx/position_details?{q}").get("data") or {}
                p["description"] = html_to_text(d.get("jobDescription"))
            except Exception:
                pass
        out.append(p)
    return out


def fetch_amazon(c: dict, targets: dict, net: Net) -> list[dict]:
    seen: dict = {}
    for term in _terms(c, targets):
        offset = 0
        while offset < _cap(c, targets):
            q = urllib.parse.urlencode([("base_query", term), ("result_limit", 100), ("offset", offset),
                                        ("normalized_country_code[]", "USA")])
            data = net.get_json(f"https://www.amazon.jobs/en/search.json?{q}")
            rows = data.get("jobs") or []
            for j in rows:
                seen.setdefault(j.get("id_icims") or j.get("id"), j)
            offset += 100
            if len(rows) < 100 or offset >= (data.get("hits") or 0):
                break
    out = []
    for jid, j in seen.items():
        desc = "\n\n".join(html_to_text(j.get(k)) for k in
                           ("description", "basic_qualifications", "preferred_qualifications") if j.get(k))
        out.append({"company": c["company"], "source": "amazon", "external_id": str(jid),
                    "title": (j.get("title") or "").strip(),
                    "url": "https://www.amazon.jobs" + (j.get("job_path") or f"/en/jobs/{jid}"),
                    "location": j.get("normalized_location") or j.get("location") or "",
                    "posted_date": _text_date(j.get("posted_date"), "%B %d, %Y"), "description": desc})
    return out


def fetch_apple(c: dict, targets: dict, net: Net) -> list[dict]:
    token = net.get_header("https://jobs.apple.com/api/v1/CSRFToken", "x-apple-csrf-token") or ""
    headers = {"x-apple-csrf-token": token, "Origin": "https://jobs.apple.com",
               "Referer": "https://jobs.apple.com/en-us/search"}
    seen: dict = {}
    for term in _terms(c, targets):
        page = 1
        while (page - 1) * 20 < _cap(c, targets):
            body = {"query": term, "filters": {}, "page": page, "locale": "en-us", "sort": "relevance",
                    "format": {"longDate": "MMMM D, YYYY", "mediumDate": "MMM D, YYYY"}}
            res = (net.post_json("https://jobs.apple.com/api/v1/search", body, headers) or {}).get("res") or {}
            rows = res.get("searchResults") or []
            for j in rows:
                seen.setdefault(j.get("positionId") or j.get("id"), j)
            if len(rows) < 20 or page * 20 >= (res.get("totalRecords") or 0):
                break
            page += 1
    out = []
    for pid, j in seen.items():
        location = "; ".join(l.get("name") or "" for l in j.get("locations") or [])
        if j.get("homeOffice"):
            location += " (Remote)"
        slug = j.get("transformedPostingTitle") or _slug(j.get("postingTitle") or "")
        out.append({"company": c["company"], "source": "apple", "external_id": str(pid),
                    "title": (j.get("postingTitle") or "").strip(),
                    "url": f"https://jobs.apple.com/en-us/details/{pid}/{slug}",
                    "location": location, "posted_date": _iso(j.get("postDateInGMT")),
                    "description": j.get("jobSummary") or ""})
    return out


_GOOGLE = "https://www.google.com/about/careers/applications/jobs/results"


def parse_google(page_html: str) -> tuple[list[list], int]:
    """Google's results page embeds its job list as JSON in AF_initDataCallback({key: 'ds:1', ...})."""
    i = page_html.find("AF_initDataCallback({key: 'ds:1'")
    if i < 0:
        return [], 0
    start = page_html.index("data:", i) + 5
    end = page_html.index(", sideChannel", start)
    data = json.loads(page_html[start:end])
    rows = data[0] or []
    total = data[2] if len(data) > 2 and isinstance(data[2], int) else len(rows)
    return rows, total


def fetch_google(c: dict, targets: dict, net: Net) -> list[dict]:
    seen: dict = {}
    for term in _terms(c, targets):
        page = 1
        while (page - 1) * 20 < _cap(c, targets):
            rows, total = parse_google(net.get_text(f"{_GOOGLE}?" + urllib.parse.urlencode({"q": term, "page": page})))
            for j in rows:
                seen.setdefault(j[0], j)
            if len(rows) < 20 or page * 20 >= total:
                break
            page += 1
    out = []
    for jid, j in seen.items():
        def part(k):
            v = j[k] if len(j) > k else None
            return html_to_text(v[1]) if isinstance(v, list) and len(v) > 1 else ""
        locs = [l[0] for l in (j[9] if len(j) > 9 and j[9] else []) if l]
        posted = j[12][0] if len(j) > 12 and j[12] else None
        title = (j[1] or "").strip()
        out.append({"company": c["company"], "source": "google", "external_id": str(jid), "title": title,
                    "url": f"{_GOOGLE}/{jid}-{_slug(title)}", "location": "; ".join(locs),
                    "posted_date": _epoch_seconds(posted),
                    "description": "\n\n".join(t for t in (part(10), part(3), part(4), part(19)) if t)})
    return out


def fetch_jibe(c: dict, targets: dict, net: Net) -> list[dict]:
    host = c["host"]
    seen: dict = {}
    for term in _terms(c, targets):
        page = 1
        while (page - 1) * 100 < _cap(c, targets):
            q = urllib.parse.urlencode({"keywords": term, "page": page, "limit": 100})
            data = net.get_json(f"https://{host}/api/jobs?{q}")
            rows = [r.get("data") or {} for r in data.get("jobs") or []]
            for j in rows:
                seen.setdefault(j.get("req_id") or j.get("slug"), j)
            if len(rows) < 100 or page * 100 >= (data.get("totalCount") or 0):
                break
            page += 1
    out = []
    for jid, j in seen.items():
        location = j.get("full_location") or ", ".join(x for x in (j.get("city"), j.get("state"), j.get("country")) if x)
        if "remote" in (j.get("location_type") or "").lower() or "remote" in (j.get("location_name") or "").lower():
            location += " (Remote)"
        desc = "\n\n".join(html_to_text(j.get(k)) for k in ("description", "responsibilities", "qualifications") if j.get(k))
        out.append({"company": c["company"], "source": "jibe", "external_id": str(jid),
                    "title": (j.get("title") or "").strip(),
                    "url": f"https://{host}/careers-home/jobs/{j.get('slug') or jid}",
                    "location": location, "posted_date": _iso(j.get("posted_date")), "description": desc})
    return out


# --- more ATS feeds and startup sources -------------------------------------------------------

def fetch_smartrecruiters(c: dict, targets: dict, net: Net) -> list[dict]:
    """Public postings API: GET api.smartrecruiters.com/v1/companies/<token>/postings (paged)."""
    co = c["token"]
    rows, offset = [], 0
    while offset < int(c.get("max_postings") or 1000):
        q = urllib.parse.urlencode({"limit": 100, "offset": offset})
        data = net.get_json(f"https://api.smartrecruiters.com/v1/companies/{co}/postings?{q}")
        page = data.get("content") or []
        rows += page
        offset += 100
        if len(page) < 100 or offset >= (data.get("totalFound") or 0):
            break
    out = []
    for j in rows:
        loc = j.get("location") or {}
        location = loc.get("fullLocation") or ", ".join(x for x in (loc.get("city"), loc.get("region"), loc.get("country")) if x)
        if loc.get("remote"):
            location += " (Remote)"
        p = {"company": c["company"], "source": "smartrecruiters", "external_id": str(j.get("id")),
             "title": (j.get("name") or "").strip(), "url": f"https://jobs.smartrecruiters.com/{co}/{j.get('id')}",
             "location": location, "posted_date": _iso(j.get("releasedDate")), "description": ""}
        if keep(p, targets):
            try:
                d = net.get_json(f"https://api.smartrecruiters.com/v1/companies/{co}/postings/{j.get('id')}")
                secs = ((d.get("jobAd") or {}).get("sections") or {})
                p["description"] = "\n\n".join(html_to_text((secs.get(k) or {}).get("text"))
                                               for k in ("jobDescription", "qualifications", "additionalInformation")
                                               if (secs.get(k) or {}).get("text"))
            except Exception:
                pass
        out.append(p)
    return out


def parse_workable(data: dict, company: str) -> list[dict]:
    out = []
    for j in data.get("jobs", []):
        location = ", ".join(x for x in (j.get("city"), j.get("state"), j.get("country")) if x)
        if j.get("telecommuting"):
            location += " (Remote)"
        out.append({"company": company, "source": "workable", "external_id": j.get("shortcode"),
                    "title": (j.get("title") or "").strip(), "url": j.get("url") or j.get("application_url"),
                    "location": location, "posted_date": _iso(j.get("published_on") or j.get("created_at")),
                    "description": html_to_text(j.get("description"))})
    return out


def parse_recruitee(data: dict, company: str) -> list[dict]:
    out = []
    for j in data.get("offers", []):
        location = j.get("location") or ", ".join(x for x in (j.get("city"), j.get("country")) if x)
        if j.get("remote"):
            location += " (Remote)"
        out.append({"company": company, "source": "recruitee", "external_id": str(j.get("id") or j.get("guid")),
                    "title": (j.get("title") or "").strip(), "url": j.get("careers_url"), "location": location,
                    "posted_date": _iso(j.get("published_at") or j.get("created_at")),
                    "description": html_to_text((j.get("description") or "") + (j.get("requirements") or ""))})
    return out


def _strip(fragment: str) -> str:
    return re.sub(r"\s+", " ", html_to_text(fragment)).strip()


def parse_jobvite(page_html: str, company: str, token: str) -> list[dict]:
    """Jobvite's public list page: rows with jv-job-list-name / jv-job-list-location cells."""
    out = []
    for row in re.findall(r"<tr[^>]*>(.*?)</tr>", page_html, re.S):
        a = re.search(r'jv-job-list-name[^>]*>\s*<a[^>]+href="([^"]+)"[^>]*>(.*?)</a>', row, re.S)
        if not a:
            continue
        loc = re.search(r'jv-job-list-location[^>]*>(.*?)</td>', row, re.S)
        href = a.group(1)
        out.append({"company": company, "source": "jobvite", "external_id": href.rstrip("/").rsplit("/", 1)[-1],
                    "title": _strip(a.group(2)), "url": urllib.parse.urljoin("https://jobs.jobvite.com/", href),
                    "location": _strip(loc.group(1)) if loc else "", "posted_date": None, "description": ""})
    return out


def fetch_jobvite(c: dict, targets: dict, net: Net) -> list[dict]:
    return parse_jobvite(net.get_text(f"https://jobs.jobvite.com/{c['token']}/jobs"), c["company"], c["token"])


def parse_icims(page_html: str, company: str) -> list[dict]:
    """iCIMS public search page (in_iframe=1): one li.iCIMS_JobCardItem per posting."""
    out = []
    for card in page_html.split('class="iCIMS_JobCardItem"')[1:]:
        a = re.search(r'<a[^>]+href="([^"?]+)[^"]*"[^>]*class="iCIMS_Anchor"[^>]*>(.*?)</a>', card, re.S) or \
            re.search(r'<a[^>]+href="([^"?]+/jobs/\d+/[^"?]+)[^"]*"[^>]*>(.*?)</a>', card, re.S)
        if not a:
            continue
        loc = re.search(r'Job Locations</span>\s*<span[^>]*>(.*?)</span>', card, re.S)
        desc = re.search(r'class="col-xs-12 description"[^>]*>(.*?)</div>', card, re.S)
        title = _strip(re.sub(r'<span class="sr-only[^>]*>.*?</span>', "", a.group(2), flags=re.S))
        m = re.search(r"/jobs/(\d+)/", a.group(1))
        out.append({"company": company, "source": "icims", "external_id": m.group(1) if m else a.group(1),
                    "title": title, "url": a.group(1), "location": _strip(loc.group(1)) if loc else "",
                    "posted_date": None, "description": _strip(desc.group(1)) if desc else ""})
    return out


def fetch_icims(c: dict, targets: dict, net: Net) -> list[dict]:
    host, seen = c["host"], {}
    for term in _terms(c, targets):
        for page in range(max(1, _cap(c, targets) // 20)):
            q = urllib.parse.urlencode({"ss": 1, "searchKeyword": term, "in_iframe": 1, "pr": page})
            rows = parse_icims(net.get_text(f"https://{host}/jobs/search?{q}"), c["company"])
            fresh = [r for r in rows if r["url"] not in seen]
            for r in fresh:
                seen[r["url"]] = r
            if not fresh:
                break
    return list(seen.values())


YC_PAGES = ["/jobs", "/jobs/role/hardware-engineer", "/jobs/role/mechanical-engineer",
            "/jobs/role/electrical-engineer"]


def fetch_ycombinator(c: dict, targets: dict, net: Net) -> list[dict]:
    """YC's public job pages embed their listings as JSON (data-page). No login, no Work at a
    Startup search (that one needs an account)."""
    seen = {}
    for path in c.get("pages") or YC_PAGES:
        m = re.search(r'data-page="([^"]+)"', net.get_text("https://www.ycombinator.com" + path))
        if not m:
            continue
        for j in (json.loads(html.unescape(m.group(1))).get("props") or {}).get("jobPostings") or []:
            seen.setdefault(j.get("id"), j)
    out = []
    for jid, j in seen.items():
        created = j.get("createdAt")
        out.append({"company": f"{j.get('companyName') or '?'} (YC {j.get('companyBatchName') or ''})".replace(" )", ")"),
                    "source": "ycombinator", "external_id": str(jid), "title": (j.get("title") or "").strip(),
                    "url": "https://www.ycombinator.com" + (j.get("url") or f"/jobs/{jid}"),
                    "location": j.get("location") or "",
                    "posted_date": _iso(created) if isinstance(created, str) and re.match(r"\d{4}-", created) else None,
                    "description": " · ".join(x for x in (j.get("companyOneLiner"), j.get("roleSpecificType"),
                                                         j.get("minExperience"), j.get("salaryRange")) if x)})
    return out


HN_KEYWORDS = ["hardware", "robotics", "robot", "thermal", "silicon", "mechanical", "asic", "fpga",
               "electrical engineer", "datacenter", "data center", "cooling", "chip", "semiconductor",
               "manufacturing", "validation", "embedded"]


def fetch_hn_whos_hiring(c: dict, targets: dict, net: Net) -> list[dict]:
    """The latest monthly 'Ask HN: Who is hiring?' thread, via the public HN Algolia API.
    Top-level comments only. Kept here only when they mention hardware-type keywords AND one of
    your locations or remote; the URL is the comment's permalink."""
    hits = net.get_json("https://hn.algolia.com/api/v1/search_by_date?tags=story,author_whoishiring&hitsPerPage=10")
    story = next((h for h in hits.get("hits") or [] if (h.get("title") or "").lower().startswith("ask hn: who is hiring")), None)
    if not story:
        return []
    thread = net.get_json(f"https://hn.algolia.com/api/v1/items/{story['objectID']}")
    words = c.get("keywords") or HN_KEYWORDS
    out = []
    for ch in thread.get("children") or []:
        text = html_to_text(ch.get("text"))
        if not text:
            continue
        first = text.split("\n", 1)[0].strip()
        parts = [x.strip() for x in first.split("|")]
        where = [x for x in parts[1:] if location_ok(x, targets)]
        p = {"company": "HN: " + parts[0][:60], "source": "hackernews",
             "external_id": str(ch.get("id")), "title": first[:160],
             "url": f"https://news.ycombinator.com/item?id={ch.get('id')}",
             "location": "; ".join(where)[:200] or "see post",
             "posted_date": _iso(ch.get("created_at")), "description": text, "prefiltered": False}
        if _has(text, words) and location_ok(text, targets):
            p["prefiltered"] = True  # keyword + location matched on the whole comment
        out.append(p)
    return out


SEARCH_BOARDS = {"workday": fetch_workday, "eightfold": fetch_eightfold, "amazon": fetch_amazon,
                 "apple": fetch_apple, "google": fetch_google, "jibe": fetch_jibe,
                 "smartrecruiters": fetch_smartrecruiters, "jobvite": fetch_jobvite, "icims": fetch_icims,
                 "ycombinator": fetch_ycombinator, "hackernews": fetch_hn_whos_hiring}


# --- saving and the run loop -----------------------------------------------------------------

def save(conn: sqlite3.Connection, postings: list[dict]) -> int:
    """Insert new postings; refresh text/date of ones we already have. Never touches status.
    Returns how many were new."""
    new = 0
    for p in postings:
        exists = conn.execute(
            "SELECT id FROM job_postings WHERE url = ? OR (company = ? AND title = ? AND "
            "COALESCE(location, '') = ?)", (p["url"], p["company"], p["title"], p["location"] or "")
        ).fetchone()
        if exists:
            conn.execute("UPDATE job_postings SET description = COALESCE(NULLIF(?, ''), description), "
                         "posted_date = COALESCE(?, posted_date), location = ? WHERE id = ?",
                         (p["description"], p["posted_date"], p["location"], exists[0]))
            continue
        conn.execute(
            "INSERT INTO job_postings (title, company, location, url, source, external_id, "
            "posted_date, description, status) VALUES (?,?,?,?,?,?,?,?, 'saved')",
            (p["title"], p["company"], p["location"], p["url"], p["source"], p["external_id"],
             p["posted_date"], p["description"]))
        new += 1
    return new


def collect(c: dict, targets: dict, net: Net) -> list[dict]:
    """Every posting one company's source lists (before filtering)."""
    if c["board"] in BOARDS:
        url_tmpl, parse = BOARDS[c["board"]]
        parse = parse or {"workable": parse_workable, "recruitee": parse_recruitee}[c["board"]]
        return parse(net.get_json(url_tmpl.format(token=c["token"])), c["company"])
    if c["board"] in SEARCH_BOARDS:
        return SEARCH_BOARDS[c["board"]](c, targets, net)
    raise ValueError(f"unknown board {c['board']!r}")


def fetch_jobs(conn: sqlite3.Connection, targets: dict | None = None, fetch=_get_json,
               pause: float = PAUSE_SECONDS, log=print, net: Net | None = None, on_all=None) -> dict:
    """Check every enabled company. 'on_all' receives every posting before filtering. 'fetch' / 'net' are swappable so tests never touch the network."""
    targets = targets or load_targets()
    if net is None:
        if fetch is _get_json:
            net = Net(gap=REQUEST_GAP if pause else 0)
        else:  # a stand-in fetch (tests): never let the other request kinds reach the network
            def offline(*_a, **_k):
                raise RuntimeError("network disabled: only the given fetch() may be used")
            net = Net(get_json=fetch, post_json=offline, get_text=offline, get_header=offline,
                      gap=REQUEST_GAP if pause else 0)
    summary = {"scanned": 0, "kept": 0, "new": 0, "companies": [], "errors": []}
    enabled = [c for c in targets["companies"] if c.get("enabled", True)]
    for i, c in enumerate(enabled):
        scanned = kept = new = 0
        error = None
        try:
            postings = collect(c, targets, net)
            scanned = len(postings)
            if on_all:
                on_all(postings)
            # HN comments are pre-filtered on the whole comment (keywords + location), not a title.
            matches = [p for p in postings if p["url"] and (keep(p, targets) if "prefiltered" not in p
                                                          else p["prefiltered"] and _recent(p, targets))]
            for p in matches:
                p.pop("prefiltered", None)
            kept = len(matches)
            new = save(conn, matches)
        except Exception as err:  # one broken board shouldn't stop the others
            error = f"{type(err).__name__}: {err}"[:200]
            summary["errors"].append({"company": c["company"], "error": error})
        conn.execute("INSERT INTO fetch_runs (company, board, scanned, kept, error) VALUES (?,?,?,?,?)",
                     (c["company"], c["board"], scanned, kept, error))
        conn.commit()
        summary["scanned"] += scanned
        summary["kept"] += kept
        summary["new"] += new
        summary["companies"].append({"company": c["company"], "board": c["board"], "scanned": scanned,
                                     "kept": kept, "new": new, "error": error})
        log(f"{c['company']:<26}{c['board']:<11}scanned {scanned:>5}  kept {kept:>3}  new {new:>3}"
            + (f"  ERROR {error}" if error else ""))
        if pause and i < len(enabled) - 1:
            time.sleep(pause)
    return summary


def last_runs(conn: sqlite3.Connection) -> list[dict]:
    return [dict(r) for r in conn.execute(
        "SELECT company, board, scanned, kept, error, run_at FROM fetch_runs f WHERE id = "
        "(SELECT MAX(id) FROM fetch_runs g WHERE g.company = f.company AND g.board = f.board) "
        "ORDER BY kept DESC, company")]
