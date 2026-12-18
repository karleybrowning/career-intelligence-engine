"""Smoke test: build a throwaway database, load the sample, search it."""

import json
import sqlite3
from pathlib import Path

import pytest

from career_engine import config, db, importer, queries

SAMPLE = Path(__file__).parent.parent / "samples" / "sample_engineer.json"


@pytest.fixture
def conn(tmp_path):
    """A fresh database in a temporary folder (never your real data)."""
    path = db.init_db(tmp_path / "career.db")
    connection = db.connect(path)
    yield connection
    connection.close()


def load_sample(conn):
    return importer.import_data(conn, json.loads(SAMPLE.read_text()))


def test_init_is_repeatable_and_sets_version(tmp_path):
    path = tmp_path / "data" / "career.db"
    db.init_db(path)
    db.init_db(path)  # second run must not fail or wipe anything
    version = db.connect(path).execute("PRAGMA user_version").fetchone()[0]
    assert version == db.SCHEMA_VERSION


def test_import_sample_counts(conn):
    counts = load_sample(conn)
    assert counts["documents"] == 3
    assert counts["evidence_spans"] == 5
    assert counts["skills"] == 4
    assert counts["requirement_matches"] == 3
    assert queries.stats(conn)["jobs_by_status"] == {"saved": 1}


def test_search_finds_evidence_and_accomplishments(conn):
    load_sample(conn)
    kinds = {hit["kind"] for hit in queries.search(conn, "heat sink")}
    assert kinds == {"evidence", "accomplishment"}


def test_private_documents_are_withheld_from_search(conn):
    load_sample(conn)
    hidden = queries.search(conn, "confidential rating")
    assert [h["text"] for h in hidden] == [queries.WITHHELD]
    shown = queries.search(conn, "confidential rating", include_private=True)
    assert "Confidential" in shown[0]["text"]


def test_database_rejects_bad_data(conn):
    load_sample(conn)
    with pytest.raises(sqlite3.IntegrityError):  # experience_type must be one of four values
        conn.execute("INSERT INTO skill_evidence (skill_id, evidence_span_id, experience_type) VALUES (1, 1, 'expert')")
    with pytest.raises(sqlite3.IntegrityError):  # foreign keys are enforced: no such document
        conn.execute("INSERT INTO evidence_spans (document_id, quote) VALUES (999, 'orphan')")


def test_bad_import_saves_nothing(conn):
    with pytest.raises(ValueError):
        importer.import_data(conn, {"documents": [{"title": "x", "doc_type": "resume", "colour": "red"}]})
    assert queries.stats(conn)["counts"]["documents"] == 0


def test_data_dir_env_var(monkeypatch, tmp_path):
    monkeypatch.setenv("CAREER_ENGINE_DATA", str(tmp_path))
    assert config.db_path() == tmp_path / "career.db"


def test_import_attaches_to_existing_rows(conn):
    """existing_id adds children to a role/project/accomplishment without duplicating it."""
    load_sample(conn)
    before = {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in ("roles", "projects", "accomplishments")}
    role_id, proj_id = conn.execute("SELECT role_id, id FROM projects LIMIT 1").fetchone()
    acc_id = conn.execute("SELECT id FROM accomplishments LIMIT 1").fetchone()[0]
    data = {
        "documents": [{"title": "Synthetic review", "doc_type": "note", "ai_allowed": 1,
                       "evidence": [{"ref": "e1", "quote": "Ran a synthetic test."}]}],
        "roles": [{"existing_id": role_id,
                   "projects": [{"existing_id": proj_id,
                                 "accomplishments": [{"statement": "Ran a synthetic test.", "evidence": ["e1"]}]}],
                   "accomplishments": [{"existing_id": acc_id, "evidence": ["e1"]}]}],
    }
    counts = importer.import_data(conn, data)
    assert counts["roles"] == 0 and counts["projects"] == 0 and counts["accomplishments"] == 1
    after = {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in before}
    assert after == {"roles": before["roles"], "projects": before["projects"], "accomplishments": before["accomplishments"] + 1}
    assert conn.execute("SELECT COUNT(*) FROM accomplishment_evidence WHERE accomplishment_id = ?", (acc_id,)).fetchone()[0] >= 1


def test_existing_id_must_exist_and_cannot_change_fields(conn):
    with pytest.raises(ValueError):
        importer.import_data(conn, {"roles": [{"existing_id": 9999}]})
    load_sample(conn)
    role_id = conn.execute("SELECT id FROM roles LIMIT 1").fetchone()[0]
    with pytest.raises(ValueError):
        importer.import_data(conn, {"roles": [{"existing_id": role_id, "title": "changed"}]})


def test_sensitive_flag_and_private_spans(conn, tmp_path):
    from career_engine import redact
    importer.import_data(conn, {"documents": [{"title": "y", "doc_type": "note", "ai_allowed": 1, "sensitive": 1,
        "evidence": [{"quote": "Validated Projectzed with Alexis on build QQ123."}, {"quote": "Ran a public benchmark."}]}]})
    r = redact.Redactor({"programs": ["Projectzed"], "people": ["Alexis"], "ids": ["QQ123"]})
    assert redact.mark_private(conn, r) == 1
    assert conn.execute("SELECT sensitive, ai_allowed FROM documents WHERE title = 'y'").fetchone()[:] == (1, 1)


def test_redactor_masks_terms_but_not_public_names():
    from career_engine import redact
    r = redact.Redactor({"programs": ["Projectzed"], "tools_and_teams": ["Widgetron"], "people": ["Al"],
                         "ids": ["QQ123"], "patterns": [{"regex": r"https?://intra\.example\S*", "label": "[internal link]"}]})
    out = r.text("Al tuned projectzed on Snapdragon X2 with Widgetron (QQ123) https://intra.example/x?y=1 algorithm")
    assert out == "[colleague] tuned [internal program] on Snapdragon X2 with [internal tool/team] ([internal ID]) [internal link] algorithm"
    assert r.apply({"a": ["Projectzed"], "n": 3}) == {"a": ["[internal program]"], "n": 3}
    assert not redact.Redactor().contains("Projectzed")
