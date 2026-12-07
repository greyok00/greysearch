#!/usr/bin/env python3
"""Cross-process verification for pacing2's shared SQLite pacer (owner order
2026-12-06: prove the swap works, not just compiles). Run directly:
    python3 tests/test_pacing2_sqlite.py
Prints PASS/FAIL lines and exits 0 on PASS. Uses fast bucket settings and a
throwaway DB; each probe runs in a FRESH Python process against the same DB.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FAST = "min_gap=0.0, max_gap=0.0, capacity=3.0, refill=6.0, domain_cooldown=0.0"

SPEND3 = """
import sys, json; sys.path.insert(0, '__REPO__')
import pacing2
h = pacing2.Humanizer(state_file='__DB__', __FAST__)
print(json.dumps([h.human_delay('searxng', 'example.org') for _ in range(3)]))
"""

SPEND1 = """
import sys, json, time; sys.path.insert(0, '__REPO__')
import pacing2
h = pacing2.Humanizer(state_file='__DB__', __FAST__)
t0 = time.time()
slept = h.human_delay('searxng', 'example.org')
print(json.dumps([slept, round(time.time() - t0, 3)]))
"""

RATE_LIMIT = """
import sys; sys.path.insert(0, '__REPO__')
import pacing2
h = pacing2.Humanizer(state_file='__DB__', __FAST__)
print(h.on_rate_limit('searxng'))
"""

WAIT_AND_LEDGER = """
import sys, json; sys.path.insert(0, '__REPO__')
import pacing2
h = pacing2.Humanizer(state_file='__DB__', __FAST__)
print(json.dumps([h.wait_for('searxng'), h.ledger_records(50)]))
"""


def run(snippet: str, db: str) -> str:
    code = (snippet.replace("__REPO__", REPO)
            .replace("__DB__", db)
            .replace("__FAST__", FAST))
    p = subprocess.run([sys.executable, "-c", code],
                       capture_output=True, text=True, timeout=120)
    if p.returncode != 0:
        raise AssertionError(f"probe failed: {p.stderr[-400:]}")
    return p.stdout.strip().splitlines()[-1]


def main() -> int:
    db = tempfile.NamedTemporaryFile(suffix=".pacer.db", delete=False).name
    a = json.loads(run(SPEND3, db))
    b = json.loads(run(SPEND1, db))
    rl = float(run(RATE_LIMIT, db))
    wj = json.loads(run(WAIT_AND_LEDGER, db))

    print("A (process 1) spent 3 tokens, sleeps:", a)
    print("B (process 2) next spend on the drained bucket:", b)
    print("A on_rate_limit ->", rl)
    print("B wait_for + ledger size:", wj[0], len(wj[1]))

    checks = {
        "A full-bucket spends carry zero wait": all(x <= 0.05 for x in a),
        "B waited for refill (slept >= 0.08s, wall >= slept)":
            b[0] >= 0.08 and b[1] >= b[0],
        "on_rate_limit returns 30s on first strike": rl == 30.0,
        "B sees A's engine cooldown in wait_for": float(wj[0]) >= 25.0,
        "ledger is shared across the four processes": len(wj[1]) >= 4,
    }
    failed = [k for k, v in checks.items() if not v]
    for k, v in checks.items():
        print(("PASS  " if v else "FAIL  ") + k)
    print("result: " + ("FAIL" if failed else f"PASS (db {db})"))
    if not failed:
        os.unlink(db)
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
