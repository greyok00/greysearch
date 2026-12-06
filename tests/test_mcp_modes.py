#!/usr/bin/env python3
"""Auto-mode routing (owner 2026-12-03): unshaped calls route by shape —
a lookup-shaped question rides the quick search lane, a research-shaped
question the deep lane; explicit arguments always win. The router never
fires when the caller already shaped the call."""
import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import greysearch_mcp as gm


def _route(query, extra=None):
    args = {"query": str(query), "background": False}
    args.update(extra or {})
    captured = {}

    real_rr = gm.research_search

    def fake_search(*a, **k):
        captured["mode"] = "search-only"
        return {"ok": True, "results": [], "ladder": []}

    def fake_deep(*a, **k):
        captured["mode"] = "deep"
        return {"started_ts": 0.0,
                "pages_fetched": [{"url": "https://a.example/x",
                                   "title": "t", "links": []}],
                "skipped_pages": [], "run_report": {}, "warnings": []}

    gm.research_search = fake_search
    gm._execute_deep = fake_deep
    gm._attach_guide = lambda result, q, path, **k: result
    try:
        out = gm.dispatch("greysearch", args)
    finally:
        gm.research_search = real_rr
    return captured, out


def test_short_lookup_routes_quick_search():
    captured, out = _route("why financial industry compliance")
    assert captured["mode"] == "search-only"
    assert "quick search" in out.get("auto_mode", "")


def test_research_shaped_routes_deep():
    captured, out = _route(
        "Which websites publish MTG limited draft card ratings for Arena "
        "sets and which expose a public JSON API for scripted ingestion?")
    assert captured["mode"] == "deep"


def test_explicit_shape_wins_over_heuristic():
    captured, _ = _route("why financial industry compliance",
                         {"tier": "deep"})
    assert captured["mode"] == "deep"
    captured, _ = _route("why financial industry compliance",
                         {"scrape_all": True})
    assert captured["mode"] == "deep"


def test_program_engine_arguments_never_get_rerouted():
    captured, _ = _route("short topic", {"max_seconds": 600,
                                         "max_results": 14})
    assert captured["mode"] == "deep"
