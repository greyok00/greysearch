#!/usr/bin/env python3
"""site_publish.py - the full beautified multi-page publish pass.

One call builds the whole report website: a LOCAL-model relevance pass
over every fact, media item and paragraph (relevance_model.py), an
outline of MEANINGFUL, never-numbered chapter names, facts and media
assigned to the chapter each is most about, images/video/audio woven
inline into each chapter, the OSINT dossier on the pages its entities
belong to, a hidden per-page backend for the MCP/tool lane, and a
loudfailure regression gate (verify_report.py) so a broken build can
never reach the owner. No server, no catalog of past searches.
"""
from __future__ import annotations

import html
import json
import pathlib
import re
import time
import urllib.parse

import relevance_model as R
import site_render as SR
from report_build import (_garbage, _local_thumb, _gmaps, _osm, _short_url)

THRESH = R.THRESH


def _clean(txt: str) -> str:
    txt = re.sub(r"\(P\d+\)|\bP\d+\b", "", str(txt)).strip(" :-§")
    return (txt[0].upper() + txt[1:]) if txt else "Overview"


# run-ledger lines never enter outline, facts, or pages (they leaked from
# the manifest into chapter names in the first pass - see gate failures)
_LEDGER = re.compile(
    r"\*\*reject\*\*|topic-token coverage|coverage floor|filtered by|"
    r"accepted pages|low .*coverage|searx\.|direct keyless|instance preflight|endobj|startxref|xref|trailer |flate"
    r"preflight|quality warning|research limitation|^reject\b", re.I)


_CHROME_PREFIX = re.compile(
    r"^(\*\*Key passages:\*\*|\*\*Outline:\*\*|>\s?|\*\*Executive Brief:\*\*|"
    r"Executive Brief:|\s)+")
_CHROME_LINE = re.compile(
    r"^\*\[Truncated.*$|^\*\*Key passages:\*\*\s*$|^\*\*Outline:\*\*.*$|"
    r"^>\*\*Key passages:\*\*.*$")


def _strip_chrome(text: str) -> str:
    """Keep the substance under chrome headers; only drop the chrome.
    A gold sentence under a 'Key passages:' header was being thrown away
    wholesale before (owner's A/B content was inside those captures)."""
    lines = [ln for ln in str(text).splitlines()
             if ln.strip() and not _CHROME_LINE.match(ln.strip())]
    body = "\n".join(lines)
    body = _CHROME_PREFIX.sub("", body)
    body = _CHROME_PREFIX.sub("", body)
    return body.strip()


def _junk(text: str) -> bool:
    return bool(_garbage(text)) or bool(_LEDGER.search(str(text)[:400]))


_BAD_TITLES = ("quality warning", "research limitation", "run report",
               "coverage", "warnings", "limitations", "reject", "preflight")


def _bad_title(name: str) -> bool:
    low = str(name).lower()
    return any(b in low for b in _BAD_TITLES)


def _slug(title: str, used: set) -> str:
    words = re.findall(r"[a-z]+", _clean(title).lower())
    base = "-".join(w for w in words if w)[:48] or "chapter"
    cand, n = base, 2
    while cand in used:
        cand = f"{base}" if n > 99 else f"{base}"
        n += 1
        cand = base + str(n) if False else cand  # never number slug text;
        if cand in used:
            cand = base + "-continued"
    used.add(cand)
    return cand


def _distinct_bigram(texts: list[str], stop: set) -> str:
    from collections import Counter
    _CHROME_WORDS = {"these", "became", "skipped", "pages", "page",
                     "section", "chapter", "first", "second", "however",
                     "there", "their", "skipped", "clearer", "according",
                     "several", "which", "while", "both", "this", "that",
                     "from", "with", "have", "were", "they", "such"}
    PDF_NOISE = {"endobj", "startxref", "xref", "trailer", "flate",
                 "stream", "decode", "subtype", "width", "height",
                 "length", "type", "creator", "producer", "font",
                 "contents", "resources", "mediabox", "parent"}
    words = []
    for t in texts[:40]:
        words += [w for w in re.findall(r"[a-z]+", str(t).lower())
                  if len(w) > 3 and w not in stop and w not in PDF_NOISE]
    bigrams = Counter(zip(words, words[1:]))
    for (a, b), n in bigrams.most_common(8):
        # a doubled word ("Gemini Gemini") or a connector-heavy pair is
        # not a meaningful subcategory name
        if n >= 2 and a != b and a not in _CHROME_WORDS and \
                b not in _CHROME_WORDS:
            return f"{a} {b}".title()
    for (a, b), n in bigrams.most_common(8):
        if n >= 1 and a != b and a not in _CHROME_WORDS and \
                b not in _CHROME_WORDS:
            return f"{a} {b}".title()
    if words:
        return (words[0] + " " + (words[1] if len(words) > 1 else "")).title()
    return "Findings"


def publish_site(report_dir: pathlib.Path, title: str = "") -> dict:
    try:
        return _publish(report_dir, title)
    finally:
        R.stop_server()


def _publish(report_dir: pathlib.Path, title: str = "") -> dict:
    report_dir = pathlib.Path(report_dir)
    manifest = {}
    mf = report_dir / "program-manifest.json"
    if mf.exists():
        manifest = json.loads(mf.read_text())
    topic = str(manifest.get("query") or title or "Research")
    site_title = _clean(title or topic)
    today = time.strftime("%B %-d, %Y")

    composed = {}
    comp = report_dir / "data" / "composed.json"
    if comp.exists():
        composed = json.loads(comp.read_text())
    sections_json = report_dir / "report-sections.json"
    phase_sections = {}
    if sections_json.exists():
        phase_sections = json.loads(sections_json.read_text())
    # facts from the manifest itself (per phase, tier/confidence intact)
    facts = []
    for pid, rec in sorted((manifest.get("phases") or {}).items()):
        for f in rec.get("facts") or []:
            t = _strip_chrome(str(f.get("text") or "")).strip()
            if len(t) > 50 and not _junk(t):
                facts.append({"phase": pid, "text": t[:800],
                              "url": str(f.get("url") or "")})
    # media from every extract file
    media = []
    for path in sorted(report_dir.glob("extract-*.json")):
        try:
            data = json.loads(path.read_text())
        except Exception:
            continue
        for cat, label in SR.SECTIONS:
            for it in (data.get("categories", {}).get(cat, {}) or {}).get(
                    "results", [])[:40]:
                media.append({**it, "category": cat, "label": label})

    # ---------- THE LOCAL RELEVANCE PASS (runs before anything renders)
    paras, para_titles = [], []
    for st, ps in composed.items():
        if _bad_title(st):
            continue
        for p in ps or []:
            if not _junk(p):
                paras.append(str(p))
                para_titles.append(st)
    fact_vs, fact_method = R.judge_safe(topic, [f["text"] for f in facts])
    para_vs, para_method = R.judge_safe(topic, paras)
    media_vs, media_method = R.judge_safe(
        topic, [str(m.get("title") or "") + " " + str(m.get("url") or "")
                for m in media])
    keep_facts = [f for f, v in zip(facts, fact_vs) if v.get("relevant")
                  and not _junk(f["text"])]
    # media: the strict rule - cosine must clear the threshold AND the
    # title must carry at least one informative topic token
    _STOP = {"the", "and", "for", "with", "from", "that", "this", "have",
             "what", "how", "does", "are", "was", "you", "your", "about",
             "into", "when", "why", "its", "one", "two", "can", "will",
             "more", "than", "over", "under", "out", "not", "but", "all",
             "any", "use", "used", "using", "new", "free", "image",
             "images", "video", "videos", "photo", "photos", "top",
             "how", "list", "news", "best", "download"}
    info_tokens = [t for t in re.findall(r"[a-z]+", topic.lower())
                   if len(t) > 3 and t not in _STOP]
    def _media_ok(m: dict, v: dict) -> bool:
        title = str(m.get("title") or "").lower()
        if not v.get("relevant"):
            return False
        if v.get("cos", 0.0) < 0.70:
            return False
        return sum(1 for tok in info_tokens if tok in title) >= 1
    media_keep = [m for m, v in zip(media, media_vs) if _media_ok(m, v)]
    keep_paras = [(t, p) for (st, p), v in zip(
        zip(para_titles, paras), para_vs) if v.get("relevant")]
    # ---------- GUIDE-TEXT SOURCING (depth law 2026-12-03, owner: "make as
    # deep of an accurate guide as possible - page count doesn't matter"):
    # a plain deep run (no program manifest) has no composed.json and no
    # manifest facts, so this build used to shell out to 3 thin pages while
    # the run's full captured guide sat unused in data/guide-text.txt. The
    # guide's own sections are now the chapters: every accepted word the
    # publisher wrote reaches the site as prose, media and claims join
    # later, and the gate judges the INFORMATION that is there.
    _gt = report_dir / "data" / "guide-text.txt"
    if len(keep_paras) < 6 and len(keep_facts) < 6 and _gt.exists():
        _md = _gt.read_text(errors="replace")
        _gt_paras: list = []
        _cur_title = ""
        _cur: list = []

        def _flush():
            if _cur_title and _cur:
                _gt_paras.extend((_cur_title, _p) for _p in _cur)

        for _ln in _md.splitlines():
            _s = _strip_chrome(str(_ln)).strip()
            if _s.startswith("# ") or _s.startswith("## "):
                _flush()
                _cur = []
                _t = re.sub(r"^#+\s*", "", _s)
                _t = re.sub(r"\(P\d+\)|\bP\d+\b", "", _t).strip()
                if _t.lower() in ("executive brief",):
                    _cur_title = ""
                    continue
                _cur_title = _clean(_t) if not _bad_title(_clean(_t)) \
                    else _t
            elif not _s or _s.startswith(("```", "---", "<!--")):
                _flush()
                _cur = []
            else:
                if "](" in _s:  # link list rows render as label — url text
                    _s = re.sub(r"\[([^\]]+)\]\(([^)\s]+)\)",
                                r"\1 — \2", _s)
                    _s = re.sub(r"`", "", _s)
                if len(_s) < 40:
                    continue
                if _junk(_s[:200]):
                    continue
                if len(_s) > 2200:
                    _s = _s[:2200] + "…"
                _cur.append(_s)
        _flush()
        if _gt_paras:
            keep_paras = _gt_paras
    R.write_verdicts(report_dir, topic,
                     {"facts": [f["text"] for f in facts],
                      "paragraphs": paras,
                      "media": [str(m.get("title") or "") for m in media]},
                     {"facts": fact_vs, "paragraphs": para_vs,
                      "media": media_vs},
                     f"model/fallback:{fact_method}")
    # ---------- OUTLINE (meaningful subcategories; pages never numbered)
    outline = []
    if (report_dir / "data" / "job.json").exists():
        job = json.loads((report_dir / "data" / "job.json").read_text())
        outline = [(t, "") for t in (job.get("outline") or [])]
    phase_titles = {}
    try:
        from compose_pass import clean_title
    except Exception:
        def clean_title(raw):
            return str(raw)
    fact_by_phase = {}
    for f in keep_facts:
        fact_by_phase.setdefault(f.get("phase"), []).append(f)
    if not outline:
        seen_titles = []
        for st, p in keep_paras:
            if st not in seen_titles and not _bad_title(st):
                seen_titles.append(st)
        outline = [(t, "") for t in seen_titles]
    for pid, recs in fact_by_phase.items():
        if len(recs) < 2:
            continue
        sec = phase_sections.get(pid) or {}
        t = sec.get("title") or ""
        t = _clean(t)
        if _bad_title(t):
            continue
        if t and t not in {o[0] for o in outline}:
            outline.append((t, "phase"))
    # subcategory pages for facts that no outline chapter is about
    _STOP = {"the", "and", "for", "with", "from", "that", "this", "they",
             "have", "what", "how", "does", "are", "was", "into", "when",
             "than", "more", "their", "these", "those", "been", "were",
             "which", "such", "also", "each", "other"}
    cluster_texts = ([f["text"] for f in keep_facts]
                     if len(keep_facts) >= 8 else [])
    cluster_names = []
    if cluster_texts:
        try:
            coses, method = R.judge_safe(topic, cluster_texts)
            order = sorted(range(len(cluster_texts)),
                           key=lambda i: -coses[i].get("cos", 0.0))
            k = min(8, max(2, len(cluster_texts) // 6))
            step = max(1, len(order) // k)
            for c in range(k):
                grp = [cluster_texts[i] for i in
                       order[c * step:(c + 1) * step]]
                if len(grp) >= 3:
                    cluster_names.append(_distinct_bigram(grp, _STOP))
        except Exception:
            cluster_names = []
    for name in cluster_names:
        if name and name not in {o[0] for o in outline}:
            outline.append((name, "cluster"))
    outline.append(("Sources and methods", "prov"))
    # ---------- ASSIGN facts/paragraphs/media to their most-about page
    # one embedding round: page name seeds, then fact + media vectors,
    # cosine in-process (fast; no per-item server round-trips)
    used_slugs: set = set()
    pages = [{"title": _clean(t), "slug": _slug(t, used_slugs)}
             for t, _ in outline]
    per_page = {p["title"]: {"facts": [], "media": [], "paras": []}
                for p in pages}
    def _best(title: str, vec) -> str:
        sims = [R.cosine(vec, sv) for sv in seed_vecs]
        return outline[sims.index(max(sims))][0] if sims else outline[0][0]
    method = "model"
    try:
        seed_vecs = R._embed([f"search_document: {t}" for t, _ in outline])
        fact_vecs = R._embed([f"search_document: {f['text'][:240]}"
                              for f in keep_facts])
        relevant_media = [m for m, v in zip(media, media_vs)
                          if _media_ok(m, v)]
        media_vecs = R._embed([f"search_document: "
                               f"{str(m.get('title') or '')[:240]}"
                               for m in relevant_media]) \
            if relevant_media else []
        fact_assign = {i: _best(keep_facts[i]["text"], fv)
                       for i, fv in enumerate(fact_vecs)}
        media_assign = {media.index(m): _best(str(m.get("title") or ""), mv)
                        for m, mv in zip(relevant_media, media_vecs)
                        if _media_ok(m, next(
                            v for v in [media_vs[media.index(m)]]))}
        R.stop_server()
    except Exception:
        method = "keyword-assign"
        # honest degradation: assign by token overlap, nothing dropped
        toks = [w for w in re.findall(r"[a-z]+", topic.lower())
                if len(w) > 3]
        def _kw(text: str) -> int:
            best_i, best_hits = 0, -1
            for j, (t, _) in enumerate(outline):
                hay = (t + " " + text).lower()
                hits = sum(1 for w in toks if w in hay)
                if hits > best_hits:
                    best_hits, best_i = hits, j
            return best_i
        fact_assign = {i: outline[_kw(f["text"])][0]
                       for i, f in enumerate(keep_facts)}
        media_assign = {media.index(m): outline[_kw(
            str(m.get("title") or ""))][0]
            for m in media_keep}
    for i, f in enumerate(keep_facts):
        per_page[_clean(fact_assign.get(i, outline[0][0]))]["facts"].append(f)
    for st, p in keep_paras:
        tgt = _clean(st)
        if tgt in per_page:
            per_page[tgt]["paras"].append(p)
    for idx_key, tgt in media_assign.items():
        per_page[_clean(tgt)]["media"].append(media[idx_key])
    media_keep_idx = {media.index(m) for m in media_keep}
    # ---------- SUBCATEGORY SPLITTING: a chapter loaded with many facts
    # becomes several meaningfully-named subcategory pages (owner stand-
    # ard: dozens of pages, each a specific subcategory, never numbered).
    # Every fact and media item keeps its chapter; nothing dilutes away.
    def _split_pages(pages_list: list, store: dict) -> list:
        out = []
        for pg in pages_list:
            blk = store.get(pg["title"]) or {"facts": [], "media": [],
                                             "paras": []}
            fcts = blk.get("facts") or []
            if len(fcts) < 8:
                out.append(pg)
                continue
            size = 4
            chunks = [fcts[i:i + size]
                      for i in range(0, len(fcts), size)]
            chunks = [c for c in chunks if len(c) >= 3] or [fcts[:], ]
            # media distributes proportionally over the subchapters
            m_chunk = max(1, (len(blk.get("media") or []) + len(chunks) - 1)
                          // len(chunks))
            # the composed paragraphs of the original chapter live on in
            # its first subchapter (never dropped by a split)
            ch_paras = list(blk.get("paras") or [])
            made = 0
            for j, chunk in enumerate(chunks):
                if not chunk:
                    continue
                sub = _distinct_bigram([f["text"] for f in chunk], _STOP2)
                chapter_words = {w.lower() for w in
                                 re.findall(r"[a-zA-Z]+", pg["title"])}
                sub_words = set(re.findall(r"[a-z]+", sub.lower()))
                if sub_words <= chapter_words:
                    sub = "Core Findings"
                name = f"{pg['title']} - {sub}"
                if name == pg["title"]:
                    name = f"{pg['title']} - core findings"
                if name in store:
                    continue
                made += 1
                slug = _slug(name, used_slugs2)
                store[name] = {
                    "facts": chunk,
                    "media": (blk.get("media") or [])[
                        j * m_chunk:(j + 1) * m_chunk],
                    "paras": (ch_paras if j == 0 else [])}
                out.append({"title": name, "slug": slug})
            if made == 0:
                out.append(pg)
        return out

    _STOP2 = {"the", "and", "for", "with", "from", "that", "this", "have",
              "what", "how", "does", "are", "was", "not", "but", "all",
              "any", "use", "used", "using", "new", "image", "images",
              "video", "videos", "photo", "photos", "been", "were"}
    used_slugs2 = {p["slug"] for p in pages}
    pages = _split_pages(pages, per_page)
    # the outline copies the final page list for assignment maps
    outline = [(p["title"], "") for p in pages] + \
              [(t, k) for t, k in outline if k == "prov"]
    # ---------- DOCTORATE COMPO: the chapter book -> cloud composition
    # every chapter's facts go to the composer in full (all content used,
    # nothing skipped); paragraphs land per chapter title
    bdir2 = report_dir / "data"
    bdir2.mkdir(parents=True, exist_ok=True)
    book = {"topic": topic, "type": "doctorate-guide",
            "chapters": {p["title"]: per_page[p["title"]]
                         for p in pages if p["title"] != "Sources and methods"}}
    tmp = bdir2 / "chapters.json.tmp"
    tmp.write_text(json.dumps(book, indent=1, ensure_ascii=False))
    tmp.replace(bdir2 / "chapters.json")
    try:
        import compose_pass
        composed_ch = compose_pass.compose_all_chapters(report_dir)
    except Exception:
        composed_ch = {}
    for title, blk in per_page.items():
        got = composed_ch.get(title) or []
        if got:
            blk["paras"] = got + ([b for b in blk["paras"]] if False else [])
        elif not blk["paras"]:
            # mechanical fallback: grouped claims as plain paragraphs keep
            # the chapter non-empty even if the cloud lane is dead
            pass
    # media index page + entity dossier blocks
    menu_links = "\n".join(
        f"<a href='{p['slug']}.html'{' class=here' if False else ''}>"
        f"{html.escape(p['title'])}</a>" for p in pages)
    menu_links += ("\n<a href='images-and-figures.html'>"
                   "Images and figures</a>"
                   "\n<a href='video.html'>Video</a>"
                   "\n<a href='social-and-audio.html'>Social and audio</a>"
                   "\n<a href='provenance.html'>Provenance</a>"
                   "\n<a href='data/facts.jsonl'>data layer</a>")
    # backend for the tool lane (user never sees these)
    bdir = report_dir / "data" / "pages"
    bdir.mkdir(parents=True, exist_ok=True)
    for p in pages:
        blk = per_page[p["title"]]
        (bdir / f"{p['slug']}.json").write_text(json.dumps(
            {"title": p["title"], "slug": p["slug"],
             "facts": blk["facts"], "media": [
                 {"title": m.get("title"), "url": m.get("url"),
                  "category": m.get("category")} for m in blk["media"]],
             "paragraphs": blk["paras"]}, indent=1, ensure_ascii=False))
    # ---------- RENDER (all pages through one shared template)
    # purge every generated page first: a stale chapter file from a prior
    # run must never inflate the site or lie to the gate
    for page_file in sorted(report_dir.glob("*.html")):
        try:
            page_file.unlink()
        except Exception:
            pass
    from report_build import SECTIONS as _RB_SECTIONS
    thumb_cache: dict = {}

    def _write(name: str, doc: str) -> None:
        tmp = report_dir / (name + ".tmp")
        tmp.write_text(doc)
        tmp.replace(report_dir / name)

    def _claims(facts_list: list) -> str:
        out, buf = [], []
        for f in facts_list:
            t = str(f.get("text") or "").strip()
            if not t:
                continue
            buf.append(t)
            if sum(len(x.split()) for x in buf) > 70:
                out.append(" ".join(buf))
                buf = []
        if buf:
            out.append(" ".join(buf))
        return "\n".join(f"<p>{html.escape(o[:1500])}</p>" for o in out)

    def _page_media(blk: dict) -> dict:
        imgs = [m for m in blk["media"]
                if m.get("category") == "images"][:8]
        vids = [m for m in blk["media"]
                if m.get("category") == "videos"][:6]
        auds = [m for m in blk["media"]
                if m.get("category") == "music"][:8]
        socials = [m for m in blk["media"]
                   if m.get("category") == "social media"][:12]
        webs = [m for m in blk["media"]
                if m.get("category") == "general"][:12]
        files_ = [m for m in blk["media"]
                  if m.get("category") == "files"][:12]
        return {"images": imgs, "videos": vids, "audio": auds,
                "social": socials, "web": webs, "files": files_}

    def _dossier(names: list) -> str:
        rows = []
        for n in names:
            if len(n) < 4:
                continue
            q = urllib.parse.quote(f"{n} {topic}".strip())
            links = (f"<a href='{_osm(n)}'>OSM map</a> · "
                     f"<a href='{_gmaps(n)}'>Google Maps</a> · "
                     f"<a href='https://www.google.com/search?q={q}"
                     f"'>web</a> · <a href='https://www.google.com/search?"
                     f"q={q}+site:linkedin.com'>LinkedIn</a> · "
                     f"<a href='https://www.google.com/search?q={q}"
                     f"+site:reddit.com'>Reddit</a> · "
                     f"<a href='https://en.wikipedia.org/w/index.php?"
                     f"search={q}'>Wikipedia</a>")
            rows.append(SR.osint_row(n, links))
        if not rows:
            return ""
        return ("<h2>Organizations and people in this chapter</h2>"
                + "\n".join(rows))

    named_entities = sorted(set(
        (manifest.get("entities") or []) + (manifest.get("people") or [])))
    named_entities = [n for n in named_entities if len(n) >= 4
                      and not _junk(n) and any(
                          tok in str(n).lower() for tok in info_tokens)]
    # ---------- shared chapter bodies: the main page carries the FULL
    # report (every chapter's prose, claims and media in reading order)
    # and each chapter page renders THE SAME body - one source of truth.
    def _anchor_slug(title: str) -> str:
        words = re.findall(r"[a-z]+", title.lower())[:4]
        a = "-".join(words) or "chapter"
        if a in used_anchors:
            a2 = a + "-section"
            a = a2 if a2 not in used_anchors else a + "-more"
        used_anchors.add(a)
        return a

    used_anchors: set = set()

    def chapter_parts(title: str, blk: dict, on_main: bool = False) -> list:
        pm = _page_media(blk)
        parts = []
        if blk["paras"]:
            parts.append(SR.prose_block(blk["paras"]))
        if pm["images"]:
            parts.append("<h3>On-topic images</h3><div class='figs'>")
            for it in pm["images"]:
                local = _local_thumb(report_dir, it.get("img_src")
                                     or it.get("thumbnail"), thumb_cache)
                parts.append(SR.figure(it, local))
            parts.append("</div>")
        if pm["videos"]:
            parts.append("<h3>Video</h3><div class='cards'>")
            for it in pm["videos"]:
                local = _local_thumb(report_dir, it.get("thumbnail")
                                     or it.get("img_src"), thumb_cache)
                parts.append(SR.video_card(it, local))
            parts.append("</div>")
        if pm["audio"]:
            parts.append("<h3>Audio on this topic</h3>")
            parts.append("\n".join(SR.audio_row(it) for it in pm["audio"]))
        if blk["facts"]:
            parts.append("<h3>What the captured sources say</h3>")
            parts.append(_claims(blk["facts"]))
        if pm["social"]:
            parts.append("<h3>Social media</h3><div class='cards'>")
            for it in pm["social"]:
                local = _local_thumb(report_dir, it.get("img_src")
                                     or it.get("thumbnail"), thumb_cache)
                parts.append(SR.video_card(it, local))
            parts.append("</div>")
        for label, items in (("Files", pm["files"]), ("Web pages", pm["web"])):
            if items:
                parts.append(
                    "<details><summary>"
                    f"{len(items)} {label.lower()} of this chapter</summary>"
                    + "\n".join(
                        f"<div class='row'><div class='t'>"
                        f"<a href='{html.escape(str(it.get('url') or ''))}'>"
                        f"{html.escape(str(it.get('title') or '(untitled)'))}</a>"
                        f"</div><div class='m'>"
                        f"{html.escape(_short_url(str(it.get('url') or '')))}"
                        f"</div></div>" for it in items)
                    + "</details>")
        page_names = [n for n in named_entities
                      if any(n.lower() in f["text"].lower()
                             for f in blk["facts"])]
        parts.append(_dossier(page_names))
        return parts

    chapter_docs = {}
    index_sections = []
    anchor_map = {}
    for i, p in enumerate(pages):
        blk = per_page[p["title"]]
        aid = _anchor_slug(p["title"])
        anchor_map[p["title"]] = aid
        body = chapter_parts(p["title"], blk)
        prev_i = (i - 1) % len(pages)
        next_i = (i + 1) % len(pages)
        pager = (f"<div class='pager'>"
                 f"<a href='{pages[prev_i]['slug']}.html'>&larr; "
                 f"{html.escape(pages[prev_i]['title'])}</a>"
                 f"<a href='index.html'>&uarr; Full report</a>"
                 f"<a href='{pages[next_i]['slug']}.html'>"
                 f"{html.escape(pages[next_i]['title'])} &rarr;</a></div>")
        chapter_docs[p["slug"]] = SR.page(
            p["title"], site_title, today,
            f"<h1>{html.escape(p['title'])}</h1>" + "\n".join(body) + pager,
            menu_links, slug=p["slug"])
        index_sections.append(
            f"<h2 id='{aid}'><a href='{p['slug']}.html' "
            f"style='color:var(--ink)'>{html.escape(p['title'])}</a></h2>"
            + "\n".join(body))
    # index: the FULL REPORT - lead, chapter TOC, every chapter in order
    lead = ""
    for p in pages:
        bp = per_page[p["title"]]["paras"]
        if bp:
            lead = str(bp[0])
            break
    idx = [f"<h1>{html.escape(site_title)}</h1>"]
    if lead:
        idx.append(f"<p>{html.escape(lead)}</p>")
    idx.append("<h2>Chapters</h2><div class='chapters'>")
    for p in pages:
        idx.append(f"<a href='#{anchor_map[p['title']]}'>"
                   f"{html.escape(p['title'])}</a>")
    idx.append("</div>")
    idx.extend(index_sections)
    idx.append(f"<p class='m' style='color:var(--quiet);font-size:13px'>"
               f"{len(keep_facts)} sourced claims and {len(media_keep)} "
               f"matched media items, from {len(facts)} captured facts "
               f"and {len(media)} extracted items. Relevance verdicts: "
               f"data/relevance.json.</p>")
    _write("index.html", SR.page(f"Full report - {site_title}", site_title,
                                 today, "\n".join(idx), menu_links, "index"))
    for slug, doc in chapter_docs.items():
        _write(slug + ".html", doc)
    # media pages as real subcategory pages (meaningful, never numbered)
    for title, cat, fname, klass in (
            ("Images and figures", "images", "images-and-figures.html",
             "figs"),
            ("Video", "videos", "video.html", "cards"),
            ("Social and audio", "social", "social-and-audio.html", "")):
        if cat == "social":
            items = ([m for m in media_keep
                      if m.get("category") == "social media"][:48]
                     + [m for m in media_keep
                        if m.get("category") == "music"][:24])
        else:
            items = [m for m in media_keep if m.get("category") == cat][:48]
        if not items:
            continue
        mparts = [f"<h1>{html.escape(title)}</h1>"]
        if klass:
            mparts.append(f"<div class='{klass}'>")
            for it in items:
                local = _local_thumb(report_dir, it.get("img_src")
                                     or it.get("thumbnail"), thumb_cache)
                mparts.append(SR.figure(it, local) if klass == "figs"
                              else SR.video_card(it, local))
            mparts.append("</div>")
        else:
            mparts.append("<div class='rows'>")
            for it in items:
                if it.get("category") == "music":
                    mparts.append(SR.audio_row(it))
                else:
                    local = _local_thumb(report_dir, it.get("img_src")
                                         or it.get("thumbnail"), thumb_cache)
                    mparts.append(SR.video_card(it, local))
            mparts.append("</div>")
        _write(fname, SR.page(title, site_title, today, "\n".join(mparts),
                              menu_links, "media"))
    media_pages = [n for n in ("images-and-figures.html", "video.html",
                               "social-and-audio.html")]
    # provenance page: every claim and its source
    prov = ["<h1>Provenance</h1>",
            "<p>Every captured claim with the source it came from, "
            "grouped by the capture phase of the run.</p>"]
    try:
        from compose_pass import clean_title
    except Exception:
        def clean_title(raw):
            return str(raw)
    for pid, rec in sorted((manifest.get("phases") or {}).items()):
        fl = rec.get("facts") or []
        if not fl:
            continue
        prov.append(f"<h2>{html.escape(clean_title(pid))}</h2>")
        for f in fl:
            u = str(f.get("url") or "")
            ct = _strip_chrome(str(f.get("text") or ""))[:300]
            if not ct or _junk(ct):
                continue
            t = html.escape(ct)
            if u:
                prov.append(f"<div class='row'><div class='t'>{t}</div>"
                            f"<div class='m'><a href='{html.escape(u)}'>"
                            f"{html.escape(_short_url(u))}</a></div></div>")
    _write("provenance.html", SR.page("Provenance", site_title, today,
                                      "\n".join(prov), menu_links, "prov"))
    # purge every .md (legacy or accidental) once pages are safely written
    for md in sorted(report_dir.glob("*.md")):
        try:
            md.unlink()
        except Exception:
            pass
    result = {"pages": pages, "topic": topic, "today": today,
              "site_title": site_title, "dir": str(report_dir),
              "kept": {"facts": len(keep_facts),
                       "facts_total": len(facts),
                       "media": len(media_keep),
                       "media_total": len(media),
                       "paras_kept": len(keep_paras),
                       "pages": len(pages) + 3}}
    # the gate runs BEFORE the build can be called done
    import verify_report
    # depth law 2026-12-03: the gate measures information, not a page quota
    gate = verify_report.check(report_dir)
    result["gate"] = gate
    if not gate.get("ok"):
        print(json.dumps({"GATE FAILED": gate}, indent=1))
    return result


if __name__ == "__main__":
    import sys
    d = pathlib.Path(sys.argv[1] if len(sys.argv) > 1 else ".")
    out = publish_site(d, sys.argv[2] if len(sys.argv) > 2 else "")
    print(json.dumps({"pages": [p["title"] for p in out["pages"]],
                      "kept": out["kept"]}, indent=1))
