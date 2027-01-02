"""One small database for everything that has to be remembered between calls."""
from __future__ import annotations

import os
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

VERSION = "1.2.0"
KEEP_DAYS = 14

HOME = Path(os.environ.get("GREYSEARCH_HOME") or Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "greysearch")


def path() -> Path:
    return Path(os.environ.get("GREYSEARCH_HOME") or HOME) / "greysearch.db"


@contextmanager
def db():
    file = path()
    file.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(file, timeout=20, isolation_level=None)
    try:
        conn.execute("""CREATE TABLE IF NOT EXISTS engines (name TEXT PRIMARY KEY, next_at REAL NOT NULL DEFAULT 0,
                        rest_until REAL NOT NULL DEFAULT 0, strikes INTEGER NOT NULL DEFAULT 0,
                        good INTEGER NOT NULL DEFAULT 0, bad INTEGER NOT NULL DEFAULT 0,
                        why TEXT NOT NULL DEFAULT '', seen REAL NOT NULL DEFAULT 0)""")
        conn.execute("""CREATE TABLE IF NOT EXISTS pages (thread TEXT NOT NULL, n INTEGER NOT NULL, url TEXT NOT NULL,
                        title TEXT NOT NULL, date TEXT NOT NULL, flags TEXT NOT NULL, text TEXT NOT NULL, at REAL NOT NULL,
                        PRIMARY KEY (thread, n))""")
        conn.execute("""CREATE TABLE IF NOT EXISTS threads (thread TEXT PRIMARY KEY, question TEXT NOT NULL,
                        asks TEXT NOT NULL, at REAL NOT NULL)""")
        conn.execute("BEGIN IMMEDIATE")
        yield conn
        conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()


def forget_old() -> None:
    """Research older than two weeks goes, and the space with it."""
    with db() as conn:
        gone = conn.execute("DELETE FROM pages WHERE thread IN (SELECT thread FROM pages GROUP BY thread HAVING MAX(at) < ?)",
                            (time.time() - KEEP_DAYS * 86400,)).rowcount
        conn.execute("DELETE FROM threads WHERE thread NOT IN (SELECT thread FROM pages)")
    if gone:
        conn = sqlite3.connect(path(), timeout=20, isolation_level=None)
        try:
            conn.execute("VACUUM")
        except sqlite3.OperationalError:
            pass
        finally:
            conn.close()
