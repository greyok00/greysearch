"""Checks that searching and reading work on this machine."""
from __future__ import annotations

import json
import shutil
import time

import direct_engines
import engine_rota
import page_reader
from ranking import Judge


def your_searxng() -> tuple:
    url = direct_engines.local_url()
    if not engine_rota.catalog(url):
        return True, f"none at {url}; not needed, the other routes are used"
    started = time.time()
    rows, asked = engine_rota.search(url, "rust borrow checker")
    return True, f"{len(rows)} results in {time.time() - started:.1f} s from {', '.join(asked)}" if rows else "running, its engines are resting"


def public_servers() -> tuple:
    count = len(direct_engines.public_servers())
    return count > 0, f"{count} public SearXNG servers to choose from"


def engine_pages() -> tuple:
    rows, asked = direct_engines.search("python packaging guide", 5)
    return bool(rows), f"{len(rows)} results from {', '.join(asked) or 'nobody: all are resting'}"


def browser() -> tuple:
    status, page = page_reader.browse("https://example.com/")
    return status == 200 and "Example Domain" in page, "opens and reads pages"


def reading() -> tuple:
    page = page_reader.read_page("https://en.wikipedia.org/wiki/Search_engine", page_reader.Gaps())
    return page["ok"], f"{len(page['text'])} characters of a test page" if page["ok"] else page["why"]


def pdfs() -> tuple:
    found = shutil.which("pdftotext")
    return bool(found), "pdftotext is there" if found else "install poppler-utils to read PDFs"


def judging() -> tuple:
    points = Judge()("When was the bridge opened?", ["It was opened to traffic in 1932.", "The bridge is painted grey."])
    if not points:
        return False, "the answer-picking model could not be loaded; ranking falls back to words only"
    return points[0] > points[1], "the small model tells an answer from a remark"


def main(as_json: bool = False) -> int:
    report = {}
    for name, check in (("your SearXNG", your_searxng), ("public servers", public_servers), ("search engine pages", engine_pages),
                        ("browser", browser), ("page reading", reading), ("PDFs", pdfs), ("answer picking", judging)):
        try:
            ok, detail = check()
        except Exception as e:
            ok, detail = False, f"{type(e).__name__}: {str(e).splitlines()[0][:150] if str(e) else ''}"
        report[name] = {"ok": ok, "detail": detail}
        if not as_json:
            print(f"[{'ok' if ok else 'NO'}] {name}: {detail}", flush=True)
    good = all(r["ok"] for r in report.values())
    print(json.dumps({"ok": good, "checks": report}, indent=1) if as_json else "Everything works." if good else "Some checks failed.")
    return 0 if good else 1
