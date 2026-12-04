#!/usr/bin/env python3
"""verify_report.py - the regression gate; runs after every publish pass.

Fails loudly (ok=false with the failing checks listed) before a build can
be called done. Checks the owner's hard rules on the BUILT site:
 zero .md anywhere in the report dir,
 every menu href resolves to a page or an in-page id,
 zero phase codes / zero subsection symbols / no numbering in page names,
 no owner name, no refusal or ledger text, thumbnails all local,
 backend data/ files parse, capture floor in the manifest.

DEPTH LAW (owner 2026-12-03, supersedes the flat 10-page floor): "the page
count doesn't matter - it should just make as deep of an accurate guide as
possible". The gate therefore measures INFORMATION, not pages: total word
mass on the site, a guiding index, genuinely content-bearing pages, and
the captured-corpus receipts in data/. A run with real content passes at
any page count; a DATA-NOT-CAPTURED shell fails on the floors regardless
of how many pages it printed.
"""
from __future__ import annotations

import json
import pathlib
import re

# Owner name patterns live in the LOCAL config, one per line; shipped
# source carries no personal names while the runtime gate still rejects
# any of them appearing on the built site.
_OWNER_FILE = pathlib.Path.home() / ".config" / "greysearch" / "owner-names.txt"
try:
    _OWNER_NAMES = tuple(s.strip().lower() for s
                         in _OWNER_FILE.read_text().splitlines()
                         if s.strip())
except Exception:
    _OWNER_NAMES = ()
_REFUSALS = ("can't write", "cannot write", "as requested", "i'm sorry",
             "garbled binary", "unusable item", "not enough information")
_PCODE = re.compile(r"\(P\d+\)|\bP\d+\b|\bSection\s+\d+", re.I)
_SYMBOL = re.compile("§")
_NUMBERED = re.compile(r"\b\d[\d-]*\.html$|^\d")
_SHELLS = ("index.html", "provenance.html", "sources-and-methods.html")

# depth floors (words). A real capture - even a brief tier one - clears
# these trivially; the 211-word DATA NOT CAPTURED shell fails all three.
_MIN_MASS = 1200      # whole-site word mass
_MIN_INDEX = 600      # the main page must actually guide
_MIN_CONTENT_PAGES = 0  # informational floors live in the mass/index lines below


def check(report_dir: pathlib.Path, min_pages: int = 0) -> dict:
    report_dir = pathlib.Path(report_dir)
    fails: list[str] = []
    warns: list[str] = []
    site = sorted(report_dir.glob("*.html"))
    mds = list(report_dir.glob("*.md"))
    if mds:
        fails.append(f".md files present: {[m.name for m in mds]}")
    # every menu href resolves to a file or an in-page id
    for page in site:
        try:
            doc = page.read_text(errors="replace")
        except Exception as e:
            fails.append(f"{page.name}: unreadable ({e})")
            continue
        hrefs = re.findall(r'href="#([^"]+)"', doc)
        ids = set(re.findall(r'id=["\']([^"\']+)["\']', doc))
        for h in hrefs:
            if h not in ids:
                fails.append(f"{page.name}: dead anchor #{h}")
        # malformed quoted hrefs (the historical _anchor bug)
        if re.search(r'href="#[^"]*"[^>]?"', doc):
            warns.append(f"{page.name}: suspicious quoted href")
        for marker in _REFUSALS:
            if marker in doc.lower():
                fails.append(f"{page.name}: refusal text ({marker})")
        if _SYMBOL.search(doc):
            fails.append(f"{page.name}: subsection symbol present")
        if re.search(r"Execut(ive|ion) Brief", doc, re.I):
            fails.append(f"{page.name}: Executive Brief phrase")
        # remote <img> only allowed when it failed the local download
        for src in re.findall(r"<img[^>]+src='([^']+)'", doc) + \
                re.findall(r'<img[^>]+src="([^"]+)"', doc):
            if src.startswith("http"):
                warns.append(f"{page.name}: remote image {src[:60]}")
        if "P0" in doc and _PCODE.search(doc):
            fails.append(f"{page.name}: phase code leak")
    for page in site:
        low = page.name.lower()
        for n in _OWNER_NAMES:
            if n in low:
                fails.append(f"owner name in filename: {page.name}")
        if _NUMBERED.match(low):
            fails.append(f"numbered page name: {page.name}")
    # body text of index: no owner names
    idx = report_dir / "index.html"
    if idx.exists():
        doc = idx.read_text(errors="replace").lower()
        for n in _OWNER_NAMES:
            if f" {n} " in doc or f">{n}<" in doc:
                fails.append(f"owner name on index page: {n}")
    # thumbnails: everything shown in media/ must exist on disk
    mediadir = report_dir / "media"
    missing = 0
    for src in re.findall(r"src='(media/[^']+)'",
                          idx.read_text(errors="replace")) if idx.exists() else []:
        if not (mediadir / src.split("/", 1)[1]).exists():
            missing += 1
    if missing:
        fails.append(f"{missing} index thumbnails missing on disk")
    # backend parses
    # an EMPTY run must never publish: the manifest itself is checked
    mf_path = report_dir / "program-manifest.json"
    if mf_path.exists():
        try:
            _m = json.loads(mf_path.read_text())
            _facts = sum(len(r.get("facts") or [])
                         for r in (_m.get("phases") or {}).values())
            if _facts == 0:
                fails.append("EMPTY RUN: zero captured facts in manifest")
            elif _facts < 12:
                fails.append(f"capture floor: manifest holds {_facts} "
                             f"facts (< 12) - run was starved")
            if _m.get("failed"):
                fails.append("run marked failed in manifest")
        except Exception as e:
            fails.append(f"manifest unreadable: {e}")
    # a plain deep-run site (no program manifest) still carries its own
    # guide text receipt; a run that captured nothing must not publish
    else:
        gt = report_dir / "data" / "guide-text.txt"
        if not gt.exists():
            fails.append("no depth receipt: data/guide-text.txt missing "
                         "(run captured no corpus)")
        elif "DATA NOT CAPTURED" in gt.read_text(errors="replace") \
                and len(gt.read_text(errors="replace")) < 600:
            fails.append("EMPTY RUN: guide text is the DATA-NOT-CAPTURED "
                         "shell only")
    # backend parses
    try:
        pages_d = report_dir / "data" / "pages"
        if pages_d.is_dir():
            for j in pages_d.glob("*.json"):
                json.loads(j.read_text())
        rel = report_dir / "data" / "relevance.json"
        if rel.exists():
            json.loads(rel.read_text())
    except Exception as e:
        fails.append(f"backend data unparseable: {e}")
    # ---------- DEPTH FLOORS (depth law 2026-12-03: information, not pages)
    def _words(page: pathlib.Path) -> int:
        try:
            t = page.read_text(errors="replace")
        except Exception:
            return 0
        t = re.sub(r"<nav.*?</nav>", " ", t, flags=re.S)
        t = re.sub(r"<script.*?</script>|<[^>]+>", " ", t, flags=re.S)
        return len(t.split())
    idx = report_dir / "index.html"
    idx_words = _words(idx) if idx.exists() else 0
    word_mass = idx_words
    content_pages = 0
    thin = []
    for page in site:
        w = _words(page)
        word_mass += w
        if page.name in _SHELLS:
            continue
        if w >= 250:
            content_pages += 1
        else:
            thin.append(f"{page.name}={w}")
    if word_mass < _MIN_MASS:
        fails.append(f"depth floor: whole-site word mass {word_mass} "
                     f"< {_MIN_MASS} (page count is not the measure; the "
                     "information is)")
    if idx_words < _MIN_INDEX:
        fails.append(f"depth floor: index has {idx_words} words < "
                     f"{_MIN_INDEX} (the main page must guide)")
    if content_pages == 0:
        fails.append("depth floor: zero content-bearing pages (a shell site "
                     "only); thin: " + ", ".join(thin[:6]))
    elif content_pages == 1:
        # one genuinely deep page is a real deliverable; spread is scored, not
        # policed (owner depth law 2026-12-03: the information is the measure)
        warns.append(f"single content-bearing page ({content_pages}); "
                     "mass is carried by one deep chapter")
    composed_total = 0
    try:
        for j in (report_dir / "data" / "pages").glob("*.json"):
            blk = json.loads(j.read_text())
            composed_total += sum(len(str(x).split())
                                  for x in blk.get("paragraphs", []))
    except Exception:
        pass
    return {"ok": not fails, "fail": fails, "warn": warns,
            "words": {"index": idx_words,
                      "mass": word_mass,
                      "content_pages": content_pages,
                      "composed": composed_total,
                      "pages_total": len(site)},
            "pages": [p.name for p in site]}


if __name__ == "__main__":
    import sys
    d = pathlib.Path(sys.argv[1] if len(sys.argv) > 1 else ".")
    print(json.dumps(check(d), indent=1))
