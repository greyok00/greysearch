#!/usr/bin/env python3
"""The `greysearch` command."""
from __future__ import annotations

import argparse
import sys


def main() -> int:
    top = argparse.ArgumentParser(prog="greysearch", description="Web research with an answer, its evidence and its sources.")
    sub = top.add_subparsers(dest="command", required=True, metavar="{ask,deep,read,links,verify,mcp,doctor}")
    for name, text in (("ask", "answer a question from about ten pages"), ("deep", "deep research: dozens of pages, several rounds")):
        p = sub.add_parser(name, help=text)
        p.add_argument("question")
        p.add_argument("--thread", default="", help="continue earlier research")
        if name == "deep":
            p.add_argument("--part", action="append", default=[], metavar="QUESTION", help="a smaller question; repeat for each")
            p.add_argument("--pages", type=int, default=40, help="most pages to read (default 40)")
            p.add_argument("--seconds", type=float, default=300, help="time to spend (default 300)")
    p = sub.add_parser("read", help="print one web page or PDF as text")
    p.add_argument("url")
    p = sub.add_parser("links", help="ranked links only")
    p.add_argument("query")
    p.add_argument("--engine", action="append", default=[], help="ask exactly this engine; repeat for more")
    p = sub.add_parser("verify", help="check claims against the sources of a thread")
    p.add_argument("thread")
    p.add_argument("claim", nargs="+")
    sub.add_parser("mcp", help="run the MCP server")
    p = sub.add_parser("doctor", help="check that searching and reading work here")
    p.add_argument("--json", action="store_true")
    a = top.parse_args()

    if a.command == "mcp":
        import greysearch_mcp
        return greysearch_mcp.main()
    if a.command == "doctor":
        import doctor
        return doctor.main(a.json)
    if a.command in ("ask", "deep"):
        import deep_research

        def note(stage: str, data: dict) -> None:
            print(f"{stage} ({', '.join(f'{k} {v}' for k, v in data.items())})", file=sys.stderr, flush=True)

        more = {"quick": True, "max_seconds": 60} if a.command == "ask" else \
            {"questions": a.part, "max_pages": a.pages, "max_seconds": a.seconds}
        result = deep_research.research(a.question, thread=a.thread, progress=note, **more)
        print(result["report_text"])
        return 0 if result["ok"] else 1
    if a.command == "verify":
        import deep_research
        result = deep_research.verify(a.claim, a.thread)
        print(result.get("report_text") or result["error"])
        return 0 if result["ok"] else 1
    if a.command == "read":
        import page_reader
        url = page_reader.canonical(a.url if "://" in a.url else f"https://{a.url}")
        page = page_reader.read_page(url, page_reader.Gaps(), least=40) if url else {"ok": False, "why": "not a web address"}
        print(f"{page['title']}\n{page['url']}\n\n{page['text']}" if page["ok"] else f"Could not read it: {page['why']}")
        return 0 if page["ok"] else 1
    import direct_engines
    found = direct_engines.named(a.query, a.engine) if a.engine else direct_engines.quick(a.query)
    for r in found["results"]:
        print(f"{r['title']}\n  {r['url']}\n  {r['snippet'][:300]}\n")
    return 0 if found["results"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
