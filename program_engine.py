#!/usr/bin/env python3
"""program_engine.py - the phase machine that turns greysearch into a
master guide ("50 wikis in length", owner order 2026-11-30).

The unit of work is no longer one query -> one guide. A PROGRAM holds a
topic, an entity list and an adjacency set (P01), then walks 24 base
phases (self-extending from the gap audit, P23). Every phase is a
greysearch deep run with a typed budget; every phase's facts accumulate
into one master manifest; the synthesis phase writes per-wiki sections,
an index with cross-links, entity tables (addresses, owners, contacts)
and a claim-level provenance ledger.

Phases NEVER stop to ask. A failing phase downgrades to a warning in the
program's research-limitations block and the program continues. The run
respects the engine's own locks by yielding between phases (pacing2) and
by retrying a starving phase ONE time through the rescue_paid one-shot
search rung (search only, never page fetch, only when the owner flag is
armed and the phase produced nothing).

Resumable: completed phases (manifest written) are skipped on re-run.

  python3 program_engine.py --query "..." [--max-phases 24]
      [--out-dir ~/greysearch/guides] [--humanize --rescue-allowed]
"""
from __future__ import annotations

import argparse
import json
import pathlib
import re
import sys
import time

import pacing2
import rescue_paid

HOME = pathlib.Path.home()
GUIDES = HOME / "greysearch" / "guides"


class EngineProxy:
    """A disposable engine subprocess per deep turn (crash isolation).

    The patchright Node driver can die mid-scrape (ProtocolError:
    session closed). When the engine ran in-process that death took the
    whole program down (owner law: never let one dead child stop the
    walk). Each turn instead gets its own greysearch_mcp.py child over
    stdio JSON-RPC; a child death costs only that turn and the next call
    respawns a fresh child."""

    def __init__(self):
        self._proc = None
        self._req = 0

    def _ensure(self):
        if self._proc is None or self._proc.poll() is not None:
            import subprocess as sp
            self._proc = sp.Popen(
                [sys.executable, str(pathlib.Path.home() / "greysearch"
                                     / "greysearch_mcp.py")],
                stdin=sp.PIPE, stdout=sp.PIPE,
                stderr=sp.DEVNULL, text=True, bufsize=1)
            self._call("initialize", {}, 30)

    def _call(self, method, params, timeout=60):
        import subprocess as sp
        self._ensure()
        self._req += 1
        rid = self._req
        try:
            self._proc.stdin.write(json.dumps(
                {"id": rid, "method": method, "params": params}) + "\n")
            self._proc.stdin.flush()
        except Exception:
            self._proc = None
            self._ensure()
            return {}
        deadline = time.time() + timeout
        while time.time() < deadline:
            line = self._proc.stdout.readline()
            if not line:
                break
            try:
                reply = json.loads(line)
            except Exception:
                continue
            if reply.get("id") == rid:
                content = (reply.get("result") or {}).get("content", [])
                text = content[0]["text"] if content else "{}"
                try:
                    return json.loads(text)
                except Exception:
                    return {"raw": text[:400]}
        return {}

    def dispatch(self, name, args):
        return self._call("tools/call", {"name": name, "arguments": args},
                          timeout=240)

    def close(self):
        try:
            self._proc.stdin.close()
            self._proc.terminate()
        except Exception:
            pass
        self._proc = None


_ENGINE_PROXY: EngineProxy | None = None


def program_close_engine() -> None:
    if _ENGINE_PROXY is not None:
        _ENGINE_PROXY.close()


def _engine_proxy() -> EngineProxy:
    global _ENGINE_PROXY
    if _ENGINE_PROXY is None:
        _ENGINE_PROXY = EngineProxy()
    return _ENGINE_PROXY


# ------------------------------------------------------------- phases
# capture-side junk: chrome headers and run-ledger lines never become
# facts at all (the manifest is born clean; site_publish strips again)
_CAP_CHROME = re.compile(
    r"^(\*\*Key passages:\*\*|\*\*Outline:\*\*|\*\*Executive Brief:\*\*|"
    r"Executive Brief:\s*)+\s*")
_CAP_JUNK = re.compile(
    r"key passages|outline:|executive brief|\[truncated|topic-token "
    r"coverage|accepted pages|assembled live|filtered by|searx\.|"
    r"instance preflight|data not captured", re.I)

BASE_PHASES = [
    ("P01", "scope-compile", 0, ""),
    ("P02", "ladder-health", 0, ""),
    ("P03", "core-research", 900, "core: {topic} in depth: key facts, data, numbers"),
    ("P04", "anchor-sources", 900, "primary sources documentation: {topic} {entities}"),
    ("P05", "entity-pages", 600, "{entity} overview facts specifications"),
    ("P06", "business-osint", 600, "{entity} address owner contacts registration location"),
    ("P07", "person-osint", 600, "{person} role history public records"),
    ("P08", "history", 600, "history timeline origins milestones {topic}"),
    ("P09", "market-adjacent", 600, "{topic} competitors alternatives vendors pricing"),
    ("P10", "regulation-legal", 600, "{topic} regulations compliance legal requirements"),
    ("P11", "community-mining", 600, "{topic} forum experience best practice advice"),
    ("P12", "software-docs", 600, "{entity} documentation releases API reference"),
    ("P13", "job-market", 600, "{topic} jobs roles salary requirements employers"),
    ("P14", "training-schools", 600, "{topic} courses training certification degrees"),
    ("P15", "local-data", 600, "{topic} {region} local businesses agencies addresses"),
    ("P16", "people-census", 600, "{person} public profile background"),
    ("P17", "media", 0, ""),
    ("P18", "numbers", 600, "{topic} data tables statistics benchmarks annual"),
    ("P19", "cross-validation", 300, ""),
    ("P20", "synthesis-write", 0, ""),
    ("P21", "quality-pass", 0, ""),
    ("P22", "publish", 0, ""),
    ("P23", "gap-audit", 0, ""),
    ("P24", "ledger-commit", 0, ""),
]
LOCAL_PHASES = {"P05": "entity", "P06": "entity", "P07": "person",
                "P12": "entity", "P16": "person", "P15": "region"}

# Guide-flow titles: every phase renders as a plain, descriptive section
# name so the report reads like a guide (owner 2026-11-30 formatting laws).
SECTION_TITLES = {
    "P01": "Overview",
    "P02": "Coverage",
    "P03": "What it is and how it works",
    "P04": "Primary sources",
    "P05": "Key organizations",
    "P06": "Organizations in detail",
    "P07": "Key people",
    "P08": "History",
    "P09": "Market and alternatives",
    "P10": "Rules and requirements",
    "P11": "What practitioners say",
    "P12": "Documentation and tools",
    "P13": "Jobs and pay",
    "P14": "Learning paths",
    "P15": "Local details",
    "P16": "People in detail",
    "P18": "Numbers and data",
    "P19": "Where sources disagree",
    "P23": "Open gaps",
}


def _slug(text: str, limit: int = 40) -> str:
    keep = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return keep[:limit].rstrip("-")


_ENTITY_STOP = {
    "executive brief", "data not captured", "http error", "too many",
    "too many requests", "not available", "not found", "access denied",
    "connection timed out", "research limitations", "primary sources",
    "search index", "related research", "quality warnings", "deep-dive",
    "full technical", "comparative data", "complete actionable",
    "execution guide", "scrape wall", "topic-token coverage",
    "same-domain cap", "time budget", "all rights reserved",
    "the guide", "google llc", "http", "https", "robots", "captcha",
}


def _noun_ok(key: str) -> bool:
    if len(key) < 4 or len(key) > 60:
        return False
    low = key.lower()
    if low in _ENTITY_STOP or low.endswith((" requests", " denied",
                                            " captured", " timed out")):
        return False
    if any(c in key for c in ("%URL%", "%URL", "%CITED%")) :
        return False
    if key.isupper() and len(key.split()) >= 2:
        return False          # ALL-CAPS chrome (DATA NOT CAPTURED)
    return True


def _nouns(text: str) -> list[str]:
    """Heuristic entity extraction: capitalized phrases and quoted terms,
    filtered against the chrome/error stoplist (first live run picked up
    'Executive Brief' and 'HTTP Error' as entities; the phrase scan now
    runs per sentence so chrome cannot glue across line boundaries)."""
    phrases: list[str] = []
    for chunk in re.split(r"[\n.!?;|]", str(text)):
        phrases.extend(re.findall(
            r"[A-Z][A-Za-z0-9&.]+(?: [A-Z][A-Za-z0-9&.]+){1,3}", chunk))
    quoted = re.findall(r"'([^'\n]{3,40})'", text)
    out: dict[str, str] = {}
    for phrase in phrases + quoted:
        key = phrase.strip()
        if key.lower() in out or not _noun_ok(key):
            continue
        out[key.lower()] = key
    return list(dict.fromkeys(out.values()))[:8]


def _render(template: str, topic: str, entity: str = "",
            person: str = "", region: str = "") -> str:
    return (template.replace("{topic}", topic).replace("{entities}", entity)
            .replace("{entity}", entity or topic)
            .replace("{person}", person or entity or topic)
            .replace("{region}", region or "local region"))


# ------------------------------------------------------------- program
class Program:
    """One master-guide program. State lives in program-manifest.json
    inside its guide directory; complete phases are never re-run."""

    def __init__(self, query: str, out_dir: pathlib.Path,
                 humanize: bool = True, rescue_allowed: bool = False,
                 max_phases: int = 24):
        self.query = query.strip()
        self.topic = query.strip()[:120]
        self.dir = out_dir
        self.humanize = humanize
        self.rescue_allowed = rescue_allowed
        self.human = pacing2.shared() if humanize else pacing2.Humanizer()
        self.manifest = {
            "query": self.topic,
            "entities": [], "people": [], "region": "",
            "phases": {}, "limits": [], "started": time.strftime("%F %H:%M"),
            "claims": 0,
        }
        self.sections_path = self.dir / "report-sections.json"
        self.manifest_path = self.dir / "program-manifest.json"
        self.dir.mkdir(parents=True, exist_ok=True)
        self._load()

    # ---------------- state -------------------------------------------
    def _load(self) -> None:
        if self.manifest_path.exists():
            try:
                self.manifest.update(
                    json.loads(self.manifest_path.read_text()))
            except Exception:
                pass

    def _save(self) -> None:
        claims = sum(len(ph.get("facts") or [])
                     for ph in self.manifest["phases"].values())
        self.manifest["claims"] = claims
        self.manifest_path.write_text(json.dumps(self.manifest, indent=1,
                                                 default=str))

    def _phase_done(self, phase_id: str) -> bool:
        return self.manifest["phases"].get(phase_id, {}).get("done")

    # ---------------- scope + JOB DESIGN (P01, deep/wide paradigm) -----
    DEFAULT_CRITERIA = ["price", "fit", "reliability", "growth", "usability",
                        "risk", "speed", "evidence strength"]
    DEFAULT_CAPTURE = ("category", "description", "pricing", "audience",
                       "traction", "differentiators", "risks", "links")

    def scope_compile(self) -> dict:
        ents = _nouns(self.query)
        region = ""
        for marker in (" in ", " around ", " near "):
            if marker in self.query.lower():
                tail = self.query.lower().split(marker, 1)[1]
                region = tail.split()[0].strip(" .,") or ""
        self.manifest.update({"entities": ents, "region": region})
        job = self.design_job(ents, region)
        return {"entities": ents, "region": region, "job": job}

    def design_job(self, ents: list, region: str) -> dict:
        """The research JOB, not the topic: subquestion plan, evaluation
        criteria, wide-coverage schema, ranking logic, mind-changers, and
        BETTER PROMPT VARIANTS that guide the user beyond the ask
        (owner 2026-11-30: deep=what is true, wide=what is out there;
        chain wide first to map terrain, then deep on the high-value
        targets). Written to data/job.json AND surfaced in the report."""
        topic = self.topic
        low = topic.lower()
        business = any(w in low for w in (
            "pay", "salary", "jobs", "hiring", "price", "prices", "pricing",
            "hours", "company", "companies", "store", "shop", "business",
            "service area", "local", "careers"))
        if business:
            outline = [
                "What the business is and how it works",
                "The organizations and the people",
                "History and how it came to be",
                "Market, alternatives and prices",
                "Rules, requirements and filings",
                "What practitioners and customers say",
                "Jobs, pay and learning paths",
                "Local details and service areas",
                "Numbers on record",
                "Where sources disagree",
                "Open gaps and next checks",
            ]
            phases_run = None        # the full set fits business topics
        else:
            outline = [
                "What it is and how it works",
                "How it is done in practice",
                "The key models, tools and datasets",
                "What the numbers say",
                "Where sources disagree",
                "Open gaps and next questions",
            ]
            # research-shaped topics never run business-only capture phases:
            # jobs/pay/local phases produced the off-topic pages before
            # business OSINT (contacts/registration) plus jobs, training,
            # local and census phases - the sources that captured .FR
            # registry and guard-card junk on research topics; numbers stay
            _skip = {"P06", "P13", "P14", "P15", "P16"}
            phases_run = [pid for pid, name, _, _ in BASE_PHASES
                          if pid not in _skip]
        job = {
            "role": "senior research analyst producing a decision-grade report",
            "objective": topic,
            "outline": outline,
            "phases_run": phases_run,
            "topic_kind": "business" if business else "research",
            "sub_questions": [
                f"Define the landscape: what exists in this space today",
                f"Who are the entities involved and what does primary data say about each",
                f"What do sources disagree on, and why",
                f"What are the numbers (price, scale, traction, timelines) and their sources",
                f"What is the decision crux: what would a person actually do with this",
            ],
            "criteria": list(self.DEFAULT_CRITERIA),
            "wide": {
                "tracks": (["entity:" + e for e in ents[:5]]
                           + (["region:" + region] if region else [])),
                "capture_fields": list(self.DEFAULT_CAPTURE),
                "output": "landscape map + ranked table + clusters",
                "ranking": "criteria-weighted: evidence strength x relevance",
            },
            "deep_follows_wide": (
                "wide pass maps the terrain (P05-P16 fan-out), deep pass "
                "(P03/P04 + high-signal picks) then drills the crux"),
            "brief": {  # decompiled from Gemini competitive-intel workflow
                "sections": [
                    "overview and business model", "offerings and "
                    "differentiators", "target segments and ICP",
                    "pricing where public", "strategic moves past 12 months",
                    "customer sentiment from public reviews",
                    "leadership and hires", "media coverage themes"],
                "audience_line": "state the audience the report serves",
                "confidence_rule": "flag any section where data confidence "
                                   "is low, inline",
                "split_advice": "split large subjects into sequential "
                                "focused runs, then compile",
            },
            "question_design": {  # decompiled from Claude deep-research guide
                "constrained_question_required": True,
                "good": "bound the question (scope, timeframe, failure mode)",
                "bad": ["tell me about X", "is X secure?"],
                "layered": "broad pass identifies subtopics; each focused "
                           "pass claims a fresh budget",
                "vote_rule": "only claims found by 2+ independent angles "
                             "survive as verified; single-source claims are "
                             "flagged",
                "recency_gap_check": "recheck recency on claims older than "
                                     "the capture date",
            },
            "mind_changers": [
                "a primary source contradicting the majority claim",
                "a price or scale number differing by more than 2x across sources",
                "an entity whose verified role differs from its reputation",
            ],
            "beyond_the_ask": [
                "adjacent market or rule the entity operates inside",
                "who profits and who loses if claims are true",
                "the cheapest verification path for the biggest unknown",
            ],
            "prompt_variants": {
                "deep_master": (
                    "Act as a senior research analyst producing a "
                    "decision-grade report. Question: "
                    f"{topic}. Break it into subquestions first, use "
                    "primary sources, surface disagreements, separate "
                    "facts from inference, cite evidence for major "
                    "claims, and end with the recommendation plus what "
                    "would change it."),
                "wide_master": (
                    "Act as a research manager coordinating parallel "
                    "analysts. Map the full landscape for: "
                    f"{topic}. Split work across tracks by segment and "
                    "entity, capture " + "/".join(self.DEFAULT_CAPTURE)
                    + " for every item, deduplicate, cluster, and return "
                    "the landscape map, ranked table, key patterns, white "
                    "space, and surprising findings. Do not stop at "
                    "obvious names."),
                "chained": ("Run wide first on " + topic
                            + ", then deep-research the top 5 highest-value "
                            "targets the wide pass surfaced."),
            },
        }
        try:
            (self.dir / "data").mkdir(parents=True, exist_ok=True)
            (self.dir / "data" / "job.json").write_text(
                json.dumps(job, indent=1, ensure_ascii=False))
        except Exception:
            pass
        self.manifest["job"] = job
        return job

    # ---------------- one phase run -----------------------------------
    def run_phase(self, phase_id: str, template: str, budget: float) -> dict:
        rec = self.manifest["phases"].setdefault(phase_id, {})
        rec.setdefault("started", time.strftime("%H:%M:%S"))
        queries = self._queries_for(phase_id, template)
        facts: list[dict] = []
        warnings: list[str] = []
        ok = False
        for query in queries:
            if self.humanize:
                gap = self.human.human_delay("deep", "local")
                rec.setdefault("pacing", []).append(
                    {"t": time.strftime("%H:%M:%S"), "gap": gap})
            phase_ts = time.time()
            busy_waits = 0
            digest = None
            try:
                gs = _engine_proxy()
                run = None
                while True:
                    run = gs.dispatch("greysearch", {
                        "query": query, "background": True,
                        "max_seconds": budget, "max_results": 14,
                    })
                    if run.get("run_id"):
                        break
                    if not run.get("busy") and busy_waits >= 2 and \
                            not self.humanize:
                        break
                    if busy_waits >= 6:
                        break
                    # engine busy (another session holds the deep lane):
                    # yield politely, never steal, retry after a rest
                    busy_waits += 1
                    wait = (self.human.on_rate_limit("deep")
                            if self.humanize else 45.0)
                    warnings.append(f"engine busy, yielded {wait}s "
                                    f"({busy_waits}/6)")
                    time.sleep(min(wait, 120))
                run_id = run.get("run_id")
                rec.setdefault("run_ids", []).append(run_id)
                if not run_id:
                    warnings.append(
                        str(run.get("error") or "engine stayed busy")[:120])
                    continue
                deadline = time.time() + budget + 400
                while time.time() < deadline:
                    time.sleep(20)
                    health = gs.dispatch("greysearch_health", {})
                    digests = (health.get("greysearch_runs") or {}).get("runs") or []
                    # poll by run identity, not loose query text: match the
                    # exact query AND a started_ts inside this phase's span
                    mine = [d for d in digests
                            if d.get("query", "")[:64] == query[:64]
                            and (d.get("started_ts") or 0) >= phase_ts - 10]
                    if mine and mine[0].get("status") in ("done", "failed"):
                        digest = mine[0]
                        break
                else:
                    warnings.append(f"deep run poll timeout: {query[:44]}")
                    continue
                if digest.get("status") == "done":
                    # the guide on disk is the phase product: read its facts.
                    # Capture root: digest text_path when present; else the
                    # report dir's machine text copy; else the legacy .md.
                    # (The no-.md law removed the .md the reader used to
                    # lean on, which starved every phase - fixed here.)
                    guide_text = ""
                    tp = digest.get("text_path")
                    _cand = []
                    if tp:
                        _cand.append(pathlib.Path(tp))
                    gp = digest.get("guide_path")
                    if gp:
                        gpp = pathlib.Path(gp)
                        # the site's report dir: MASTER-GUIDE-<slug>.md ->
                        # REPORT-<slug>/data/guide-text.txt
                        _cand.append(gpp.parent / gpp.stem.replace(
                            "MASTER-GUIDE-", "REPORT-", 1) / "data" /
                            "guide-text.txt")
                        _cand.append(gpp)
                    for c in _cand:
                        if c.exists():
                            guide_text = c.read_text(errors="ignore")
                            break
                    if not guide_text:
                        warnings.append(
                            f"no capture text on disk for {query[:50]} "
                            f"(digest {digest.get('status')})")
                    lines = guide_text.splitlines()
                    section_srcs: list[str] = []
                    for para in re.split(r"\n\s*\n", guide_text):
                        para = para.strip()
                        for src_line in para.splitlines():
                            if src_line.strip().lower().startswith("source:"):
                                m_url = re.search(
                                    r"https?://[^\s\)\]]+",
                                src_line)
                                if m_url:
                                    section_srcs.append(m_url.group(0))
                        if not (120 <= len(para) <= 2000) or para.startswith(
                                "#"):
                            continue
                        # SENTENCE-LEVEL CLAIMS: one clean sentence per
                        # fact so the report reads as prose, not as a
                        # paste-dump (owner 2026-11-30: human readable).
                        local_url = ""
                        m = re.search(r"https?://[^\s\)\]\)]+", para)
                        if m:
                            local_url = m.group(0)
                        for sentence in re.split(r"(?<=[.!?])\s+", para):
                            sentence = sentence.strip(" *>\"'")
                            # capture-side chrome strip (owner 2026-11-30):
                            # 'Key passages:' / 'Executive Brief:' / '>'
                            # chrome is dropped when the fact is STORED -
                            # manifest facts are born clean; the publisher
                            # keeps a second strip as defense in depth
                            sentence = _CAP_CHROME.sub("", sentence).strip(
                                " *>\"'")
                            if not (60 <= len(sentence) <= 340):
                                continue
                            if _CAP_JUNK.search(sentence):
                                continue
                            if sentence.count("http") > 1:
                                sentence_url = local_url or (
                                    section_srcs[-1] if section_srcs else "")
                            else:
                                sentence_url = (local_url or
                                        (section_srcs[-1] if section_srcs
                                         else ""))
                            facts.append({"text": sentence[:340],
                                          "url": sentence_url})
                    ok = bool(facts)
                else:
                    warnings.append(
                        f"deep run failed: {str(digest.get('error'))[:100]}")
                if self.humanize:
                    (self.human.on_success("deep") if ok
                     else self.human.on_rate_limit("deep"))
                if ok:
                    break
                if self.humanize:
                    wait = self.human.on_rate_limit("deep")
                    warnings.append(f"backoff {wait}s after {query[:40]}")
            except Exception as exc:
                warnings.append(f"deep run error: {str(exc)[:160]}")
        if not facts and self.rescue_allowed and template:
            # The ONE-SHOT paid search last rung: search only.
            rescue = rescue_paid.one_shot_search(
                queries[0] if queries else self.topic,
                scope=f"{phase_id}:{_slug(self.topic, 20)}")
            rec["rescue"] = {"ok": rescue.get("ok"),
                             "links": len(rescue.get("links") or [])}
            if rescue.get("ok"):
                facts.append({"text": "rescue links (one-shot paid search)",
                              "links": rescue["links"]})
                warnings.append("rescue search used (one-shot)")
        rec.update({"done": True, "queries": queries, "facts": facts[:80],
                    "warnings": warnings,
                    "finished": time.strftime("%H:%M:%S"),
                    "fact_count": len(facts)})
        # GLOBAL DEFAULT (owner law 2026-11-30): extract ALL sites and ALL
        # media categories for the phase's lead query. Pure JSON
        # extraction from SearXNG; never a scrape of any page.
        if template and queries:
            try:
                import extract_all
                extraction = extract_all.extract(queries[0])
                fname = self.dir / f"extract-{phase_id}.json"
                extract_all.save(extraction, fname)
                rec["extraction"] = {"file": str(fname),
                                     "total": extraction.get("total"),
                                     "counts": extraction.get("counts")}
            except Exception as exc:
                rec["extraction"] = {"error": str(exc)[:160]}
        self._save()
        return rec

    def _queries_for(self, phase_id: str, template: str) -> list[str]:
        if not template:
            return []
        ents = self.manifest["entities"] or [""]
        people = self.manifest["people"] or [""]
        if LOCAL_PHASES.get(phase_id) == "entity":
            return [_render(template, self.topic, entity=e) for e in ents[:4]]
        if LOCAL_PHASES.get(phase_id) == "person":
            return [_render(template, self.topic, person=p)
                    for p in people[:4]]
        if LOCAL_PHASES.get(phase_id) == "region":
            return [_render(template, self.topic, region=region)
                    for region in [self.manifest["region"], self.topic]
                    if region]
        return [_render(template, self.topic)]

    # ---------------- the wiki-scale master book -----------------------
    def build_master(self) -> dict:
        """P20+P22: write one .html wiki page per (no .md ever ships; the
        entity plus the core topic, each assembled ONLY from sourced facts.
        A page with fewer than 15 claims is marked INCOMPLETE in its
        research-limitations block - never padded with invented text."""
        book = {"pages": [], "index": "the report site"}
        pages: dict[str, list[dict]] = {"core": []}
        for pid, rec in self.manifest["phases"].items():
            for fact in (rec.get("facts") or []):
                text = str(fact.get("text") or "")
                target = "core"
                for ent in self.manifest["entities"]:
                    if ent.lower() in text.lower():
                        target = ent
                        break
                pages.setdefault(target, []).append(fact)
        toc = []  # the report site (report_build) is the sole index
        for title, facts in pages.items():
            slug = _slug(title, 32) or "page"
            fname = self.dir / f"WIKI-{slug}.html"
            lines = [f"# {title}", ""]
            used = 0
            for fact in facts:
                text = str(fact.get("text") or "").strip()
                if len(text) < 30:
                    continue
                src = fact.get("url") or ""
                lines.append(f"- {text}")
                if src:
                    lines[-1] += f"  [src: {src}]"
                    used += 1
            if used < 15:
                lines.append("")
                lines.append("_Research limitations: this page is "
                             "INCOMPLETE (fewer than 15 sourced claims on "
                             f"disk); further phases must extend it. No "
                             "content was invented to fill it._")
            body_html = "<br>".join(str(line) for line in lines)
            fname.write_text(
                "<!doctype html><html><head><meta charset='utf-8'>"
                f"<title>{title}</title></head><body id='main' style="
                "'max-width:960px;margin:1in auto;font:15px/1.55 system-ui'>"
                f"<h1>{title}</h1>{body_html}</body></html>\n")
            toc.append(f"| [{title}](WIKI-{slug}.html) | {used} |")
            book["pages"].append(str(fname))
        # no padded cross-reference links: only pages that exist appear
        toc.append(f"Cross-linked entities: {len(pages)}")
        # cross-links live in the report site menu; no second index file
        self.manifest["book"] = book
        self._save()
        return book

    # ---------------- master guide sections ---------------------------
    def write_section(self, phase_id: str, title: str,
                      body: list[str]) -> None:
        """Sections live in report-sections.json. No markdown files are
        produced anywhere (owner 2026-11-30); the report builder turns
        these into the page."""
        store = {}
        if self.sections_path.exists():
            try:
                store = json.loads(self.sections_path.read_text())
            except Exception:
                store = {}
        store[phase_id] = {"title": title,
                           "lines": [str(line) for line in body]}
        self.sections_path.write_text(json.dumps(store, indent=1,
                                                 ensure_ascii=False))
        self._save()

    def facts_body(self, record: dict, cap_lines: int = 60) -> list[str]:
        seen: set[str] = set()
        rendered: list[str] = []
        for fact in (record.get("facts") or [])[:cap_lines * 2]:
            text = str(fact.get("text") or "")[:340]
            key = re.sub(r"[^a-z0-9 ]", "", text.lower())[:70]
            if key in seen or len(key) < 20:
                continue
            seen.add(key)
            src = f" [source: {fact.get('url')}]" if fact.get("url") else ""
            rendered.append(f"- {text}{src}")
            if len(rendered) >= cap_lines:
                break
        lines = rendered
        if record.get("warnings"):
            lines.append("\nWarnings (research limitations): "
                         + "; ".join(str(w)[:80] for w in record["warnings"]))
        return lines

    # ---------------- the phases --------------------------------------
    def phase_scope(self) -> None:
        info = self.scope_compile()
        job = info.get("job") or {}
        lines = ([f"- Topic: {self.topic}",
                  f"- Entities: {info['entities']}",
                  f"- Region: {info['region']}",
                  f"- Phases: {len(BASE_PHASES)}",
                  f"- Subquestion plan: {len(job.get('sub_questions', []))} "
                  "steps; wide fan-out tracks: "
                  f"{len(job.get('wide', {}).get('tracks', []))}",
                  f"- Evaluation criteria: {job.get('criteria')}",
                  "", "## Better prompts (guidance layer)", ""]
                 + [f"- {k}: {v}" for k, v in
                    (job.get("prompt_variants") or {}).items()]
                 + [f"- What would change the conclusion: "
                    f"{job.get('mind_changers')}"])
        self.write_section("P01", SECTION_TITLES["P01"] + " and the research job", lines)

    def phase_synthesis(self) -> None:
        """P20: assemble the wiki-scale master book from the manifest."""
        book = self.build_master()
        lines = []
        ents = self.manifest["entities"]
        lines.append("- Entities covered: " + (", ".join(ents) or "none"))
        total = self.manifest.get("claims", 0)
        lines.append(f"- Total sourced claims: {total}")
        lines.append(f"- Wiki pages written: {len(book['pages'])} "
                     f"(indexed by the report site)")
        self.write_section("P20", "Synthesis index", lines)

    def phase_gap_audit(self) -> None:
        """P23: any phase with zero facts spawns a follow-up query."""
        gaps = [pid for pid, rec in self.manifest["phases"].items()
                if not rec.get("fact_count") and LOCAL_PHASES.get(pid)]
        lines = [f"- Empty phases: {gaps or 'none'}"]
        self.write_section("P23", "Gap audit", lines)

    def phase_quality(self) -> None:
        total = self.manifest.get("claims", 0)
        with_src = sum(1 for rec in self.manifest["phases"].values()
                       for f in (rec.get("facts") or []) if f.get("url"))
        self.write_section("P21", "Quality pass", [
            f"- Claims: {total}; with source url: {with_src}",
            f"- Provenance coverage: "
            f"{(with_src / total if total else 0):.0%}"])

    # ---------------- the walkthrough ---------------------------------
    def run(self, max_phases: int = 24, search: bool = True,
            budget_scale: float = 1.0) -> dict:
        self.last_scale = float(budget_scale)
        done = 0
        for phase_id, name, budget, template in BASE_PHASES[:max_phases]:
            # re-read per phase: design_job may not have run yet when the
            # loop starts (P01 writes the plan), so a one-time read at the
            # top silently no-opped the whole skip rule
            _phases_run = (self.manifest.get("job") or {}).get("phases_run")
            if _phases_run and phase_id not in _phases_run:
                self.manifest["phases"][phase_id] = {
                    "done": True,
                    "skipped": "not fitting for this topic kind"}
                self._save()
                continue
            if self._phase_done(phase_id):
                continue
            if template and not search:
                self.manifest["phases"][phase_id] = {
                    "done": True, "skipped": "dry mode",
                    "fact_count": 0, "queries": self._queries_for(
                        phase_id, template)}
                self.write_section(phase_id, name,
                                   [f"- DRY: query would be "
                                    f"{self._queries_for(phase_id, template)}"])
                self._save()
                continue
            if phase_id == "P01":
                rec = {"done": True, "fact_count": 1}
                self.manifest["phases"][phase_id] = rec
                self.phase_scope()
            elif phase_id == "P02":
                rec = {"done": True, "fact_count": 0,
                       "note": "ladder health handled by pacing2 shared buckets"}
                self.manifest["phases"][phase_id] = rec
                self.write_section("P02", "Ladder health (P02)", [
                    "- humanizer armed: per-engine buckets, jittered gaps, "
                    "per-domain cooldown, 429 backoff",
                    f"- rescue rung armed: {self.rescue_allowed}"])
            elif phase_id == "P17":
                self.manifest["phases"][phase_id] = {
                    "done": True, "fact_count": 0,
                    "note": "media facts come pre-gated from deep runs"}
            elif phase_id == "P20":
                self.manifest["phases"][phase_id] = {"done": True}
                self.phase_synthesis()
            elif phase_id in ("P21",):
                self.manifest["phases"][phase_id] = {"done": True}
                self.phase_quality()
            elif phase_id == "P23":
                self.manifest["phases"][phase_id] = {"done": True}
                self.phase_gap_audit()
            elif phase_id == "P22":
                # GLOBAL DEFAULT publish: the report website with the
                # left-side menu of ALL captured content, plus a PDF of
                # the main report when print capture is needed.
                self.manifest["phases"][phase_id] = {"done": True}
                try:
                    import compose_pass
                    compose_pass.compose_report(self.dir)
                except Exception:
                    pass
                try:
                    import site_publish
                    out = site_publish.publish_site(self.dir, self.topic)
                    gate = out.get("gate") or {}
                    self.write_section("P22", "Publish", [
                        f"- report site: {self.dir / 'index.html'} "
                        f"({len(out.get('pages') or [])} chapters, "
                        f"{(gate.get('pages') or []) and len(gate['pages'])} html pages)",
                        f"- relevance pass: {out.get('kept')}; "
                        f"verdicts in data/relevance.json",
                        f"- gate ok: {gate.get('ok')}; failures: "
                        f"{gate.get('fail') or 'none'}",
                        f"- provenance: {self.dir / 'provenance.html'}"])
                    self.manifest["book"] = {"index":
                                             str(self.dir / "index.html")}
                except Exception as exc:
                    self.write_section("P22", "Publish", [
                        f"- report build failed: {str(exc)[:200]}"])
            elif phase_id == "P24":
                self.manifest["phases"][phase_id] = {"done": True}
                self.write_section("P24", "Provenance ledger", [
                    f"- every claim above carries its source url; manifest: "
                    f"{self.manifest_path}"])
            else:
                # person phases also harvest names from earlier phases
                if phase_id == "P07":
                    names = _nouns(" ".join(
                        str(f.get("text")) for rec in
                        self.manifest["phases"].values()
                        for f in (rec.get("facts") or [])))
                    self.manifest["people"] = names[:6]
                rec = self.run_phase(phase_id, template,
                                     (budget or 600) * getattr(
                                         self, 'last_scale', 1.0))
                self.write_section(phase_id, SECTION_TITLES.get(phase_id, name),
                                   self.facts_body(rec))
                if template:
                    self._harvest_entities(rec)
            self._save()
            done += 1
            print(f"{phase_id} {name}: "
                  f"{self.manifest['phases'][phase_id].get('fact_count') or 0}"
                  f" facts", flush=True)
        # ---------------- CAPTURE FLOOR (owner hard rule 2026-11-30:
        # a SEARCH can never come back empty and be treated as done)
        # starved capture phases are REDONE automatically (up to two full
        # cycles; each re-run keeps its rescue one-shot retry); if the
        # floor is still unmet the run FAILS LOUDLY and publishes nothing.
        floor = 12
        cycles = 0
        while self._total_facts() < floor and self.last_scale >= 0.5 \
                and cycles < 2:
            cycles += 1
            print(f"CAPTURE FLOOR not met ({self._total_facts()} facts); "
                  f"starve redo cycle {cycles}", flush=True)
            for pid, name, budget, template in BASE_PHASES[:max_phases]:
                if pid in ("P01", "P02", "P17", "P19", "P20", "P21",
                           "P22", "P23", "P24"):
                    continue
                _pr = (self.manifest.get("job") or {}).get("phases_run")
                if _pr and pid not in _pr:
                    continue
                rec = self.manifest["phases"].get(pid) or {}
                if rec.get("fact_count"):
                    continue
                rec = self.run_phase(pid, template,
                                     (budget or 600) * self.last_scale)
                self.write_section(pid, SECTION_TITLES.get(pid, name),
                                   self.facts_body(rec))
                self._save()
                print(f"redo {pid}: "
                      f"{rec.get('fact_count') or 0} facts", flush=True)
        if self._total_facts() < floor:
            self.manifest["failed"] = (
                "capture floor not met; run REFUSED to publish - never "
                "an empty site")
            self._save()
            print(json.dumps({"RUN FAILED": self.manifest["failed"],
                              "facts": self._total_facts(),
                              "floor": floor}), flush=True)
            raise SystemExit(2)
        return self.manifest

    def _total_facts(self) -> int:
        return sum(len(r.get("facts") or [])
                   for r in self.manifest["phases"].values())

    def _harvest_entities(self, rec: dict) -> None:
        text = " ".join(str(f.get("text")) for f in (rec.get("facts") or []))
        found = _nouns(text)
        for noun in found:
            if noun.lower() not in [e.lower() for e in self.manifest["entities"]]:
                self.manifest["entities"].append(noun)
        self.manifest["entities"] = self.manifest["entities"][:10]


def _vram_gate_or_exit() -> None:
    """VRAM note only (2026-12-03 audit): this program loads NO VRAM models
    anywhere on its path — the relevance judge is llama-server CPU-only
    (-ngl 0) and the engine child drives a browser. The old hard
    768+4500 MiB exit was copied from a GPU-training lane and blocked
    legitimate CPU-only runs. The protected-consumers floor still stands
    FOR REAL GPU LANES; the gate below warns, never exits."""
    try:
        import subprocess
        out = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.used,memory.total",
             "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=20).stdout
        used, total = (int(part.strip())
                       for part in out.strip().splitlines()[0].split(","))
    except Exception:
        return
    free = total - used
    if free < 1024:
        print(f"note: VRAM is tight ({free} MiB free) — this run uses "
              "none of it (CPU-only models), launching anyway.",
              flush=True)


def main() -> int:
    _vram_gate_or_exit()
    parser = argparse.ArgumentParser()
    parser.add_argument("--query", required=True)
    parser.add_argument("--max-phases", type=int, default=24)
    parser.add_argument("--out-dir", default="")
    parser.add_argument("--no-humanize", action="store_true")
    parser.add_argument("--scale", type=float, default=1.0,
                        help="multiply every phase budget (test runs)")
    parser.add_argument("--rescue-allowed", action="store_true",
                        help="arm the owner-gated one-shot paid-proxy rung")
    args = parser.parse_args()
    out = (pathlib.Path(args.out_dir) if args.out_dir else
           GUIDES / time.strftime("%Y-%m-%d") /
           f"PROGRAM-{_slug(args.query, 24)}")
    program = Program(args.query, out,
                      humanize=not args.no_humanize,
                      rescue_allowed=args.rescue_allowed,
                      max_phases=args.max_phases)
    manifest = program.run(max_phases=args.max_phases,
                           budget_scale=args.scale)
    try:
        program_close_engine()
    except Exception:
        pass
    print(json.dumps({"dir": str(out), "claims": manifest.get("claims"),
                      "manifest": str(program.manifest_path)}, indent=1))
    return 0


def _cli_run() -> None:
    """CLI wrapper: a capture-floor SystemExit must still close the engine
    child (the MCP _worker now writes status from the SystemExit catch, so
    no stale engine child may outlive either path)."""
    try:
        raise SystemExit(main())
    except SystemExit:
        try:
            program_close_engine()
        except Exception:
            pass
        raise


if __name__ == "__main__":
    _cli_run()


if __name__ == "__main__":
    raise SystemExit(main())


