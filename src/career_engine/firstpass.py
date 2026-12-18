"""The quick first pass: a rough tier and percentage for every saved posting nobody has read yet.

It compares the posting's terms with your evidence, so it is fast but crude. The page always labels it
"quick estimate". Once an assistant reads the posting (fit.py), that judgment replaces this one.
Results are stored in the first_pass table because scoring everything takes several seconds.
"""

import re
import sqlite3

from .queries import _fts_query

TIERS = ("Strong", "Possible", "Stretch")
TIER_STRONG_ASSESSED, TIER_POSSIBLE_ASSESSED = 0.6, 0.4
TIER_STRONG_PROV, TIER_STRONG_HITS, TIER_POSSIBLE_HITS, TIER_ADJACENT_HITS = 0.35, 3, 5, 3
CORE_TITLE = ["thermal", "thermomechanical", "thermo-mechanical", "cooling", "acoustic", "acoustics",
              "characterization", "post-silicon", "bring-up", "bringup", "hardware validation",
              "system validation", "systems validation", "platform validation", "power and performance",
              "power & performance", "power/performance", "performance validation", "power validation",
              "hardware systems", "hardware engineer", "mechanical engineer", "mechanical design",
              "product design", "reliability engineer", "validation engineer", "hardware test", "npi"]
ADJACENT_TITLE = ["test", "validation", "reliability", "power", "mechanical", "systems engineer",
                  "system engineer", "hardware", "silicon", "integration", "data center", "datacenter",
                  "manufacturing", "quality", "robotics", "device", "devices", "platform"]
OFF_DOMAIN = ["erp", "sap", "iam", "identity", "solutions architect", "solution architect", "rf",
              "antenna", "payments", "planner", "facilities", "construction", "firmware", "serdes",
              "pcie", "rtl", "design verification", "physical design", "analog", "network", "networking",
              "cloud", "sre", "devops", "it"]
SENIOR_LEAD = ["director", "senior manager", "manager", "head of", "vp", "principal", "distinguished",
               "fellow"]
DOMAIN_TERMS = {"thermal", "thermal management", "heat transfer", "heat sink", "cooling", "liquid cooling",
                "cold plate", "airflow", "cfd", "fea", "finite element", "ansys", "thermocouple",
                "instrumentation", "characterization", "acoustics", "power", "power management",
                "power delivery", "battery", "validation", "reliability", "failure analysis", "root cause",
                "doe", "design of experiments", "data analysis", "python", "silicon", "soc", "gpu",
                "accelerator", "npi", "manufacturing", "consumer electronics", "solidworks", "creo",
                "siemens nx", "mechanical design", "prototyping", "test automation", "data center", "server"}

# Terms the provisional scorer looks for in a posting. Lower-case.
VOCAB = [
    "thermal", "thermal management", "heat transfer", "heat sink", "cooling", "liquid cooling",
    "cold plate", "immersion cooling", "airflow", "cfd", "fea", "finite element", "ansys",
    "icepak", "flotherm", "fluent", "abaqus", "solidworks", "creo", "siemens nx", "cad", "gd&t",
    "tolerance analysis", "dfm", "dfa", "mechanical design", "enclosure", "injection molding",
    "sheet metal", "power delivery", "power integrity", "power management", "power", "battery",
    "pcb", "electronics", "signal integrity", "validation", "verification", "test automation",
    "testing", "reliability", "halt", "failure analysis", "root cause", "doe",
    "design of experiments", "statistics", "data analysis", "python", "matlab", "jmp", "sql",
    "labview", "c++", "firmware", "embedded", "silicon", "asic", "soc", "gpu", "accelerator",
    "packaging", "data center", "server", "rack", "npi", "manufacturing", "supply chain",
    "contract manufacturer", "prototyping", "prototype", "systems engineering", "robotics",
    "actuator", "sensor", "motor", "instrumentation", "thermocouple", "oscilloscope",
    "characterization", "acoustics", "vibration", "structural", "materials", "six sigma",
    "consumer electronics", "mechatronics",
]


def _contains(text: str, term: str) -> bool:
    return re.search(r"(?<![a-z0-9])" + re.escape(term) + r"(?![a-z0-9+])", text) is not None


# ---------------------------------------------------------------------------- provisional

class EvidenceIndex:
    """Which terms YOUR evidence mentions. Built once per request, then reused per job.
    Only quotes from ai_allowed=1 documents count, the same rule search uses."""

    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn
        self.cache: dict[str, list[int]] = {}
        self.skills = {}  # lower-case skill name -> evidence ids (public only)
        for s in conn.execute("SELECT id, name FROM skills"):
            ids = [r[0] for r in conn.execute(
                "SELECT e.id FROM skill_evidence se JOIN evidence_spans e ON e.id = se.evidence_span_id "
                "JOIN documents d ON d.id = e.document_id WHERE se.skill_id = ? AND d.ai_allowed = 1 "
                "ORDER BY CASE se.experience_type WHEN 'hands_on' THEN 0 ELSE 1 END LIMIT 3", (s["id"],))]
            self.skills[s["name"].lower()] = ids

    def has_skill(self, term: str) -> bool:
        return bool(self.skills.get(term))

    def evidence_for_term(self, term: str) -> list[int]:
        if term in self.cache:
            return self.cache[term]
        ids = list(self.skills.get(term, []))
        if not ids:
            ids = [r[0] for r in self.conn.execute(
                "SELECT f.ref_id FROM search_fts f JOIN evidence_spans e ON e.id = f.ref_id "
                "JOIN documents d ON d.id = e.document_id "
                "WHERE search_fts MATCH ? AND f.kind = 'evidence' AND d.ai_allowed = 1 "
                "ORDER BY rank LIMIT 3", (_fts_query(term),))] if _fts_query(term) else []
        self.cache[term] = ids
        return ids


def provisional_coverage(index: EvidenceIndex, text: str) -> dict:
    """Keyword coverage for a posting nobody has assessed yet."""
    low = (text or "").lower()
    terms = [t for t in VOCAB if _contains(low, t)]
    terms += [s for s in index.skills if len(s) > 2 and s not in terms and _contains(low, s)]
    # Drop a term that is just part of a longer matched term ("cooling" inside "liquid cooling").
    terms = [t for t in terms if not any(t != o and _contains(o, t) for o in terms)]
    # met     = one of your skills, backed by evidence, has this exact name
    # partial = the word only shows up somewhere in your quotes (a mention isn't proof of skill)
    # gap     = nothing in your evidence mentions it
    items = []
    for t in terms:
        ids = index.evidence_for_term(t)
        status = "met" if index.has_skill(t) else "partial" if ids else "gap"
        items.append({"text": t, "status": status, "evidence_ids": ids})
    met = sum(1 for i in items if i["status"] == "met")
    partial = sum(1 for i in items if i["status"] == "partial")
    total = len(items)
    return {
        "mode": "provisional",
        "coverage": round((met + 0.5 * partial) / total, 3) if total >= 3 else None,
        "confidence": round(min(0.35, 0.1 + 0.015 * total), 2) if total >= 3 else 0.05,
        "items": items,
        "met": met, "partial": partial, "total": total,
    }


def domain_hits(score: dict) -> list[str]:
    """DOMAIN_TERMS that the posting mentions and your evidence backs (met or partial)."""
    return sorted({i["text"] for i in score.get("items") or []
                   if i.get("status") in ("met", "partial") and i["text"] in DOMAIN_TERMS})


def relevance_tier(title: str, score: dict) -> tuple[str, str]:
    """Strong / Possible / Stretch plus a one-line reason. Rules are in the comment at the top."""
    cov = score.get("coverage")
    if score.get("mode") == "assessed" and cov is not None:
        tier = "Strong" if cov >= TIER_STRONG_ASSESSED else "Possible" if cov >= TIER_POSSIBLE_ASSESSED else "Stretch"
        return tier, f"assessed coverage {round(cov * 100)}%"
    low = (title or "").lower()
    core = [w for w in CORE_TITLE if _contains(low, w)]
    adjacent = [w for w in ADJACENT_TITLE if _contains(low, w)]
    off = [w for w in OFF_DOMAIN if _contains(low, w)]
    senior = [w for w in SENIOR_LEAD if _contains(low, w)]
    points = 0 if off else 2 if core else 1 if adjacent else 0
    items = score.get("items") or []
    hits = domain_hits(score)
    hit_txt = f"{len(hits)} domain terms in your evidence" + (f" ({', '.join(hits[:4])})" if hits else "")
    cov_txt = "too little text to score" if cov is None else f"{round(cov * 100)}% provisional coverage"
    if points == 2 and not senior and len(hits) >= TIER_STRONG_HITS and cov is not None and cov >= TIER_STRONG_PROV:
        return "Strong", f"title names your core work ({core[0]}); {hit_txt}; {cov_txt}"
    if (points == 2 and (hits or cov is None)) or (points == 1 and len(hits) >= TIER_ADJACENT_HITS):
        why = f"core title ({core[0]})" if core else f"adjacent title ({adjacent[0]})"
        if senior and points == 2:
            why += f", {senior[0]}-level"
        return "Possible", f"{why}; {hit_txt}; {cov_txt}"
    if len(hits) >= TIER_POSSIBLE_HITS:
        return "Possible", f"evidence overlap despite the title; {hit_txt}"
    why = f"off-domain title ({off[0]})" if off else "title outside your core areas"
    return "Stretch", f"{why}; {hit_txt}; {cov_txt}"


def update(conn: sqlite3.Connection, everything: bool = False) -> int:
    """Score postings that have no first-pass result yet (or all of them). Returns how many."""
    if everything:
        conn.execute("DELETE FROM first_pass")
    rows = conn.execute("SELECT id, title, description FROM job_postings WHERE id NOT IN "
                        "(SELECT job_id FROM first_pass)").fetchall()
    index = EvidenceIndex(conn) if rows else None
    for j in rows:
        score = provisional_coverage(index, (j["description"] or "") + "\n" + j["title"])
        tier, why = relevance_tier(j["title"], score)
        matched = [i["text"] for i in score["items"] if i["status"] == "met"][:4]
        conn.execute("INSERT INTO first_pass (job_id, tier, pct, reason, matched) VALUES (?,?,?,?,?)",
                     (j["id"], tier, score["coverage"], why, ", ".join(matched)))
    conn.commit()
    return len(rows)


def load(conn: sqlite3.Connection) -> dict[int, dict]:
    return {r["job_id"]: dict(r) for r in conn.execute("SELECT * FROM first_pass")}
