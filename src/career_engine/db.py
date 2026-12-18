"""Opening the database and creating / upgrading its tables."""

import os
import sqlite3
from importlib.resources import files
from pathlib import Path

from . import config

# Bump this when you change the schema, and add the upgrade SQL to MIGRATIONS.
SCHEMA_VERSION = 5

# The pipeline board's columns, in order. The UI and CLI both read this list.
PIPELINE_STAGES = [
    "saved", "researching", "tailoring", "ready", "applied", "interviewing", "offer", "closed",
]

# MIGRATIONS[n] upgrades a database from version n+1 to n+2.
# Version 1 is the baseline in schema.sql.
MIGRATIONS: list[str] = [
    # --- v1 -> v2: richer pipeline stages, job-finder bookkeeping, match confidence ---------
    # SQLite can't edit a CHECK constraint in place, so job_postings is rebuilt with the
    # standard "create new table, copy rows, swap" recipe. Foreign keys are switched off
    # while swapping so dropping the old table does NOT cascade-delete requirements.
    """
    PRAGMA foreign_keys = OFF;
    BEGIN;
    CREATE TABLE job_postings_v2 (
        id                 INTEGER PRIMARY KEY,
        title              TEXT NOT NULL,
        company            TEXT NOT NULL,
        location           TEXT,
        url                TEXT UNIQUE,
        source             TEXT,            -- greenhouse / lever / ashby / manual / linkedin ...
        external_id        TEXT,            -- the board's own id for the posting
        posted_date        TEXT,
        description        TEXT,
        status             TEXT NOT NULL DEFAULT 'saved'
                           CHECK (status IN ('saved', 'researching', 'tailoring', 'ready',
                                             'applied', 'interviewing', 'offer', 'closed')),
        applied_date       TEXT,            -- recorded by YOU; the app never applies anywhere
        stage_updated_at   TEXT,
        notes              TEXT,
        coverage_required  REAL CHECK (coverage_required  BETWEEN 0 AND 1),
        coverage_preferred REAL CHECK (coverage_preferred BETWEEN 0 AND 1),
        confidence         REAL CHECK (confidence BETWEEN 0 AND 1),
        found_at           TEXT NOT NULL DEFAULT (datetime('now'))
    );
    INSERT INTO job_postings_v2 (id, title, company, location, url, source, posted_date,
        description, status, coverage_required, coverage_preferred, confidence, found_at)
    SELECT id, title, company, location, url, source, posted_date, description,
        CASE status WHEN 'applying' THEN 'tailoring' WHEN 'interview' THEN 'interviewing'
                    ELSE status END,
        coverage_required, coverage_preferred, confidence, found_at
    FROM job_postings;
    DROP TABLE job_postings;
    ALTER TABLE job_postings_v2 RENAME TO job_postings;
    CREATE INDEX IF NOT EXISTS idx_jobs_status ON job_postings(status);

    -- How sure the assistant is about one requirement verdict (0..1).
    ALTER TABLE requirement_matches ADD COLUMN confidence REAL
        CHECK (confidence BETWEEN 0 AND 1);

    -- One row per company per job-finder run, so the funnel can show "scanned".
    CREATE TABLE IF NOT EXISTS fetch_runs (
        id       INTEGER PRIMARY KEY,
        run_at   TEXT NOT NULL DEFAULT (datetime('now')),
        company  TEXT NOT NULL,
        board    TEXT NOT NULL,
        scanned  INTEGER NOT NULL DEFAULT 0,
        kept     INTEGER NOT NULL DEFAULT 0,
        error    TEXT
    );
    COMMIT;
    PRAGMA foreign_keys = ON;
    """,
    # --- v2 -> v3: mark documents that hold sensitive employer information ------------------
    # sensitive = 1 means: the source holds employer-internal names or links. Its evidence can
    # still be used; the internal terms themselves are masked on output (see redact.py).
    """
    ALTER TABLE documents ADD COLUMN sensitive INTEGER NOT NULL DEFAULT 0
        CHECK (sensitive IN (0, 1));
    -- private = 1: this quote contains a term from private_terms.json, so outputs mask it.
    ALTER TABLE evidence_spans ADD COLUMN private INTEGER NOT NULL DEFAULT 0
        CHECK (private IN (0, 1));
    """,
    # --- v3 -> v4: fit verdicts judged per requirement (see fit.py) -------------------------
    """
    ALTER TABLE requirements ADD COLUMN importance TEXT NOT NULL DEFAULT 'normal'
        CHECK (importance IN ('core', 'normal', 'minor'));
    ALTER TABLE requirements ADD COLUMN dealbreaker INTEGER NOT NULL DEFAULT 0
        CHECK (dealbreaker IN (0, 1));
    CREATE TABLE job_assessments (
        job_id          INTEGER PRIMARY KEY REFERENCES job_postings(id) ON DELETE CASCADE,
        daily_work      TEXT NOT NULL,      -- what this person does all day, in one sentence
        different_field INTEGER NOT NULL DEFAULT 0 CHECK (different_field IN (0, 1)),
        preference      TEXT NOT NULL CHECK (preference IN ('high', 'medium', 'low')),
        preference_note TEXT,
        reason_for      TEXT NOT NULL,
        reason_against  TEXT NOT NULL,
        question        TEXT,               -- something only the person can answer
        pay             TEXT NOT NULL DEFAULT 'not stated',
        benefits        TEXT NOT NULL DEFAULT 'not stated',
        assessed_by     TEXT,
        assessed_at     TEXT NOT NULL DEFAULT (datetime('now'))
    );
    """,
    # --- v4 -> v5: stored results of the quick first pass (see firstpass.py) ----------------
    """
    CREATE TABLE first_pass (
        job_id  INTEGER PRIMARY KEY REFERENCES job_postings(id) ON DELETE CASCADE,
        tier    TEXT NOT NULL,
        pct     REAL,               -- NULL = too little text to estimate
        reason  TEXT,
        matched TEXT
    );
    """,
]


def connect(path: Path | None = None, check_same_thread: bool = True) -> sqlite3.Connection:
    """Open the database. Rows come back like dicts (row["title"])."""
    conn = sqlite3.connect(path or config.db_path(), check_same_thread=check_same_thread)
    conn.row_factory = sqlite3.Row
    # SQLite ignores foreign keys unless you turn them on for every connection.
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db(path: Path | None = None) -> Path:
    """Create the data folder and database if missing, then bring it up to date.
    Safe to run repeatedly."""
    path = path or config.db_path()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    # A private file: only your Mac user can read it.
    os.close(os.open(path, os.O_CREAT | os.O_RDWR, 0o600))

    conn = connect(path)
    try:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version == 0:  # brand-new database: build everything from schema.sql
            conn.executescript(files("career_engine").joinpath("schema.sql").read_text())
            version = 1
        for sql in MIGRATIONS[version - 1 :]:  # then apply any later upgrades in order
            conn.executescript(sql)
            version += 1
            conn.execute(f"PRAGMA user_version = {version}")
            conn.commit()
        problems = conn.execute("PRAGMA foreign_key_check").fetchall()
        if problems:
            raise sqlite3.IntegrityError(f"foreign key problems after upgrade: {len(problems)}")
        conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        conn.commit()
    finally:
        conn.close()
    return path
