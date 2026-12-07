#!/usr/bin/env python3
"""pacing2.py - the humanizer: search pacing that reads like a person.

Additive module; nothing existing changes behavior until a caller opts in.

Per-engine token buckets, jittered inter-request rests, per-domain
cooldowns, and 429/403-aware exponential backoff. Records every pause so a
run report can show the pacing ledger. No network I/O here: callers wrap
their own fetch call in `human_delay(engine, domain)` before hitting it.

v2 (owner order 2026-12-06): state moved from per-process dicts (optionally
mirrored to a JSON file) into ONE shared WAL-mode SQLite store. Cross-process
reservations are atomic via BEGIN IMMEDIATE, so every lane, MCP server and
program run pointing at the same DB path share one bucket set. The old
JSON-state design also leaked stale-monotonic timestamps across process
restarts; shared state now uses wall-clock time. The class API, defaults and
the sleep-never-while-holding-a-lock rule are unchanged.
"""
from __future__ import annotations

import os
import random
import sqlite3
import threading
import time
from contextlib import contextmanager

DEFAULT_MIN_GAP = 0.8
DEFAULT_MAX_GAP = 3.5
DEFAULT_CAPACITY = 6.0          # seconds of search budget per bucket
DEFAULT_REFILL = 0.9            # tokens (seconds) per second refill rate
DEFAULT_DOMAIN_COOLDOWN = 45.0
BACKOFF_MAX = 3


def _default_db() -> str:
    env = os.environ.get("GREYSEARCH_PACE_DB", "").strip()
    if env:
        return env
    base = os.path.join(os.path.expanduser("~"), ".local", "share", "greysearch")
    try:
        os.makedirs(base, exist_ok=True)
    except Exception:
        pass
    return os.path.join(base, "pacer.db")


class Humanizer:
    """One humanizer per process; all processes on one DB path share buckets."""

    def __init__(self, state_file: str | None = None,
                 min_gap: float = DEFAULT_MIN_GAP,
                 max_gap: float = DEFAULT_MAX_GAP,
                 capacity: float = DEFAULT_CAPACITY,
                 refill: float = DEFAULT_REFILL,
                 domain_cooldown: float = DEFAULT_DOMAIN_COOLDOWN):
        self.min_gap = float(min_gap)
        self.max_gap = float(max_gap)
        self.capacity = float(capacity)
        self.refill = float(refill)
        self.domain_cooldown = float(domain_cooldown)
        self.db_path = (str(state_file).strip() if state_file and
                        str(state_file).strip() else _default_db())
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=30.0, isolation_level=None)
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA busy_timeout=15000;")
        return conn

    @contextmanager
    def _conn(self):
        """RAII variant: sqlite3 Connection's own context manager commits on
        exit but does NOT close the file descriptor — every `with connect()`
        leaked one. This always closes, rolling back any open transaction
        first (audit fix 2026-12-06: 160 fds leaked across 60 paced calls)."""
        conn = self._connect()
        try:
            yield conn
        finally:
            try:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
            except Exception:
                pass
            conn.close()

    def _init_db(self) -> None:
        with self._conn() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS rate_buckets (
                    bucket_key     TEXT PRIMARY KEY,
                    tokens         REAL NOT NULL,
                    last_ts        REAL NOT NULL,
                    cooldown_until REAL NOT NULL DEFAULT 0.0
                );
                CREATE TABLE IF NOT EXISTS backoff_counts (
                    engine TEXT PRIMARY KEY,
                    count  INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS pace_ledger (
                    ts            REAL NOT NULL,
                    engine        TEXT NOT NULL,
                    domain        TEXT NOT NULL,
                    gap           REAL NOT NULL,
                    cooldown_wait REAL NOT NULL
                );
                """
            )

    def _now(self) -> float:
        return time.time()

    def _refill_row(self, conn, engine: str):
        """Read + refill one engine bucket inside the caller's
        BEGIN IMMEDIATE transaction. Returns (tokens, ts_now, engine_cooldown)."""
        now = self._now()
        row = conn.execute(
            "SELECT tokens, last_ts, cooldown_until FROM rate_buckets "
            "WHERE bucket_key = ?", (engine,)).fetchone()
        if row is None:
            conn.execute(
                "INSERT INTO rate_buckets (bucket_key, tokens, last_ts, cooldown_until) "
                "VALUES (?, ?, ?, 0.0)", (engine, self.capacity, now))
            return self.capacity, now, 0.0
        tokens = min(self.capacity, max(0.0, float(row[0])) +
                     max(0.0, now - float(row[1])) * self.refill)
        conn.execute("UPDATE rate_buckets SET tokens = ?, last_ts = ? "
                     "WHERE bucket_key = ?", (tokens, now, engine))
        return tokens, now, float(row[2])

    def _cool(self, conn, key: str) -> float:
        row = conn.execute(
            "SELECT cooldown_until FROM rate_buckets WHERE bucket_key = ?",
            (key,)).fetchone()
        return float(row[0]) if row else 0.0

    def human_delay(self, engine: str, domain: str = "",
                    gap_scale: float = 1.0) -> float:
        """Sleep the humanized gap for this engine/domain pair and spend
        one bucket token. Returns the seconds slept (recorded)."""
        key = f"{engine}|{(domain or '').lower()}"
        wait = 0.0
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            tokens, now, cool = self._refill_row(conn, engine)
            if cool > now:
                wait = max(wait, cool - now)
            dcool = self._cool(conn, key)
            if dcool > now:
                wait = max(wait, dcool - now)
            if tokens >= 1.0:
                conn.execute("UPDATE rate_buckets SET tokens = ?, last_ts = ? "
                             "WHERE bucket_key = ?",
                             (max(0.0, tokens - 1.0), now, engine))
            else:
                wait = max(wait, (1.0 - tokens) / self.refill)
                conn.execute("UPDATE rate_buckets SET tokens = 0.0, last_ts = ? "
                             "WHERE bucket_key = ?", (now, engine))
            conn.execute("COMMIT")
        finally:
            conn.close()
        gap = random.uniform(self.min_gap, self.max_gap) * max(0.0, gap_scale)
        slept = max(0.0, wait) + gap
        time.sleep(slept)
        # Cooldown + ledger bookkeeping happens AFTER the rest, so no sleep
        # ever happens while another process waits on the BEGIN IMMEDIATE lock.
        with self._conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            self._refill_row(conn, engine)
            conn.execute("UPDATE rate_buckets SET cooldown_until = ? "
                         "WHERE bucket_key = ?",
                         (self._now() + self.domain_cooldown, key))
            conn.execute("INSERT INTO pace_ledger "
                         "(ts, engine, domain, gap, cooldown_wait) "
                         "VALUES (?, ?, ?, ?, ?)",
                         (time.time(), engine, domain, round(gap, 2),
                          round(wait, 2)))
            conn.execute("DELETE FROM pace_ledger WHERE ts NOT IN "
                         "(SELECT ts FROM pace_ledger ORDER BY ts DESC LIMIT 200)")
            conn.execute("COMMIT")
        return round(slept, 2)

    def on_rate_limit(self, engine: str, backoff_max: int = BACKOFF_MAX) -> float:
        """A 429/403 arrived: exponential backoff for this engine. Returns
        the seconds the next request must wait. The counter decays after
        two clean human_delay gaps."""
        with self._conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT count FROM backoff_counts WHERE engine = ?",
                (engine,)).fetchone()
            count = min(int(backoff_max), (int(row[0]) + 1) if row else 1)
            conn.execute(
                "INSERT INTO backoff_counts (engine, count) VALUES (?, ?) "
                "ON CONFLICT(engine) DO UPDATE SET count = excluded.count",
                (engine, count))
            wait = (2.0 ** count) * 15.0          # 30s, 60s, 120s, ...
            conn.execute(
                "INSERT INTO rate_buckets (bucket_key, tokens, last_ts, cooldown_until) "
                "VALUES (?, 0.0, ?, ?) ON CONFLICT(bucket_key) DO UPDATE SET "
                "cooldown_until = MAX(rate_buckets.cooldown_until, excluded.cooldown_until)",
                (engine + "|*", self._now(), self._now() + wait))
            conn.execute("COMMIT")
            return round(wait, 2)

    def on_success(self, engine: str) -> None:
        with self._conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT count FROM backoff_counts WHERE engine = ?",
                (engine,)).fetchone()
            if row and int(row[0]) > 0:
                conn.execute("UPDATE backoff_counts SET count = count - 1 "
                             "WHERE engine = ?", (engine,))
            conn.execute("COMMIT")

    def wait_for(self, engine: str, domain: str = "") -> float:
        """Return (not sleep) the seconds still owed for engine/domain."""
        conn = self._connect()
        try:
            now = self._now()
            cool_domain = self._cool(conn, f"{engine}|{(domain or '').lower()}")
            cool_engine = self._cool(conn, engine + "|*")
            owed = max(0.0, cool_domain - now, cool_engine - now)
            row = conn.execute(
                "SELECT tokens, last_ts FROM rate_buckets "
                "WHERE bucket_key = ?", (engine,)).fetchone()
            if row:
                tokens = min(self.capacity,
                             max(0.0, float(row[0])) +
                             max(0.0, now - float(row[1])) * self.refill)
                if tokens < 1.0:
                    owed = max(owed, (1.0 - tokens) / self.refill)
            return round(owed, 2)
        finally:
            conn.close()

    def _as_dict(self) -> dict:
        buckets, backoff, ledger = {}, {}, []
        with self._conn() as conn:
            for k, tok, last, cool in conn.execute(
                    "SELECT bucket_key, tokens, last_ts, cooldown_until "
                    "FROM rate_buckets"):
                buckets[k] = [last, tok, cool]
            for e, c in conn.execute("SELECT engine, count FROM backoff_counts"):
                backoff[e] = c
            for ts, e, d, gp, cw in conn.execute(
                    "SELECT ts, engine, domain, gap, cooldown_wait "
                    "FROM pace_ledger ORDER BY ts DESC LIMIT 200"):
                ledger.append({"engine": e, "domain": d, "t": ts,
                               "gap": gp, "cooldown_wait": cw})
        return {"buckets": buckets, "cooldown": {},
                "backoff": backoff, "ledger": ledger}

    def ledger_records(self, last: int = 40) -> list:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT ts, engine, domain, gap, cooldown_wait FROM pace_ledger "
                "ORDER BY ts DESC LIMIT ?", (int(last),)).fetchall()
        return [{"engine": e, "domain": d, "t": ts,
                 "gap": gp, "cooldown_wait": cw}
                for ts, e, d, gp, cw in reversed(rows)]


_shared: Humanizer | None = None
_shared_lock = threading.Lock()


def shared(state_file: str | None = None) -> Humanizer:
    """Process-wide humanizer so all lanes share one bucket set (and, with
    the shared SQLite path, one bucket set across every process)."""
    global _shared
    with _shared_lock:
        if _shared is None:
            _shared = Humanizer(state_file=state_file)
        return _shared


if __name__ == "__main__":
    human = shared()
    print("wait owed:", human.wait_for("searxng", "example.org"))
    print("ledger:", human.ledger_records(5))
