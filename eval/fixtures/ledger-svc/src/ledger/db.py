import sqlite3
from pathlib import Path


def connect(path: Path | str = "data/dev.db") -> sqlite3.Connection:
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    return db
