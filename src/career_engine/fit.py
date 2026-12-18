"""How well a job fits, judged requirement by requirement. No keyword matching.

An assistant reads the posting and your evidence, then saves one assessment per job
(`career assess FILE.json`, format in ASSESSING.md). This module only applies fixed rules:

  Strong    = no dealbreaker gaps, most core asks directly met, and 75%+ at least partly met
  Stretch   = no dealbreaker gaps, and at least half the core asks met or partly met
  Long shot = exactly one dealbreaker gap, with at least half the core asks met or partly met
  Skip      = anything weaker, or a different profession

Preference (would you want it?) is stored separately and never raises the fit.
"""

import sqlite3

VERDICTS = ("Strong", "Stretch", "Long shot", "Skip")
PREFERENCES = ("high", "medium", "low")
IMPORTANCE = ("core", "normal", "minor")
WEIGHT = {"core": 3, "normal": 2, "minor": 1}
MET, PARTLY = "strong", "adjacent"


def verdict(reqs: list[dict], different_field: bool = False) -> tuple[str, str]:
    """(verdict, plain-language reason) from judged requirements."""
    judged = [r for r in reqs if r.get("verdict")]
    core = [r for r in judged if r["kind"] == "required" and r["importance"] == "core"] or \
           [r for r in judged if r["kind"] == "required"] or judged
    if not core:
        return "Skip", "no requirements were judged"
    met = sum(r["verdict"] == MET for r in core)
    backed = met + sum(r["verdict"] == PARTLY for r in core)
    blockers = [r["text"] for r in judged if r["dealbreaker"] and r["verdict"] == "gap"]
    tally = f"{met} of {len(core)} core asks met, {backed - met} partly"
    if different_field:
        return "Skip", "a different profession from yours"
    if len(blockers) >= 2:
        return "Skip", f"{len(blockers)} dealbreakers missing: {'; '.join(blockers[:2])}"
    if blockers:
        kind = "Long shot" if backed / len(core) >= 0.5 else "Skip"
        return kind, f"dealbreaker missing: {blockers[0]}; {tally}"
    if met / len(core) > 0.5 and backed / len(core) >= 0.75:
        return "Strong", tally
    if backed / len(core) >= 0.5:
        return "Stretch", tally
    return "Skip", tally


def overall(reqs: list[dict]) -> float:
    """0 to 1 across every ask, including preferred ones. Only used to order jobs with equal verdicts."""
    judged = [r for r in reqs if r.get("verdict")]
    total = sum(WEIGHT[r["importance"]] for r in judged)
    got = sum(WEIGHT[r["importance"]] * {MET: 1, PARTLY: 0.5}.get(r["verdict"], 0) for r in judged)
    return got / total if total else 0.0


def screening_view(source: str | None, reqs: list[dict]) -> dict:
    """Unofficial estimate of how the employer's hiring system would describe this application,
    ASSUMING the submitted resume clearly shows the cited evidence. Employers may not use these
    features, and their real criteria are private."""
    req = [r for r in reqs if r["kind"] == "required" and r.get("verdict")]
    met = sum(r["verdict"] == MET for r in req)
    part = sum(r["verdict"] in (PARTLY, "uncommunicated") for r in req)
    miss = len(req) - met - part
    src = (source or "").lower()
    if not req:
        return {"system": "Unknown", "result": "Not enough judged requirements", "how": ""}
    if src == "workday":
        result = ("Likely A or B" if met == len(req) else
                  "Borderline: C unless it accepts your related experience" if miss == 0 else
                  "Likely C" if met + part > miss else "Likely D")
        return {"system": "Workday HiredScore", "result": result,
                "how": "Missing even one basic qualification usually drops the grade below B."}
    if src == "ashby":
        return {"system": "Ashby", "result": f"{met} meets · {part} uncertain · {miss} does not meet",
                "how": "Ashby checks each recruiter-written criterion. It gives no overall score."}
    if src == "greenhouse":
        total = sum(WEIGHT[r["importance"]] for r in req)
        got = sum(WEIGHT[r["importance"]] * (1 if r["verdict"] == MET else 0.5 if r["verdict"] == PARTLY else 0)
                  for r in req) / total
        result = "Strong" if got >= .8 else "Good" if got >= .6 else "Partial" if got >= .35 else "Limited"
        return {"system": "Greenhouse Talent Matching", "result": f"{result} match",
                "how": "Greenhouse sorts by qualifications the recruiter weighted. Cut-offs here are our guess."}
    return {"system": "This employer's system", "result": f"{met} met · {part} partly · {miss} missing",
            "how": "No public description of how this one ranks people, so this is just the checklist."}


# ---------------------------------------------------------------------------- saving

def _check(a: dict, conn: sqlite3.Connection) -> None:
    for key in ("daily_work", "for", "against", "preference", "requirements"):
        if not a.get(key):
            raise ValueError(f"assessment is missing {key!r}")
    if a["preference"] not in PREFERENCES:
        raise ValueError(f"preference must be one of: {', '.join(PREFERENCES)}")
    for r in a["requirements"]:
        ids = r.get("evidence") or []
        if r.get("importance", "normal") not in IMPORTANCE:
            raise ValueError(f"importance must be one of: {', '.join(IMPORTANCE)}")
        if r["verdict"] in (MET, PARTLY) and not ids:
            raise ValueError(f"needs evidence ids: {r['text']!r}")
        for i in ids:
            row = conn.execute("SELECT d.ai_allowed FROM evidence_spans e JOIN documents d "
                               "ON d.id = e.document_id WHERE e.id = ?", (i,)).fetchone()
            if row is None or not row[0]:
                raise ValueError(f"evidence {i} does not exist or is not allowed")


def save(conn: sqlite3.Connection, job_id: int, a: dict) -> str:
    """Replace a job's assessment. All or nothing. Returns the verdict."""
    _check(a, conn)
    if not conn.execute("SELECT 1 FROM job_postings WHERE id = ?", (job_id,)).fetchone():
        raise LookupError(f"no job with id {job_id}")
    conn.execute("SAVEPOINT assess")
    try:
        conn.execute("DELETE FROM requirements WHERE job_id = ?", (job_id,))
        for r in a["requirements"]:
            rid = conn.execute(
                "INSERT INTO requirements (job_id, text, kind, importance, dealbreaker) VALUES (?,?,?,?,?)",
                (job_id, r["text"], r.get("kind", "required"), r.get("importance", "normal"),
                 int(bool(r.get("dealbreaker"))))).lastrowid
            mid = conn.execute(
                "INSERT INTO requirement_matches (requirement_id, verdict, explanation, confidence) VALUES (?,?,?,?)",
                (rid, r["verdict"], r.get("why"), r.get("confidence", a.get("confidence", 0.7)))).lastrowid
            conn.executemany("INSERT INTO requirement_match_evidence VALUES (?, ?)",
                             [(mid, i) for i in dict.fromkeys(r.get("evidence") or [])])
        conn.execute(
            "INSERT OR REPLACE INTO job_assessments (job_id, daily_work, different_field, preference, "
            "preference_note, reason_for, reason_against, question, pay, benefits, assessed_by) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (job_id, a["daily_work"], int(bool(a.get("different_field"))), a["preference"],
             a.get("preference_note"), a["for"], a["against"], a.get("question"),
             a.get("pay") or "not stated", a.get("benefits") or "not stated", a.get("assessed_by")))
        conn.execute("RELEASE assess")
    except Exception:
        conn.execute("ROLLBACK TO assess")
        conn.execute("RELEASE assess")
        raise
    from .jobs import requirement_rows
    return verdict(requirement_rows(conn, job_id), bool(a.get("different_field")))[0]


def load(conn: sqlite3.Connection) -> dict[int, dict]:
    return {r["job_id"]: dict(r) for r in conn.execute("SELECT * FROM job_assessments")}
