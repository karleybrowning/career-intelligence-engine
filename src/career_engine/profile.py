"""Read-only questions for the Profile / evidence explorer screen.

Everything here only READS the database. Text from a document marked ai_allowed=0 is
replaced with a placeholder unless include_private=True (the UI has a toggle for you).
"""

import sqlite3

from .queries import WITHHELD

# Strongest first: when one skill has several kinds of evidence, the skill is grouped
# under the strongest kind it has.
EXPERIENCE_ORDER = ["hands_on", "adjacent", "conceptual", "developing"]


def roles(conn: sqlite3.Connection) -> list[dict]:
    """Your roles, newest first, with their projects."""
    out = []
    for r in conn.execute(
        "SELECT * FROM roles ORDER BY COALESCE(end_date, '9999') DESC, start_date DESC"
    ):
        role = dict(r)
        role["projects"] = [dict(p) for p in conn.execute(
            "SELECT p.id, p.name, p.summary, p.start_date, p.end_date, "
            "(SELECT COUNT(*) FROM accomplishments a WHERE a.project_id = p.id) AS accomplishments "
            "FROM projects p WHERE p.role_id = ? ORDER BY p.start_date DESC, p.id", (r["id"],))]
        role["accomplishments"] = conn.execute(
            "SELECT COUNT(*) FROM accomplishments a LEFT JOIN projects p ON p.id = a.project_id "
            "WHERE a.role_id = ? OR p.role_id = ?", (r["id"], r["id"])).fetchone()[0]
        out.append(role)
    return out


def skills(conn: sqlite3.Connection) -> dict:
    """Skills grouped by their strongest experience_type, each with evidence counts."""
    groups: dict[str, list] = {t: [] for t in EXPERIENCE_ORDER}
    groups["no_evidence"] = []
    for s in conn.execute("SELECT id, name, category FROM skills ORDER BY name COLLATE NOCASE"):
        counts = dict(conn.execute(
            "SELECT experience_type, COUNT(*) FROM skill_evidence WHERE skill_id = ? "
            "GROUP BY experience_type", (s["id"],)).fetchall())
        best = next((t for t in EXPERIENCE_ORDER if counts.get(t)), "no_evidence")
        groups[best].append({**dict(s), "experience_type": best,
                             "evidence_count": sum(counts.values()), "by_type": counts})
    for items in groups.values():
        items.sort(key=lambda x: (-x["evidence_count"], x["name"].lower()))
    return groups


def _accomplishment_private(conn, acc_id: int) -> bool:
    return conn.execute(
        "SELECT 1 FROM accomplishment_evidence ae JOIN evidence_spans e ON e.id = ae.evidence_span_id "
        "JOIN documents d ON d.id = e.document_id WHERE ae.accomplishment_id = ? AND d.ai_allowed = 0 "
        "LIMIT 1", (acc_id,)).fetchone() is not None


def accomplishments(conn: sqlite3.Connection, include_private: bool = False) -> list[dict]:
    """Accomplishments with their support level, role/project and evidence count."""
    out = []
    rows = conn.execute(
        "SELECT a.*, p.name AS project, COALESCE(r1.company, r2.company) AS company, "
        "COALESCE(r1.title, r2.title) AS role_title, "
        "(SELECT COUNT(*) FROM accomplishment_evidence ae WHERE ae.accomplishment_id = a.id) AS evidence_count "
        "FROM accomplishments a LEFT JOIN projects p ON p.id = a.project_id "
        "LEFT JOIN roles r1 ON r1.id = a.role_id LEFT JOIN roles r2 ON r2.id = p.role_id "
        "ORDER BY CASE a.support_strength WHEN 'strong' THEN 0 WHEN 'moderate' THEN 1 ELSE 2 END, a.id")
    for a in rows:
        item = dict(a)
        item["private"] = _accomplishment_private(conn, a["id"])
        if item["private"] and not include_private:
            item["statement"] = WITHHELD
            item["metric_value"] = None
        out.append(item)
    return out


def _evidence_rows(conn, sql: str, params: tuple, include_private: bool) -> list[dict]:
    out = []
    for e in conn.execute(sql, params):
        item = dict(e)
        item["private"] = not item.pop("ai_allowed")
        if item["private"] and not include_private:
            item["quote"] = WITHHELD
        out.append(item)
    return out


EVIDENCE_COLUMNS = ("e.id, e.quote, e.location, d.id AS document_id, d.title AS document, "
                    "d.doc_type, d.date AS document_date, d.reliability, d.source_path, d.ai_allowed")


def evidence_for(conn: sqlite3.Connection, kind: str, item_id: int,
                 include_private: bool = False) -> dict:
    """The exact quotes behind one skill, accomplishment, project or role."""
    if kind == "skill":
        head = conn.execute("SELECT name AS title, category AS subtitle FROM skills WHERE id = ?",
                            (item_id,)).fetchone()
        quotes = _evidence_rows(conn,
            f"SELECT {EVIDENCE_COLUMNS}, se.experience_type, se.proficiency, se.last_used "
            "FROM skill_evidence se JOIN evidence_spans e ON e.id = se.evidence_span_id "
            "JOIN documents d ON d.id = e.document_id WHERE se.skill_id = ? ORDER BY "
            "CASE se.experience_type WHEN 'hands_on' THEN 0 WHEN 'adjacent' THEN 1 "
            "WHEN 'conceptual' THEN 2 ELSE 3 END, e.id", (item_id,), include_private)
    elif kind == "accomplishment":
        row = conn.execute("SELECT statement, support_strength FROM accomplishments WHERE id = ?",
                           (item_id,)).fetchone()
        head = None
        if row:
            private = _accomplishment_private(conn, item_id)
            head = {"title": WITHHELD if private and not include_private else row["statement"],
                    "subtitle": f"support: {row['support_strength']}"}
        quotes = _evidence_rows(conn,
            f"SELECT {EVIDENCE_COLUMNS} FROM accomplishment_evidence ae "
            "JOIN evidence_spans e ON e.id = ae.evidence_span_id "
            "JOIN documents d ON d.id = e.document_id WHERE ae.accomplishment_id = ? ORDER BY e.id",
            (item_id,), include_private)
    elif kind in ("project", "role"):
        if kind == "project":
            head = conn.execute("SELECT name AS title, summary AS subtitle FROM projects WHERE id = ?",
                                (item_id,)).fetchone()
            where, params = "a.project_id = ?", (item_id,)
        else:
            head = conn.execute("SELECT title, company AS subtitle FROM roles WHERE id = ?",
                                (item_id,)).fetchone()
            where = "a.role_id = ? OR a.project_id IN (SELECT id FROM projects WHERE role_id = ?)"
            params = (item_id, item_id)
        quotes = _evidence_rows(conn,
            f"SELECT DISTINCT {EVIDENCE_COLUMNS} FROM accomplishments a "
            "JOIN accomplishment_evidence ae ON ae.accomplishment_id = a.id "
            "JOIN evidence_spans e ON e.id = ae.evidence_span_id "
            f"JOIN documents d ON d.id = e.document_id WHERE {where} ORDER BY e.id",
            params, include_private)
    elif kind == "evidence":
        head = {"title": f"Evidence #{item_id}", "subtitle": None}
        quotes = _evidence_rows(conn, f"SELECT {EVIDENCE_COLUMNS} FROM evidence_spans e "
                                "JOIN documents d ON d.id = e.document_id WHERE e.id = ?",
                                (item_id,), include_private)
    else:
        raise ValueError(f"unknown kind '{kind}'")
    if head is None:
        raise LookupError(f"no {kind} with id {item_id}")
    return {"kind": kind, "id": item_id, **dict(head), "evidence": quotes}


def evidence_by_ids(conn: sqlite3.Connection, ids: list[int], include_private: bool = False) -> list[dict]:
    if not ids:
        return []
    marks = ",".join("?" for _ in ids)
    return _evidence_rows(conn, f"SELECT {EVIDENCE_COLUMNS} FROM evidence_spans e "
                          f"JOIN documents d ON d.id = e.document_id WHERE e.id IN ({marks}) ORDER BY e.id",
                          tuple(ids), include_private)


def summary(conn: sqlite3.Connection) -> dict:
    one = lambda sql: conn.execute(sql).fetchone()[0]
    return {
        "roles": one("SELECT COUNT(*) FROM roles"),
        "projects": one("SELECT COUNT(*) FROM projects"),
        "accomplishments": one("SELECT COUNT(*) FROM accomplishments"),
        "skills": one("SELECT COUNT(*) FROM skills"),
        "evidence": one("SELECT COUNT(*) FROM evidence_spans"),
        "documents": one("SELECT COUNT(*) FROM documents"),
        "private_documents": one("SELECT COUNT(*) FROM documents WHERE ai_allowed = 0"),
    }
