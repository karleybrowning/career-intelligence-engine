"""Bulk-load a JSON file into the database (the AI assistant's way to save its work).

JSON shape (see samples/sample_engineer.json for a full example):

  {
    "documents":    [ {title, doc_type, ..., "evidence": [ {"ref": "e1", quote, location} ]} ],
    "roles":        [ {company, title, ..., "projects": [ {"ref": "p1", name, ...,
                          "accomplishments": [ {statement, ..., "evidence": ["e1"], "skills": ["Python"]} ]} ],
                       "accomplishments": [ ...role-level... ]} ],
    "skills":       [ {name, category, "evidence": [ {"evidence": "e1", "project": "p1",
                          experience_type, proficiency, last_used} ]} ],
    "job_postings": [ {title, company, ..., "requirements": [ {text, kind,
                          "match": {verdict, explanation, "evidence": ["e1"]}} ],
                       "resume": {file_path, "bullets": [ {text, rationale, "evidence": ["e1"]} ]}} ]
  }

A "ref" is a nickname for a row, valid only inside this file. Anywhere a ref is expected you may
instead write a plain integer: the id of a row already in the database.
Field names must match the database columns exactly. The whole file is imported in ONE
transaction: if anything is wrong, nothing is saved.
"""

import sqlite3
from collections import Counter


class Importer:
    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn
        self.refs: dict[str, int] = {}  # nickname -> database id
        self.counts: Counter = Counter()  # table -> rows added

    # --- small helpers --------------------------------------------------------------------

    def insert(self, table: str, record: dict, nested: tuple = ()) -> int:
        """INSERT one row. Keys in 'nested' (child lists) and 'ref' are not columns, so skip them."""
        valid = {row["name"] for row in self.conn.execute(f"PRAGMA table_info({table})")}
        columns = {}
        for key, value in record.items():
            if key in nested or key == "ref":
                continue
            if key not in valid:
                raise ValueError(f"{table}: unknown field '{key}' (valid: {', '.join(sorted(valid))})")
            columns[key] = value
        names = ", ".join(columns)
        marks = ", ".join("?" for _ in columns)
        cur = self.conn.execute(f"INSERT INTO {table} ({names}) VALUES ({marks})", list(columns.values()))
        self.counts[table] += 1
        if record.get("ref"):
            if record["ref"] in self.refs:
                raise ValueError(f"ref '{record['ref']}' is used twice")
            self.refs[record["ref"]] = cur.lastrowid
        return cur.lastrowid

    def resolve(self, ref) -> int:
        """Turn a nickname (or an existing integer id) into a database id."""
        if isinstance(ref, int):
            return ref
        if ref not in self.refs:
            raise ValueError(f"unknown ref '{ref}' (define it earlier in the file, or use a numeric id)")
        return self.refs[ref]

    def link(self, table: str, **ids: int) -> None:
        """Add a row to a link table (ignored if that pair already exists)."""
        self.conn.execute(
            f"INSERT OR IGNORE INTO {table} ({', '.join(ids)}) VALUES ({', '.join('?' for _ in ids)})",
            list(ids.values()),
        )

    def skill_id(self, name: str, category: str | None = None) -> int:
        """Find a skill by name or create it (names are case-insensitive)."""
        row = self.conn.execute("SELECT id, category FROM skills WHERE name = ?", (name,)).fetchone()
        if row is None:
            self.counts["skills"] += 1
            return self.conn.execute(
                "INSERT INTO skills (name, category) VALUES (?, ?)", (name, category)).lastrowid
        if category and not row["category"]:
            self.conn.execute("UPDATE skills SET category = ? WHERE id = ?", (category, row["id"]))
        return row["id"]

    # --- one method per part of the JSON ---------------------------------------------------

    def document(self, rec: dict) -> None:
        doc_id = self.insert("documents", rec, nested=("evidence",))
        for span in rec.get("evidence", []):
            self.insert("evidence_spans", {**span, "document_id": doc_id})

    def existing(self, table: str, rec: dict) -> int | None:
        """An 'existing_id' key means: attach children to that row instead of inserting a new one.
        Only child lists (and 'ref') are allowed beside it, so nothing is silently overwritten."""
        if "existing_id" not in rec:
            return None
        row_id = rec["existing_id"]
        if self.conn.execute(f"SELECT 1 FROM {table} WHERE id = ?", (row_id,)).fetchone() is None:
            raise ValueError(f"{table}: existing_id {row_id} not found")
        extra = set(rec) - {"existing_id", "ref", "projects", "accomplishments", "evidence", "skills"}
        if extra:
            raise ValueError(f"{table}: existing_id {row_id} can only add children, not fields: "
                             f"{', '.join(sorted(extra))}")
        if rec.get("ref"):
            if rec["ref"] in self.refs:
                raise ValueError(f"ref '{rec['ref']}' is used twice")
            self.refs[rec["ref"]] = row_id
        return row_id

    def accomplishment(self, rec: dict, role_id=None, project_id=None) -> None:
        acc_id = self.existing("accomplishments", rec)
        if acc_id is None:
            acc_id = self.insert("accomplishments", {**rec, "role_id": role_id, "project_id": project_id},
                                 nested=("evidence", "skills"))
        for ref in rec.get("evidence", []):
            self.link("accomplishment_evidence", accomplishment_id=acc_id, evidence_span_id=self.resolve(ref))
        for name in rec.get("skills", []):
            self.link("skill_accomplishments", skill_id=self.skill_id(name), accomplishment_id=acc_id)

    def role(self, rec: dict) -> None:
        role_id = self.existing("roles", rec)
        if role_id is None:
            role_id = self.insert("roles", rec, nested=("projects", "accomplishments"))
        for proj in rec.get("projects", []):
            project_id = self.existing("projects", proj)
            if project_id is None:
                project_id = self.insert("projects", {**proj, "role_id": role_id},
                                         nested=("accomplishments",))
            for acc in proj.get("accomplishments", []):
                self.accomplishment(acc, project_id=project_id)
        for acc in rec.get("accomplishments", []):
            self.accomplishment(acc, role_id=role_id)

    def skill(self, rec: dict) -> None:
        skill_id = self.skill_id(rec["name"], rec.get("category"))
        for item in rec.get("evidence", []):
            row = {k: v for k, v in item.items() if k not in ("evidence", "project")}
            row["skill_id"] = skill_id
            row["evidence_span_id"] = self.resolve(item["evidence"])
            if "project" in item:
                row["project_id"] = self.resolve(item["project"])
            self.insert("skill_evidence", row)

    def job(self, rec: dict) -> None:
        job_id = self.insert("job_postings", rec, nested=("requirements", "resume"))
        for req in rec.get("requirements", []):
            req_id = self.insert("requirements", {**req, "job_id": job_id}, nested=("match",))
            if "match" in req:
                match = req["match"]
                match_id = self.insert("requirement_matches", {**match, "requirement_id": req_id},
                                       nested=("evidence",))
                for ref in match.get("evidence", []):
                    self.link("requirement_match_evidence", match_id=match_id,
                              evidence_span_id=self.resolve(ref))
        if "resume" in rec:
            resume = rec["resume"]
            resume_id = self.insert("resumes", {**resume, "job_id": job_id}, nested=("bullets",))
            for bullet in resume.get("bullets", []):
                bullet_id = self.insert("resume_bullets", {**bullet, "resume_id": resume_id},
                                        nested=("evidence",))
                for ref in bullet.get("evidence", []):
                    self.link("resume_bullet_evidence", bullet_id=bullet_id,
                              evidence_span_id=self.resolve(ref))


def import_data(conn: sqlite3.Connection, data: dict) -> Counter:
    """Import everything in one transaction. Returns how many rows were added per table."""
    sections = {"documents": "document", "roles": "role", "skills": "skill", "job_postings": "job"}
    unknown = set(data) - set(sections)
    if unknown:
        raise ValueError(f"unknown top-level key(s): {', '.join(sorted(unknown))}")
    importer = Importer(conn)
    with conn:  # commits if everything works, rolls back everything if anything raises
        for key, method in sections.items():  # order matters: later parts cite earlier refs
            for record in data.get(key, []):
                getattr(importer, method)(record)
    return importer.counts
