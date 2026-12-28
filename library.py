"""Keeps the pages of a research thread in a knowledge-ingestor library, where they stay searchable offline."""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import List

import store


def home() -> Path:
    return Path(os.environ.get("GREYSEARCH_LIBRARY") or Path.home() / "knowledge-ingestor")


def keep(thread: str, used: List[int], db: str) -> dict:
    script = home() / "keep_thread.py"
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,40}", db or ""):
        return {"ok": False, "why": "give the library a name of letters, digits, - and _ (db=)"}
    if not script.is_file():
        return {"ok": False, "why": f"no library program at {home()}; install knowledge-ingestor or point GREYSEARCH_LIBRARY at it"}
    env = {**os.environ, "GREYSEARCH_HOME": str(store.path().parent), "GREYSEARCH_PATH": str(Path(__file__).resolve().parent)}
    try:
        ran = subprocess.run([os.environ.get("GREYSEARCH_LIBRARY_PYTHON") or sys.executable, str(script)], env=env, text=True,
                             input=json.dumps({"db": db, "thread": thread, "used": used}), capture_output=True, timeout=1200)
    except subprocess.TimeoutExpired:
        return {"ok": False, "why": "the library took more than 20 minutes"}
    for line in reversed(ran.stdout.splitlines()):
        if line.startswith("{"):
            try:
                got = json.loads(line)
            except ValueError:
                continue
            return {"ok": False, "why": got["error"]} if got.get("error") else {"ok": True, **got}
    return {"ok": False, "why": (ran.stderr.strip().splitlines() or ["the library gave no receipt"])[-1][:300]}
