"""A wiki article from research: a lead, a section for each question and numbered references, all in the words of the sources."""
from __future__ import annotations

import html as _html
import os
import re
from datetime import date
from pathlib import Path
from typing import Any, List

from page_reader import site
from ranking import flat, tokens


def home() -> Path:
    return Path(os.environ.get("GREYSEARCH_WIKI_DIR") or Path.home() / "greysearch-guides")


def heading(question: str) -> str:
    text = flat(question, 140).rstrip("?.!: ")
    return text[:1].upper() + text[1:]


_SENTENCE = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9\"“(])")
_ITEM = re.compile(r"^(?:[-*•]|\d{1,2}[.)])\s+")
_LIST = re.compile(r"(?:^|\s)[-•]\s+\S")
PER_SECTION = 8


def shaped(passage: str, text: str) -> List[str]:
    """The passage as its page had it: paragraphs and list items on their own lines, headings and cut-off ends left out."""
    blocks = [b for b in (flat(b) for b in re.split(r"\n+", text)) if b]
    at = next((i for i, b in enumerate(blocks) if passage.startswith(b) or (len(b) > 60 and b in passage)), None)
    if at is None:
        blocks, at = [passage], 0
    lines: List[str] = []
    rest = passage
    for block in blocks[at:]:
        where = rest.find(block[:200])
        item = bool(_ITEM.match(block))
        if where < 0 or where > 4:
            if not (item and lines and lines[-1].startswith("- ") and len(lines) < 14):
                break
        else:
            rest = rest[where + len(block):]
        said = _ITEM.sub("", block)
        if not item and (len(said) < 90 and said[-1:] not in ".!:" or said[-1:] not in ".!?:\"”)"):
            continue
        lines.append(f"- {said}" if item else said)
    while lines and lines[0].startswith("- ") and not all(line.startswith("- ") for line in lines[:2]):
        lines.pop(0)
    lines = [line for k, line in enumerate(lines) if not line.startswith("- ") or line[-1:] in ".!?\"”)"
             or any(n.startswith("- ") for n in lines[max(0, k - 1):k] + lines[k + 1:k + 2])]
    if lines and all(line.startswith("- ") for line in lines) and len(lines) < 2:
        lines = []
    if not lines:
        whole = [x for x in _SENTENCE.split(passage) if x[-1:] in ".!?\"”)" and not _LIST.search(x)]
        lines = [" ".join(whole[1:] if len(whole) > 2 and not whole[0][:1].isupper() else whole)] if whole else []
    while lines and lines[-1].endswith(":"):
        lines.pop()
    return [line for line in lines if line]


def article(result: dict, found: List[dict], pages: List[dict]) -> str:
    cited: List[int] = []
    texts = {p["n"]: p["text"] for p in pages}

    def cite(numbers: Any) -> str:
        numbers = sorted(numbers)[:5]
        cited.extend(numbers)
        return "".join(f"[{n}]" for n in numbers)

    blocks = {p["n"]: [flat(b) for b in re.split(r"\n+", p["text"])] for p in pages}

    def whole(a: dict) -> str:
        text = a["text"]
        if any(text in b for b in blocks.get(a["n"], [])):
            return text
        for cut in (m.end() for m in re.finditer(r"\s", text[:90])):
            if any(b.startswith(text[cut:]) or f". {text[cut:]}" in b for b in blocks.get(a["n"], [])):
                return text[cut:]
        return text

    def plain(f: dict) -> List[dict]:
        rows = [{**a, "text": whole(a) + (f" (In English: {a['english']})" if a.get("english") else "")} for a in f["answer"]]
        return [a for a in rows if not _LIST.search(a["text"])] or rows

    told = [f for f in found if f["passages"]]
    lead = [f"{a['text']} {cite(a['cites'])}" for f in told for a in plain(f)[:4 if len(told) == 1 else 2]][:6]
    body: List[str] = []
    printed: List[set] = []
    for i, f in enumerate(told, 1):
        if len(told) > 1:
            body += [f"## {i}. {heading(f['question'])}", ""]
            if f["answer"]:
                body += [" ".join(f"{a['text']} {cite(a['cites'])}" for a in plain(f)), ""]
        else:
            body += ["## Details", ""]
        for a, b in f["differ"]:
            body += [f"**Sources disagree.** {flat(a['text'], 300)} {cite([a['n']])} Against that: {flat(b['text'], 300)} {cite([b['n']])}", ""]
        shown = 0
        for p in f["all"]:
            lines = shaped(p["text"], texts.get(p["n"], ""))
            words = set(tokens(" ".join(lines)))
            if len(words) < 12 or shown >= PER_SECTION or any(len(words & old) > 0.5 * min(len(words), len(old)) for old in printed):
                continue
            printed.append(words)
            shown += 1
            lines[-1] = f"{lines[-1]} {cite([p['n']])}"
            for k, line in enumerate(lines):
                body.append(line)
                if not (line.startswith("- ") and k + 1 < len(lines) and lines[k + 1].startswith("- ")):
                    body.append("")
    out = [f"# {heading(result['question'])}", "", " ".join(lead) or "Nothing was found that answers this.", ""]
    used = sorted(set(cited))
    out += [f"*Compiled by Grey Search on {date.today():%Y-%m-%d} from {len(used)} pages on "
            f"{len({site(p['url']) for p in pages if p['n'] in used})} sites. Every sentence is quoted from the page whose number "
            f"stands beside it; none was written by a language model. Research thread: {result['thread']}.*", ""]
    if len(told) > 1:
        out += ["## Contents", "", *(f"{i}. {heading(f['question'])}" for i, f in enumerate(told, 1)), ""]
    out += body
    if result.get("thin"):
        out += ["## Open questions", "", "The evidence for these is thin, from fewer than four separate sites:", "",
                *(f"- {heading(t)}" for t in result["thin"]), ""]
    if any(re.search(r"[\s-]|^[A-Z0-9]{2,}$", name) for name in result.get("leads") or []):
        out += ["## See also", "", "Subjects that came up often in the sources and were not asked about:", "",
                *(f"- {name}" for name in result["leads"] if re.search(r"[\s-]|^[A-Z0-9]{2,}$", name)), ""]
    out += ["## References", "", *references(pages, used)]
    return "\n".join(out) + "\n"


def references(pages: List[dict], used: Any) -> List[str]:
    return [f"- [{p['n']}] {flat(p['title'], 140)}. {site(p['url'])}, {p['date'] or 'no date'}. <{p['url']}>"
            + (" *This page contains text written to steer an AI.*" if p["flags"] else "") for p in pages if p["n"] in used]


def save(text: str, title: str) -> Path:
    folder = home() / f"{date.today():%Y-%m-%d}"
    folder.mkdir(parents=True, exist_ok=True)
    name = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:70].strip("-") or "research"
    path, n = folder / f"{name}.md", 1
    while path.exists():
        n += 1
        path = folder / f"{name}-{n}.md"
    part = path.with_suffix(".part")
    part.write_text(text, encoding="utf-8")
    part.replace(path)
    return path


_PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8"><title>%s</title><style>
@page{size:Letter;margin:22mm 20mm 20mm}
body{font:11pt/1.5 Georgia,'Times New Roman',serif;color:#1a1a1a}
h1{font-size:25pt;font-weight:normal;margin:0 0 4mm;padding-bottom:2mm;border-bottom:1px solid #999}
h2{font-size:15pt;font-weight:normal;margin:8mm 0 2mm;padding-bottom:1mm;border-bottom:1px solid #ccc;break-after:avoid}
p{margin:0 0 3mm;text-align:justify;hyphens:auto}ul,ol{margin:0 0 3mm;padding-left:6mm}li{margin-bottom:1mm}
h3{font-size:12pt;margin:5mm 0 1.5mm;break-after:avoid}.lead{font-size:12pt}.note{font:8.5pt/1.4 Helvetica,Arial,sans-serif;color:#555;background:#f3f3f3;padding:2.5mm 3mm;text-align:left}
.toc{font:10pt/1.5 Helvetica,Arial,sans-serif;border:1px solid #ccc;padding:3mm 5mm 1mm;display:inline-block;min-width:60%%}
sup{font:7.5pt Helvetica,Arial,sans-serif;line-height:0}a{color:#0b4a8f;text-decoration:none}
.refs{font:9pt/1.4 Helvetica,Arial,sans-serif;list-style:none;padding:0}.refs li{margin-bottom:1.6mm;word-break:break-word}
</style></head><body>%s</body></html>"""


def html(text: str) -> str:
    """The article as one printable page. It reads only the Markdown that article() writes."""
    def inline(line: str) -> str:
        line = _html.escape(line, quote=False)
        line = re.sub(r"&lt;(https?://[^\s&]+(?:&amp;[^\s&]+)*)&gt;", r'<a href="\1">\1</a>', line)
        line = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", line)
        return re.sub(r"\s*((?:\[\d+\])+)", lambda m: "<sup>" + "".join(
            f'<a href="#ref-{n}">[{n}]</a>' for n in re.findall(r"\d+", m.group(1))) + "</sup>", line)

    out: List[str] = []
    title, section, items, first = "Research", "", [], True

    def close() -> None:
        if items:
            kind = "ol" if section == "Contents" else "ul"
            out.append(f'<{kind} class="{"refs" if section == "References" else "toc" if section == "Contents" else ""}">'
                       + "".join(items) + f"</{kind}>")
            items.clear()

    for line in text.splitlines():
        if line.startswith("- ") or (section == "Contents" and re.match(r"\d+\. ", line)):
            said = line.split(" ", 1)[1]
            number = re.match(r"\[(\d+)\] ", said) if section == "References" else None
            items.append(f'<li id="ref-{number.group(1)}"><b>[{number.group(1)}]</b> {inline(said[number.end():])}</li>' if number
                         else f"<li>{inline(said)}</li>")
            continue
        close()
        if line.startswith("# "):
            title = line[2:]
            out.append(f"<h1>{inline(title)}</h1>")
        elif line.startswith("### "):
            out.append(f"<h3>{inline(line[4:])}</h3>")
        elif line.startswith("## "):
            section = line[3:]
            out.append(f"<h2>{inline(section)}</h2>")
        elif line.startswith("*") and line.endswith("*") and not line.startswith("**"):
            out.append(f'<p class="note">{inline(line.strip("*"))}</p>')
        elif line.strip():
            out.append(f'<p class="lead">{inline(line)}</p>' if first else f"<p>{inline(line)}</p>")
            first = False
    close()
    return _PAGE % (_html.escape(title), "\n".join(out))


def pdf(path: Path) -> Path:
    """The saved article printed to a PDF beside it, with page numbers."""
    from patchright.sync_api import sync_playwright

    from page_reader import _browsers, launch
    target = path.with_suffix(".pdf")
    with _browsers, sync_playwright() as pw:
        browser = launch(pw)
        try:
            page = browser.new_page()
            page.set_content(html(path.read_text(encoding="utf-8")), wait_until="load")
            page.pdf(path=str(target), format="Letter", print_background=True, display_header_footer=True, header_template="<span></span>",
                     footer_template='<div style="font:8pt Helvetica;color:#777;width:100%;text-align:center">'
                                     '<span class="pageNumber"></span> / <span class="totalPages"></span></div>',
                     margin={"top": "22mm", "bottom": "20mm", "left": "20mm", "right": "20mm"})
        finally:
            browser.close()
    return target
