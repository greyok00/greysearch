"""Checks that searching and reading work on this machine."""
from __future__ import annotations

import json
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
    """Each engine by name, because some of them turn away some addresses."""
    rows, asked, why = direct_engines.together("python packaging guide", list(direct_engines.USUAL), 10)
    if not rows and len(set(why.values())) == 1:
        return False, why[asked[0]]
    count = {n: sum(n in r["engines"] for r in rows) for n in asked}
    return bool(rows), "; ".join(f"{n} {why.get(n) or f'{count[n]} results'}" for n in asked)


def browser() -> tuple:
    try:
        status, page = page_reader.browse("https://example.com/")
    except page_reader.NoBrowser as e:
        return False, str(e)
    return status == 200 and "Example Domain" in page, "opens and reads pages"


def reading() -> tuple:
    page = page_reader.read_page("https://en.wikipedia.org/wiki/Search_engine", page_reader.Gaps())
    return page["ok"], f"{len(page['text'])} characters of a test page" if page["ok"] else page["why"]


PDF = (b"%PDF-1.4\n1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj 2 0 obj<</Type/Pages/Kids[3 0 R]/Count 1>>endobj "
       b"3 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 300 100]/Contents 4 0 R/Resources<</Font<</F 5 0 R>>>>>>endobj "
       b"4 0 obj<</Length 43>>stream\nBT /F 12 Tf 20 50 Td (Reading works) Tj ET\nendstream endobj "
       b"5 0 obj<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>endobj trailer<</Root 1 0 R>>")


def pdfs() -> tuple:
    ok = "Reading works" in page_reader.pdf_text(PDF)
    return ok, "a test file was read" if ok else "the test file could not be read; it takes the Python package pypdfium2 or the program pdftotext"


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
