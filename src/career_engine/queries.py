"""Read-only questions we ask the database: keyword search and summary counts."""

import sqlite3

WITHHELD = "[withheld: from a document marked ai_allowed=0]"

# Tables shown by `career stats`, in a friendly order.
COUNTED_TABLES = [
    "documents", "evidence_spans", "roles", "projects", "accomplishments", "skills",
    "skill_evidence", "job_postings", "requirements", "requirement_matches",
    "resumes", "resume_bullets",
]


def _fts_query(text: str) -> str:
    """Make user text safe for FTS5: quote every word so symbols can't break the syntax.
    Several words means ALL must appear."""
    return " ".join('"' + word.replace('"', '""') + '"' for word in text.split())


def search(conn: sqlite3.Connection, text: str, limit: int = 10,
           include_private: bool = False) -> list[dict]:
    """Keyword-search evidence quotes and accomplishments, best match first.

    Guard rail: text that comes from an ai_allowed=0 document is replaced with a
    placeholder unless include_private=True. The AI assistant uses the default; you
    can pass --include-private yourself. (It is a safety net, not a security boundary.)
    """
    query = _fts_query(text)
    if not query:
        return []
    hits = conn.execute(
        "SELECT kind, ref_id, body FROM search_fts WHERE search_fts MATCH ? ORDER BY rank LIMIT ?",
        (query, limit),
    ).fetchall()

    results = []
    for hit in hits:
        item = {"kind": hit["kind"], "id": hit["ref_id"], "text": hit["body"]}
        if hit["kind"] == "evidence":
            row = conn.execute(
                "SELECT d.title, d.ai_allowed, e.location FROM evidence_spans e "
                "JOIN documents d ON d.id = e.document_id WHERE e.id = ?", (hit["ref_id"],)
            ).fetchone()
            item["source"] = f"{row['title']} ({row['location'] or 'no location'})"
            private = not row["ai_allowed"]
        else:  # an accomplishment is private if ANY quote backing it is private
            row = conn.execute(
                "SELECT support_strength FROM accomplishments WHERE id = ?", (hit["ref_id"],)
            ).fetchone()
            item["source"] = f"support: {row['support_strength']}"
            private = conn.execute(
                "SELECT 1 FROM accomplishment_evidence ae "
                "JOIN evidence_spans e ON e.id = ae.evidence_span_id "
                "JOIN documents d ON d.id = e.document_id "
                "WHERE ae.accomplishment_id = ? AND d.ai_allowed = 0 LIMIT 1", (hit["ref_id"],)
            ).fetchone() is not None
        if private and not include_private:
            item["text"] = WITHHELD
        results.append(item)
    return results


def stats(conn: sqlite3.Connection) -> dict:
    """Row counts per table, plus how the job board and skills break down."""
    counts = {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in COUNTED_TABLES}
    jobs = dict(conn.execute("SELECT status, COUNT(*) FROM job_postings GROUP BY status").fetchall())
    skills = dict(conn.execute(
        "SELECT experience_type, COUNT(DISTINCT skill_id) FROM skill_evidence GROUP BY experience_type"
    ).fetchall())
    return {"counts": counts, "jobs_by_status": jobs, "skills_by_experience_type": skills}
