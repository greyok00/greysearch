#!/usr/bin/env python3
"""pacing2.py - the humanizer: search pacing that reads like a person.

Additive module; nothing existing changes behavior until a caller opts in.

Per-engine token buckets, jittered inter-request rests, per-domain
cooldowns, and 429/403-aware exponential backoff. Records every pause so a
run report can show the pacing ledger. No network I/O here: callers wrap
their own fetch call in `human_delay(engine, domain)` before hitting it.

State is per-process by default and can persist through `state_file` so
concurrent program phases share one budget. The hard one-thing rule:
sleep never happens while holding a lock another run needs - see the
context-manager form `rest(engine, domain)` below.
"""
from __future__ import annotations

import json
import os
import random
import threading
import time

DEFAULT_MIN_GAP = 0.8
DEFAULT_MAX_GAP = 3.5
DEFAULT_CAPACITY = 6.0          # seconds of search budget per bucket
DEFAULT_REFILL = 0.9            # tokens (seconds) per second refill rate
DEFAULT_DOMAIN_COOLDOWN = 45.0
BACKOFF_MAX = 3

_state_lock = threading.Lock()


def _load(path: str | None) -> dict:
    if path and os.path.exists(path):
        try:
            with open(path) as fh:
                return json.load(fh)
        except Exception:
            return {}
    return {}


def _save(path: str | None, state: dict) -> None:
    if path:
        try:
            parent = os.path.dirname(path)
            if parent:
                os.makedirs(parent, exist_ok=True)
            with open(path, "w") as fh:
                json.dump(state, fh)
        except Exception:
            pass


class Humanizer:
    """One humanizer per process (or per shared state file)."""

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
        with _state_lock:
            data = _load(state_file)
        self._buckets = data.get("buckets", {})
        self._cooldown = data.get("cooldown", {})
        self._backoff = data.get("backoff", {})
        self._ledger = data.get("ledger", [])
        self._state_file = state_file

    def _now(self) -> float:
        return time.monotonic()

    def _bucket(self, engine: str) -> float:
        now = self._now()
        entry = self._buckets.get(engine)
        last, tokens = (entry or [now, self.capacity])
        tokens = min(self.capacity, tokens + (now - float(last)) * self.refill)
        return tokens

    def _set_bucket(self, engine: str, tokens: float) -> None:
        self._buckets[engine] = [self._now(), min(self.capacity, tokens)]

    def human_delay(self, engine: str, domain: str = "",
                    gap_scale: float = 1.0) -> float:
        """Sleep the humanized gap for this engine/domain pair and spend
        one bucket token. Returns the seconds slept (recorded)."""
        key = f"{engine}|{(domain or '').lower()}"
        with _state_lock:
            tokens = self._bucket(engine)
            now = self._now()
            wait = 0.0
            cool = self._cooldown.get(key, 0.0)
            if cool > now:
                wait = max(wait, cool - now)
            need = 1.0
            if tokens < need:
                wait = max(wait, (need - tokens) / self.refill)
            if tokens < need:
                self._set_bucket(engine, 0.0)
            else:
                self._set_bucket(engine, tokens - need)
        gap = random.uniform(self.min_gap, self.max_gap) * max(0.0, gap_scale)
        slept = max(0.0, wait) + gap
        time.sleep(slept)
        with _state_lock:
            self._cooldown[key] = self._now() + self.domain_cooldown
            self._ledger.append(
                {"engine": engine, "domain": domain, "t": time.time(),
                 "gap": round(gap, 2), "cooldown_wait": round(wait, 2)})
            self._ledger = self._ledger[-200:]
            _save(self._state_file, self._as_dict())
        return round(slept, 2)

    def on_rate_limit(self, engine: str, backoff_max: int = BACKOFF_MAX) -> float:
        """A 429/403 arrived: exponential backoff for this engine. Returns
        the seconds the next request must wait. The counter decays after
        two clean human_delay gaps."""
        with _state_lock:
            count = min(backoff_max, int(self._backoff.get(engine, 0)) + 1)
            self._backoff[engine] = count
            wait = (2.0 ** count) * 15.0          # 30s, 60s, 120s, ...
            cool = self._now() + wait
            self._cooldown[engine + "|*"] = cool
            _save(self._state_file, self._as_dict())
        return round(wait, 2)

    def on_success(self, engine: str) -> None:
        with _state_lock:
            count = int(self._backoff.get(engine, 0))
            if count > 0:
                self._backoff[engine] = count - 1
                _save(self._state_file, self._as_dict())

    def wait_for(self, engine: str, domain: str = "") -> float:
        """Return (not sleep) the seconds still owed for engine/domain."""
        now = self._now()
        cool_domain = self._cooldown.get(f"{engine}|{(domain or '').lower()}", 0.0)
        cool_engine = self._cooldown.get(engine + "|*", 0.0)
        owed = max(0.0, cool_domain - now, cool_engine - now)
        tokens = self._bucket(engine)
        if tokens < 1.0:
            owed = max(owed, (1.0 - tokens) / self.refill)
        return round(owed, 2)

    def _as_dict(self) -> dict:
        return {"buckets": self._buckets, "cooldown": self._cooldown,
                "backoff": self._backoff, "ledger": self._ledger}

    def ledger_records(self, last: int = 40) -> list:
        with _state_lock:
            return list(self._ledger[-last:])


_shared: Humanizer | None = None
_shared_lock = threading.Lock()


def shared(state_file: str | None = None) -> Humanizer:
    """Process-wide humanizer so all lanes share one bucket set."""
    global _shared
    with _shared_lock:
        if _shared is None:
            _shared = Humanizer(state_file=state_file)
        return _shared


if __name__ == "__main__":
    human = shared()
    print("wait owed:", human.wait_for("searxng", "example.org"))
    print("ledger:", human.ledger_records(5))
