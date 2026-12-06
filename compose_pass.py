#!/usr/bin/env python3
"""compose_pass.py - the cloud composition pass (owner 2026-11-30).

Raw captures are not readable output. This pass asks the cloud intern
(ollama :11600, glm or mistral lane, think:false) to write each report
section as coherent plain-English prose, constrained to the captured
facts. The intern may NOT invent: every sentence must carry the meaning
of a sourced fact; the source lists stay attached in the page builder.

Output: data/composed.json {section_title: [paragraphs]}.
Call once per report dir before report_build, or let report_build fall
back to the mechanical composition when no composed file exists.
"""
from __future__ import annotations

import json
import os
import pathlib
import re
import urllib.request

OLLAMA = "http://127.0.0.1:11600/api/chat"
MODELS = ("glm-5.3-flash:cloud", "glm-5.2:cloud", "mistral-large-4:cloud")

# Plain titles keyed by phase id (owner 2026-11-30, HARD: no phase codes
# anywhere in output, ever). Kept local so the composer has no import
# cycle with the engine.
PHASE_TITLES = {
    "P01": "Overview and the research job", "P02": "Coverage",
    "P03": "What it is and how it works", "P04": "Primary sources",
    "P05": "Key organizations", "P06": "Organizations in detail",
    "P07": "Key people", "P08": "History",
    "P09": "Market and alternatives", "P10": "Rules and requirements",
    "P11": "What practitioners say", "P12": "Documentation and tools",
    "P13": "Jobs and pay", "P14": "Learning paths",
    "P15": "Local details", "P16": "People in detail",
    "P18": "Numbers and data", "P19": "Where sources disagree",
    "P23": "Open gaps",
}


def clean_title(raw: str) -> str:
    """A phase id or a title never contains a P-code; the reader sees
    plain words only."""
    import re as _re
    title = PHASE_TITLES.get(str(raw), str(raw))
    title = _re.sub(r"\(P\d+\)|\bP\d+\b", "", title).strip(" :-")
    if not title:
        title = "Overview"
    return title[0].upper() + title[1:]


def compose_allowed() -> bool:
    """HEURISTICS FIRST (owner 2026-12-03): the cloud composition lane
    spends ollama :11600 tokens on every publish, so it is OPT-IN now.
    GREYSEARCH_ALLOW_COMPOSE=1 arms it; GREYSEARCH_NO_MODEL=1 (the standing
    kill switch llm_audit honours) always disarms it. With the lane off the
    publishers fall back to the deterministic extraction prose they already
    carry (NO-EMPTY-SECTION path), and the site build gate accepts that."""
    if str(os.environ.get("GREYSEARCH_NO_MODEL", "")).strip().lower() \
            in ("1", "true", "yes"):
        return False
    return os.environ.get("GREYSEARCH_ALLOW_COMPOSE", "").strip().lower() \
        in ("1", "true", "yes")


def _chat(prompt: str) -> str:
    for model in MODELS:
        body = json.dumps({
            "model": model,
            "messages": [{"role": "user", "content": prompt}],
            "stream": False, "think": False,
            "options": {"num_predict": 2048, "temperature": 0.3},
        }).encode()
        request = urllib.request.Request(OLLAMA, data=body,
                                         headers={"Content-Type":
                                                  "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=120) as resp:
                data = json.loads(resp.read().decode("utf-8", "ignore"))
            text = str((data.get("message") or {}).get("content") or "")
            text = re.sub(r"<think>.*?</think>", "", text,
                          flags=re.S).strip()
            if text and text.upper().strip() != "READY":
                return text
        except Exception:
            continue
    return ""


def compose_section(title: str, facts: list[dict],
                    topic: str = "") -> list[str]:
    """One section: plain guide prose from sourced facts only."""
    lines = []
    for i, fact in enumerate(facts[:26], 1):
        text = str(fact.get("text") or "").strip()
        if text and len(text) > 25 and not _garbage(text):
            lines.append(f"{i}. {text}")
    if not lines:
        return []
    prompt = (
        "You are writing ONE section of a factual research report on: "
        f"{topic or 'the captured topic'}. Section: {title}.\\n"
        "Write 2-3 short plain-English paragraphs ABOUT THIS TOPIC ITSELF that a person can read "
        "as a guide. Rules: every statement must come ONLY from these "
        "captured facts; no invention, no filler, do not mention that "
        "these are facts, do not write any list, no headings, no bullet "
        "points, no symbols like section signs, no phrase 'Executive "
        "Brief'. Facts:\\n" + "\\n".join(lines))
    text = _chat(prompt)
    if not text:
        return []
    paras = [re.sub(r"[*#§]", "", p).strip() for p in text.split("\n\n")]
    return [p for p in paras if 40 < len(p) < 900][:6]


def _garbage(text: str) -> bool:
    low = text.lower()
    return any(m in low for m in (
        "http error", "too many requests", "executive brief",
        "key passages", "truncated", "access denied", "assembled live",
        "search lanes", "scrape wall", "search coverage",
        "accepted pages", "time budget", "instance preflight",
        "preflight", "warnings", "research limitations",
        "run hit its", "unjudged", "unscraped", "coverage for this run",
        str(pathlib.Path.home()), ".md", "bytes", "byte file", "run report",
        "manifest", "guide at", "stored in the guides directory",
        "entry point is the"))


def compose_report(report_dir: pathlib.Path) -> dict:
    """Every section of the manifest, composed; writes data/composed.json."""
    if not compose_allowed():
        return {}
    manifest = {}
    mf = report_dir / "program-manifest.json"
    if mf.exists():
        manifest = json.loads(mf.read_text())
    section_src = report_dir / "report-sections.json"
    sections = {}
    if section_src.exists():
        sections = json.loads(section_src.read_text())
    titles = {pid: rec.get("title") or pid
              for pid, rec in (manifest.get("phases") or {}).items()}
    out = {}
    for pid, rec in sorted(sections.items()) or \
            sorted(manifest.get("phases", {}).items()):
        title = clean_title((rec or {}).get("title") or titles.get(pid) or pid)
        facts = rec.get("facts") or (manifest["phases"].get(pid, {})
                                     or {}).get("facts") or []
        composed = compose_section(title, facts,
                                   manifest.get("query") or "")
        if not composed:
            # NO EMPTY SECTIONS: when the cloud pass yields nothing, the
            # section still gets its captured sentences as plain prose
            # (nothing invented, nothing missing silently).
            keep = [str(f.get("text") or "").strip()
                    for f in facts
                    if len(str(f.get("text") or "")) > 60
                    and not _garbage(str(f.get("text") or ""))]
            if keep:
                blob = " ".join(keep[:12])
                composed = [blob[i:i + 800].strip()
                            for i in range(0, min(len(blob), 2400), 800)]
        if composed:
            out[title] = composed
    data = report_dir / "data"
    data.mkdir(parents=True, exist_ok=True)
    (data / "composed.json").write_text(json.dumps(out, indent=1,
                                                   ensure_ascii=False))
    return out


if __name__ == "__main__":
    import sys
    target = pathlib.Path(sys.argv[1] if len(sys.argv) > 1 else ".")
    result = compose_report(target)
    print(json.dumps({"dir": str(target),
                      "sections_composed": list(result),
                      "paragraphs": sum(len(v) for v in result.values())},
                     indent=1))


# ---------------- CHAPTER COMPOSITION (doctorate-depth guide pass) ----
def compose_chapter(title: str, facts: list, topic: str) -> list:
    """One chapter of the guide: 4-6 plain-English paragraphs ABOUT THE
    TOPIC ITSELF through this chapter's lens, every statement sourced
    from the chapter's captured facts. ALL facts may be used (chunked
    across calls); nothing invented, no lists or headings."""
    used = []
    for f in facts:
        t = str(f.get("text") or "").strip()
        if len(t) > 60 and not _garbage(t):
            used.append(t)
    if not used:
        return []
    paras: list[str] = []
    chunk = 30
    calls = max(1, (len(used) + chunk - 1) // chunk)
    for ci in range(calls):
        part = used[ci * chunk:(ci + 1) * chunk]
        prompt = (
            "You are writing one chapter of an exhaustive, doctorate-level "
            f"research guide on: {topic or 'the captured topic'}. "
            f"Chapter: {title}.\n"
            "Write 4-6 substantive plain-English paragraphs ABOUT THIS "
            "TOPIC through this chapter's lens: mechanisms, methods, "
            "numbers, trade-offs, disagreements among sources, and what "
            "a practitioner should conclude. Rules: every statement MUST "
            "come from the captured facts below; no invention; no "
            "filler; do not mention the facts; no lists, headings, "
            "numbers-as-section-codes, subsection symbols, or the phrase "
            "'Executive Brief'. Facts:\n"
            + "\n".join(f"{i+1}. {t[:340]}" for i, t in enumerate(part)))
        text = _chat(prompt)
        if text:
            for para in text.split("\n\n"):
                para = re.sub(r"[*#§]", "", para).strip()
                if 60 < len(para) < 1400:
                    paras.append(para)
    # NO-EMPTY-SECTION: when the cloud lane yields nothing, the chapter
    # still carries its captured sentences as plain grouped prose
    if not paras:
        blob = " ".join(used[:14])
        paras = [blob[i:i + 900].strip()
                 for i in range(0, min(len(blob), 2700), 900) if blob]
    return paras[:10]


def compose_all_chapters(report_dir) -> dict:
    """data/chapters.json (written by site_publish) -> composed chapter
    prose at data/composed-chapters.json. Keys are chapter titles only."""
    if not compose_allowed():
        return {}
    ch = report_dir / "data" / "chapters.json"
    if not ch.exists():
        return {}
    book = json.loads(ch.read_text())
    topic = str(book.get("topic") or "")
    out = {}
    for title, blk in (book.get("chapters") or {}).items():
        paras = compose_chapter(title, blk.get("facts") or [], topic)
        if paras:
            out[title] = paras
    oc = report_dir / "data" / "composed-chapters.json"
    tmp = oc.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(out, indent=1, ensure_ascii=False))
    tmp.replace(oc)
    return out
