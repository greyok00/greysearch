import json
import subprocess
import sys
import threading
from pathlib import Path

import deep_research
import direct_engines
import greysearch_mcp as mcp


def test_a_real_client_can_connect_and_list_the_tools(tmp_path):
    asks = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "greysearch", "arguments": {}}},
            {"jsonrpc": "2.0", "id": 4, "method": "nope"}]
    done = subprocess.run([sys.executable, str(Path(mcp.__file__))], input="\n".join(map(json.dumps, asks)) + "\n",
                          capture_output=True, text=True, timeout=60, cwd=tmp_path)
    got = {m["id"]: m for m in map(json.loads, done.stdout.splitlines())}
    assert got[1]["result"]["serverInfo"]["name"] == "greysearch"
    assert [t["name"] for t in got[2]["result"]["tools"]] == ["greysearch", "greysearch_health"]
    assert "query=" in got[3]["result"]["content"][0]["text"] and got[4]["error"]["code"] == -32601


def test_a_long_run_is_handed_over_by_its_id(monkeypatch):
    monkeypatch.setenv("GREYSEARCH_WAIT_S", "0.2")
    done = threading.Event()
    monkeypatch.setattr(deep_research, "research", lambda *a, **k: (done.wait(60), {"report_text": "ANSWER"})[1])
    first = json.loads(mcp.greysearch({"query": "slow one", "deep_research": True}))
    assert first["status"] == "running" and "slow one" in mcp.greysearch_health({})
    monkeypatch.setenv("GREYSEARCH_WAIT_S", "50")
    done.set()
    assert mcp.greysearch_health({"run_id": first["run_id"]}) == "ANSWER"
    assert "No research called" in mcp.greysearch_health({"run_id": "run-x"})


def test_each_way_of_asking_reaches_its_part(monkeypatch):
    seen = []
    monkeypatch.setattr(deep_research, "research", lambda q, asks, **k: (seen.append(bool(k.get("quick"))), {"report_text": q})[1])
    assert mcp.greysearch({"query": "a"}) == "a" and mcp.greysearch({"questions": ["b", "c"]}) == "b"
    assert mcp.greysearch({"query": "d", "deep_research": True}) == "d" and seen == [True, False, False]
    row = {"title": "T", "url": "https://t.org/", "snippet": "s"}
    monkeypatch.setattr(direct_engines, "named", lambda q, names: {"results": [row], "engines_silent": {"bing": "resting"}})
    assert "https://t.org/" in mcp.greysearch({"query": "a", "engines": "bing"})
    assert "needs the thread" in mcp.greysearch({"verify": ["x [1]"]})


def test_a_long_page_is_read_in_parts(monkeypatch):
    page = {"ok": True, "url": "https://t.org/", "title": "T", "date": "", "text": "a" * 20_000 + "END", "links": [], "flags": []}
    monkeypatch.setattr(deep_research, "read_page", lambda *a, **k: page)
    assert "start=20000" in mcp.greysearch({"url": "t.org"})
    assert mcp.greysearch({"url": "t.org", "start": 20000}).endswith("END")
