"""Jobs, their requirements, the pipeline board, and the funnel.

Fit is judged per requirement by an assistant that reads the posting (see fit.py and ASSESSING.md).
Postings nobody has read yet show the quick first pass instead (firstpass.py), labelled as an estimate.
A fit verdict is not a chance of being hired.
"""


import sqlite3
from datetime import datetime, timezone

from . import firstpass, fit
from .db import PIPELINE_STAGES

VERDICT_SCORE = ("strong", "adjacent", "uncommunicated", "gap")
# How the UI names each verdict.
VERDICT_LABEL = {"strong": "met", "adjacent": "partial", "uncommunicated": "unproven", "gap": "gap"}
SHORTLIST_STAGES = ("researching", "tailoring", "ready", "applied", "interviewing", "offer")


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def requirement_rows(conn: sqlite3.Connection, job_id: int) -> list[dict]:
    rows = []
    for r in conn.execute(
        "SELECT q.id, q.text, q.kind, q.importance, q.dealbreaker, m.id AS match_id, m.verdict, m.explanation, m.confidence "
        "FROM requirements q LEFT JOIN requirement_matches m ON m.requirement_id = q.id "
        "WHERE q.job_id = ? ORDER BY CASE q.kind WHEN 'required' THEN 0 ELSE 1 END, q.id", (job_id,)):
        item = dict(r)
        item["status"] = VERDICT_LABEL.get(r["verdict"], "unassessed")
        item["evidence_ids"] = [x[0] for x in conn.execute(
            "SELECT evidence_span_id FROM requirement_match_evidence WHERE match_id = ?",
            (r["match_id"],))] if r["match_id"] else []
        rows.append(item)
    return rows


JOB_COLUMNS = ("id, title, company, location, url, source, posted_date, status, applied_date, "
               "stage_updated_at, notes, confidence, found_at")


ORDER = ("Strong", "Stretch", "Long shot", "Skip", "Passed over", "Not assessed")
# How the quick first pass maps onto the page's categories. Its weakest tier is left unscored.
QUICK = {"Strong": "Strong", "Possible": "Stretch"}


def _add_fit(item: dict, reqs: list[dict], a: dict | None, quick: dict | None,
             passed: dict | None = None) -> None:
    """Attach the fit: a judged verdict if someone read the posting, else the quick first pass."""
    if a is None:
        if quick and quick["tier"] in QUICK:
            item["fit"] = {"judged": False, "verdict": QUICK[quick["tier"]], "overall": quick["pct"],
                           "reason": quick["reason"], "matched": quick["matched"]}
        else:
            why = (passed or {}).get(item["url"])
            item["fit"] = {"judged": False, "verdict": "Passed over" if why else "Not assessed", "overall": None,
                           "reason": why or "Nobody has read this posting against your evidence yet."}
        return
    v, why = fit.verdict(reqs, bool(a["different_field"]))
    core = [r for r in reqs if r["kind"] == "required" and r["importance"] == "core"] or reqs
    item["fit"] = {**a, "judged": True, "verdict": v, "reason": why,
                   "overall": round(fit.overall(reqs), 3),
                   "core_met": sum(r["verdict"] == "strong" for r in core),
                   "core_partly": sum(r["verdict"] == "adjacent" for r in core), "core_total": len(core),
                   "screening": fit.screening_view(item.get("source"), reqs)}


def _rank(j: dict) -> tuple:
    f = j["fit"]
    return (ORDER.index(f["verdict"]), not f["judged"], f["overall"] is None, -(f["overall"] or 0),
            j["company"], j["title"])


def list_jobs(conn: sqlite3.Connection, passed: dict | None = None) -> list[dict]:
    """Every saved posting ('passed' maps url -> why it was screened out). Within each category: judged ones first, then highest percentage."""
    judged, quick = fit.load(conn), firstpass.load(conn)
    out = []
    for job in conn.execute(f"SELECT {JOB_COLUMNS} FROM job_postings"):
        item = dict(job)
        a = judged.get(job["id"])
        _add_fit(item, requirement_rows(conn, job["id"]) if a else [], a, quick.get(job["id"]), passed)
        out.append(item)
    out.sort(key=_rank)
    return out


def job_detail(conn: sqlite3.Connection, job_id: int) -> dict:
    job = conn.execute("SELECT * FROM job_postings WHERE id = ?", (job_id,)).fetchone()
    if job is None:
        raise LookupError(f"no job with id {job_id}")
    item = dict(job)
    item["requirements"] = requirement_rows(conn, job_id)
    _add_fit(item, item["requirements"], fit.load(conn).get(job_id), firstpass.load(conn).get(job_id))
    return item


def funnel(conn: sqlite3.Connection, jobs: list[dict] | None = None, scanned: dict | None = None) -> list[dict]:
    """Counts at each step. 'scanned' comes from scan.py: {total, read}."""
    jobs = jobs if jobs is not None else list_jobs(conn)
    scanned = scanned or {}
    n = lambda *vs: sum(1 for j in jobs if j["status"] != "closed" and j["fit"]["verdict"] in vs)
    return [
        {"stage": "Scanned on boards", "count": max(scanned.get("total", 0), len(jobs))},
        {"stage": "Kept by filters", "count": sum(1 for j in jobs if j["status"] != "closed")},
        {"stage": "Strong + Stretch", "count": n("Strong", "Stretch")},
        {"stage": "Strong", "count": n("Strong")},
        {"stage": "Shortlisted", "count": sum(1 for j in jobs if j["status"] in SHORTLIST_STAGES), "extra": True},
    ]


# ---------------------------------------------------------------------------- writes
# Everything below only writes to YOUR local database. Nothing is sent anywhere.

def set_stage(conn: sqlite3.Connection, job_id: int, stage: str, applied_date: str | None = None) -> None:
    if stage not in PIPELINE_STAGES:
        raise ValueError(f"stage must be one of: {', '.join(PIPELINE_STAGES)}")
    cur = conn.execute(
        "UPDATE job_postings SET status = ?, stage_updated_at = ?, "
        "applied_date = CASE WHEN ? IS NOT NULL THEN ? WHEN ? = 'applied' AND applied_date IS NULL "
        "THEN date('now', 'localtime') ELSE applied_date END WHERE id = ?",
        (stage, _now(), applied_date, applied_date, stage, job_id))
    if cur.rowcount == 0:
        raise LookupError(f"no job with id {job_id}")


def add_job(conn: sqlite3.Connection, title: str, company: str, url: str | None = None,
            location: str | None = None, source: str = "manual", posted_date: str | None = None,
            description: str | None = None, status: str = "saved",
            applied_date: str | None = None, notes: str | None = None) -> int:
    if status not in PIPELINE_STAGES:
        raise ValueError(f"status must be one of: {', '.join(PIPELINE_STAGES)}")
    cur = conn.execute(
        "INSERT INTO job_postings (title, company, url, location, source, posted_date, description, "
        "status, applied_date, stage_updated_at, notes) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (title, company, url, location, source, posted_date, description, status, applied_date,
         _now(), notes))
    return cur.lastrowid


def add_requirement(conn: sqlite3.Connection, job_id: int, text: str, kind: str = "required") -> int:
    cur = conn.execute("INSERT INTO requirements (job_id, text, kind) VALUES (?, ?, ?)",
                       (job_id, text, kind))
    return cur.lastrowid


def add_match(conn: sqlite3.Connection, requirement_id: int, verdict: str,
              evidence_ids: list[int], confidence: float | None = None,
              explanation: str | None = None) -> int:
    """Record (or replace) the verdict for one requirement, with the quotes behind it."""
    if verdict not in VERDICT_SCORE:
        raise ValueError(f"verdict must be one of: {', '.join(VERDICT_SCORE)}")
    if verdict in ("strong", "adjacent") and not evidence_ids:
        raise ValueError("a strong or adjacent verdict needs at least one evidence id")
    conn.execute("DELETE FROM requirement_matches WHERE requirement_id = ?", (requirement_id,))
    cur = conn.execute(
        "INSERT INTO requirement_matches (requirement_id, verdict, explanation, confidence) "
        "VALUES (?, ?, ?, ?)", (requirement_id, verdict, explanation, confidence))
    for eid in evidence_ids:
        conn.execute("INSERT INTO requirement_match_evidence (match_id, evidence_span_id) VALUES (?, ?)",
                     (cur.lastrowid, eid))
    return cur.lastrowid
