"""HTTP fallback for wall-wounded browser scrapes: a time-shaped scrape
wall retries the page ONCE over lightweight HTTP (same clean/gate
pipeline); a 401/403-class access wall NEVER falls back; at most 5
fallbacks per run. All lanes stubbed; nothing real connects."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import research_integration as ri

from test_full_capture_tiers import _stub_deep_bridge


def _ok_fallback(url):
    body = ("HTTP fallback verification body. " * 200)
    return {"ok": True, "url": url, "final_url": url, "title": "HTTP page",
            "text": body, "raw_text": body, "html": "<html></html>",
            "html_capped": False, "status_code": 200,
            "scrape_transport": "http-fallback",
            "transport_note": "browser scrape wall exceeded; http fallback",
            "http_fallback": True, "chars": len(body), "truncated": False,
            "domain": "example.one", "tier": "unlisted"}


def _ok_browser_result(url):
    body = ("Browser fetched verification body. " * 200)
    return {"ok": True, "url": url, "final_url": url,
            "title": "Browser page", "text": body, "raw_text": body,
            "html": "", "html_capped": False, "links": [], "images": [],
            "videos": [], "audios": [], "pdfs": [], "canvases": [],
            "iframes": [], "meta": {}, "status_code": 200, "tables": [],
            "headings": [], "code_blocks": [], "injection_flags": [],
            "injection_scanned": True, "elapsed_s": 0.1,
            "scrape_transport": "scrape direct (no proxy)"}


def _wire(monkeypatch, fallback_behaviour, log):
    bridge = _stub_deep_bridge(monkeypatch, n_results=3)
    monkeypatch.setattr(bridge, "_HTTP_FALLBACK_GAP_S", 0.0)
    calls = {"n": 0}

    def fake_fallback(url, max_chars=0, browser_error=""):
        calls["n"] += 1
        log.append({"url": url, "browser_error": browser_error})
        return fallback_behaviour(url)

    monkeypatch.setattr(bridge, "http_fallback_scrape", fake_fallback)
    return bridge, calls


def test_wall_failure_and_access_wall_classifiers():
    assert ri.is_scrape_wall_failure("scrape wall (60s effective) exceeded")
    assert ri.is_scrape_wall_failure("scrape wall (3s effective) exceeded")
    assert ri.is_scrape_wall_failure("scrape worker error: timed out")
    assert not ri.is_scrape_wall_failure("no title/snippet")
    # a wall the SITE raised is never fallback material
    assert not ri.is_scrape_wall_failure("HTTP 403 Forbidden")
    assert ri.is_access_wall_failure("HTTPError 403 Forbidden", 403)
    assert ri.is_access_wall_failure("bot-wall, blank page, or JS-only")
    assert not ri.is_access_wall_failure("scrape wall exceeded", 0)
    assert not ri.is_access_wall_failure("anything", 200)


def test_wall_exceeded_retries_once_via_http(monkeypatch):
    log = []
    bridge, calls = _wire(monkeypatch, lambda url: _ok_fallback(url), log)

    def fake_scrape(url, max_chars=0, slot="", mode=None):
        if url.endswith("lead-1"):
            return {"ok": False, "url": url,
                    "error": "scrape wall (60s effective) exceeded"}
        return _ok_browser_result(url)

    monkeypatch.setattr(bridge, "research_scrape", fake_scrape)
    res = bridge.research_deep(
        "http fallback wall verification", max_pages=2,
        max_total_seconds=30, enable_semantic_judge=False,
        search_proxy="off")
    assert calls["n"] == 1, "exactly one http fallback per walled page"
    assert log[0]["browser_error"].startswith("scrape wall")
    fb_pages = [p for p in res.get("all_scraped_pages", [])
                if p.get("url", "").endswith("lead-1")]
    assert fb_pages
    assert fb_pages[0].get("scrape_transport") == "http-fallback"
    # the transport note rides the page record
    assert "http fallback" in str(fb_pages[0].get("transport_note"))


def test_403_never_falls_back(monkeypatch):
    log = []
    bridge, calls = _wire(monkeypatch, lambda url: _ok_fallback(url), log)

    def fake_scrape(url, max_chars=0, slot="", mode=None):
        if url.endswith("lead-0"):
            return {"ok": False, "url": url, "status_code": 403,
                    "error": "fetch failed: HTTP 403 Forbidden"}
        return _ok_browser_result(url)

    monkeypatch.setattr(bridge, "research_scrape", fake_scrape)
    res = bridge.research_deep(
        "403 access-wall verification", max_pages=2, max_total_seconds=30,
        enable_semantic_judge=False, search_proxy="off")
    assert calls["n"] == 0, "access walls stay rejects, no http fallback"
    assert not any(p.get("url", "").endswith("lead-0")
                   for p in res.get("all_scraped_pages", []))


def test_fallback_failure_names_both_attempts(monkeypatch):
    log = []
    bridge, calls = _wire(monkeypatch, lambda url: {
        "ok": False, "url": url, "error": "http fallback failed: timeout"},
        log)

    def fake_scrape(url, max_chars=0, slot="", mode=None):
        if url.endswith("lead-0"):
            return {"ok": False, "url": url,
                    "error": "scrape wall (60s effective) exceeded"}
        return _ok_browser_result(url)

    monkeypatch.setattr(bridge, "research_scrape", fake_scrape)
    res = bridge.research_deep(
        "double-failure verification", max_pages=2, max_total_seconds=30,
        enable_semantic_judge=False, search_proxy="off")
    assert calls["n"] == 1
    rej = [s for s in res.get("skipped_pages", [])
           if s.get("url", "").endswith("lead-0")]
    assert rej
    reason = str(rej[-1].get("reason", ""))
    assert "scrape wall" in reason and "http fallback" in reason, \
        "reject names BOTH attempts"


def test_fallback_cap_returns_none_without_network(monkeypatch):
    bridge = object.__new__(ri.ResearchScraperBridge)
    bridge._HTTP_FALLBACK_CAP = 5
    bridge._HTTP_FALLBACK_TIMEOUT_S = 1.0
    bridge._HTTP_FALLBACK_GAP_S = 0.0
    bridge._http_fallback_count = 5
    bridge._http_fallback_last = 0.0
    called = {"n": 0}

    def _boom(*a, **k):
        called["n"] += 1
        raise AssertionError("network must not be touched at the cap")

    import urllib.request as _ureq
    monkeypatch.setattr(_ureq, "urlopen", _boom)
    assert bridge.http_fallback_scrape("https://example.com/x") is None
    assert called["n"] == 0


def test_http_html_text_extraction():
    raw = ("<html><head><title>Settlement Listing</title>"
           "<style>x{color:red}</style></head><body>"
           "<script>var a=1;</script><h1>Claims</h1>"
           "<p>First settlement paragraph with detail.</p>"
           "<p>Second paragraph.</p></body></html>")
    out = ri._http_html_text(raw)
    assert out["title"] == "Settlement Listing"
    assert "First settlement paragraph" in out["text"]
    assert "var a" not in out["text"]
    assert "color:red" not in out["text"]
