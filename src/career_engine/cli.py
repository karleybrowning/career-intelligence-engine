"""The `career` command. This is the assistant's (and your) door into the database.

    career init                      create the database
    career add-document ...          register a source document        -> prints its id
    career add-evidence ...          save an exact quote from it         -> prints its id
    career add-skill NAME            create a skill
    career search TEXT               keyword search over quotes and accomplishments
    career stats                     what's in the database
    career import-json FILE          bulk-load structured data (see importer.py)

  Jobs (the assistant writes its analysis with these; nothing is ever submitted anywhere):
    career add-job ...               save a posting by hand (URL + text file)  -> prints its id
    career add-requirement ...       one requirement from a posting            -> prints its id
    career add-match ...             verdict + evidence ids for a requirement  -> prints its id
    career set-stage JOB STAGE       move a job on the pipeline board (local only)
    career jobs                      list postings with their fit verdicts
    career fetch-jobs                pull public postings from Greenhouse / Lever / Ashby boards
    career ui                        open the web app at http://127.0.0.1:8765
"""

import argparse
import json
import sqlite3
import sys

from . import config, db, finder, firstpass, fit, importer, jobs, queries, redact, scan


def cmd_init(args) -> int:
    path = db.init_db()
    print(f"Database ready: {path}")
    return 0


def cmd_add_document(args) -> int:
    with db.connect() as conn:
        cur = conn.execute(
            "INSERT INTO documents (title, doc_type, source_path, date, reliability, ai_allowed, notes) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (args.title, args.type, args.path, args.date, args.reliability, 0 if args.no_ai else 1, args.notes),
        )
    print(f"document id {cur.lastrowid}")
    return 0


def cmd_add_evidence(args) -> int:
    with db.connect() as conn:
        cur = conn.execute(
            "INSERT INTO evidence_spans (document_id, quote, location) VALUES (?, ?, ?)",
            (args.document, args.quote, args.location),
        )
    print(f"evidence id {cur.lastrowid}")
    return 0


def cmd_add_skill(args) -> int:
    with db.connect() as conn:
        cur = conn.execute("INSERT INTO skills (name, category) VALUES (?, ?)", (args.name, args.category))
    print(f"skill id {cur.lastrowid}")
    return 0


def cmd_search(args) -> int:
    with db.connect() as conn:
        results = queries.search(conn, " ".join(args.text), args.limit, args.include_private)
    redactor = redact.load()
    if not results:
        print("No matches.")
    for r in results:
        print(redactor.text(f"[{r['kind']} #{r['id']}] {r['text']}\n    {r['source']}"))
    return 0


def cmd_stats(args) -> int:
    with db.connect() as conn:
        s = queries.stats(conn)
    for table, n in s["counts"].items():
        print(f"{table:<22}{n}")
    print("jobs by status:       ", s["jobs_by_status"] or "-")
    print("skills by experience: ", s["skills_by_experience_type"] or "-")
    return 0


def cmd_import_json(args) -> int:
    with open(args.file) as f:
        data = json.load(f)
    with db.connect() as conn:
        counts = importer.import_data(conn, data)
        private = redact.mark_private(conn)
    print("Imported:", ", ".join(f"{n} {table}" for table, n in counts.items()) or "nothing")
    print(f"Evidence quotes holding private terms (masked on output): {private}")
    return 0


def cmd_mark_private(args) -> int:
    with db.connect() as conn:
        private = redact.mark_private(conn)
    print(f"{private} evidence quotes contain terms from {redact.terms_path()} (masked on output)")
    return 0


def _parse_ids(text: str | None) -> list[int]:
    return [int(x) for x in (text or "").replace(" ", "").split(",") if x]


def cmd_add_job(args) -> int:
    description = None
    if args.description_file:
        with open(args.description_file) as f:
            description = f.read()
    with db.connect() as conn:
        job_id = jobs.add_job(conn, args.title, args.company, url=args.url, location=args.location,
                              source=args.source, posted_date=args.posted, description=description,
                              status=args.status, applied_date=args.applied_date, notes=args.notes)
    print(f"job id {job_id}")
    return 0


def cmd_add_requirement(args) -> int:
    with db.connect() as conn:
        req_id = jobs.add_requirement(conn, args.job, args.text, args.kind)
    print(f"requirement id {req_id}")
    return 0


def cmd_add_match(args) -> int:
    with db.connect() as conn:
        match_id = jobs.add_match(conn, args.requirement, args.verdict, _parse_ids(args.evidence),
                                  args.confidence, args.rationale)
    print(f"match id {match_id}")
    return 0


def cmd_set_stage(args) -> int:
    with db.connect() as conn:
        jobs.set_stage(conn, args.job, args.stage, args.applied_date)
    print(f"job {args.job} -> {args.stage}")
    return 0


def cmd_jobs(args) -> int:
    with db.connect() as conn:
        rows = jobs.list_jobs(conn)
    pct = lambda f: "--" if f["overall"] is None else f"{f['overall'] * 100:.0f}%" + ("" if f["judged"] else "~")
    for j in rows[: args.limit]:
        print(f"#{j['id']:<6}{j['fit']['verdict']:<11}{pct(j['fit']):<6}{j['status']:<13}{j['company']}: {j['title']}")
    print(f"{len(rows)} postings. ~ = quick estimate, not read yet. A fit verdict is not a chance of being hired.")
    return 0


def cmd_assess(args) -> int:
    with open(args.file) as f:
        data = json.load(f)
    scanned = scan.connect()
    with db.connect() as conn:  # one transaction: if any assessment is invalid, nothing is saved
        for a in data if isinstance(data, list) else [data]:
            job_id = a.get("job") or scan.adopt(conn, a["url"], scanned)
            try:
                v = fit.save(conn, job_id, a)
            except (ValueError, KeyError) as err:
                raise ValueError(f"job {job_id}: {err}")
            row = conn.execute("SELECT company, title FROM job_postings WHERE id = ?", (job_id,)).fetchone()
            print(f"#{job_id:<6}{v:<10}{row['company']}: {row['title']}")
    return 0


def cmd_fetch_jobs(args) -> int:
    targets = finder.load_targets()
    if args.company:
        wanted = {c.lower() for c in args.company}
        targets["companies"] = [c for c in targets["companies"] if c["company"].lower() in wanted]
    with db.connect() as conn:
        s = finder.fetch_jobs(conn, targets)
    print(f"Scanned {s['scanned']} postings, kept {s['kept']} matching your filters, {s['new']} new.")
    return 0


def cmd_rescore(args) -> int:
    with db.connect() as conn:
        print(f"Scored {firstpass.update(conn, everything=True)} postings.")
    return 0


def cmd_scan_all(args) -> int:
    conn = scan.connect()
    s = scan.scan_all(conn)
    unique = conn.execute("SELECT COUNT(*) FROM scanned").fetchone()[0]
    print(f"Stored {s['scanned']} postings this run; {unique} in {scan.path()}.")
    return 0


def cmd_ui(args) -> int:
    from . import web  # imported here so the core CLI works without the ui extra
    if not args.no_open:
        import threading, webbrowser
        threading.Timer(1.5, lambda: webbrowser.open(f"http://127.0.0.1:{args.port}")).start()
    web.run(port=args.port)
    return 0


def build_parser() -> argparse.ArgumentParser:
    from . import CREDIT, __version__
    parser = argparse.ArgumentParser(prog="career", description="Career Intelligence Engine database tool",
                                     epilog=CREDIT)
    parser.add_argument("--version", action="version", version=f"career {__version__} · {CREDIT}")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("init", help="create the database").set_defaults(func=cmd_init)

    p = sub.add_parser("add-document", help="register a source document")
    p.add_argument("--title", required=True)
    p.add_argument("--type", required=True, help="resume, performance_review, project_notes, ...")
    p.add_argument("--path", help="where the original file lives")
    p.add_argument("--date")
    p.add_argument("--reliability", choices=["high", "medium", "low"], default="medium")
    p.add_argument("--no-ai", action="store_true", help="mark ai_allowed=0: the assistant must not read it")
    p.add_argument("--notes")
    p.set_defaults(func=cmd_add_document)

    p = sub.add_parser("add-evidence", help="save an exact quote from a document")
    p.add_argument("--document", type=int, required=True, help="document id")
    p.add_argument("--quote", required=True)
    p.add_argument("--location", help="page / section")
    p.set_defaults(func=cmd_add_evidence)

    p = sub.add_parser("add-skill", help="create a skill")
    p.add_argument("name")
    p.add_argument("--category")
    p.set_defaults(func=cmd_add_skill)

    p = sub.add_parser("search", help="keyword search")
    p.add_argument("text", nargs="+")
    p.add_argument("--limit", type=int, default=10)
    p.add_argument("--include-private", action="store_true", help="show text from ai_allowed=0 documents")
    p.set_defaults(func=cmd_search)

    sub.add_parser("stats", help="row counts").set_defaults(func=cmd_stats)

    p = sub.add_parser("mark-private", help="re-flag quotes that contain private terms")
    p.set_defaults(func=cmd_mark_private)

    p = sub.add_parser("import-json", help="bulk-load a JSON file")
    p.add_argument("file")
    p.set_defaults(func=cmd_import_json)

    p = sub.add_parser("add-job", help="save a job posting by hand")
    p.add_argument("--title", required=True)
    p.add_argument("--company", required=True)
    p.add_argument("--url")
    p.add_argument("--location")
    p.add_argument("--source", default="manual", help="linkedin, company site, recruiter...")
    p.add_argument("--posted", help="posting date, YYYY-MM-DD")
    p.add_argument("--description-file", help="text file holding the job description")
    p.add_argument("--status", choices=db.PIPELINE_STAGES, default="saved")
    p.add_argument("--applied-date", help="YYYY-MM-DD, if you already applied yourself")
    p.add_argument("--notes")
    p.set_defaults(func=cmd_add_job)

    p = sub.add_parser("add-requirement", help="add one requirement to a job")
    p.add_argument("--job", type=int, required=True)
    p.add_argument("--text", required=True, help="the requirement as the posting words it")
    p.add_argument("--kind", choices=["required", "preferred"], default="required")
    p.set_defaults(func=cmd_add_requirement)

    p = sub.add_parser("add-match", help="judge a requirement against your evidence")
    p.add_argument("--requirement", type=int, required=True)
    p.add_argument("--verdict", required=True, choices=list(jobs.VERDICT_SCORE),
                   help="strong=met, adjacent=partial, uncommunicated=probably have it but no proof, gap")
    p.add_argument("--evidence", help="comma-separated evidence ids, e.g. 3,17")
    p.add_argument("--confidence", type=float, help="0 to 1: how sure the verdict is")
    p.add_argument("--rationale", help="one or two sentences: why this verdict")
    p.set_defaults(func=cmd_add_match)

    p = sub.add_parser("set-stage", help="move a job on the pipeline board")
    p.add_argument("job", type=int)
    p.add_argument("stage", choices=db.PIPELINE_STAGES)
    p.add_argument("--applied-date")
    p.set_defaults(func=cmd_set_stage)

    p = sub.add_parser("jobs", help="list postings with fit verdicts")
    p.add_argument("--limit", type=int, default=30)
    p.set_defaults(func=cmd_jobs)

    p = sub.add_parser("fetch-jobs", help="pull public postings from job boards (read-only)")
    p.add_argument("--company", action="append", help="only this company (repeatable)")
    p.set_defaults(func=cmd_fetch_jobs)

    p = sub.add_parser("assess", help="save judged assessments from a JSON file (format: ASSESSING.md)")
    p.add_argument("file")
    p.set_defaults(func=cmd_assess)

    sub.add_parser("rescore", help="redo the quick first pass, e.g. after adding evidence").set_defaults(func=cmd_rescore)

    sub.add_parser("scan-all", help="store EVERY public posting, before any title filter (read-only)"
                   ).set_defaults(func=cmd_scan_all)

    p = sub.add_parser("ui", help="start the web app on http://127.0.0.1:8765")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--no-open", action="store_true", help="don't open the browser")
    p.set_defaults(func=cmd_ui)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command != "init" and not config.db_path().exists():
        print(f"No database at {config.db_path()}. Run: career init", file=sys.stderr)
        return 1
    db.init_db()  # cheap; applies any pending schema upgrade before a command runs
    try:
        return args.func(args)
    except (ValueError, LookupError, sqlite3.Error, OSError, json.JSONDecodeError) as err:
        print(f"Error: {err}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
