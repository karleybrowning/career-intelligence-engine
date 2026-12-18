"""Fit rules, saving assessments, and the keep-everything scan. Synthetic data, no network."""

import json
from importlib.resources import files
from pathlib import Path

import pytest

from career_engine import db, firstpass, fit, importer, jobs, scan


def req(v, importance="core", dealbreaker=False, kind="required"):
    return {"text": f"{v} ask", "kind": kind, "importance": importance, "dealbreaker": dealbreaker, "verdict": v}


def test_verdict_rules():
    S, A, G = req("strong"), req("adjacent"), req("gap")
    block = req("gap", dealbreaker=True)
    assert fit.verdict([S, S, S, A])[0] == "Strong"
    assert fit.verdict([S, A, G, A])[0] == "Stretch"
    assert fit.verdict([S, G, G, G])[0] == "Skip"
    assert fit.verdict([S, S, S, block])[0] == "Long shot"
    assert fit.verdict([S, S, S, S], different_field=True)[0] == "Skip"


def test_high_average_cannot_hide_two_dealbreakers():
    reqs = [req("strong")] * 8 + [req("gap", dealbreaker=True)] * 2
    assert fit.verdict(reqs)[0] == "Skip"


def test_unknown_dealbreaker_is_a_question_not_a_gap():
    assert fit.verdict([req("strong"), req("strong"), req("uncommunicated", dealbreaker=True)])[0] == "Stretch"


def test_preferred_gaps_do_not_lower_the_verdict():
    assert fit.verdict([req("strong"), req("strong")] + [req("gap", kind="preferred")] * 5)[0] == "Strong"


def test_screening_views():
    reqs = [req("strong"), req("gap")]
    assert fit.screening_view("workday", [req("strong")])["result"] == "Likely A or B"
    assert "does not meet" in fit.screening_view("ashby", reqs)["result"]
    assert fit.screening_view("greenhouse", reqs)["result"] == "Partial match"


@pytest.fixture
def conn(tmp_path):
    db.init_db(tmp_path / "t.db")
    c = db.connect(tmp_path / "t.db")
    sample = Path(__file__).parent.parent / "samples" / "sample_engineer.json"
    importer.import_data(c, json.loads(sample.read_text()))
    yield c
    c.close()


def assessment(ev, **over):
    return {"daily_work": "Tests things.", "for": "a", "against": "b", "preference": "high",
            "requirements": [{"text": "testing", "importance": "core", "verdict": "strong", "evidence": [ev]}], **over}


def test_save_is_all_or_nothing_and_replaces(conn):
    ev = conn.execute("SELECT e.id FROM evidence_spans e JOIN documents d ON d.id=e.document_id WHERE ai_allowed=1").fetchone()[0]
    jid = jobs.add_job(conn, "Test Engineer", "Fictional Co")
    assert fit.save(conn, jid, assessment(ev)) == "Strong"
    assert fit.save(conn, jid, assessment(ev)) == "Strong"
    assert len(jobs.requirement_rows(conn, jid)) == 1
    with pytest.raises(ValueError):
        fit.save(conn, jid, assessment(99999))
    with pytest.raises(ValueError):
        fit.save(conn, jid, assessment(ev, requirements=[{"text": "x", "verdict": "strong"}]))
    assert jobs.job_detail(conn, jid)["fit"]["verdict"] == "Strong"
    private = conn.execute("SELECT e.id FROM evidence_spans e JOIN documents d ON d.id=e.document_id WHERE ai_allowed=0").fetchone()[0]
    with pytest.raises(ValueError):
        fit.save(conn, jid, assessment(private))


def test_scan_keeps_every_title_and_adopts(conn, tmp_path):
    s = scan.connect(tmp_path / "s.db")
    post = lambda n, t: {"company": "X", "title": t, "location": "Remote", "url": f"https://x.com/{n}", "source": "ashby",
                         "external_id": str(n), "posted_date": "2026-12-01", "description": "d"}
    targets = {"companies": [{"company": "X", "board": "ashby", "token": "x"}]}
    out = scan.scan_all(s, targets, collect=lambda c: [post(1, "Oddly Named Role"), post(2, "Chef")], log=lambda *_: None)
    assert out["scanned"] == 2 and scan.counts(tmp_path / "s.db") == {"total": 2, "read": 0}
    s.execute("UPDATE scanned SET decision = 'read' WHERE url LIKE '%/1'")
    scan.store(s, [post(1, "Oddly Named Role")])
    assert scan.counts(tmp_path / "s.db")["read"] == 1  # decisions survive a re-scan
    jid = scan.adopt(conn, "https://x.com/1", s)
    assert scan.adopt(conn, "https://x.com/1", s) == jid


def test_ties_break_on_percentage_and_unread_jobs_keep_a_quick_estimate(conn):
    ev = conn.execute("SELECT e.id FROM evidence_spans e JOIN documents d ON d.id=e.document_id WHERE ai_allowed=1").fetchone()[0]
    weak, good = (jobs.add_job(conn, "Role", co, url=f"https://x.com/{co}") for co in ("AAA", "ZZZ"))
    core = {"text": "testing", "importance": "core", "verdict": "strong", "evidence": [ev]}
    fit.save(conn, weak, assessment(ev, requirements=[core, {"text": "extra", "verdict": "gap"}]))
    fit.save(conn, good, assessment(ev))
    unread = jobs.add_job(conn, "Thermal Engineer", "New Co", description="thermal design CFD python cooling airflow")
    firstpass.update(conn)
    rows = jobs.list_jobs(conn)
    order = [r["id"] for r in rows]
    assert order.index(good) < order.index(weak)
    f = next(r for r in rows if r["id"] == unread)["fit"]
    assert f["judged"] is False and f["overall"] is not None and f["verdict"] in ("Strong", "Stretch")
    assert firstpass.update(conn) == 0  # stored, not recomputed
