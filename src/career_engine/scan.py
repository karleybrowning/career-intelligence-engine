"""Keep EVERY posting the job finder sees, before any title or location filter.

finder.fetch_jobs only saves postings that pass a title keyword filter, which hides good jobs with
unusual titles. This module stores all of them in a separate file, <data dir>/scanned.db, so they
can be screened by what the job actually is. Same rules as finder.py: public, read-only requests.
"""

import sqlite3
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from . import config, finder

SCHEMA = """
CREATE TABLE IF NOT EXISTS scanned (
    id INTEGER PRIMARY KEY,
    company TEXT NOT NULL, title TEXT NOT NULL, location TEXT, url TEXT UNIQUE, source TEXT,
    external_id TEXT, posted_date TEXT, description TEXT,
    last_seen TEXT NOT NULL DEFAULT (datetime('now')),
    decision TEXT,          -- read = worth a full read; passed = screened out; NULL = not screened
    reason TEXT             -- why it was passed over
);
CREATE INDEX IF NOT EXISTS idx_scanned_company ON scanned(company);
"""


def path() -> Path:
    return config.db_path().parent / "scanned.db"


def connect(p: Path | None = None) -> sqlite3.Connection:
    p = p or path()
    fresh = not p.exists()
    conn = sqlite3.connect(p)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    if fresh:
        p.chmod(0o600)
    return conn


def counts(p: Path | None = None) -> dict:
    """{total, read} for the funnel; empty when nothing has been scanned this way yet."""
    p = p or path()
    if not p.exists():
        return {}
    conn = connect(p)
    try:
        total, read = conn.execute("SELECT COUNT(*), COALESCE(SUM(decision = 'read'), 0) FROM scanned").fetchone()
        return {"total": total, "read": read}
    finally:
        conn.close()


def passed_over(p: Path | None = None) -> dict[str, str]:
    """url -> reason, for postings screened out."""
    p = p or path()
    if not p.exists():
        return {}
    conn = connect(p)
    try:
        return {r["url"]: r["reason"] or "" for r in conn.execute("SELECT url, reason FROM scanned WHERE decision = 'passed'")}
    finally:
        conn.close()


def adopt(conn: sqlite3.Connection, url: str, scanned: sqlite3.Connection) -> int:
    """The job_postings id for a url, copying it over from the scan if needed."""
    row = conn.execute("SELECT id FROM job_postings WHERE url = ?", (url,)).fetchone()
    if row:
        return row[0]
    s = scanned.execute("SELECT * FROM scanned WHERE url = ?", (url,)).fetchone()
    if s is None:
        raise LookupError(f"not in the scan: {url}")
    # Insert directly: companies reuse titles, so matching on title could attach the wrong posting.
    return conn.execute(
        "INSERT INTO job_postings (title, company, location, url, source, external_id, posted_date, description, "
        "status) VALUES (?,?,?,?,?,?,?,?, 'saved')",
        (s["title"], s["company"], s["location"], s["url"], s["source"], s["external_id"], s["posted_date"],
         s["description"])).lastrowid


def store(conn: sqlite3.Connection, postings: list[dict]) -> int:
    """Insert or refresh postings. Earlier screening decisions are kept."""
    n = 0
    for p in postings:
        if not p.get("url") or not p.get("title"):
            continue
        conn.execute(
            "INSERT INTO scanned (company, title, location, url, source, external_id, posted_date, description) "
            "VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(url) DO UPDATE SET title = excluded.title, "
            "location = excluded.location, posted_date = COALESCE(excluded.posted_date, posted_date), "
            "description = COALESCE(NULLIF(excluded.description, ''), description), last_seen = datetime('now')",
            (p["company"], p["title"], p.get("location") or "", p["url"], p["source"], p.get("external_id"),
             p.get("posted_date"), p.get("description") or ""))
        n += 1
    conn.commit()
    return n


def scan_all(conn: sqlite3.Connection, targets: dict | None = None, collect=None, workers: int = 6, log=print) -> dict:
    """Store every posting from every enabled company. 'collect' is swappable for tests."""
    targets = dict(targets or finder.load_targets())
    # An empty include list means the search sites return listings without opening each detail page.
    targets["title_include"] = []
    collect = collect or (lambda c: finder.collect(c, targets, finder.Net(gap=finder.REQUEST_GAP)))
    companies = [c for c in targets["companies"] if c.get("enabled", True)]
    total, errors = 0, {}
    with ThreadPoolExecutor(workers) as pool:
        jobs = {pool.submit(collect, c): c["company"] for c in companies}
        for f in as_completed(jobs):
            try:
                n = store(conn, f.result())
                total += n
                log(f"{jobs[f]:<32}{n:>6}")
            except Exception as err:  # one broken board shouldn't stop the others
                errors[jobs[f]] = f"{type(err).__name__}: {err}"[:200]
                log(f"{jobs[f]:<32} ERROR {errors[jobs[f]]}")
    return {"scanned": total, "errors": errors}
