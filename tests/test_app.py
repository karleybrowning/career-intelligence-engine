"""Tests for the jobs/profile queries, the job finder and the web API. Synthetic data only:
the fictional sample person plus made-up postings. No network calls."""

import json
import sqlite3
from importlib.resources import files
from pathlib import Path

import pytest

from career_engine import db, finder, importer, jobs, profile

SAMPLE = Path(__file__).parent.parent / "samples" / "sample_engineer.json"


@pytest.fixture
def conn(tmp_path):
    path = db.init_db(tmp_path / "career.db")
    connection = db.connect(path)
    importer.import_data(connection, json.loads(SAMPLE.read_text()))
    connection.commit()
    yield connection
    connection.close()


# ---------------------------------------------------------------- migration

def test_v1_database_upgrades_without_losing_jobs(tmp_path):
    path = tmp_path / "old.db"
    old = sqlite3.connect(path)
    old.executescript(files("career_engine").joinpath("schema.sql").read_text())
    old.execute("PRAGMA user_version = 1")
    old.execute("INSERT INTO job_postings (id, title, company, status) VALUES (1, 'T', 'C', 'applying')")
    old.execute("INSERT INTO requirements (job_id, text, kind) VALUES (1, 'CFD', 'required')")
    old.commit()
    old.close()
    db.init_db(path)
    conn = db.connect(path)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == db.SCHEMA_VERSION
    assert conn.execute("SELECT status FROM job_postings").fetchone()[0] == "tailoring"
    assert conn.execute("SELECT COUNT(*) FROM requirements").fetchone()[0] == 1  # not cascaded away
    with pytest.raises(sqlite3.IntegrityError):  # new CHECK constraint is live
        conn.execute("UPDATE job_postings SET status = 'hired'")


# ---------------------------------------------------------------- profile

def test_skills_grouped_by_strongest_experience(conn):
    groups = profile.skills(conn)
    names = {k: [s["name"] for s in v] for k, v in groups.items()}
    assert "CFD" in names["hands_on"]
    assert "Machine learning" in names["developing"]
    assert all(s["evidence_count"] >= 1 for s in groups["hands_on"])


def test_evidence_for_skill_and_private_withheld(conn):
    cfd = conn.execute("SELECT id FROM skills WHERE name = 'CFD'").fetchone()[0]
    detail = profile.evidence_for(conn, "skill", cfd)
    assert "CFD study" in detail["evidence"][0]["quote"]
    assert detail["evidence"][0]["document"]
    private_id = conn.execute("SELECT e.id FROM evidence_spans e JOIN documents d ON d.id = e.document_id "
                              "WHERE d.ai_allowed = 0").fetchone()[0]
    hidden = profile.evidence_for(conn, "evidence", private_id)
    assert hidden["evidence"][0]["quote"].startswith("[withheld")
    shown = profile.evidence_for(conn, "evidence", private_id, include_private=True)
    assert "Confidential" in shown["evidence"][0]["quote"]


def test_roles_and_accomplishments(conn):
    assert profile.roles(conn)[0]["company"]
    accs = profile.accomplishments(conn)
    assert accs and all("support_strength" in a for a in accs)


# ---------------------------------------------------------------- coverage

def test_add_match_replaces_and_requires_evidence(conn):
    jid = jobs.add_job(conn, "Validation Engineer", "Fictional Co")
    rid = jobs.add_requirement(conn, jid, "Python test automation")
    with pytest.raises(ValueError):
        jobs.add_match(conn, rid, "strong", [])
    ev = conn.execute("SELECT id FROM evidence_spans WHERE quote LIKE 'Wrote Python%'").fetchone()[0]
    jobs.add_match(conn, rid, "adjacent", [ev], 0.8, "scripts, not a framework")
    jobs.add_match(conn, rid, "strong", [ev], 0.9, "on reflection")
    rows = jobs.requirement_rows(conn, jid)
    assert len(rows) == 1 and rows[0]["verdict"] == "strong"


def test_stages_and_funnel(conn):
    jid = jobs.list_jobs(conn)[0]["id"]
    jobs.set_stage(conn, jid, "applied")
    applied = conn.execute("SELECT status, applied_date FROM job_postings WHERE id = ?", (jid,)).fetchone()
    assert applied["status"] == "applied" and applied["applied_date"]
    with pytest.raises(ValueError):
        jobs.set_stage(conn, jid, "hired")
    f = {x["stage"]: x["count"] for x in jobs.funnel(conn)}
    assert f["Shortlisted"] == 1 and f["Scanned on boards"] == 1


# ---------------------------------------------------------------- job finder (fake network)

FAKE = {
    "greenhouse": {"jobs": [
        {"id": 1, "title": "Thermal Engineer, Accelerators", "absolute_url": "https://ex.com/gh/1",
         "location": {"name": "Seattle, WA"}, "first_published": "2026-12-01T00:00:00Z",
         "content": "&lt;p&gt;Design &lt;b&gt;liquid cooling&lt;/b&gt;&lt;/p&gt;"},
        {"id": 2, "title": "Software Engineer, Hardware Tools", "absolute_url": "https://ex.com/gh/2",
         "location": {"name": "Seattle, WA"}, "first_published": "2026-12-01", "content": ""},
        {"id": 3, "title": "Mechanical Engineer", "absolute_url": "https://ex.com/gh/3",
         "location": {"name": "Austin, TX"}, "first_published": "2026-12-01", "content": ""},
    ]},
    "lever": [{"id": "a", "text": "Hardware Validation Engineer", "hostedUrl": "https://ex.com/lv/a",
               "categories": {"location": "Palo Alto, CA", "allLocations": ["Palo Alto, CA"]},
               "createdAt": 1765000000000, "descriptionPlain": "Validate boards", "lists": []}],
    "ashby": {"jobs": [{"id": "z", "title": "Reliability Engineer", "jobUrl": "https://ex.com/ab/z",
                        "location": "Remote", "isRemote": True, "publishedAt": "2026-12-10T00:00:00Z",
                        "descriptionPlain": "HALT testing", "isListed": True}]},
}


def fake_fetch(url):
    for board in FAKE:
        if board in url:
            return FAKE[board]
    raise AssertionError(url)


TARGETS = {**finder.DEFAULT_TARGETS, "companies": [
    {"company": "GH Co", "board": "greenhouse", "token": "x"},
    {"company": "LV Co", "board": "lever", "token": "y"},
    {"company": "AB Co", "board": "ashby", "token": "z"},
], "max_age_days": None}


def test_finder_filters_dedupes_and_records_runs(conn):
    s = finder.fetch_jobs(conn, TARGETS, fetch=fake_fetch, pause=0, log=lambda *_: None)
    assert (s["scanned"], s["kept"], s["new"]) == (5, 3, 3)  # software + Austin filtered out
    again = finder.fetch_jobs(conn, TARGETS, fetch=fake_fetch, pause=0, log=lambda *_: None)
    assert again["new"] == 0                                    # deduped by URL
    gh = conn.execute("SELECT description, posted_date FROM job_postings WHERE url = 'https://ex.com/gh/1'").fetchone()
    assert gh["description"] == "Design liquid cooling" and gh["posted_date"] == "2026-12-01"
    assert {r["company"] for r in finder.last_runs(conn)} == {"GH Co", "LV Co", "AB Co"}
    assert jobs.funnel(conn, scanned={"total": 5})[0]["count"] == 5


def test_finder_survives_a_broken_board(conn):
    def broken(url):
        raise OSError("boom")
    s = finder.fetch_jobs(conn, TARGETS, fetch=broken, pause=0, log=lambda *_: None)
    assert len(s["errors"]) == 3 and s["new"] == 0


def test_targets_file_created_with_defaults(tmp_path):
    t = finder.load_targets(tmp_path / "targets.json")
    assert (tmp_path / "targets.json").exists() and t["companies"]


# ---------------------------------------------------------------- web API

@pytest.fixture
def client(tmp_path, monkeypatch):
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient
    from career_engine import web
    monkeypatch.setenv("CAREER_ENGINE_DATA", str(tmp_path))
    path = db.init_db(tmp_path / "career.db")
    c = db.connect(path)
    importer.import_data(c, json.loads(SAMPLE.read_text()))
    c.commit()
    c.close()
    finder.load_targets()  # write default targets into the temp folder
    return TestClient(web.create_app(path, fetch=fake_fetch), base_url="http://127.0.0.1:8765")


H = {"X-Career-Engine": "1"}


def test_api_pages_and_profile(client):
    assert client.get("/").status_code == 200
    assert "Career" in client.get("/").text
    p = client.get("/api/profile").json()
    assert p["roles"] and p["skills"]["hands_on"] and p["accomplishments"]
    sid = p["skills"]["hands_on"][0]["id"]
    assert client.get(f"/api/evidence/skill/{sid}").json()["evidence"]
    assert client.get("/api/evidence/skill/9999").status_code == 404


def test_api_search_respects_ai_allowed(client):
    hidden = client.get("/api/search", params={"q": "confidential rating"}).json()["results"]
    assert hidden[0]["text"].startswith("[withheld")
    shown = client.get("/api/search", params={"q": "confidential rating", "include_private": "true"}).json()
    assert "Confidential" in shown["results"][0]["text"]


def test_api_jobs_detail_and_stage(client):
    data = client.get("/api/jobs").json()
    assert [f["stage"] for f in data["funnel"]][0] == "Scanned on boards"
    jid = data["jobs"][0]["id"]
    detail = client.get(f"/api/jobs/{jid}").json()
    assert detail["requirements"][0]["status"] in ("met", "partial", "unproven", "gap")
    assert detail["evidence"]  # quotes behind the matched requirements
    r = client.post(f"/api/jobs/{jid}/stage", json={"stage": "researching"}, headers=H)
    assert r.json()["stage"] == "researching"
    assert client.post(f"/api/jobs/{jid}/stage", json={"stage": "nope"}, headers=H).status_code == 400


def test_api_guards(client):
    from fastapi.testclient import TestClient
    jid = client.get("/api/jobs").json()["jobs"][0]["id"]
    # writes need the custom header
    assert client.post(f"/api/jobs/{jid}/stage", json={"stage": "saved"}).status_code == 403
    # requests addressed to another host name are refused
    evil = TestClient(client.app, base_url="http://evil.example")
    assert evil.get("/api/jobs").status_code == 403


def test_api_fetch_jobs_uses_fake_network(client):
    s = client.post("/api/fetch-jobs", headers=H).json()
    assert s["scanned"] > 0
    assert client.get("/api/finder").json()["last_runs"]


def test_api_masks_private_terms(tmp_path, monkeypatch):
    """Synthetic private terms are masked in API output; the stored quote is untouched."""
    from fastapi.testclient import TestClient
    from career_engine import web
    monkeypatch.setenv("CAREER_ENGINE_DATA", str(tmp_path))
    (tmp_path / "private_terms.json").write_text(json.dumps({"programs": ["Projectzed"], "people": ["Alexis"]}))
    path = db.init_db(tmp_path / "career.db")
    c = db.connect(path)
    importer.import_data(c, {"documents": [{"title": "Synthetic", "doc_type": "note", "ai_allowed": 1,
        "evidence": [{"quote": "Thermal validation on Projectzed with Alexis."}]}]})
    c.close()
    client = TestClient(web.create_app(db_path=path), base_url="http://127.0.0.1")
    body = client.get("/api/search", params={"q": "thermal"}).text
    assert "Projectzed" not in body and "Alexis" not in body and "[internal program]" in body
    c = db.connect(path)
    assert c.execute("SELECT private FROM evidence_spans").fetchone()[0] == 1
    assert "Projectzed" in c.execute("SELECT quote FROM evidence_spans").fetchone()[0]
