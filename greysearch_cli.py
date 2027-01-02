#!/usr/bin/env python3
"""The `greysearch` command."""
from __future__ import annotations

import argparse
import os
import re
import shutil
import sys

import store


def _choice(a: argparse.Namespace, ask: bool) -> tuple:
    """What to give back. Deep research on a terminal asks when it was not said."""
    import deep_research
    said, db = a.out, a.db
    if not said and ask and sys.stdin.isatty() and sys.stderr.isatty():
        print("What do you want from this research?\n  1  the answer here\n  2  a wiki article in a file\n"
              "  3  a PDF guide of that article\n  4  the pages kept in a library for later searches\n  5  all four", file=sys.stderr)
        picked = set(re.findall(r"[1-5]", input("Choice, several allowed [1]: ")))
        said = "all" if "5" in picked else ",".join(n for k, n in (("1", "answer"), ("2", "wiki"), ("3", "pdf"), ("4", "rag")) if k in picked)
    want = deep_research.wants(said)
    if "rag" in want and not db:
        if not (sys.stdin.isatty() and sys.stderr.isatty()):
            raise SystemExit("--out rag needs --db NAME: the library to keep the pages in")
        db = input("Library name: ").strip()
    return want, db


def _server() -> list:
    """The full command an agent starts."""
    me = os.path.abspath(sys.argv[0])
    return [sys.executable, me, "mcp"] if me.endswith(".py") else [me, "mcp"]


def _connect(command: list | None, keys: list, file: str) -> int:
    """With no agent named, every agent that is really here: Claude Code only when its command is."""
    import agents
    keys = keys or [x.key for x in agents.known() if x.found() and (x.shape != "cli" or shutil.which(x.command))]
    if keys or file:
        return agents.apply("greysearch", command, keys, file)
    print("No AI agent was found on this computer.")
    if command:
        print("Add this to the MCP settings of your agent:\n\n" + agents.snippet("greysearch", command))
    return 0


def main() -> int:
    top = argparse.ArgumentParser(prog="greysearch", description="Web research with an answer, its evidence and its sources.")
    top.add_argument("--version", action="version", version=f"greysearch {store.VERSION}")
    sub = top.add_subparsers(dest="command", required=True, metavar="{ask,deep,thread,article,read,links,social,login,verify,library,mcp,connect,disconnect,doctor}")
    for name, text in (("ask", "answer a question from about ten pages"), ("deep", "deep research: dozens of pages, several rounds")):
        p = sub.add_parser(name, help=text)
        p.add_argument("question")
        p.add_argument("--thread", default="", help="continue earlier research")
        p.add_argument("--out", default="", metavar="WHAT", help="answer, wiki, pdf, rag or all, with commas between several")
        p.add_argument("--db", default="", metavar="NAME", help="with rag: the library to keep the pages in")
        if name == "deep":
            p.add_argument("--language", default="", metavar="CODE", help="search in this language too, such as de or ja; answers come with an English translation")
            p.add_argument("--part", action="append", default=[], metavar="QUESTION", help="a smaller question; repeat for each")
            p.add_argument("--pages", type=int, default=40, help="most pages to read (default 40)")
            p.add_argument("--seconds", type=float, default=300, help="time to spend (default 300)")
    p = sub.add_parser("thread", help="a wiki article or library entry from research already done, without searching again")
    p.add_argument("thread")
    p.add_argument("--out", default="wiki", metavar="WHAT", help="answer, wiki, pdf, rag or all (default wiki)")
    p.add_argument("--db", default="", metavar="NAME", help="with rag: the library to keep the pages in")
    p = sub.add_parser("read", help="print one web page or PDF as text")
    p.add_argument("url")
    p = sub.add_parser("links", help="ranked links only")
    p.add_argument("query")
    p.add_argument("--engine", action="append", default=[], help="ask exactly this engine; repeat for more")
    p.add_argument("--category", default="general", help="images, videos, news, science, it, files, music, map, repos, books, "
                   "shopping, 'social media' or 'q&a' (needs your own SearXNG)")
    p.add_argument("--language", default="", help="results in this language or country, for example de, ja or pt-BR (needs your own SearXNG)")
    p.add_argument("--limit", type=int, default=12, help="most results (default 12)")
    p.add_argument("--json", action="store_true", help="print the results as JSON, with every image, video, map and file field")
    p = sub.add_parser("article", help="check an article written from a thread against its sources, then save it")
    p.add_argument("thread")
    p.add_argument("file", help="the article in Markdown, with [n] after every sentence")
    p.add_argument("--out", default="wiki", metavar="WHAT", help="wiki or pdf (default wiki)")
    p = sub.add_parser("social", help="posts from social sites, searched with your own signed-in account")
    p.add_argument("query")
    p.add_argument("--site", action="append", default=[], help="x or facebook; repeat for both (default x)")
    p.add_argument("--posts", type=int, default=20, help="keep searching until this many posts on the subject (default 20, most 100)")
    p = sub.add_parser("login", help="open a browser window to sign in to a social site yourself; close it when done")
    p.add_argument("site", nargs="+", help="x or facebook, or both")
    p = sub.add_parser("verify", help="check claims against the sources of a thread")
    p.add_argument("thread")
    p.add_argument("claim", nargs="+")
    p = sub.add_parser("library", help="search the pages kept with --out rag, without the network; alone it lists the libraries")
    p.add_argument("name", nargs="?", default="")
    p.add_argument("words", nargs="*")
    sub.add_parser("mcp", help="run the MCP server")
    for name, text in (("connect", "add the MCP server to the AI agents on this computer"), ("disconnect", "take it out of them again")):
        p = sub.add_parser(name, help=text)
        p.add_argument("--agent", action="append", default=[], metavar="NAME", help="only this agent, such as claude or opencode; repeat for more")
        p.add_argument("--file", default="", metavar="PATH", help="a JSON settings file with an mcpServers section, for any other agent")
    p = sub.add_parser("doctor", help="check that searching and reading work here")
    p.add_argument("--json", action="store_true")
    a = top.parse_args()

    if a.command == "mcp":
        import greysearch_mcp
        return greysearch_mcp.main()
    if a.command in ("connect", "disconnect"):
        return _connect(_server() if a.command == "connect" else None, a.agent, a.file)
    if a.command == "library":
        import library
        if not a.words:
            print("\n".join(library.names()) or "No library yet. --out rag --db NAME makes one.")
            return 0
        try:
            print(library.write_up(" ".join(a.words), a.name))
        except ValueError as e:
            raise SystemExit(str(e)) from None
        return 0
    if a.command == "doctor":
        import doctor
        return doctor.main(a.json)
    if a.command in ("ask", "deep"):
        import deep_research

        def note(stage: str, data: dict) -> None:
            print(f"{stage} ({', '.join(f'{k} {v}' for k, v in data.items())})", file=sys.stderr, flush=True)

        more = {"quick": True, "max_seconds": 90} if a.command == "ask" else \
            {"questions": a.part, "max_pages": a.pages, "max_seconds": a.seconds, "language": a.language}
        want, db = _choice(a, a.command == "deep")
        result = deep_research.research(a.question, thread=a.thread, progress=note, output=want, db=db, **more)
        print(result["report_text"])
        return 0 if result["ok"] else 1
    if a.command == "article":
        import deep_research
        try:
            with open(a.file, encoding="utf-8") as f:
                text = f.read()
        except (OSError, UnicodeDecodeError) as why:
            print(f"Could not read {a.file}: {getattr(why, 'strerror', '') or 'it is not a text file'}", file=sys.stderr)
            return 1
        result = deep_research.written(a.thread, text, a.out)
        print(result["report_text"])
        return 0 if result["ok"] else 1
    if a.command == "login":
        import social
        print(social.login(a.site))
        return 0
    if a.command == "social":
        import social
        found = [social.search(s, a.query, a.posts) for s in a.site or ["x"]]
        print(social.write_up(a.query, found))
        return 0 if any(f["ok"] for f in found) else 1
    if a.command == "thread":
        import deep_research
        result = deep_research.from_thread(a.thread, *_choice(a, False))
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
    found = direct_engines.named(a.query, a.engine) if a.engine else \
        direct_engines.quick(a.query, a.limit, category=a.category, language=a.language)
    if a.json:
        import json
        print(json.dumps(found, indent=1, default=str))
        return 0 if found["results"] else 1
    for r in found["results"]:
        print(f"{r['title']}\n  {r['url']}\n  {r['snippet'][:300]}")
        for key in direct_engines.MEDIA:
            if key in r and key != "template":
                print(f"  {key}: {str(r[key])[:300]}")
        print()
    for name, why in (found.get("engines_silent") or {}).items():
        print(f"{name}: {why}", file=sys.stderr)
    if not found["results"]:
        print("No results.", file=sys.stderr)
    return 0 if found["results"] else 1


def leave(code: int) -> None:
    """End now: a search server that is still silent must not keep a finished command open."""
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(code)


def run() -> None:
    leave(main())


if __name__ == "__main__":
    run()
