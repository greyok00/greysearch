#!/usr/bin/env python3
"""Sequential deep-research program runner for the Mindrift judge research.

Drives ~/greysearch/greysearch_mcp.py over stdio JSON-RPC (the same engine
the MCP tool uses, same one-run-at-a-time locks). Runs the queued program
one run at a time, honoring 'busy' by waiting, and writes each run's status
plus the final digest to a status file the main session reads.

  python3 ~/greysearch/program_runner.py
"""
from __future__ import annotations

import json
import pathlib
import subprocess
import sys
import time

HOME = pathlib.Path.home()
MCP = HOME / "greysearch" / "greysearch_mcp.py"
STATUS = HOME / "greysearch" / "guides" / "2026-11-30" / "program-runner-status.json"

QUEUE = [
    {"q": "Rubric-guided and aspect-wise pairwise LMM judging protocols for image evaluation: RAVEN-Eval style rubric-guided automatic evaluation, position-swap bidirectional scoring (forward and reverse order averaging), judge calibration, position bias and verbosity bias controls, logit/token-probability confidence for judge verdicts",
     "tier": "report", "budget": 900, "max_results": 14},
    {"q": "No-reference image quality assessment (NIQE BRISQUE MUSIQ) ensembles for detecting AI image artifacts: washed-out low contrast bright lift, dim under-exposed lighting, plastic smooth over-sharpening, grain and banding; directional artifact rules that decide which of two images a human prefers, machine vision artifact detection literature",
     "tier": "report", "budget": 900, "max_results": 14},
    {"q": "Stacking and fusing heterogeneous judge scores for binary preference prediction: GBDT and logistic stacking of model margins, Chatbot Arena LMSYS winning pairwise judge recipes, reward model ensemble weighting and calibration, how much labeled data is needed, holdout and pre-registration discipline for preferring an ensemble over the best single model",
     "tier": "report", "budget": 900, "max_results": 14},
]


def call(proc, name, args, rid):
    payload = json.dumps({"id": rid, "method": "tools/call",
                          "params": {"name": name, "arguments": args}})
    proc.stdin.write(payload + "\n")
    proc.stdin.flush()


def read_reply(proc, rid, timeout=7200):
    deadline = time.time() + timeout
    while time.time() < deadline:
        line = proc.stdout.readline()
        if not line:
            time.sleep(1)
            continue
        try:
            req = json.loads(line)
        except Exception:
            continue
        if req.get("id") == rid:
            inner = req.get("result", {}).get("content", [])
            text = inner[0]["text"] if inner else "{}"
            try:
                return json.loads(text)
            except Exception:
                return {"raw": text[:2000]}
    return {"timeout": True}


def write_status(state):
    STATUS.write_text(json.dumps(state, indent=2, default=str))


def main():
    runs = []
    state = {"program": "mindrift-judge-4h", "started_iso": time.ctime(),
             "runs": runs}
    write_status(state)
    proc = subprocess.Popen(
        [sys.executable, str(MCP)],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL, text=True, bufsize=1)
    call(proc, "initialize", {}, 1)
    init = read_reply(proc, 1, 60)
    state["init"] = str(init)[:120]
    write_status(state)
    rid = 2
    for index, item in enumerate(QUEUE, 1):
        rid += 1
        args = {"query": item["q"], "background": True, "tier": item["tier"],
                "max_seconds": item["budget"], "max_results": item["max_results"]}
        call(proc, "greysearch", args, rid)
        resp = read_reply(proc, rid, 120)
        run_id = resp.get("run_id") or f"queued-{index}"
        entry = {"i": index, "run_id": run_id, "status": "fired",
                 "started_iso": time.ctime()}
        runs.append(entry)
        write_status(state)
        # poll health until this run finishes (status done/failed/absent)
        deadline = time.time() + item["budget"] + 1500
        while time.time() < deadline:
            time.sleep(30)
            rid += 1
            call(proc, "greysearch_health", {}, rid)
            health = read_reply(proc, rid, 60)
            digests = (health.get("greysearch_runs") or {}).get("runs") or []
            mine = [d for d in digests
                    if d.get("query", "")[:40] == item["q"][:40]]
            if mine:
                st = mine[0]
                entry.update({
                    "status": st.get("status"),
                    "guide_path": st.get("guide_path"),
                    "elapsed_s": st.get("elapsed_s"),
                    "pages_ok": st.get("pages_ok"),
                    "findings": st.get("findings"),
                })
                write_status(state)
                if st.get("status") in ("done", "failed"):
                    break
        write_status(state)
    state["finished_iso"] = time.ctime()
    write_status(state)


if __name__ == "__main__":
    main()
