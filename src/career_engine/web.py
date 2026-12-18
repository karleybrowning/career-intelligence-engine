"""The local web app: a small FastAPI server plus one static page (static/index.html).

It only READS your database, except for moving a job between pipeline columns and running the
job finder (read-only GETs to public job boards). There are no AI calls and no API keys, and
nothing here applies, submits or sends anything anywhere.

Start it with:  career ui        (http://127.0.0.1:8765, reachable only from this Mac)
"""

import json
import sqlite3
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel

from . import config, db, finder, firstpass, jobs, profile, queries, redact, scan

STATIC = Path(__file__).parent / "static"
ALLOWED_HOSTS = {"127.0.0.1", "localhost"}


class StageChange(BaseModel):
    stage: str
    applied_date: str | None = None


def create_app(db_path: Path | None = None, fetch=None) -> FastAPI:
    """Build the app. Tests pass a temporary db_path and a fake 'fetch' (no network)."""
    app = FastAPI(title="Career Intelligence Engine", docs_url=None, redoc_url=None, openapi_url=None)
    path = db.init_db(db_path or config.db_path())  # also applies schema upgrades

    @app.middleware("http")
    async def local_only(request: Request, call_next):
        # Refuse requests whose Host isn't this machine (blocks "DNS rebinding" tricks), and
        # require a custom header on writes so another website can't fire them from your browser.
        host = (request.headers.get("host") or "").split(":")[0]
        if host not in ALLOWED_HOSTS:
            return JSONResponse({"detail": "local access only"}, status_code=403)
        if request.method == "POST" and request.headers.get("x-career-engine") != "1":
            return JSONResponse({"detail": "missing X-Career-Engine header"}, status_code=403)
        return await call_next(request)

    @app.middleware("http")
    async def mask_private_terms(request: Request, call_next):
        # Every JSON answer passes through the private-term mask (redact.py), so internal
        # codenames, names and links never reach the page or anything copied from it.
        response = await call_next(request)
        if not request.url.path.startswith("/api/") or \
                "application/json" not in response.headers.get("content-type", ""):
            return response
        redactor = redact.load()
        body = b"".join([chunk async for chunk in response.body_iterator])
        if not redactor:
            data = json.loads(body)
        else:
            data = redactor.apply(json.loads(body))
        headers = {k: v for k, v in response.headers.items() if k.lower() != "content-length"}
        return JSONResponse(data, status_code=response.status_code, headers=headers)

    with db.connect(path) as _conn:  # keep the private flags in step with the term list
        redact.mark_private(_conn)
        firstpass.update(_conn)  # only scores postings that have no result yet

    def get_conn():
        conn = db.connect(path, check_same_thread=False)
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    @app.get("/")
    def index():
        return FileResponse(STATIC / "index.html")

    @app.get("/api/summary")
    def summary(conn: sqlite3.Connection = Depends(get_conn)):
        return {"profile": profile.summary(conn), "stages": db.PIPELINE_STAGES}

    @app.get("/api/profile")
    def get_profile(include_private: bool = False, conn: sqlite3.Connection = Depends(get_conn)):
        return {"roles": profile.roles(conn), "skills": profile.skills(conn),
                "accomplishments": profile.accomplishments(conn, include_private),
                "summary": profile.summary(conn)}

    @app.get("/api/evidence/{kind}/{item_id}")
    def evidence(kind: str, item_id: int, include_private: bool = False,
                 conn: sqlite3.Connection = Depends(get_conn)):
        try:
            return profile.evidence_for(conn, kind, item_id, include_private)
        except ValueError as err:
            raise HTTPException(400, str(err))
        except LookupError as err:
            raise HTTPException(404, str(err))

    @app.get("/api/search")
    def search(q: str = "", include_private: bool = False, limit: int = 25,
               conn: sqlite3.Connection = Depends(get_conn)):
        return {"query": q, "results": queries.search(conn, q, min(limit, 100), include_private)}

    @app.get("/api/jobs")
    def list_jobs(conn: sqlite3.Connection = Depends(get_conn)):
        store = path.parent / "scanned.db"
        rows = jobs.list_jobs(conn, scan.passed_over(store))
        return {"jobs": rows, "funnel": jobs.funnel(conn, rows, scan.counts(store)), "stages": db.PIPELINE_STAGES}

    @app.get("/api/jobs/{job_id}")
    def job(job_id: int, include_private: bool = False, conn: sqlite3.Connection = Depends(get_conn)):
        try:
            detail = jobs.job_detail(conn, job_id)
        except LookupError as err:
            raise HTTPException(404, str(err))
        ids = sorted({i for r in detail["requirements"] for i in r["evidence_ids"]})
        detail["evidence"] = {e["id"]: e for e in profile.evidence_by_ids(conn, ids, include_private)}
        return detail

    @app.post("/api/jobs/{job_id}/stage")
    def move(job_id: int, change: StageChange, conn: sqlite3.Connection = Depends(get_conn)):
        try:
            jobs.set_stage(conn, job_id, change.stage, change.applied_date)
        except ValueError as err:
            raise HTTPException(400, str(err))
        except LookupError as err:
            raise HTTPException(404, str(err))
        return {"ok": True, "id": job_id, "stage": change.stage}

    @app.get("/api/finder")
    def finder_info(conn: sqlite3.Connection = Depends(get_conn)):
        t = finder.load_targets()
        return {"targets_path": str(finder.targets_path()), "companies": t["companies"],
                "not_found": t.get("not_found", []), "title_include": t["title_include"],
                "title_exclude": t["title_exclude"], "locations": t["locations"],
                "max_age_days": t.get("max_age_days"), "last_runs": finder.last_runs(conn)}

    @app.post("/api/fetch-jobs")
    def fetch_jobs(conn: sqlite3.Connection = Depends(get_conn)):
        kwargs = {"fetch": fetch, "pause": 0} if fetch else {}
        store = scan.connect(path.parent / "scanned.db")
        try:  # save the ones that pass your filters, and keep a copy of everything else too
            s = finder.fetch_jobs(conn, log=lambda *_: None, on_all=lambda ps: scan.store(store, ps), **kwargs)
        finally:
            store.close()
        firstpass.update(conn)
        return s

    return app


def run(host: str = "127.0.0.1", port: int = 8765) -> None:
    import uvicorn
    if host not in ALLOWED_HOSTS:
        raise ValueError("the UI only binds to this machine (127.0.0.1)")
    uvicorn.run(create_app(), host=host, port=port, log_level="info")
