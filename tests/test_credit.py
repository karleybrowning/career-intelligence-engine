"""The original author's credit must ship with every copy (Apache 2.0, Section 4(d) and the NOTICE file)."""

from pathlib import Path

import pytest

from career_engine import CREDIT, cli

ROOT = Path(__file__).resolve().parents[1]


def test_notice_credits_the_author():
    notice = (ROOT / "NOTICE").read_text()
    assert "Karley Browning" in notice and "karleybrowning.io" in notice


def test_ui_shows_the_credit():
    page = (ROOT / "src" / "career_engine" / "static" / "index.html").read_text()
    assert "Built by Karley Browning" in page and "https://karleybrowning.io" in page


def test_cli_version_shows_the_credit(capsys):
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(["--version"])
    assert CREDIT in capsys.readouterr().out
