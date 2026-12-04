#!/usr/bin/env python3
"""report_build.py - the REPORT publisher (owner format law 2026-11-30).

Reports are never called master guides. The product is a static WEBSITE:
a persistent left-side menu of ALL captured content, with the full report
as the main page, plus dedicated sections for images, video, audio,
social media, files, wiki pages and provenance - "just like SearXNG
columns, for every search, at all times".

NO .md FILE EVER SHIPS (owner 2026-11-30, HARD): legacy REPORT-FULL.md /
WIKI-*.md inputs are rendered into html and then removed from the report
directory. Thumbnails are downloaded into media/ at build time so images
actually display instead of relying on hosts that block hotlinking.

Reads a program/report directory (program-manifest.json, REPORT-FULL.md,
extract-*.json from extract_all.py) and writes index.html. PDF capture of
unscrapable data rides pdf_export.py when asked; extraction itself never
scrapes pages.

  python3 report_build.py <report_dir> [-o OUT.html] [--title T]
"""
from __future__ import annotations

import argparse
import html
import json
import pathlib
import re
import urllib.parse
import urllib.request

SECTIONS = (
    ("images", "Images"),
    ("videos", "Video"),
    ("music", "Audio"),
    ("files", "Files"),
    ("social media", "Social media"),
    ("general", "Web pages"),
)

_CSS = """
:root{--ink:#14181D;--quiet:#5A6572;--line:#D8DDE3;--paper:#F2F4F6;
      --card:#FFFFFF;--accent:#2a78d6;--note:#EEF3F8;--warn:#C25B33;
      --warn-bg:#FAEEEA;--ok:#2F7D53;--menu-bg:#171A1E;--menu-ink:#E9EDF1;
      --menu-quiet:#9AA5B1;--menu-line:#343A41}
*{box-sizing:border-box}
html,body{margin:0;padding:0}
body{font:15.5px/1.6 system-ui,-apple-system,"Segoe UI",sans-serif;
     color:var(--ink);background:var(--paper);text-align:left}
a{color:var(--accent);text-decoration:none}
a:hover{text-decoration:underline}
#menu{position:fixed;left:0;top:0;bottom:0;width:250px;overflow-y:auto;
      background:var(--menu-bg);color:var(--menu-ink);padding:20px 16px;
      z-index:10}
#menu .eyebrow{font-size:10.5px;letter-spacing:.14em;text-transform:uppercase;
               color:var(--menu-quiet);margin:0 0 6px}
#menu .menu-title{font-size:16px;font-weight:700;letter-spacing:-.02em;
                  color:var(--menu-ink);margin:0 0 4px;line-height:1.3}
#menu .menu-date{font-size:12px;color:var(--menu-quiet);margin:0 0 14px;
                 padding-bottom:10px;border-bottom:1px solid var(--menu-line)}
#menu a:not(.chip){display:block;color:var(--menu-ink);padding:6px 8px;
                   border-radius:6px;font-size:13.5px}
#menu a:hover{background:#23282f;text-decoration:none}
#menu .count{color:var(--menu-quiet);font-size:11.5px;margin-left:6px}
#main{margin-left:250px;padding:0 1in 2in 0.6in;max-width:none;text-align:left}
h1{font-size:1.9rem;letter-spacing:-.02em;margin:24px 0 16px;color:var(--ink)}
h2{border-bottom:1px solid var(--line);padding-bottom:6px;margin-top:40px;
   font-size:1.35rem;letter-spacing:-.02em;color:var(--ink);text-align:left}
p{margin:0 0 1em;text-align:left;max-width:none}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(260px,1fr));
      gap:14px;width:100%}
.card{background:var(--card);border:1px solid var(--line);border-radius:6px;
      padding:12px;overflow:hidden;text-align:left}
.card img{max-width:100%;width:100%;height:auto;aspect-ratio:1/1;
          object-fit:cover;border-radius:3px;display:block;margin-bottom:8px;
          background:var(--note);opacity:0;transition:opacity .2s}
.card img.loaded{opacity:1}
.card .title{font-size:14px;font-weight:600;text-align:left}
.card .meta{font-size:11.5px;color:var(--quiet);word-break:break-all}
.card.nothumb img{display:none}
.row{border-bottom:1px solid var(--line);padding:8px 0;text-align:left}
.row .avatar{width:44px;height:44px;border-radius:8px;display:block;
              float:left;margin-right:10px;object-fit:cover}
.row .t{font-weight:600}

.row .t{font-weight:600}
.row .m{font-size:12.5px;color:var(--quiet);word-break:break-all}
details summary{cursor:pointer;font-weight:600;font-size:14.5px;color:var(--ink)}
details{border:1px solid var(--line);border-radius:5px;padding:8px 12px;
        margin:10px 0;background:var(--card)}
.incomplete{background:var(--warn-bg);color:var(--warn);
            border:1px solid;border-radius:5px;padding:10px;font-size:14px;
            margin:10px 0}
@media (max-width:900px){#menu{position:static;width:auto}#main{margin-left:0}}
@media print{
  #menu{display:none}
  #main{margin-left:0;padding:0 1in}
  body{background:#fff;color:#14181D}
  .card img,.row,.card{page-break-inside:avoid}
}
@page{size:auto;margin:0.5in}
@media (prefers-color-scheme:dark){
  :root:not([data-theme=light]){--ink:#E9EDF1;--quiet:#9AA5B1;--line:#343A41;
    --paper:#111418;--card:#171A1E;--accent:#5598e7;--note:#1F242B;
    --warn:#E5875F;--warn-bg:#2B1D15;--ok:#63B585}
}
:root[data-theme=dark]{--ink:#E9EDF1;--quiet:#9AA5B1;--line:#343A41;
  --paper:#111418;--card:#171A1E;--accent:#5598e7;--note:#1F242B;
  --warn:#E5875F;--warn-bg:#2B1D15;--ok:#63B585}
"""[1:-1]

_MEDIA_FIELDS = ("img_src", "thumbnail", "audio_src", "iframe_src",
                 "embedded_url")

# GARBAGE FILTER (owner 2026-11-30: the report must be human readable;
# run-ledger lines, 429/HTTP errors, truncated-paste banners and repeated
# chrome must never appear in the readable text).
_GARBAGE_RE = re.compile(
    r"^(searx\.space|search lanes|instance preflight|direct keyless|"
    r"local: degraded|filtered by|assembled live|based on \d+ accepted|"
    r"search coverage for this run|\*\[truncated|key passages:>"
    r"|outline: \s*$)", re.I)


def _garbage(line: str) -> bool:
    low = str(line).lower()
    if _GARBAGE_RE.match(low):
        return True
    for marker in ("executive brief", "key passages:", "outline:",
                   "http error 429", "http error 403", "too many requests",
                   "access denied", "truncated: this section",
                   "scrape wall (60s", "low topic-token coverage",
                   "title coverage 0.", "body coverage 0.",
                   "assembled live from", "*[truncat", "error:",
                   # model refusal / meta talk never renders (owner
                   # seen "I can't write this section as requested")
                   "can't write", "cannot write", "i'm sorry", "as requested",
                   "unusable item", "garbled binary", "i cannot verify",
                   "i do not have", "not enough information",
                   "no captured facts", "i'm unable", "i am unable"):
        if marker in low:
            return True
    return False


def _osm(q: str) -> str:
    return ("https://www.openstreetmap.org/search?query="
            + urllib.parse.quote(q))


def _gmaps(q: str) -> str:
    return ("https://www.google.com/maps/search/"
            + urllib.parse.quote(q))


def _local_thumb(report_dir: pathlib.Path, url: str,
                 cache: dict) -> str:
    """Download a thumbnail into report_dir/media/ so the page displays it
    even when the origin host blocks hotlinking. Returns the relative
    path on success, "" on any failure (the caller then falls back to the
    remote URL, then to a title-only card)."""
    url = str(url or "").strip()
    if not url.startswith(("http://", "https://")) or url in cache:
        return cache.get(url, "")
    import hashlib
    media_dir = report_dir / "media"
    media_dir.mkdir(parents=True, exist_ok=True)
    req = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0 (X11; Linux x86_64; rv:128.0) "
                      "Gecko/20100101 Firefox/128.0",
        "Accept": "image/*,*/*;q=0.8"})
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            data = resp.read(500_000)
            ctype = (resp.headers.get("Content-Type") or "").split(";")[0]
    except Exception:
        cache[url] = ""
        return ""
    if not data or not ctype.startswith("image"):
        cache[url] = ""
        return ""
    ext = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp",
           "image/gif": ".gif", "image/avif": ".avif"}.get(ctype)
    if not ext:
        tail = url.rsplit(".", 1)[-1].lower()
        ext = "." + tail if tail in ("jpg", "jpeg", "png", "webp", "gif",
                                     "avif") else ".jpg"
    name = hashlib.sha1(url.encode()).hexdigest()[:16] + ext
    try:
        (media_dir / name).write_bytes(data)
    except Exception:
        cache[url] = ""
        return ""
    cache[url] = f"media/{name}"
    return cache[url]


def _short_url(url: str, cap: int = 90) -> str:
    """Display form of a URL: domain plus a trimmed path, so a card's
    meta line never wraps into a paragraph."""
    try:
        sp = urllib.parse.urlsplit(str(url or ""))
        shown = sp.netloc + (sp.path[:cap] if sp.path else "")
        return re.sub(r"[?#].*$", "", shown) or shown[:cap]
    except Exception:
        return str(url or "")[:cap]


def _card(item: dict, kind: str, local: str = "") -> str:
    title = html.escape(str(item.get("title") or "(untitled)"))
    url = html.escape(str(item.get("url") or ""))
    engine = html.escape(str(item.get("engine") or ""))
    thumb = local or item.get("img_src") or item.get("thumbnail") or ""
    # COPY CONTAINMENT (heir of the portal-era chosen-image law): a media
    # reference inside the served tree must be either a build-downloaded
    # media/<hash> or a web URL — a raw local filesystem path is never
    # rendered, it falls back to the nothumb title card.
    if thumb and not (str(thumb).startswith("media/")
                      or str(thumb).startswith(("http://", "https://"))):
        thumb = ""
    parts = ['<div class="card">']
    if thumb:
        src_safe = html.escape(str(thumb), quote=True)
        parts.append(f'<img loading="lazy" decoding="async" '
                     f'src="{src_safe}" '
                     f'alt="{html.escape(str(item.get("title") or ""),
                                    quote=True)}" '
                     "onerror=\"this.style.display='none';"
                     "this.closest('.card').classList.add('nothumb')\">")
    parts.append(f'<div class="title"><a href="{url}">{title}</a></div>')
    parts.append(f'<div class="meta">{engine} · '
                 f'{html.escape(_short_url(str(item.get("url") or "")))}'
                 f'</div>')
    parts.append("</div>")
    return "\n".join(parts)


def _rows(items: list) -> str:
    out = []
    for item in items:
        title = html.escape(str(item.get("title") or "(untitled)"))
        url = html.escape(str(item.get("url") or ""))
        meta = " · ".join(str(item.get(k)) for k in ("engine", "publishedDate",
                                                     "filesize", "seeders",
                                                     "author")
                          if item.get(k))
        out.append(f'<div class="row"><div class="t"><a href="{url}">'
                   f'{title}</a></div><div class="m">{html.escape(meta)} '
                   f'· {url}</div></div>')
    return "\n".join(out)


def _md_to_page(path: pathlib.Path, report_dir: pathlib.Path) -> str:
    """Convert a legacy WIKI-*.md page to a styled .html page in place and
    return its stem. The .md is deleted after conversion (no .md ships)."""
    import hashlib
    lines = path.read_text(errors="replace").splitlines()
    h1 = path.stem.replace("WIKI-", "")
    items = []
    intro = []
    for line in lines:
        line = line.strip()
        if not line:
            continue
        if line.startswith("# "):
            h1 = line[2:].strip()
            continue
        if line.startswith(("- ", "* ")):
            items.append(line[2:].strip())
        elif line.startswith("<"):
            continue
        elif len(line) > 80 and not items:
            intro.append(line)
    body = [f"<h1>{html.escape(h1)}</h1>"]
    for para in intro:
        body.append(f"<p>{html.escape(para[:900])}</p>")
    if items:
        body.append("<ul>")
        for it in items:
            src_m = re.match(r"^(.*?)(?:  ?\[src: ?(https?://\S+?)\])?$", it)
            text, src = (src_m.group(1) if src_m else it), (
                src_m.group(2) if src_m and src_m.group(2) else "")
            li = html.escape(str(text)[:400])
            if src:
                li += f' <a href="{html.escape(src)}">[src]</a>'
            body.append(f"<li>{li}</li>")
        body.append("</ul>")
    aid = hashlib.sha1(path.stem.encode()).hexdigest()[:10]
    page = ("<!doctype html><html><head><meta charset='utf-8'>"
            f"<title>{html.escape(h1)}</title>"
            f"<style>{_CSS}</style></head><body>"
            f"<div id='main' style='padding:1in'><a href='index.html'>&larr; "
            f"back to the report</a>{''.join(body)}"
            f"<div id='{aid}'></div></div></body></html>")
    out = path.with_suffix(".html")
    tmp = out.with_suffix(".html.tmp")
    tmp.write_text(page)
    tmp.replace(out)
    path.unlink()
    return path.stem


def build(report_dir: pathlib.Path, out: pathlib.Path,
          title: str = "") -> pathlib.Path:
    manifest = {}
    mf = report_dir / "program-manifest.json"
    if mf.exists():
        manifest = json.loads(mf.read_text())
    # composed cloud prose takes precedence (owner 2026-11-30); the
    # mechanical composition is the fallback.
    composed: dict = {}
    comp_path = report_dir / "data" / "composed.json"
    if comp_path.exists():
        try:
            composed = json.loads(comp_path.read_text())
        except Exception:
            composed = {}
    sections_json = report_dir / "report-sections.json"
    section_lines: dict[str, dict] = {}
    if sections_json.exists():
        try:
            section_lines = json.loads(sections_json.read_text())
        except Exception:
            section_lines = {}
    full = report_dir / "REPORT-FULL.md"
    master = full if full.exists() else report_dir / "MASTER-PROGRAM.md"
    report_md = master.read_text(errors="replace") if (
        master.exists() and not composed) else ""
    report_html_bits = []
    for para in report_md.splitlines() + [""]:
        para = para.strip()
        if not para or _garbage(para):
            continue
        if para.startswith("**Quality warnings") or para.startswith(
                "Warnings ") or para.startswith("*Research limitations"):
            report_html_bits.append("<p class='incomplete'>"
                                    + html.escape(para[:300])
                                    + "</p>")
            continue
        if len(para) > 2000:            # raw paste blocks: skip, they live
            continue                    # in the run report behind sources
        marked = para.replace("**Executive Brief:**", "").replace(
            "Executive Brief:", "").strip(">* \t")
        if marked.startswith("Because") and para.count("Executive") >= 0:
            para = marked
        para = para.replace("Executive Brief", "").strip('*> \t')
        # the subsection symbol never renders (owner law 2026-11-30)
        para = para.replace("§", "")
        if para.startswith("# "):
            title = re.sub(r"\(P\d+\)|\bP\d+\b", "", para[2:])
            report_html_bits.append(f"<h1>{html.escape(title)}</h1>")
        elif para.startswith("## "):
            ptitle = re.sub(r"\(P\d+\)|\bP\d+\b", "", para[3:])
            ptitle = ptitle.replace("-", " ").replace("_", " ").strip()
            if ptitle.lower().startswith("claim verification"):
                continue          # votes render as their own section below
            pretty = ptitle
            if report_html_bits:
                report_html_bits.append(
                    f"<h2>{html.escape(pretty[0].upper() + pretty[1:])}</h2>")
        elif para.startswith("- "):
            text = re.sub(r"\[src: ?(https?://\S+)\]",
                          r' <a href="\1">[src]</a>', para[2:])
            text = re.sub(r"\(P\d+\)|\bP\d+\b", "", text)
            if "Claim verification" in text or "full votes: data/" in text:
                continue
            # prose grouping: consecutive claims merge into paragraphs
            # of up to ~90 words, then a fresh paragraph starts
            if report_html_bits and report_html_bits[-1].startswith(
                    "<p style='margin:0 0 1em'>"):
                prev_word_count = len(report_html_bits[-1].split())
                if prev_word_count < 90 and len(text) + prev_word_count * 6 < 800:
                    prev = report_html_bits.pop()
                    merged = prev[len("<p style='margin:0 0 1em'>"):-len("</p>")]
                    text = merged + " " + text
            report_html_bits.append(f"<p style='margin:0 0 1em'>{text}</p>")
        else:
            clean = re.sub(r"\(P\d+\)|\bP\d+\b", "", para)
            clean = re.sub(r"^#+\s*", "", clean).strip()
            report_html_bits.append(f"<p style='color:#6b7280'>"
                                    f"{html.escape(clean[:600])}</p>")
    _SOCIAL_HOSTS = ("reddit.com", "mastodon", "x.com", "twitter.com",
                     "facebook.com", "instagram.com", "threads.net",
                     "bsky.app", "linkedin.com", "tiktok.com", "pinterest.",
                     "quora.com", "youtube.com", "youtu.be", "vk.com")
    def _host(u: str) -> str:
        try:
            return urllib.parse.urlsplit(str(u or "")).netloc.lower()
        except Exception:
            return ""
    # extractions: collect every extract-*.json in the dir
    sections = {label: [] for _, label in SECTIONS}
    for path in sorted(report_dir.glob("extract-*.json")):
        try:
            data = json.loads(path.read_text())
        except Exception:
            continue
        for cat_key, label in SECTIONS:
            block = (data.get("categories") or {}).get(cat_key) or {}
            for item in (block.get("results") or [])[:40]:
                host = _host(item.get("url"))
                # social media is for social sites ONLY: github, package
                # hubs and plain sites land in Web pages (mixed-data fix)
                if label == "Social media" and not any(
                        h in host for h in _SOCIAL_HOSTS):
                    sections["Web pages"].append(item)
                else:
                    sections[label].append(item)
    q_tokens = sorted({t for t in re.split(r"[^a-z0-9]+",
                       str(manifest.get("query") or title or "").lower())
                       if len(t) > 3})
    # generic words from the query cannot make a random photo "relevant":
    # "a/b calibration judge images" does not license cat photos.
    _INFO_STOP = {"images", "image", "photos", "photo", "pictures", "free",
                  "best", "download", "wallpaper", "examples", "example",
                  "list", "news", "video", "videos", "top", "how"}
    info_tokens = [t for t in q_tokens if t not in _INFO_STOP]
    _img_board_engines = ("pixiv", "deviantart", "openclipart", "wallhaven",
                          "unsplash")
    def relevant(item: dict) -> bool:
        """Topic-matched media: two informative query tokens in the title,
        or one informative title token plus one in the URL. Generic words
        (image/photos/free) never qualify on their own; image-board engine
        results never qualify for research topics."""
        hay_title = str(item.get("title") or "").lower()
        hay_url = urllib.parse.unquote(str(item.get("url") or "")).lower()
        if (item.get("engine") or "") in _img_board_engines:
            return False
        hits_t = sum(1 for tok in info_tokens if tok in hay_title)
        hits_u = sum(1 for tok in info_tokens if tok in hay_url)
        return hits_t >= 2 or (hits_t >= 1 and hits_u >= 1)
    import time as _time
    nav = ['<nav id="menu">',
           '<div class="eyebrow">Research report</div>',
           f'<div class="menu-title">{html.escape(title or "Report")}</div>',
           f'<div class="menu-date">{_time.strftime("%B %-d, %Y")}'
           '</div>']
    nav.append('<a href="#main-report">Full report</a>')
    for cat_key, label in SECTIONS:
        count = len(sections[label])
        nav.append(f'<a href="#sec-{_anchor(cat_key)}">{label}'
                   f'<span class="count">{count}</span></a>')
    _ENT_GARBAGE2 = ("too-many-requests", "http-error", "data-not",
                     "not-captured", "access-denied", "executive-brief",
                     "search-lanes", "instance-preflight")
    # WIKI section pages: convert every legacy .md to .html in place (the
    # .md is consumed; no .md file ever ships - owner 2026-11-30), then
    # link ONLY files that actually exist (the blank-tab bug was the menu
    # linking .html names for pages that were still .md on disk).
    convert_error = None
    try:
        for path in sorted(report_dir.glob("WIKI-*.md")):
            if path.stem.replace("WIKI-", "").lower() == "core":
                continue
            _md_to_page(path, report_dir)
    except Exception as exc:
        convert_error = str(exc)[:160]
    wiki_stems = []
    for path in sorted(report_dir.glob("WIKI-*.html")):
        stem = path.stem.replace("WIKI-", "")
        low = stem.lower()
        if any(g in low for g in _ENT_GARBAGE2) or low == "core":
            continue
        # only pages about the research question enter the menu (junk
        # legacy captures stay on disk unlinked)
        if not any(tok in low for tok in info_tokens):
            continue
        wiki_stems.append(stem)
    # no WIKI entries in the menu: they were pages of other/older runs and
    # mixed past captures in (owner 2026-11-30). The menu carries THIS
    # report only.
    nav.append('<a href="provenance.html">Provenance</a>')
    # provenance side page: every claim with its source, grouped by phase
    try:
        from compose_pass import clean_title
    except Exception:
        def clean_title(raw):
            return str(raw)
    prov = ["<!doctype html><html><head><meta charset='utf-8'>",
            "<title>Provenance</title>", f"<style>{_CSS}</style></head><body>",
            "<div id='main'><h1>Provenance ledger</h1>",
            "<p><a href='index.html'>&larr; back to the report</a></p>"]
    for pid, rec in sorted((manifest.get("phases") or {}).items()):
        facts = rec.get("facts") or []
        if not facts:
            continue
        prov.append("<h2>" + html.escape(clean_title(pid)) + "</h2>")
        for fact in facts:
            url = str(fact.get("url") or "")
            text = html.escape(str(fact.get("text") or "")[:300])
            if url:
                prov.append(f"<div class='row'><div class='t'>{text}"
                            f"</div><div class='m'><a href='"
                            f"{html.escape(url)}'>{html.escape(url)}"
                            f"</a></div></div>")
    if len(prov) <= 6:
        prov.append("<p class='incomplete'>No sourced claims recorded yet "
                    "in the manifest; nothing may be invented to fill "
                    "this.</p>")
    prov.append("</div></body></html>")
    _pv = report_dir / "provenance.html"
    _tmp = _pv.with_suffix(".html.tmp")
    _tmp.write_text("\n".join(prov))
    _tmp.replace(_pv)
    # MACHINE LAYER (owner 2026-11-30): clean structured data beside the
    # prose so a coding model extracts without reading the report.
    data_dir = report_dir / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    # claim VOTING (decompiled from the Claude deep-research survivor vote):
    # claims repeated with 2+ distinct source URLs are verified; one
    # source only is flagged. Never dropped silently, always marked.
    votes: dict[str, dict] = {}
    for pid, rec in sorted((manifest.get("phases") or {}).items()):
        for fact in (rec.get("facts") or []):
            key = re.sub(r"[^a-z0-9 ]", "",
                         str(fact.get("text") or "").lower())[:90]
            if len(key) < 25:
                continue
            slot = votes.setdefault(key, {"text": "", "url": "", "urls": set()})
            slot["text"] = slot["text"] or str(fact.get("text"))[:400]
            slot["url"] = slot["url"] or str(fact.get("url") or "")
            if fact.get("url"):
                slot["urls"].add(fact["url"])
    vote_rows = {k: {"text": v["text"], "first_url": v["url"],
                     "sources": len(v["urls"]),
                     "confidence": "verified" if len(v["urls"]) >= 2
                     else "single"}
                 for k, v in votes.items()}
    (data_dir / "claims-votes.json").write_text(
        json.dumps(vote_rows, indent=1, ensure_ascii=False))
    verified = sum(1 for v in vote_rows.values()
                   if v["confidence"] == "verified")
    fact_line = 0
    with (data_dir / "facts.jsonl").open("w") as fh:
        for pid, rec in sorted((manifest.get("phases") or {}).items()):
            for fact in (rec.get("facts") or []):
                url = str(fact.get("url") or "")
                key = re.sub(r"[^a-z0-9 ]", "",
                             str(fact.get("text") or "").lower())[:90]
                vote = vote_rows.get(key) or {}
                tier = "sourced" if url else "unresolved"
                fh.write(json.dumps({"id": f"{pid}-{fact_line}",
                                     "phase": pid,
                                     "text": str(fact.get("text") or "")[:400],
                                     "url": url, "tier": tier,
                                     "confidence": vote.get(
                                         "confidence", "single")},
                                    ensure_ascii=False) + "\n")
                fact_line += 1
    entities = []
    for name in (manifest.get("entities") or []) + (manifest.get("people") or []):
        if len(name) < 4:
            continue
        kind = "person" if name in (manifest.get("people") or []) else "business"
        mention = []
        for pid, rec in sorted((manifest.get("phases") or {}).items()):
            for i, fact in enumerate(rec.get("facts") or []):
                if name.lower() in str(fact.get("text") or "").lower():
                    mention.append({"id": f"{pid}-{i}", "phase": pid})
        entities.append({"name": name, "kind": kind,
                         "maps": {"osm": _osm(name), "google": _gmaps(name)},
                         "mentions": mention[:40]})
    (data_dir / "entities.json").write_text(
        json.dumps({"entities": entities}, indent=1, ensure_ascii=False))
    media = []
    for path in sorted(report_dir.glob("extract-*.json")):
        try:
            extraction = json.loads(path.read_text())
        except Exception:
            continue
        for cat_key, label in SECTIONS:
            for item in (extraction.get("categories", {}).get(cat_key, {})
                         or {}).get("results", []):
                media.append({"category": cat_key, "title": item.get("title"),
                              "url": item.get("url"), "engine": item.get("engine"),
                              "thumb": item.get("img_src") or item.get("thumbnail"),
                              "meta": {k: item.get(k) for k in _MEDIA_FIELDS
                                       + ("filesize", "seeders", "author")
                                       if item.get(k)}})
    (data_dir / "media.json").write_text(
        json.dumps({"media": media}, indent=1, ensure_ascii=False))
    (data_dir / "report.json").write_text(json.dumps(
        {"query": manifest.get("query"), "started": manifest.get("started"),
         "claims": manifest.get("claims"),
         "phases": {pid: {"fact_count": rec.get("fact_count"),
                          "done": rec.get("done"),
                          "warnings": rec.get("warnings")}
                    for pid, rec in (manifest.get("phases") or {}).items()},
         "limits": manifest.get("limits")},
        indent=1, ensure_ascii=False))
    nav.append(f'<a href="data/facts.jsonl">data layer</a>')
    # (the menu closes later, after the composed section links join it)
    body = ['<div id="main">', '<section id="main-report">']
    _pc = re.compile(r"\(P\d+\)|\bP\d+\b")
    def _title_clean(txt: str) -> str:
        txt = _pc.sub("", str(txt)).strip(" :-")
        if not txt:
            return "Overview"
        return txt[0].upper() + txt[1:]
    if composed:
        clean_q = _title_clean(manifest.get("query") or title or "Report")
        if len(clean_q) > 110:
            clean_q = clean_q[:110].rsplit(" ", 1)[0]
        # never leave a dangling opening paren or stray punctuation
        while clean_q and clean_q[-1] in "( ,;:-":
            cut = clean_q[-1]
            clean_q = clean_q[:-1]
            if cut == "(" and clean_q.count("(") < clean_q.count(")"):
                break
        open_parens = clean_q.count("(") - clean_q.count(")")
        if open_parens > 0:
            clean_q = clean_q.rstrip()
            if "(" in clean_q:
                clean_q = clean_q[:clean_q.rindex("(")].rstrip(" ,;:-")
        body.append(f"<h1>{html.escape(clean_q)}</h1>")
    _composed_titles = []
    if composed:
        for sec_title, paras in composed.items():
            good = [str(p) for p in (paras or []) if not _garbage(p)]
            if not good:
                continue          # a refusal or all-garbage section never renders
            pretty = _title_clean(sec_title)
            pretty_id = pretty.lower().replace(" ", "-")[:40]
            _composed_titles.append((pretty, pretty_id))
            body.append(f"<h2 id='{pretty_id}'>"
                        f"{html.escape(pretty)}</h2>")
            for para in good:
                body.append(f"<p style='margin:0 0 1em'>"
                            f"{html.escape(para)}</p>")
    if not composed and not report_html_bits:
        body.append("<p class='incomplete'>No report text yet; extraction "
                    "succeeded below. Prohibited from inventing content.</p>")
    body.extend(report_html_bits)
    body.append("</section>")
    for pretty, pretty_id in _composed_titles:
        nav.append(f'<a href="#{pretty_id}">{html.escape(pretty)}</a>')
    nav.append("</nav>")
    # LINK-DENSE DOSSIER BLOCK right after the text: maps + OSINT +
    # filings + learn links for every named entity (owner order: text on
    # top, then the tools, then media sections - never a link pile first).
    named = sorted(set((manifest.get("entities") or [])
                       + (manifest.get("people") or [])))
    if named:
        _ENT_GARBAGE = ("too many requests", "http error", "data not",
                        "not captured", "access denied", "executive brief",
                        "search lanes", "instance preflight", "http",
                        "guide", "policies", "wikipedia")
        named = [n for n in named
                 if len(n) >= 4 and not any(
                     g in n.lower() for g in _ENT_GARBAGE)
                 # topic-relevance: the entity must share a token with the
                 # research question itself (junk captures from unrelated
                 # pages, like a domain-resellers guide, never enter).
                 and any(tok in str(n).lower() for tok in info_tokens)]
        if named:
            body.append("<h2 id='sec-dossiers'>Businesses &amp; people: "
                        "maps, OSINT, filings, learn links</h2>")
        import hashlib as _ah
        for name in named:
            if len(name) < 4:
                continue
            context = manifest.get("query") or ""
            q = urllib.parse.quote(f"{name} {context}".strip())
            # square avatar for every entity (owner: OSINT gets a square)
            initials = "".join(w[0] for w in name.split()[:2]).upper() or "?"
            _hue = int(_ah.sha1(name.encode()).hexdigest()[:4], 16) % 360
            body.append(
                f"<div class='row osint'><img class='avatar' loading='lazy' "
                f"src='data:image/svg+xml;charset=utf-8,"
                f"%3Csvg%20xmlns='http://www.w3.org/2000/svg'%20viewBox='0%200%2064%2064'%3E"
                f"%3Crect%20width='64'%20height='64'%20rx='8'%20fill='hsl({_hue},38%25,42%25)'/%3E"
                f"%3Ctext%20x='32'%20y='42'%20font-family='sans-serif'%20font-size='28'"
                f"%20fill='white'%20text-anchor='middle'%3E{initials}"
                f"%3C/text%3E%3C/svg%3E' alt=''>{html.escape(name)}"
                f"</div><div><b>Open in tools:</b> "
                f"<a href='{_osm(name)}'>OSM map</a> · "
                f"<a href='{_gmaps(name)}'>Google Maps</a> · "
                f"<a href='https://www.google.com/search?q={q}+address+"
                f"owner+hours'>web + owner</a> · "
                f"<a href='https://www.google.com/search?q={q}+license+"
                f"filing+registration'>filings</a> · "
                f"<a href='https://www.google.com/search?"
                f"tbm=isch&amp;q={q}'>images</a> · "
                f"<a href='https://www.google.com/search?tbm=vid&amp;"
                f"q={q}'>video</a> · "
                f"<a href='https://www.google.com/search?q={q}"
                f"+site:linkedin.com'>LinkedIn</a> · "
                f"<a href='https://www.google.com/search?q={q}"
                f"+site:reddit.com'>Reddit</a> · "
                f"<b>Learn:</b> "
                f"<a href='https://en.wikipedia.org/w/index.php?search="
                f"{q}'>Wikipedia</a> · "
                f"<a href='https://www.youtube.com/results?search_query="
                f"{q}'>YouTube</a> · "
                f"<a href='https://scholar.google.com/scholar?q={q}'>"
                f"scholar</a></div></div>")
    # MEDIA FIGURE STRIP: topically-matched images carried INTO the report.
    thumb_cache: dict = {}
    ranked = [item for item in (sections.get("Images") or [])
              if relevant(item)]
    figs = ranked[:12]
    _media_total = len(sections.get("Images") or [])
    body.append("<h2 id='sec-media-strip'>Media on this topic</h2>")
    body.append('<div class="grid">')
    for item in figs:
        local = _local_thumb(report_dir, item.get("img_src")
                             or item.get("thumbnail"), thumb_cache)
        body.append(_card(item, "images", local))
    if not figs:
        body.append("<p class='incomplete'>No images match this research "
                    "topic, so none are shown. The Images section lists "
                    f"{_media_total} extracted items for transparency.</p>")
    body.append("</div>")
    for cat_key, label in SECTIONS:
        body.append(f"<h2 id='sec-{_anchor(cat_key)}'>{label} "
                    f"<span style='color:#9ca3af;font-size:14px'>"
                    f"{len(sections[label])}</span></h2>")
        if not sections[label]:
            body.append("<p style='color:#6b7280'>No items extracted for "
                        "this category.</p>")
        elif cat_key in ("images", "videos", "social media"):
            if cat_key == "images":
                shown = [item for item in sections[label] if relevant(item)
                         and (item.get("img_src") or item.get("thumbnail")
                              or item.get("url"))]
            else:
                # videos + social media pass the SAME topical gate; random
                # workout clips or wallet tutorials never match a research
                # question. Duplicates collapse (same title OR same url).
                shown, seen_any = [], set()
                for item in sections[label]:
                    if not relevant(item):
                        continue
                    tkey = str(item.get("title") or "").lower()[:60]
                    ukey = str(item.get("url") or "")
                    if (tkey and tkey in seen_any) or ukey in seen_any:
                        continue
                    if tkey:
                        seen_any.add(tkey)
                    if ukey:
                        seen_any.add(ukey)
                    shown.append(item)
            body.append('<div class="grid">')
            for item in shown[:60]:
                local = ""
                if cat_key == "videos":
                    local = _local_thumb(
                        report_dir,
                        item.get("thumbnail") or item.get("img_src"),
                        thumb_cache)
                body.append(_card(item, cat_key, local))
            if cat_key == "images" and (not shown):
                body.append("<p class='incomplete'>No images matched this "
                            f"topic's query of {_media_total} extracted; "
                            "showing only topic-matched media.</p>")
            body.append("</div>")
        else:
            # on-topic rows lead: informative-token hits on the title sort
            # the section; zero-hit junk keeps its order at the tail
            def _rank(item: dict) -> int:
                t = str(item.get("title") or "").lower()
                return -sum(1 for tok in info_tokens if tok in t)
            _sorted_rows = sorted(sections[label], key=_rank)
            # phase extracts overlap the same result; collapse by title+host
            _dedup, _seen_keys = [], set()
            for it in _sorted_rows:
                k = (str(it.get("title") or "").lower()[:60],
                     _host(it.get("url")))
                if k in _seen_keys:
                    continue
                _seen_keys.add(k)
                _dedup.append(it)
            rows_shown = _dedup[:40]
            rows_rest = _dedup[40:]
            body.append(_rows(rows_shown))
            if rows_rest:
                body.append(f"<details><summary>All {len(sections[label])} "
                            f"{label.lower()} items</summary>")
                body.append(_rows(rows_rest))
                body.append("</details>")
    # claim verification lives on the page and in data/, never in a .md
    if vote_rows:
        body.append("<h2 id='sec-votes'>Claim verification (survivor "
                    "vote)</h2>")
        body.append(f"<p>{len(vote_rows)} distinct claims checked across "
                    f"their sources: <b>{verified}</b> confirmed by two or "
                    f"more independent sources, "
                    f"{len(vote_rows) - verified} single-source. Full "
                    f"votes: <a href='data/claims-votes.json'>data/"
                    f"claims-votes.json</a>.</p>")
    body.append("</div>")
    doc = ("<!doctype html><html><head><meta charset='utf-8'>"
           "<meta name='viewport' content='width=device-width,initial-scale=1'>"
           f"<title>{html.escape(title or 'Greysearch Report')}</title>"
           f"<style>{_CSS}</style></head><body>"
           f"<div id='layout'>{''.join(nav)}{''.join(body)}</div></body>"
           "</html>")
    doc += "<script>document.querySelectorAll('.card img').forEach("
    doc += "i=>i.complete&&i.naturalWidth?i.classList.add('loaded'):"
    doc += "i.addEventListener('load',()=>i.classList.add('loaded')));"
    doc += "</script>"
    out.parent.mkdir(parents=True, exist_ok=True)
    # Atomic write: a browser reload can never catch a half-written page
    # (blank-tab race fixed; owner seen 2026-11-30).
    tmp = out.with_suffix(out.suffix + ".tmp")
    tmp.write_text(doc)
    tmp.replace(out)
    # PURGE: no .md file ever ships from the report directory. Legacy
    # inputs are consumed only AFTER the page was built from them.
    purged = []
    for md in sorted(report_dir.glob("*.md")):
        try:
            md.unlink()
            purged.append(md.name)
        except Exception:
            pass
    if convert_error:
        print(json.dumps({"convert_error": convert_error}))
    return out


def _anchor(text: str) -> str:
    import hashlib
    return '"' + hashlib.sha1(text.encode()).hexdigest()[:10] + '"'


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("report_dir")
    parser.add_argument("-o", "--out", default="")
    parser.add_argument("--title", default="")
    args = parser.parse_args()
    directory = pathlib.Path(args.report_dir)
    out_path = (pathlib.Path(args.out) if args.out else
                directory / "index.html")
    built = build(directory, out_path, args.title)
    md_left = [p.name for p in directory.glob("*.md")]
    print(json.dumps({"report_site": str(built),
                      "md_files_left": md_left}, indent=1))
