#!/usr/bin/env python3
"""greysearch_cli.py - thin command wrapper; the MCP tools are the product.

There is no portal, no server, and no catalog of past searches (owner
directive 2026-11-30, HARD): the engine is reachable as MCP tools
(greysearch / greysearch_health / greysearch_program) or this CLI's single
one-shot subcommand. Output lands as a local report website per run.

    greysearch search "q"   run a one-shot search (delegates to research.py)
    greysearch              print this usage
"""
from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path


def main() -> int:
    ap = argparse.ArgumentParser(
        prog="greysearch",
        description="One-shot web search CLI. The engine's real surface is "
                    "its MCP tools; output is a local report website.")
    ap.add_argument("cmd", nargs="?", default="help",
                    choices=["search", "help"])
    ap.add_argument("rest", nargs="*", help="query text for `search`")
    args = ap.parse_args()

    if args.cmd == "search":
        q = " ".join(args.rest).strip()
        if not q:
            print('usage: greysearch search "your question"')
            return 2
        exe = Path(sys.executable)
        research_py = Path(__file__).resolve().parent / "research.py"
        return subprocess.run([str(exe), str(research_py), q]).returncode
    ap.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
