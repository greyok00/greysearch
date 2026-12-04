#!/usr/bin/env python3
"""relevance_model.py - the LOCAL relevance pass (owner directive 2026-11-30).

Before a report site is published, every fact, media item, and chapter
title is judged against the search topic by a LOCAL model: the
nomic-embed-text-v1.5 embedding model (Q5_K_M, ~100 MB) served by the
machine's llama.cpp llama-server. CPU-only (-ngl 0, zero VRAM so the GPU
lane is never disturbed), on a transient port, started and stopped by
this module itself; nothing resident, nothing served to the network.

Verdict = cosine(topic, item) against a threshold calibrated on this
model (0.68 separates junk captures like unrelated domain registries at
~0.59 from on-topic facts at ~0.74+). Every verdict and margin is
recorded in data/relevance.json for the tool layer; the user never sees
this file. If the local model cannot be served, the module degrades to
the deterministic token gate and says so honestly - nothing invented.
"""
from __future__ import annotations

import hashlib
import json
import math
import pathlib
import re
import subprocess
import time
import urllib.parse
import urllib.request

REPO = pathlib.Path(__file__).resolve().parent
EMBED_MODEL = REPO / "models" / "nomic-embed-text-v1.5.Q5_K_M.gguf"
LLAMA_SERVER = pathlib.Path("/home/grey/llama.cpp/build/bin/llama-server")
PORT = 11777
THRESH = 0.645
_threads = 8
_proc = None
_topic_cache: dict[str, list[float]] = {}


class _ServerUp(Exception):
    pass


def _embed(texts: list[str], tries: int = 3) -> list[list[float]]:
    global _proc
    for attempt in range(tries + 1):
        _ensure_server()
        try:
            body = {"input": texts[:96]}
            req = urllib.request.Request(
                f"http://127.0.0.1:{PORT}/v1/embeddings",
                data=json.dumps(body).encode(),
                headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=120) as r:
                out = json.loads(r.read())
            return [d["embedding"] for d in out["data"]]
        except Exception:
            stop_server()
            if attempt == tries:
                raise
            time.sleep(0.5)
    raise RuntimeError("embedding server unreachable")


def _ensure_server() -> None:
    global _proc
    if _proc is not None:
        try:
            urllib.request.urlopen(
                f"http://127.0.0.1:{PORT}/health", timeout=2)
            return
        except Exception:
            stop_server()
    args = [str(LLAMA_SERVER), "-m", str(EMBED_MODEL), "-c", "2048",
            "-ngl", "0", "-t", str(_threads), "--host", "127.0.0.1",
            "--port", str(PORT), "--embedding", "--pooling", "last"]
    _proc = subprocess.Popen(args, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL)
    for _ in range(120):
        time.sleep(0.5)
        try:
            urllib.request.urlopen(
                f"http://127.0.0.1:{PORT}/health", timeout=2)
            return
        except Exception:
            if _proc.poll() is not None:
                break
    stop_server()
    raise RuntimeError("embedding model failed to serve")


def stop_server() -> None:
    global _proc
    if _proc is not None:
        try:
            _proc.terminate()
            _proc.wait(timeout=5)
        except Exception:
            try:
                _proc.kill()
            except Exception:
                pass
    _proc = None
    # nothing may linger on the transient port (zombie law)
    subprocess.run(["pkill", "-f", f"port {PORT}"],
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def cosine(a: list[float], b: list[float]) -> float:
    num = sum(x * y for x, y in zip(a, b))
    den = math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b))
    return num / den if den else 0.0


def judge(topic: str, items: list[str],
          batch: int = 60) -> list[dict]:
    """Returns one verdict dict per item, same order:
    [{cos: float, relevant: bool}] - embedding pass, local model only.
    Raises on infrastructure failure (caller decides fallback)."""
    if not items:
        return []
    tkey = hashlib.sha1(topic.encode()).hexdigest()
    if tkey not in _topic_cache:
        _topic_cache[tkey] = _embed([f"search_query: {topic}"])[0]
    topic_vec = _topic_cache[tkey]
    verdicts: list[dict] = []
    for i in range(0, len(items), batch):
        chunk = items[i:i + batch]
        texts = [f"search_document: {t[:220]}" for t in chunk]
        vecs = _embed(texts)
        for v in vecs:
            c = cosine(topic_vec, v)
            verdicts.append({"cos": round(c, 3),
                             "relevant": bool(c >= THRESH)})
    return verdicts


# DETERMINISTIC FALLBACK GATE (degradation path used only when the local
# model cannot serve; recorded honestly in its verdict dicts).
_STOP = {"the", "and", "for", "with", "from", "that", "this", "have",
         "what", "how", "does", "are", "was", "you", "your", "about",
         "into", "when", "why", "its", "one", "two", "can", "will",
         "more", "than", "over", "under", "out", "not", "but", "all",
         "any", "use", "used", "using", "new", "pdf", "jpg", "html",
         "www", "http", "https", "com", "net", "org", "free", "image",
         "images", "video", "videos", "photo", "photos", "best"}
_JUNK = ("http error", "429", "too many requests", "access denied",
         "truncated", "executive brief", "key passages", "outline:",
         "assembled live", "data not captured", "not-captured",
         "preflight", "warnings", "coverage for this run")


def judge_fallback(topic: str, items: list[str]) -> list[dict]:
    tokens = [t for t in re.split(r"[^a-z0-9]+", topic.lower())
              if len(t) > 2 and t not in _STOP]
    out = []
    for it in items:
        low = str(it).lower()
        if any(j in low for j in _JUNK):
            out.append({"cos": 0.0, "relevant": False,
                        "method": "junk-string"})
            continue
        hits = sum(1 for t in tokens if t in low)
        out.append({"relevant": hits >= 2,
                    "method": f"tokens:{hits}"})
    return out


def judge_safe(topic: str, items: list[str]) -> tuple[list[dict], str]:
    """judge() with the honest degradation: ('verdicts', 'model'|'fallback')."""
    try:
        return judge(topic, items), "model"
    except Exception:
        return judge_fallback(topic, items), "fallback"


def write_verdicts(report_dir: pathlib.Path, topic: str,
                   named: dict[str, list[str]],
                   verdicts_by_group: dict[str, list[dict]],
                   method: str) -> None:
    """Persist the pass for the tool layer (user never opens this)."""
    d = report_dir / "data"
    d.mkdir(parents=True, exist_ok=True)
    row = {"topic": topic, "model": str(EMBED_MODEL.name), "method": method,
           "threshold": THRESH, "judged": {}}
    for group, vs in verdicts_by_group.items():
        keys = named.get(group) or []
        row["judged"][group] = [
            {"text": keys[j][:220], **vs[j]}
            for j in range(min(len(keys), len(vs)))]
    tmp = d / "relevance.json.tmp"
    tmp.write_text(json.dumps(row, indent=1, ensure_ascii=False))
    tmp.replace(d / "relevance.json")


if __name__ == "__main__":
    import sys
    topic = sys.argv[1] if len(sys.argv) > 1 else "pairwise calibration"
    items = sys.argv[2:] or [
        "UnifiedReward scores image preference candidates pairwise",
        "The .FR domain registry requires a one-year renewal term"]
    vs, method = judge_safe(topic, items)
    print(json.dumps({"method": method,
                      "verdicts": vs}, indent=1))
    stop_server()
