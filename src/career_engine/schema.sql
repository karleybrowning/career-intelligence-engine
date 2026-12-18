-- Career Intelligence Engine: database schema (version 1)
--
-- Big idea: every claim is traceable to EVIDENCE.
--   documents  ->  evidence_spans (exact quotes)  ->  accomplishments / skills / resume bullets
-- If a resume bullet can't point back to a quote in a real document, it shouldn't exist.
--
-- Dates are TEXT in ISO form: '2021', '2021-06' or '2021-06-15'. The sibling
-- date_precision column says which one you meant (year | month | day), so we never
-- invent a month or day we don't actually know.
-- This file is idempotent (IF NOT EXISTS) and is applied by db.py.

-------------------------------------------------------------------------------
-- 1. SOURCES: where information comes from
-------------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS documents (
    id          INTEGER PRIMARY KEY,
    title       TEXT NOT NULL,
    doc_type    TEXT NOT NULL,          -- e.g. resume, performance_review, project_notes, job_description
    source_path TEXT,                   -- where the original file lives on disk (a pointer, not a copy)
    date        TEXT,                   -- when the document was written
    reliability TEXT NOT NULL DEFAULT 'medium'
                CHECK (reliability IN ('high', 'medium', 'low')),  -- how much to trust it
    ai_allowed  INTEGER NOT NULL DEFAULT 1 CHECK (ai_allowed IN (0, 1)),
                                        -- 0 = the AI assistant must NOT read this document's content
    notes       TEXT,
    added_at    TEXT NOT NULL DEFAULT (datetime('now'))   -- UTC
);

-- An evidence span is an exact quote from a document. Everything else cites these.
CREATE TABLE IF NOT EXISTS evidence_spans (
    id          INTEGER PRIMARY KEY,
    document_id INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    quote       TEXT NOT NULL,          -- verbatim text from the document
    location    TEXT                    -- page / section / line, so you can find it again
);
CREATE INDEX IF NOT EXISTS idx_evidence_document ON evidence_spans(document_id);

-------------------------------------------------------------------------------
-- 2. EXPERIENCE: what you did
-------------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS roles (
    id             INTEGER PRIMARY KEY,
    company        TEXT NOT NULL,
    title          TEXT NOT NULL,
    start_date     TEXT,
    end_date       TEXT,                -- NULL = current role
    date_precision TEXT CHECK (date_precision IN ('year', 'month', 'day')),
    notes          TEXT
);

CREATE TABLE IF NOT EXISTS projects (
    id             INTEGER PRIMARY KEY,
    role_id        INTEGER NOT NULL REFERENCES roles(id) ON DELETE CASCADE,
    name           TEXT NOT NULL,
    summary        TEXT,
    start_date     TEXT,
    end_date       TEXT,
    date_precision TEXT CHECK (date_precision IN ('year', 'month', 'day'))
);

-- An accomplishment belongs to a project, a role, or both.
CREATE TABLE IF NOT EXISTS accomplishments (
    id               INTEGER PRIMARY KEY,
    project_id       INTEGER REFERENCES projects(id) ON DELETE CASCADE,
    role_id          INTEGER REFERENCES roles(id) ON DELETE CASCADE,
    statement        TEXT NOT NULL,     -- one factual sentence about what happened
    metric_value     TEXT,              -- e.g. '12%'. Leave NULL unless a document states the number!
    impact_type      TEXT,              -- free text: cost, performance, reliability, schedule, quality...
    support_strength TEXT NOT NULL DEFAULT 'moderate'
                     CHECK (support_strength IN ('strong', 'moderate', 'weak')),
                                        -- how well the linked evidence backs the statement
    CHECK (project_id IS NOT NULL OR role_id IS NOT NULL)
);

-- Which quotes support which accomplishment (many-to-many).
CREATE TABLE IF NOT EXISTS accomplishment_evidence (
    accomplishment_id INTEGER NOT NULL REFERENCES accomplishments(id) ON DELETE CASCADE,
    evidence_span_id  INTEGER NOT NULL REFERENCES evidence_spans(id) ON DELETE CASCADE,
    PRIMARY KEY (accomplishment_id, evidence_span_id)
);

-------------------------------------------------------------------------------
-- 3. SKILLS: what you can do, and HOW you know it
-------------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS skills (
    id       INTEGER PRIMARY KEY,
    name     TEXT NOT NULL UNIQUE COLLATE NOCASE,   -- 'Python' and 'python' are the same skill
    category TEXT                                   -- e.g. thermal, software, validation, tooling
);

-- One row = "skill X is shown by quote Y". A skill can have many of these.
CREATE TABLE IF NOT EXISTS skill_evidence (
    id               INTEGER PRIMARY KEY,
    skill_id         INTEGER NOT NULL REFERENCES skills(id) ON DELETE CASCADE,
    evidence_span_id INTEGER NOT NULL REFERENCES evidence_spans(id) ON DELETE CASCADE,
    project_id       INTEGER REFERENCES projects(id) ON DELETE SET NULL,
    -- How you used the skill. This is what keeps a resume honest:
    --   hands_on   = you did the work yourself
    --   conceptual = you understand it but haven't applied it
    --   adjacent   = you did something close to it
    --   developing = actively learning it now
    experience_type  TEXT NOT NULL
                     CHECK (experience_type IN ('hands_on', 'conceptual', 'adjacent', 'developing')),
    proficiency      INTEGER CHECK (proficiency BETWEEN 1 AND 5),
    last_used        TEXT
);
CREATE INDEX IF NOT EXISTS idx_skill_evidence_skill ON skill_evidence(skill_id);

CREATE TABLE IF NOT EXISTS skill_accomplishments (
    skill_id          INTEGER NOT NULL REFERENCES skills(id) ON DELETE CASCADE,
    accomplishment_id INTEGER NOT NULL REFERENCES accomplishments(id) ON DELETE CASCADE,
    PRIMARY KEY (skill_id, accomplishment_id)
);

-------------------------------------------------------------------------------
-- 4. JOBS: what employers want, and how well the evidence covers it
-------------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS job_postings (
    id                 INTEGER PRIMARY KEY,
    title              TEXT NOT NULL,
    company            TEXT NOT NULL,
    location           TEXT,
    url                TEXT UNIQUE,     -- UNIQUE so the same posting isn't saved twice
    source             TEXT,            -- linkedin, company site, recruiter email...
    posted_date        TEXT,
    description        TEXT,            -- full job description text
    status             TEXT NOT NULL DEFAULT 'saved'
                       CHECK (status IN ('saved', 'applying', 'applied', 'interview', 'offer', 'closed')),
                                        -- the columns of the Leadline-style board
    -- Coverage = share of this job's requirements that your evidence supports (0.0 to 1.0).
    -- It is NOT a chance of getting the job. Suggested formula (the assistant computes it):
    --   strong = 1, adjacent = 0.5, uncommunicated/gap = 0, averaged over the requirements.
    coverage_required  REAL CHECK (coverage_required  BETWEEN 0 AND 1),
    coverage_preferred REAL CHECK (coverage_preferred BETWEEN 0 AND 1),
    -- Confidence = how sure we are about those coverage numbers (0.0 to 1.0): low when the
    -- description was short or most matches rest on weak evidence.
    confidence         REAL CHECK (confidence BETWEEN 0 AND 1),
    found_at           TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_jobs_status ON job_postings(status);

CREATE TABLE IF NOT EXISTS requirements (
    id     INTEGER PRIMARY KEY,
    job_id INTEGER NOT NULL REFERENCES job_postings(id) ON DELETE CASCADE,
    text   TEXT NOT NULL,               -- one requirement, as written in the posting
    kind   TEXT NOT NULL CHECK (kind IN ('required', 'preferred'))
);
CREATE INDEX IF NOT EXISTS idx_requirements_job ON requirements(job_id);

-- The verdict for one requirement:
--   strong         = clear evidence you've done this
--   adjacent       = evidence of something close
--   uncommunicated = you probably have it, but no document says so yet (fix: add evidence)
--   gap            = no sign of it
CREATE TABLE IF NOT EXISTS requirement_matches (
    id             INTEGER PRIMARY KEY,
    requirement_id INTEGER NOT NULL UNIQUE REFERENCES requirements(id) ON DELETE CASCADE,
    verdict        TEXT NOT NULL CHECK (verdict IN ('strong', 'adjacent', 'uncommunicated', 'gap')),
    explanation    TEXT
);

CREATE TABLE IF NOT EXISTS requirement_match_evidence (
    match_id         INTEGER NOT NULL REFERENCES requirement_matches(id) ON DELETE CASCADE,
    evidence_span_id INTEGER NOT NULL REFERENCES evidence_spans(id) ON DELETE CASCADE,
    PRIMARY KEY (match_id, evidence_span_id)
);

-------------------------------------------------------------------------------
-- 5. RESUMES: tailored output, every bullet cited
-------------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS resumes (
    id         INTEGER PRIMARY KEY,
    job_id     INTEGER REFERENCES job_postings(id) ON DELETE SET NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    file_path  TEXT                     -- where the generated file was saved
);

CREATE TABLE IF NOT EXISTS resume_bullets (
    id        INTEGER PRIMARY KEY,
    resume_id INTEGER NOT NULL REFERENCES resumes(id) ON DELETE CASCADE,
    text      TEXT NOT NULL,
    rationale TEXT                      -- why this bullet was chosen for this job
);

CREATE TABLE IF NOT EXISTS resume_bullet_evidence (
    bullet_id        INTEGER NOT NULL REFERENCES resume_bullets(id) ON DELETE CASCADE,
    evidence_span_id INTEGER NOT NULL REFERENCES evidence_spans(id) ON DELETE CASCADE,
    PRIMARY KEY (bullet_id, evidence_span_id)
);

-------------------------------------------------------------------------------
-- 6. KEYWORD SEARCH (SQLite FTS5)
-------------------------------------------------------------------------------
-- One search index over evidence quotes AND accomplishment statements.
-- kind says which table a hit came from; ref_id is that row's id.
-- Triggers keep the index in sync automatically, so nobody has to remember to.

CREATE VIRTUAL TABLE IF NOT EXISTS search_fts USING fts5(
    kind UNINDEXED, ref_id UNINDEXED, body
);

CREATE TRIGGER IF NOT EXISTS evidence_ai AFTER INSERT ON evidence_spans BEGIN
    INSERT INTO search_fts (kind, ref_id, body) VALUES ('evidence', new.id, new.quote);
END;
CREATE TRIGGER IF NOT EXISTS evidence_ad AFTER DELETE ON evidence_spans BEGIN
    DELETE FROM search_fts WHERE kind = 'evidence' AND ref_id = old.id;
END;
CREATE TRIGGER IF NOT EXISTS evidence_au AFTER UPDATE OF quote ON evidence_spans BEGIN
    UPDATE search_fts SET body = new.quote WHERE kind = 'evidence' AND ref_id = old.id;
END;

CREATE TRIGGER IF NOT EXISTS accomplishment_ai AFTER INSERT ON accomplishments BEGIN
    INSERT INTO search_fts (kind, ref_id, body) VALUES ('accomplishment', new.id, new.statement);
END;
CREATE TRIGGER IF NOT EXISTS accomplishment_ad AFTER DELETE ON accomplishments BEGIN
    DELETE FROM search_fts WHERE kind = 'accomplishment' AND ref_id = old.id;
END;
CREATE TRIGGER IF NOT EXISTS accomplishment_au AFTER UPDATE OF statement ON accomplishments BEGIN
    UPDATE search_fts SET body = new.statement WHERE kind = 'accomplishment' AND ref_id = old.id;
END;
