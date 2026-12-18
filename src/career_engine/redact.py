"""Mask internal terms before anything leaves the app.

Your career documents may contain employer-internal words: program codenames, internal tool or
team names, colleague names, links and build/bug IDs. Those stay in the database (the quotes are
exact), but every API response and CLI printout that could feed a resume runs through this mask:

    "Restored throttling on Projectx with Jane"  ->  "Restored throttling on [internal program] with [colleague]"

The term list lives in <data dir>/private_terms.json, next to career.db, so it is never in git:

    {"programs": ["..."], "tools_and_teams": ["..."], "partners": ["..."], "people": ["..."],
     "ids": ["..."], "patterns": [{"regex": "https?://\\S*internal\\S*", "label": "[internal link]"}]}

Public product and chip names simply don't go in the list.
Evidence spans that contain a term are flagged evidence_spans.private = 1 (see mark_private).
"""

import json
import re
import sqlite3
from pathlib import Path

from . import config

LABELS = {
    "programs": "[internal program]",
    "tools_and_teams": "[internal tool/team]",
    "partners": "[partner]",
    "people": "[colleague]",
    "ids": "[internal ID]",
}
CASE_SENSITIVE = {"people"}  # "Al" the colleague, not "algorithm"; names are matched as written


def terms_path() -> Path:
    return config.data_dir() / "private_terms.json"


class Redactor:
    def __init__(self, terms: dict | None = None):
        self.rules: list[tuple[re.Pattern, str]] = []
        terms = terms or {}
        for pat in terms.get("patterns", []):  # links and ID shapes first, they are the longest
            self.rules.append((re.compile(pat["regex"]), pat.get("label", "[internal]")))
        for category, label in LABELS.items():
            words = sorted({w for w in terms.get(category, []) if w and w.strip()}, key=len, reverse=True)
            if words:
                alt = "|".join(re.escape(w) for w in words)
                flags = 0 if category in CASE_SENSITIVE else re.IGNORECASE
                self.rules.append((re.compile(rf"(?<![A-Za-z0-9])(?:{alt})(?![A-Za-z0-9])", flags), label))

    def __bool__(self) -> bool:
        return bool(self.rules)

    def text(self, value: str) -> str:
        for rule, label in self.rules:
            value = rule.sub(label, value)
        return value

    def contains(self, value: str | None) -> bool:
        return bool(value) and any(rule.search(value) for rule, _ in self.rules)

    def apply(self, obj):
        """Mask every string inside a JSON-like value (dict keys are left alone)."""
        if isinstance(obj, str):
            return self.text(obj)
        if isinstance(obj, list):
            return [self.apply(v) for v in obj]
        if isinstance(obj, dict):
            return {k: self.apply(v) for k, v in obj.items()}
        return obj


_cache: dict = {}


def load(path: Path | None = None) -> Redactor:
    """The current term list (re-read when the file changes). Missing file = nothing masked."""
    path = path or terms_path()
    try:
        mtime = path.stat().st_mtime
    except FileNotFoundError:
        return Redactor()
    key = (str(path), mtime)
    if key not in _cache:
        _cache.clear()
        _cache[key] = Redactor(json.loads(path.read_text()))
    return _cache[key]


def mark_private(conn: sqlite3.Connection, redactor: Redactor | None = None) -> int:
    """Set evidence_spans.private = 1 on every quote containing a private term (0 otherwise).
    Returns how many spans are private."""
    redactor = redactor if redactor is not None else load()
    rows = conn.execute("SELECT id, quote, private FROM evidence_spans").fetchall()
    with conn:
        for row in rows:
            flag = 1 if redactor.contains(row[1]) else 0
            if flag != row[2]:
                conn.execute("UPDATE evidence_spans SET private = ? WHERE id = ?", (flag, row[0]))
    return conn.execute("SELECT COUNT(*) FROM evidence_spans WHERE private = 1").fetchone()[0]
