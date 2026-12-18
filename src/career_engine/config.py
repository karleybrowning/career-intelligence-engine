"""Where the data lives. Nothing else in the app hard-codes a path."""

import os
from pathlib import Path

DEFAULT_DATA_DIR = "~/CareerEngineData"


def data_dir() -> Path:
    """Folder holding the database. Override with the CAREER_ENGINE_DATA env var."""
    return Path(os.environ.get("CAREER_ENGINE_DATA", DEFAULT_DATA_DIR)).expanduser()


def db_path() -> Path:
    """The single SQLite file: <data dir>/career.db"""
    return data_dir() / "career.db"
