"""Relevance tiers (Strong / Possible / Stretch) on synthetic scores and postings."""

import json
from pathlib import Path

import pytest

from career_engine import db, firstpass, importer, jobs

SAMPLE = Path(__file__).parent.parent / "samples" / "sample_engineer.json"


def prov(cov, hits=()):
    return {"mode": "provisional", "coverage": cov,
            "items": [{"text": h, "status": "met"} for h in hits] + [{"text": "python", "status": "gap"}]}


H3 = ("thermal", "cooling", "validation")  # all in DOMAIN_TERMS
H4 = H3 + ("power",)


@pytest.mark.parametrize("title,score,tier", [
    ("Thermal Engineer", prov(0.6, H3), "Strong"),
    ("Thermal Engineer", prov(0.6, ("thermal",)), "Possible"),          # too few domain terms
    ("Thermal Engineer", prov(None), "Possible"),                       # too little text
    ("Principal Thermal Engineer", prov(0.6, H4), "Possible"),         # senior leadership capped
    ("Test Engineer", prov(0.6, H4), "Possible"),                       # adjacent title
    ("ERP Test Automation Engineer", prov(0.9, H4 + ("python",)), "Possible"),  # off-domain, big overlap
    ("ERP Test Automation Engineer", prov(0.9, H4), "Stretch"),
    ("ERP Test Automation Engineer", prov(0.9, ("python",)), "Stretch"),
    ("Optical Lab Lead", prov(0.3), "Stretch"),
    ("Manufacturing Quality Engineer", prov(0.5, ("manufacturing",)), "Stretch"),  # adjacent, 1 hit
    ("Manufacturing Quality Engineer", prov(0.5, ("manufacturing", "python")), "Stretch"),
    ("Manufacturing Quality Engineer", prov(0.5, ("manufacturing", "python", "reliability")), "Possible"),
    ("Thermal Engineer", prov(0.3), "Stretch"),                            # core title, no evidence overlap
    ("Anything", {"mode": "assessed", "coverage": 0.7}, "Strong"),
    ("Anything", {"mode": "assessed", "coverage": 0.45}, "Possible"),
    ("Thermal Engineer", {"mode": "assessed", "coverage": 0.2}, "Stretch"),
])
def test_tier_rules(title, score, tier):
    assert firstpass.relevance_tier(title, score)[0] == tier


def test_list_jobs_has_tiers_and_funnel_counts(tmp_path):
    conn = db.connect(db.init_db(tmp_path / "c.db"))
    importer.import_data(conn, json.loads(SAMPLE.read_text()))
    jobs.add_job(conn, "Data Center Operations Engineer", "Synthetic Co", url="https://ex.com/1",
                 description="Rack moves and tickets")
    firstpass.update(conn)
    rows = jobs.list_jobs(conn)
    order = [jobs.ORDER.index(r["fit"]["verdict"]) for r in rows]
    assert order == sorted(order) and all(r["fit"]["reason"] for r in rows)
    f = {x["stage"]: x["count"] for x in jobs.funnel(conn, rows)}
    assert f["Strong"] <= f["Strong + Stretch"] <= f["Kept by filters"] == len(rows)
    conn.close()
