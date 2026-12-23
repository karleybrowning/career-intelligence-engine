# Career Intelligence Engine

**Created by [Karley Browning](https://karleybrowning.io)** · Apache 2.0 licensed: free to use, change and share, as long as the credit stays.

A private, local database of everything you have done (documents, projects, skills, accomplishments), plus a job board that shows how well your **documented evidence** covers each job's requirements.

**The app contains no AI and needs no API key.** An AI assistant in a chat session does the thinking (reading documents, analyzing job descriptions, writing resume bullets, finding jobs). It saves its work into this app's database through a small command-line tool. The app stores it, searches it, and (soon) shows it on a Leadline-style funnel/board.

## How the pieces fit

```mermaid
flowchart LR
    DOCS[Your documents<br/>resumes, notes, reviews] -->|assistant reads<br/>if ai_allowed| AI[AI assistant<br/>in a chat session]
    JOBS[Job postings] --> AI
    AI -->|career import-json<br/>career add-*| DB[(career.db<br/>SQLite on your Mac)]
    AI -->|career search / stats| DB
    DB --> UI[Local web UI<br/>funnel and board, coming later]
```

Every fact in the database points back to an **evidence span**: an exact quote from one of your documents. A resume bullet with no quote behind it should not exist.

## Privacy

- The database lives in `~/CareerEngineData/career.db`, **outside this repo**, and is created readable only by your Mac user. Set `CAREER_ENGINE_DATA` to use a different folder.
- `.gitignore` blocks database files, `.env` and `data/` as a safety net. The only data in the repo is a fictional sample.
- Each document has an `ai_allowed` flag. If it is 0 (`career add-document --no-ai`), **the assistant must not read that document's content**. `career search` also withholds text from those documents unless you pass `--include-private`. That is a guard rail, not a security wall: the assistant is expected to respect the flag.
- The only network traffic is the job finder reading public job-board feeds. Your database is never sent anywhere.

## Setup

```bash
uv sync                  # install into a local .venv (add --extra ui later for the web UI)
uv run career init       # create ~/CareerEngineData/career.db
uv run career import-json samples/sample_engineer.json   # optional: try the fictional sample
uv run career search "heat sink"
uv run career stats
uv run pytest            # run the tests (they use a temporary database)
```

To experiment without touching real data: `CAREER_ENGINE_DATA=/tmp/career-play uv run career init`.

## What is in the repo

| Path | Purpose |
|---|---|
| `src/career_engine/schema.sql` | All tables, heavily commented. Start reading here. |
| `src/career_engine/db.py` | Opens the database; creates and upgrades it from schema.sql |
| `src/career_engine/importer.py` | Loads a nested JSON file in one all-or-nothing transaction |
| `src/career_engine/queries.py` | Keyword search and statistics |
| `src/career_engine/cli.py` | The `career` command |
| `src/career_engine/config.py` | Where the data folder is |
| `samples/sample_engineer.json` | A fictional person showing the JSON format |
| `src/career_engine/profile.py` | Queries for the Profile / evidence screen |
| `src/career_engine/fit.py` | Fit verdict rules, saving assessments, hiring-system estimate |
| `src/career_engine/scan.py` | Stores every posting before filtering, with screening decisions |
| `src/career_engine/jobs.py` | Job list and ranking, funnel, pipeline stages |
| `src/career_engine/finder.py` | Job finder, read-only: public ATS feeds (Greenhouse, Lever, Ashby, Gem, Rippling, SmartRecruiters, Workable, Recruitee, Jobvite, iCIMS), big-company career searches (Workday, Eightfold, Amazon, Apple, Google, Jibe), YC public job pages and HN Who's Hiring. Wide title filter first; jobs.py then tiers each posting Strong / Possible / Stretch against your evidence |
| `src/career_engine/web.py` | The local FastAPI server behind the UI |
| `src/career_engine/static/index.html` | The whole UI: one page, no build step, no external requests |
| `tests/test_db.py` | Smoke tests |
| `tests/test_app.py` | Tests for queries, finder and API (synthetic data, no network) |

## Key ideas

- **Evidence spans:** exact quotes, tied to a document. Accomplishments, skills, job matches and resume bullets all cite them.
- **experience_type:** `hands_on`, `conceptual`, `adjacent` or `developing`. Keeps resumes honest about *how* you know a skill.
- **Requirement verdicts:** `strong`, `adjacent`, `uncommunicated` (you likely have it but no document says so) or `gap`.
- **Coverage, not a callback chance:** `coverage_required` and `coverage_preferred` (0 to 1) say how much of a job's requirements your evidence supports. `confidence` says how much to trust that number.
- **Unsourced numbers stay empty:** `metric_value` is NULL unless a document states it.

## The app

```bash
uv sync --extra ui
career ui                       # http://127.0.0.1:8765, only reachable from this Mac
career fetch-jobs               # pull public postings for the companies in ~/CareerEngineData/targets.json
```

Run it in the background and stop it:

```bash
nohup .venv/bin/career ui --no-open > ~/CareerEngineData/ui.log 2>&1 &
kill $(lsof -tiTCP:8765 -sTCP:LISTEN)
```

Screens: **Jobs** (funnel + ranked cards), **Pipeline** (saved → researching → tailoring → ready to apply → applied →
interviewing → offer → closed), **Profile & evidence** (click anything to see its quotes), **Job finder**.
The app makes no AI calls, needs no API key, and never applies, submits or sends anything. The pipeline only records
what you did yourself.

### How the assistant writes analysis

```bash
career add-job --title "..." --company "..." --url URL --description-file jd.txt   # -> job id
career add-requirement --job 12 --text "5+ years thermal design" --kind required    # -> requirement id
career add-match --requirement 40 --verdict strong --evidence 3,17 --confidence 0.8 \
                 --rationale "Led the CFD study for the handheld fan curve"
career set-stage 12 researching
career jobs
```

### Match categories and percentages

`career scan-all` stores every public posting in `~/CareerEngineData/scanned.db` before any title filter. An assistant
screens them, reads the promising ones, and saves one assessment per job with `career assess FILE.json`. The rules are in
`src/career_engine/fit.py` and the method is in [ASSESSING.md](ASSESSING.md):

- **Strong:** no dealbreaker gaps, most core asks directly met
- **Stretch:** no dealbreaker gaps, at least half the core asks met or partly met
- **Long shot:** one dealbreaker missing
- **Skip:** two or more missing, or a different profession

A job nobody has read yet shows a **quick estimate** (`firstpass.py`, marked `~`): Strong or Stretch from a rough comparison of
the posting's terms with your evidence. Reading the job replaces it. After adding evidence, run `career rescore`. The "How their system might see you" panel is an unofficial
estimate based on public Workday, Ashby and Greenhouse documentation.

## Next steps

1. **Resume fit:** compare one chosen resume against a job's requirements, separately from the full evidence.
2. **Resume generation:** tailored bullets, each citing its evidence.
3. **More boards:** Workday-style career sites need a different approach and aren't covered yet.

## License and credit

Copyright 2026 Karley Browning. Licensed under the [Apache License 2.0](LICENSE).

You are welcome to use, modify and redistribute this project, commercially or not. If you share a copy or a modified version, keep the [NOTICE](NOTICE) file and the copyright line, which credit the original author. If it helps you, I'd love to hear about it: [karleybrowning.io](https://karleybrowning.io).

Built by Karley Browning · [karleybrowning.io](https://karleybrowning.io)
