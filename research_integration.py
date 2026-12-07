#!/usr/bin/env python3
"""
Research integration bridge: patchright stealth scraper + SearXNG ladder + the
research pipeline's site tiers.

- no `site:` query variants (engines ignore them; they waste most of a deep
  run's wall-clock and pollute results with off-topic domains).
- deep runs are BUDGET-BOUNDED (per-page cap + wall-clock), polite to
  domains, and report every skipped page WITH its reason: a thin result
  says exactly what was attempted and why it came up short instead of
  pretending to be a complete answer.
- paragraph structure preserved end-to-end (flattening pages to one line
  turns published guides into word-walls).
- one process-wide bridge (constructing a full bridge + engine test per
  call is wasteful).
"""

from __future__ import annotations

import html
import json
import os
import random
import re
import sys
import queue
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, List, Optional
from urllib.parse import (parse_qsl, unquote, urlencode, urlparse, urlunparse)
from datetime import datetime, timezone

from patchright_scraper import PatchrightScraper
from searxng_integrated import (SearXNGEngineManager, _split_selection, _instance_probes,
                               _rotate_order)
import proxy_mode as _proxy_mode

try:
    import page_clean as _page_clean
    import relevance as _relevance
except Exception:
    import page_clean as _page_clean
    import relevance as _relevance

_repo_root = os.path.dirname(os.path.abspath(__file__))
if _repo_root not in sys.path:
    sys.path.insert(0, _repo_root)

import pipeline_sites as pipeline

# Run heartbeat: a live run stamps research/run-heartbeat.json (pid + epoch
# ts) at start and on every stage/scrape step, so the idle reaper can tell
# an in-flight run (whose report is only written at run END) apart from true
# idleness and leave the MCP alone.
_RUN_HEARTBEAT_PATH = os.path.join(
    os.path.dirname(os.path.abspath(__file__)),
    "research", "run-heartbeat.json")

def _hb_touch() -> None:
    try:
        os.makedirs(os.path.dirname(_RUN_HEARTBEAT_PATH), exist_ok=True)
        _tmp = _RUN_HEARTBEAT_PATH + ".tmp"
        with open(_tmp, "w") as f:
            json.dump({"pid": os.getpid(), "ts": round(time.time(), 1)}, f)
        os.replace(_tmp, _RUN_HEARTBEAT_PATH)
    except Exception:
        pass

def _hb_clear() -> None:
    try:
        os.remove(_RUN_HEARTBEAT_PATH)
    except Exception:
        pass

DEFAULT_MAX_PAGES = 12
DEFAULT_BUDGET_S = 240.0
try:
    import tuning as _tuning
except Exception:
    _tuning = None

# Auto-resume: the durable search record rides the search_done emit and
# the run's registry row; a resume replays it verbatim instead of redoing
# the search. One cap at emit keeps the record bounded on
# the live stream. SEARCH_POOL_MAX caps the replayed pool one time at emit;
# resume reads the stored copy un-capped (it was never stored bigger).
# Overrides: GREYSEARCH_SEARCH_POOL_MAX / GREYSEARCH_SEARCH_PLAN_MAX.
SEARCH_POOL_MAX = int(os.environ.get("GREYSEARCH_SEARCH_POOL_MAX") or 120)
SEARCH_PLAN_MAX = int(os.environ.get("GREYSEARCH_SEARCH_PLAN_MAX") or 24)
SEARCH_LADDER_MAX = 20

_PREFLIGHT_TIMEOUT_S = 5.0
_PREFLIGHT_GAP_S = 3.0

_TRANSPORT_RE = re.compile(
    r"(?i)scrape wall|wedge|TargetClosedError|"
    r"Target page, context or browser has been closed|scrape worker error")

def _is_transport_reject(rec: Any) -> bool:
    """True for a rejected-page record whose death was transport-shaped
    (wall, wedge, dead browser), not a relevance/duplicate verdict. The
    retry wave only re-attempts these: a coverage or duplicate verdict is
    a decision, not a failure."""
    if not isinstance(rec, dict):
        return False
    return (str(rec.get("decision") or "") == "reject"
            and bool(_TRANSPORT_RE.search(str(rec.get("reason") or ""))))


class _WallThreadPool:
    """A one-slot worker pool on a DAEMON thread with the same
    submit()/result(timeout=)/shutdown() surface the search-lane
    ThreadPoolExecutor had. The executor's worker was non-daemon, so a
    lane wedged past its wall still held the whole process at interpreter
    exit (the run reported done, then hung forever joining the worker -
    the visible 'crash'). Daemon threads cannot hold the process; the
    abandoned lane dies with it."""

    def __init__(self):
        self._q: "queue.SimpleQueue" = queue.SimpleQueue()
        self._t = threading.Thread(target=self._run, daemon=True)
        self._t.start()

    def _run(self):
        while True:
            fn, args, kwargs, box = self._q.get()
            if fn is None:
                return
            try:
                box["res"] = fn(*args, **kwargs)
            except BaseException as e:  # noqa: BLE001 - recorded, not raised
                box["err"] = e
            finally:
                box["done"].set()

    def submit(self, fn, *args, **kwargs):
        box = {"done": threading.Event()}
        self._q.put((fn, args, kwargs, box))
        return _WallFuture(box)

    def shutdown(self, wait=False, cancel_futures=False):
        self._q.put((None, (), {}, {"done": threading.Event()}))


class _WallFuture:
    def __init__(self, box):
        self._box = box

    def result(self, timeout=None):
        if not self._box["done"].wait(timeout):
            raise TimeoutError("lane wall elapsed")
        if "err" in self._box:
            raise self._box["err"]
        return self._box.get("res")


def _wall_thread_pool():
    return _WallThreadPool()


_LANE_ADD_SHAPES = (
    ("local", re.compile(r"^local:\s*[1-9]\d* results")),
    ("local unfiltered rescue",
     re.compile(r"^local unfiltered rescue:\s*[1-9]\d* results")),
    ("searx.space", re.compile(r"^searx\.space: total after lane [1-9]\d*")),
    ("searx.space browser",
     re.compile(r"^searx\.space browser:\s*[1-9]\d* results$")),
    ("searx_fallback merge",
     re.compile(r"^searx_fallback merge:\s*\+[1-9]\d*")),
    ("direct keyless", re.compile(r"^direct keyless:\s*\+[1-9]\d*")),
    ("archive-org",
     re.compile(r"^direct keyless:\s*\+[1-9]\d* "
                r"\([^)]*archive-org[^)]*\)")),
    ("google browser", re.compile(r"^google browser:\s*[1-9]\d* results\b")),
    ("direct catalog",
     re.compile(r"^direct catalog: \S+ (?:rss|sitemap|forum|page) "
                r"\+[1-9]\d*$")),
)

def _lane_keys_from_ladder(records: Any) -> List[str]:
    """Lane keys read off a run's own ladder records: each record whose text
    matches a shape that means that lane ADDED results to the merged pool
    names its lane. Records for 0 results, +0, off-topic-only drops, held
    back, not engaged, or skipped lanes never match, so a lane that ran and
    swept nothing is never attributed as producing. First appearance in the
    records wins the order."""
    keys: List[str] = []
    for rec in (records or []):
        text = str(rec).strip()
        for key, shape in _LANE_ADD_SHAPES:
            if key not in keys and shape.match(text):
                keys.append(key)
    return keys

_LANE_ADD_KEYS = frozenset(key for key, _shape in _LANE_ADD_SHAPES)

def _is_lane_record(rec: Any) -> bool:
    """True when the record's colon prefix names one of the run's search
    lanes (the _LANE_ADD_SHAPES key family, producing or not): run-level
    lane truth keeps priority in the persisted ladder, so per-entity
    detail can never crowd an engaged lane's records out of it."""
    return str(rec or "").split(":", 1)[0].strip() in _LANE_ADD_KEYS

def _engine_attribution(search_result: Optional[Dict[str, Any]],
                        fallback: Optional[List[str]] = None) -> List[str]:
    """Per-search engine attribution for the persisted records: the manager's
    engines_tried KEPT IN THE LEAD, and when the run's own ladder records
    name a producing lane the manager did not report, that lane is appended
    (deduplicated, in first-seen ladder order) so an external lane that
    added rows keeps its credit (the union with the manager's list, not a
    swap).
    When engines_tried itself is empty, the ladder scan stands alone and
    every record that shows results ADDED names its lane key. When no
    ladder record names a producing lane, the caller's selection keeps the
    selection context."""
    result = search_result if isinstance(search_result, dict) else {}
    tried = result.get("engines_tried")
    ladder_keys = _lane_keys_from_ladder(result.get("ladder"))
    if isinstance(tried, list):
        tried_str = [str(e) for e in tried if str(e)]
        if tried_str:
            if not ladder_keys:
                return tried_str
            merged = list(tried_str)
            for key in ladder_keys:
                if key not in merged:
                    merged.append(key)
            return merged
    return (ladder_keys or [str(e) for e in (fallback or [])])

def _pace(key: str) -> float:
    """Pacing helper: doctor.py writes research/tuning.json; its floors rule."""
    return _tuning.scaled(key) if _tuning is not None else 3.0

_FLOOR_HUNT_EXTENSIONS_DEFAULT = 0

def floor_hunt_extensions() -> int:
    """This run's floor-hunt extension allowance: the relevant-floor ladder
    may keep climbing its rungs, but it may extend the run budget for the
    hunt at most GREYSEARCH_FLOOR_HUNT_EXTENSIONS times per run; the
    default 0 hunts inside the budget the run was handed. Junk or negative
    values fall back to the default."""
    try:
        v = int(str(os.environ.get("GREYSEARCH_FLOOR_HUNT_EXTENSIONS", "")
                    or _FLOOR_HUNT_EXTENSIONS_DEFAULT))
    except ValueError:
        v = _FLOOR_HUNT_EXTENSIONS_DEFAULT
    return max(_FLOOR_HUNT_EXTENSIONS_DEFAULT, v)

_POLITENESS_S = 3.0
_THIN_RESULTS_THRESHOLD = 3

_NAV_NOISE = re.compile(
    r"(?i)(skip to content|open our|about us|our etfs|merch\b|contact us|"
    r"subscribe\b|tune into|sign in|log in|trending now|watchlist|"
    r"\bsymbol name\b|\bmenu\b|\bcookie\b|\b×\b|invest now|open education)")
_REPEATED_TOKEN = re.compile(
    r"(\b\w[\w@®™×-]{2,}\b)(?:[ \n,|·:]*\b\1\b){2,}", re.IGNORECASE)

# Named gating constants: the fact extractor (_extract_facts) decides
# which sentences become guide evidence and how many exist; each cap below is
# that decision made explicit.
FACT_MIN_SENTENCE_CHARS = 60   # shorter than this is a fragment, not a fact
FACT_MAX_SENTENCE_CHARS = 500  # longer is narrative prose, not a fact
FACT_MIN_TERM_HITS = 2         # a fact must mention >=2 question terms
FACT_NAV_NOISE_MAX_HITS = 2    # >=2 nav-chrome hits -> menu residue, not prose
FACT_MAX_FACTS = 40            # overall corpus cap after dedupe
# A run accepting fewer pages than this is reported thin ("DATA NOT
# CAPTURED" rather than padding): the warning threshold only; nothing is
# deleted because of it.
THIN_RUN_MIN_ACCEPTED = 3

def _clean_result_url(url: str) -> str:
    """Strip tracking/redirect residue from a search-result URL before it
    can enter any pool: html-escaped ampersands (&amp;, e.g. DuckDuckGo URL
    fragments arriving as '&amp;rut=<hash>'), DuckDuckGo's trailing rut=
    id, utm_* links, bing's msockid session tag. Unescape BEFORE parsing:
    the encoded ampersand would otherwise split a query pair."""
    if not url:
        return ""
    u = html.unescape(str(url))
    u = re.sub(r"[?&;]rut=[^&?\s]*;?", "", u)
    try:
        p = urlparse(u)
        if p.netloc and "uddg=" in u:
            m = re.search(r"uddg=([^&]+)", u)
            if m:
                u = unquote(m.group(1))
                p = urlparse(u)
        q = [(k, v) for k, v in parse_qsl(p.query, keep_blank_values=True)
             if not k.lower().startswith("utm_")
             and k.lower() not in ("rut", "msockid")]
        return urlunparse(p._replace(query=urlencode(q)))
    except Exception:
        return u

def _judge_view(page: Dict[str, Any]) -> Dict[str, Any]:
    """Flatten ``page["clean"]`` onto the page for the relevance judge.

    Scraped pages keep the chrome-free content under ``clean`` (``h2s``,
    ``excerpt``, ``body_text``, ``canonical_url``), while ``judge_pages`` and
    ``contamination_check`` read those keys at the top level.  Without this
    merge the judge sees only the title and URL.
    """
    if not isinstance(page, dict):
        return page
    clean = page.get("clean")
    if not isinstance(clean, dict):
        return page
    return {**page, **clean}

def _judge_batch(question: str, batch: List[Dict[str, Any]]) -> List[Optional[Dict[str, Any]]]:
    """Judge one batch on its cleaned view and store decisions on the
    ORIGINAL page objects, so downstream page data is unchanged."""
    decisions = _relevance.judge_pages(
        question, [_judge_view(page) for page in batch])
    for k, decision in enumerate(decisions):
        batch[k]["relevance"] = decision
    return decisions


_LIVE_PARA_CAP = 120    # paragraphs per page inside a live SSE payload
_LIVE_PARA_CHARS = 320  # per-paragraph clip inside a live SSE payload


def _slim_curation(page: Dict[str, Any], page_id: str) -> Optional[Dict[str, Any]]:
    """Live preview record for the portal's scraped stage event: the same
    curation record the run will finally save (built by the same builder,
    so page and paragraph ids are identical by construction), clipped so
    the SSE stream stays light. The full text lands when the run finishes
    and writes the sidecar; the live pane says so in plain words."""
    try:
        import greysearch_mcp as _gm
        rec = _gm._curation_page(page, page_id)
    except Exception:
        return None
    paras = rec.get("paragraphs") or []
    total = len(paras)
    long_p = any(len(str(p.get("text") or "")) > _LIVE_PARA_CHARS
                 for p in paras)
    if total > _LIVE_PARA_CAP or long_p:
        rec["paragraphs"] = [
            {"id": p.get("id"),
             "text": str(p.get("text") or "")[:_LIVE_PARA_CHARS]}
            for p in paras[:_LIVE_PARA_CAP]]
        rec["paragraphs_truncated"] = True
        rec["paragraphs_total"] = total
    return rec

_CONNECTIVE_WORDS = {
    "and", "or", "but", "for", "with", "the", "a", "an", "of", "in", "on",
    "to", "from", "by", "about", "into", "over", "after", "before",
    "between", "vs", "versus", "that", "this", "it", "its", "is", "are",
    "was", "were", "be", "been", "how", "what", "why", "when", "which",
    "who", "do", "does", "did", "can", "could", "should", "would", "will",
    "not", "no", "as", "at", "if", "so", "up", "down", "get", "make",
}
_MAX_ENTITY_WORDS = 4
_MAX_ENTITY_QUERIES = 4

def _is_camel(word: str) -> bool:
    """Mixed-case single word = a strong NAME boundary (PrismML, NInfer)."""
    core = word.strip("._-")
    if len(core) < 2 or not core[0].isalpha() or not core[0].isupper():
        return False
    rest = core[1:]
    return any(c.isupper() for c in rest) and any(c.islower() for c in rest)

def _decompose_query(question: str) -> List[str]:
    """Split a research question into short per-entity keyword queries.

    Splitting rules: comma/semicolon/pipe/newline/'vs' boundaries; CamelCase
    and digit-capped names ("27B") act as entity anchors; connective words
    are stripped everywhere. Each query keeps at most a few words. The full
    question is NEVER one query (short keyword searches only, never
    long-tail)."""
    q = (question or "").strip()
    if not q:
        return []
    chunks = re.split(r"[,\n;|]+|\bvs\b|\bversus\b", q, flags=re.IGNORECASE)
    entities: List[str] = []
    cur: List[str] = []
    for chunk in chunks:
        for tok in re.split(r"[^\w\-.']+", chunk):
            low = tok.lower().strip(".'")
            if not tok or not low or low in _CONNECTIVE_WORDS:
                continue
            if cur and _is_camel(tok):
                entities.append(" ".join(cur))
                cur = [tok]
                continue
            cur.append(tok)
            if len(cur) >= _MAX_ENTITY_WORDS:
                entities.append(" ".join(cur))
                cur = []
        if cur:
            entities.append(" ".join(cur))
            cur = []
    out, seen = [], set()
    for e in entities:
        e = re.sub(r"\s+", " ", e).strip(" .,;:()'-").strip()
        k = e.lower()
        words = e.split()
        named = any(ch.isdigit() for ch in e) \
            or any(_is_camel(w) for w in words) \
            or any(w.isupper() and len(w) >= 2 for w in words)
        if e and k not in seen and len(words) <= _MAX_ENTITY_WORDS \
                and (len(words) >= 2 or named):
            seen.add(k)
            out.append(e)
    if not out:
        out = [_strip_connectives(q)]
    if len(out) > _MAX_ENTITY_QUERIES:
        out = out[:_MAX_ENTITY_QUERIES]
    return out

def _strip_connectives(query: str, max_words: int = 6) -> str:
    """Remove connective/stopword tokens from a query; keeps the rest in order."""
    keep = [t for t in re.split(r"[^\w\-.']+", query or "")
            if t and t.lower() not in _CONNECTIVE_WORDS]
    return " ".join(keep[:max_words]).strip(" .,;:()")

def _entity_token_sets(question: str) -> List[set]:
    """Token sets for the topical gate, one per TOPIC (not per 4-word
    entity chunk): a pool candidate is on-topic when it matches ANY
    topic's tokens (two minimum), so a page that serves one side of a
    double-topic question survives the gate instead of being starved by
    fragments of the OTHER topic."""
    topics = _topic_decompose(question) or _decompose_query(question)
    return [set(re.split(r"[^a-z0-9]+", _s.lower())) - {""}
            for _s in topics]

_TOPICAL_JOIN_RE = re.compile(r"\s+(?:AND|OR)\s+", re.IGNORECASE)
_MAX_TOPIC_QUERIES = 8
_VARIANTS_PER_TOPIC = 3
_TOPIC_WORD_CEILING = 10

def _topic_decompose(question: str) -> List[str]:
    """Split a research question into distinct TOPICS.

    Explicit AND/OR joins mark topic boundaries ("free birthday rewards
    US AND open class action settlements"); a single very long clause
    (>24 words, run 768f0acd64fa's 31-token double-topic question) is
    itself de-facto multi-topic and splits on comma/semicolon groups.
    Each topic keeps its content words in order; a short single-topic
    question returns just itself."""
    q = (question or "").strip()
    if not q:
        return []
    parts = [p2.strip(" .,;:")
             for _p in re.split(r"\bvs\b|\bversus\b", q,
                                flags=re.IGNORECASE)
             for p2 in _TOPICAL_JOIN_RE.split(_p)
             if p2.strip()]
    if len(parts) == 1 and len(q.split()) > 24:
        parts = [p.strip(" .,;:") for p in re.split(r"[;]+", q)
                 if p.strip()] or parts
    # re-split any part that still carries an inner join (AND inside a
    # comma group) so "X and Y, Z" becomes X | Y | Z
    out: List[str] = []
    for p in parts:
        out.extend(x.strip(" .,;:") for x in re.split(r"\s+and\s+|\s+or\s+",
                                                      p, flags=re.IGNORECASE)
                   if x.strip())
    return out or [q]

def _topic_queries(question: str) -> List[str]:
    """Focused sub-queries for the search lanes: each topic gets one
    primary keyword form (content words, capped) plus up to two shorter
    cores, so a topic that phrase-matches poorly on its full form still
    hits on its core. Total lanes are bounded to _MAX_TOPIC_QUERIES so
    politeness and the search wall/budget stay intact."""
    forms: List[str] = []
    for tp in _topic_decompose(question):
        variants: List[str] = []
        for limit in (_TOPIC_WORD_CEILING, 6, 4):
            v = _strip_connectives(tp, limit)
            if v and v.lower() not in {x.lower() for x in variants}:
                variants.append(v)
        forms.extend(variants[:_VARIANTS_PER_TOPIC])
    seen: set = set()
    out: List[str] = []
    for f in forms:
        if f.lower() not in seen:
            seen.add(f.lower())
            out.append(f)
    return out[:_MAX_TOPIC_QUERIES]

_JUNK_POOL_DOMAINS = {
    # content-scrapes / document-mills / Q&A / social-video hosts that
    # crowd out real candidates for the search-pool cap (run 768f0acd64fa:
    # scribd/sourceforge/conlang.info fills). Sites.json's "excluded"
    # list also applies (pipeline.EXCLUDED); this set covers the
    # pool-poisoners that run reports keep re-adding there ad hoc.
    "scribd.com", "sourceforge.net", "conlang.info", "slideshare.net",
    "slideshare.com", "studocu.com", "coursehero.com", "quizlet.com",
    "academia.edu", "issuu.com", "docplayer.net", "scribdassets.com",
    "pinterest.com", "pinterest.co.uk", "facebook.com", "fb.watch",
    "tiktok.com", "linkedin.com", "x.com", "twitter.com",
    "answers.com", "ask.com", "ehow.com", "wikihow.com",
    "almanag.com", "brainly.com", "byjus.com", "gauthmath.com",
    # Sites that must not be crawled without explicit permission, blog
    # crawls included.
    "mindrift.ai", "mindrift.toloka.ai", "toloka.ai", "toloka.com",
    "label-exhed4afhtahh0b7.eastus2-01.azurewebsites.net",
}
_JUNK_POOL_URL_RE = re.compile(
    r"(?:facebook\.com|fb\.watch)/[^/]+/videos"
    r"|pinterest\.[a-z.]+/pin"
    r"|sourceforge\.net/directory"
    r"|/\.well-known/", re.I)

def _pool_entry_blocked(url: str, title: str = "", domain: str = "",
                        extra_domains: set = frozenset()) -> bool:
    """True when a search result (or resume-pool row) must never enter the
    ranked pool: junk domain, junk URL shape, or a homepage-with-no-article
    signal. Same homepage rule the prefilter applies, run EARLY at pool
    entry so a lane's wall time is never spent on results that would be
    rejected pre-scrape anyway."""
    u = url or ""
    dom = (domain or "").lower()
    dom = dom[4:] if dom.startswith("www.") else dom
    if not dom:
        try:
            dom = urlparse(u).netloc.lower()
            dom = dom[4:] if dom.startswith("www.") else dom
        except Exception:
            dom = ""
    if dom in _JUNK_POOL_DOMAINS or dom in extra_domains:
        return True
    if _JUNK_POOL_URL_RE.search(u):
        return True
    path = urlparse(u).path or "/"
    if _relevance._HOMEPAGE_PATH.match(path) and not \
            _relevance._PROCEDURAL_TITLE.search(title or ""):
        return True
    return False

def _pool_rank_key(r: Dict[str, Any], q_tokens: set) -> tuple:
    """Pool ordering key: topic-token coverage over title+snippet+url
    FIRST (engine return order carries no relevance signal — run
    768f0acd64fa ranked sourceforge ahead of real candidates purely by
    return order), then the prefilter/artifact signals."""

    hay = " ".join([str(r.get("title") or ""), str(r.get("snippet") or ""),
                    str(r.get("url") or "")]).lower()
    cov = sum(1 for t in q_tokens if t in hay)
    pf = r.get("prefilter") or {}
    tier_score = 0 if r.get("tier") == "primary" else 1 \
        if r.get("tier") == "secondary" else 2
    deprio = 1 if pf.get("decision") == "deprioritize" else 0
    procedural = 1 if (pf.get("procedural")
                       or _relevance._PROCEDURAL_TITLE.search(
                           r.get("title") or "")) else 0
    return (-cov, deprio, tier_score, -procedural)

def _pool_breadth_cap(rows: List[Dict[str, Any]],
                      per_domain: int = 3) -> List[Dict[str, Any]]:
    """Round-robin across sub-query lanes before the per-domain cap lands:
    one sub-query's junk can't fill the pool head at the expense of the
    other topic. Rows carry lane_i (their originating sub-query); rows
    without one (pinned/catalog/resume) ride one shared lane. Rows beyond
    a domain's cap aren't discarded — they sink to the tail of the pool
    (the cap shapes RANKING, not existence), after all breadth-first picks.
    """
    groups: Dict[Any, List[Dict[str, Any]]] = {}
    for r in rows:
        li = r.get("lane_i")
        groups.setdefault(li if isinstance(li, int) else "x", []).append(r)
    out: List[Dict[str, Any]] = []
    spilled: List[Dict[str, Any]] = []
    dcount: Dict[str, int] = {}
    queues = list(groups.values())
    while queues:
        still: List[List[Dict[str, Any]]] = []
        for q in queues:
            while q:
                r = q.pop(0)
                d = str(r.get("domain") or "")
                if dcount.get(d, 0) >= per_domain:
                    spilled.append(r)
                    continue
                dcount[d] = dcount.get(d, 0) + 1
                out.append(r)
                break
            if q:
                still.append(q)
        queues = still
    return out + spilled

def _cap_reason(reason: str, cap: int = 200) -> str:
    """Truncate a composed reason WITHOUT cutting mid-token: a bare [:200]
    slice can produce visually broken strings like "...itself | title )".
    Semicolon-separated segments are whole
    information units; keep whole ones up to the cap."""
    r = (reason or "").strip()
    if len(r) <= cap:
        return r
    kept, used = [], 0
    for seg in r.split("; "):
        if used + len(seg) + (2 if kept else 0) > cap and kept:
            break
        if not kept and len(seg) > cap:
            cut = r[:cap].rsplit(" ", 1)[0]
            return cut.rstrip(" ,;|") + " ..."
        kept.append(seg)
        used += len(seg) + 2
    return "; ".join(kept)

def _dedupe_skipped(entries: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """One report entry per URL (first occurrence wins). Gate rejections land
    in both `rejected_by_gate` and `skipped`; the run report concatenates the
    two lists, so without this every rejection was listed twice in the
    report (and again on a rerun)."""
    out: List[Dict[str, Any]] = []
    seen: set = set()
    for e in entries:
        key = (e.get("url") or "", str(e.get("reason") or "")[:120])
        if key in seen:
            continue
        seen.add(key)
        out.append(e)
    return out

# Owner incident 2026-11-25 (runs 71d6ee830c75 / 2671fc054448): ad-heavy
# listing pages (thefreebieguy.com, trypayout.app) stall inside the stealth
# browser's JS render while plain HTTP with a browser UA returns the full
# HTML in under 2 s. When the browser scrape hits its wall the page is now
# retried ONCE through a lightweight HTTP fetch that runs the SAME
# clean/gate pipeline; only a wall to the browser followed by a failed
# HTTP attempt rejects the page, and both attempts are named.
HTTP_FALLBACK_CAP = int(os.environ.get(
    "GREYSEARCH_HTTP_FALLBACK_CAP", "") or 8)
# per-page scrape floor (owner order 2026-12-07, second pass: 180s so slow
# JS pages fully render during the FIRST scrape — re-scraping raises the
# odds of tripping bot walls again). Each page gets up to this much browser
# time; the leftover-budget share logic on top governs the tail.
PAGE_WALL_FLOOR = max(
    25.0, min(300.0, float(os.environ.get("GREYSEARCH_PAGE_WALL_S", "") or 180)))

_GREYSEARCH_PROGRESS_PATH = os.path.join(
    os.path.expanduser("~"), ".local", "state", "greysearch-progress.json")


def _progress_write(stage: str, data: dict) -> None:
    """Run progress to one file the conky side-panel reads (owner order
    2026-12-07: a visible percentage while a deep run works, so nobody has
    to guess what a lane is doing). Never raises, never load-bearing: a
    stale file simply reads as idle on the panel."""
    try:
        now = time.time()
        try:
            prev = json.load(open(_GREYSEARCH_PROGRESS_PATH))
        except Exception:
            prev = {}
        total = int(data.get("pool") or data.get("of")
                    or prev.get("total") or 0)
        done = int(prev.get("done") or 0)
        if stage == "scraped" and isinstance(data.get("n"), int):
            if done < data["n"]:
                done = int(data["n"])
        if stage == "judged" and isinstance(data.get("judged_so_far"), int):
            done = max(done, int(data["judged_so_far"]))
        if stage == "done":
            done = max(done, total)
        total = max(total, int(prev.get("total") or 0), done)
        if stage == "searching":
            pct = 3
        elif stage == "search_done":
            pct = 10
        elif stage == "done":
            pct = 100
        elif total:
            pct = min(97, round(10 + 80.0 * done / float(total)))
        else:
            pct = max(int(prev.get("pct") or 0), 12)
        payload = {"ts": round(now), "stage": stage, "pct": pct,
                   "done": done, "total": total,
                   "url": str(data.get("url") or "")[-90:]}
        os.makedirs(os.path.dirname(_GREYSEARCH_PROGRESS_PATH), exist_ok=True)
        tmp = _GREYSEARCH_PROGRESS_PATH + ".tmp"
        with open(tmp, "w") as fh:
            json.dump(payload, fh)
        os.replace(tmp, _GREYSEARCH_PROGRESS_PATH)
    except Exception:
        pass
HTTP_FALLBACK_TIMEOUT_S = 25.0
HTTP_FALLBACK_GAP_S = 3.0
_HTTP_FALLBACK_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                     "AppleWebKit/537.36 (KHTML, like Gecko) "
                     "Chrome/124.0.0.0 Safari/537.36")

_WALL_ERR_RE = re.compile(
    r"(?i)scrape wall|timed out|timeout|wedge|TargetClosedError")
# A wall the SITE raised (401/403 bot-wall to the browser) is never retried
# over HTTP - that would be hammering an access wall, and the reject stands.
_ACCESS_WALL_ERR_RE = re.compile(
    r"(?i)\b401\b|\b403\b|bot-wall|access wall|unauthorized|forbidden")


def is_scrape_wall_failure(error: Any) -> bool:
    """True when a failed browser scrape died of TIME (wall/hang), not of an
    access wall - only that shape earns one HTTP fallback."""
    e = str(error or "")
    if _ACCESS_WALL_ERR_RE.search(e):
        return False
    return bool(_WALL_ERR_RE.search(e))


def is_access_wall_failure(error: Any, status: Any = 0) -> bool:
    """True when the site itself refused the browser (401/403-class): the
    HTTP fallback must never apply."""
    try:
        st = int(status or 0)
    except (TypeError, ValueError):
        st = 0
    if st in (401, 403, 407):
        return True
    return bool(_ACCESS_WALL_ERR_RE.search(str(error or "")))


_HTTP_SCRIPT_RE = re.compile(
    r"(?is)<script\b.*?</script>|<style\b.*?</style>|<noscript\b.*?</noscript"
    r">|<head\b.*?</head>|<!--.*?-->")
_HTTP_TITLE_RE = re.compile(r"(?is)<title[^>]*>(.*?)</title>")


def _http_html_text(raw: str) -> Dict[str, str]:
    """Minimal HTML->text for the HTTP fallback: title + paragraph-bearing
    body text. The SAME page_clean gate runs downstream, so this only needs
    to be honest, not clever - clean_page derives h1/h2/canonical from the
    raw html kept on the record."""
    body_html = _HTTP_SCRIPT_RE.sub(" ", raw or "")
    body_html = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</li>|</h[1-6]>|</tr>",
                       "\n", body_html)
    text = _page_clean._norm_ws(html.unescape(_page_clean._strip_tags(
        body_html)))
    title = ""
    m = _HTTP_TITLE_RE.search(raw or "")
    if m:
        title = _page_clean._norm_ws(html.unescape(
            _page_clean._strip_tags(m.group(1))))
    return {"title": title, "text": text}


class ResearchScraperBridge:
    """Bridge between the patchright scraper and the research pipeline."""

    # Class-level defaults keep tests that construct the bridge with
    # object.__new__ (no __init__) from tripping over the wedge guard.
    _scrape_wedges = 0
    _SCRAPE_WEDGE_MAX = 8
    _http_fallback_count = 0
    _http_fallback_seen: set = set()
    _http_fallback_result: Dict[str, str] = {}
    _http_fallback_used = 0
    _HTTP_FALLBACK_CAP = HTTP_FALLBACK_CAP
    _HTTP_FALLBACK_TIMEOUT_S = HTTP_FALLBACK_TIMEOUT_S
    _HTTP_FALLBACK_GAP_S = HTTP_FALLBACK_GAP_S

    def __init__(self):
        self._scrape_slot = None
        self._active_scrapes = set()
        self._scrape_wedges = 0
        self._SCRAPE_WEDGE_MAX = 8
        self._http_fallback_count = 0
        self._http_fallback_last = 0.0
        self.scraper = PatchrightScraper(stealth_level="high")
        self.searxng_manager = SearXNGEngineManager()
        self.sites_data = pipeline.SITES
        self.excluded_domains = set(pipeline.EXCLUDED)
        self._last_domain_hit: Dict[str, float] = {}
        self._sent_split = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9])")

    def research_scrape(self, url: str, max_chars: int = 0,
                        slot: str = "", mode: Any = None) -> Dict[str, Any]:
        """Scrape a URL on the session's ONE slot browser. max_chars=0/None =
        whole page, never truncated. Truncation happens ONLY when a caller
        explicitly passes a positive max_chars, and it is then FLAGGED via
        truncated=True so no silent truncation can masquerade as ok.
        slot: when a scrape job lands on a scrape-pool worker thread, the
        run's lane binding rides along with the job and pins the worker's
        browser_session resolution (worker threads share no env with the
        runner). mode rides along ONLY for the
        wayback availability consult (SEARCH-class); the scrape transport
        itself stays direct exactly as before. A wayback miss or failure
        carries an honest note next to the original error; a wayback rescue
        returns the ARCHIVED copy with attribution (via_wayback names it)."""
        if slot:
            try:
                import browser_session as _bs_slot
                _bs_slot.set_thread_slot(slot)
            except Exception:
                pass
        start_time = time.time()
        domain = self._extract_domain(url)
        if domain in self.excluded_domains:
            return {"ok": False, "error": f"{domain} is on the excluded list",
                    "url": url, "domain": domain, "tier": "excluded",
                    "truncated": False}

        self._politeness_wait(domain)
        try:
            fetch_result = self.scraper.fetch_url(url, mode=mode)
        except TypeError:
            fetch_result = self.scraper.fetch_url(url)
        scrape_transport = (fetch_result.get("scrape_transport")
                            or _proxy_mode.scrape_guard_note())
        fetch_ok = bool(fetch_result.get("ok"))
        if not fetch_ok:
            err = fetch_result.get("error", "Fetch failed")
            wbnote = str(fetch_result.get("wayback") or "")
            resc = fetch_result.get("via_wayback") or ""
            return {
                "ok": False,
                "url": url,
                "domain": domain,
                "tier": self._get_tier(domain),
                "error": (err + "; wayback: " + wbnote) if wbnote else err,
                "fetched": self._now(),
                "truncated": False,
                **({"via_wayback": resc} if resc else {}),
            }

        text_content = fetch_result.get("text", "") or ""
        truncated = False
        if max_chars and max_chars > 0 and len(text_content) > max_chars:
            text_content = text_content[:max_chars]
            last_space = text_content.rfind(' ')
            if last_space > max_chars * 0.8:
                text_content = text_content[:last_space]
            truncated = True

        return {
            "ok": bool(text_content),
            "url": url,
            "final_url": fetch_result.get("final_url", url),
            "title": fetch_result.get("title", ""),
            "domain": domain,
            "tier": self._get_tier(domain),
            "scrape_transport": scrape_transport,
            "fetched": self._now(),
            "chars": len(text_content),
            "truncated": truncated,
            "text": text_content,
            "raw_text": fetch_result.get("raw_text", ""),
            "html": fetch_result.get("html", ""),
            "html_capped": fetch_result.get("html_capped", False),
            "links": fetch_result.get("links", []),
            "images": fetch_result.get("images", []),
            "videos": fetch_result.get("videos", []),
            "audios": fetch_result.get("audios", []),
            "pdfs": fetch_result.get("pdfs", []),
            "canvases": fetch_result.get("canvases", []),
            "iframes": fetch_result.get("iframes", []),
            "meta": fetch_result.get("meta", {}),
            "status_code": fetch_result.get("status_code", 0),
            "tables": fetch_result.get("tables", []),
            "headings": fetch_result.get("headings", []),
            "code_blocks": fetch_result.get("code_blocks", []),
            "injection_flags": fetch_result.get("injection_flags", []),
            "injection_scanned": fetch_result.get("injection_scanned", False),
            **({"via_wayback": str(fetch_result.get("via_wayback") or "")}
               if fetch_result.get("via_wayback") else {}),
            "elapsed_s": fetch_result.get("elapsed_s", round(time.time() - start_time, 2)),
            "key_backends_available": {"patchright": True},
        }

    def _preflight_ping(self, base_url: str,
                        proxy_res: Dict[str, Any]) -> bool:
        """One /healthz ping against a candidate instance: HTTP 200 marks the
        instance ALIVE for this run, any other outcome (non-200, refusal,
        challenge body, timeout, non-HTTP response) counts it dead for THIS
        run. /healthz is an endpoint SearXNG serves; it is NOT a search
        request, so the ping never feeds results and never benches anyone.
        The ping is a SEARCH transport: the opener resolves per call from
        the mode, or the plain default transport when no mode was resolved."""
        try:
            url = f"{str(base_url or '').rstrip('/')}/healthz"
            with _proxy_mode.open_search(
                    url, timeout=_PREFLIGHT_TIMEOUT_S, mode=proxy_res,
                    headers={"User-Agent": "Mozilla/5.0",
                             "Accept": "application/json"}) as resp:
                return bool(getattr(resp, "status", 0) == 200)
        except Exception:
            return False

    def _instance_preflight(self, proxy_res: Dict[str, Any],
                            deadline: Optional[float] = None
                            ) -> Dict[str, Any]:
        """PRE-FLIGHT PING: at the start of a deep
        run, before the first public-instance probe, the run pings its
        candidate instance pool on /healthz. Candidates: up to the
        GREYSEARCH_INSTANCE_PROBES cap of the cached searx.space pool,
        starting at the run's rotating offset, taken one at a time at least
        3 s apart with a 5 s timeout each. The alive instances (HTTP 200)
        become this run's pool ordering via the manager's
        set_run_pool_order, so the searches' searx.space probes start from
        them, and the digest line "instance preflight: alive X of Y tried"
        rides the run plan. Nothing raises: a whole-preflight failure is
        recorded as unavailable and the run continues."""
        out: Dict[str, Any] = {"alive": [], "dead": [], "candidates": [],
                               "tried": 0, "elapsed_s": 0.0, "line": ""}
        _t0 = time.time()
        try:
            _cap = _instance_probes()
            _disc = getattr(self.searxng_manager,
                            "_discover_public_instances", None)
            _pin = getattr(self.searxng_manager, "set_run_pool_order", None)
            if callable(_disc):
                candidates = [u for u in _rotate_order(list(
                    _disc(max_instances=_cap, mode=proxy_res) or []))][:_cap]
                out["candidates"] = list(candidates)
                alive: List[str] = []
                dead: List[str] = []
                for i, _base in enumerate(candidates):
                    if (deadline is not None
                            and time.time() + _PREFLIGHT_TIMEOUT_S > deadline):
                        out["clipped"] = len(candidates) - i
                        candidates = candidates[:i]
                        break
                    if i:
                        time.sleep(_PREFLIGHT_GAP_S)
                    if self._preflight_ping(_base, proxy_res):
                        alive.append(_base)
                    else:
                        dead.append(_base)
                out["alive"], out["dead"], out["tried"] = (
                    alive, dead, len(candidates))
                if candidates:
                    out["line"] = (f"instance preflight: "
                                   f"alive {len(alive)} of "
                                   f"{len(candidates)} tried")
                    if out.get("clipped"):
                        out["line"] += (f" (clipped by the run wall; "
                                        f"{out['clipped']} candidates "
                                        f"untried)")
                if callable(_pin):
                    _pin(alive)
        except Exception as _pf_err:
            out["line"] = (f"instance preflight: unavailable "
                           f"({type(_pf_err).__name__}: "
                           f"{str(_pf_err)[:80]})")
        out["elapsed_s"] = round(time.time() - _t0, 2)
        return out

    def research_search(self,
                        query: str,
                        category: str = "general",
                        max_results: int = 12,
                        time_range: str = "",
                        language: str = "",
                        engines: Optional[List[str]] = None,
                        search_proxy: Optional[str] = None,
                        floor_hunt_left: Optional[int] = None,
                        wall_s: Optional[float] = None) -> Dict[str, Any]:
        """Research-oriented search. The SearXNG manager itself now runs the
        automatic ladder (local -> searx.space -> direct keyless); this adds a
        merge of the searx_fallback ladder when local results come back thin
        (< 3), and always records which lanes produced what. Connective words
        are stripped from the search string (never long-tail); the original
        question stays on the result for gate/judge use.

        engines: optional user selection; when non-empty it rides
        BOTH the manager's additive request and the thin-merge fallback search
        (the fallback lane can only accept it in its local query param).

        search_proxy: "off" (default) or "on"; unset
        means GREYSEARCH_SEARCH_PROXY decides. Both ladder surfaces resolve
        their search openers per call from it and record the mode first in
        every ladder; the resolved mode rides back on the result.

        floor_hunt_left: the budget extensions this run still
        has for the relevant-floor hunt (floor_hunt_extensions() minus what
        earlier lanes of the run already took); the manager engages the
        upper rungs either way and only extends the budget when this is
        above 0."""
        search_q = _strip_connectives(query) or query
        # the lane wall rides down into every sub-lane so pacing and
        # browser waits can never outrun the lane's own budget
        _wall = float(wall_s) if wall_s and float(wall_s) > 0 else None
        _t_lane = time.time()
        _left = (lambda: (_wall - (time.time() - _t_lane))
                 if _wall is not None else None)
        search_result = self.searxng_manager.search(
            query=search_q, category=category, max_results=max_results,
            time_range=time_range, language=language, engines=engines,
            search_proxy=search_proxy, floor_hunt_left=floor_hunt_left,
            # the manager gets the wall MINUS the post-search processing
            # slice (judge/prefilter over the merged rows): a lane that
            # returns its rows must still have its own budget left to
            # deliver them to the run (incident 2026-12-03: a lane that
            # found 141 rows was wall-killed inside the browser rung and
            # the run never saw them)
            wall_s=(max(30.0, _wall - 15.0) if _wall and _wall > 15.0
                    else None),
            max_seconds=(max(5.0, min(60.0, _left()))
                         if _left() is not None and _left() < 60.0
                         else 60.0))

        ladder = list(search_result.get("ladder") or [])
        results = list(search_result.get("results") or [])

        if len(results) < _THIN_RESULTS_THRESHOLD:
            # the fallback ladder (instances + browser + all four direct
            # lanes + auto-retry) can stack well past the lane wall on its
            # own, so it runs on a bounded join: the lane returns at the
            # wall with an honest line either way
            _merge_left = _left() if _left() is not None else 120.0
            try:
                import searx_fallback as _sf
                _budget = os.environ.get(
                    "GREYSEARCH_INSTANCE_BUDGET_S", "25")
                try:
                    _budget = float(_budget)
                except (TypeError, ValueError):
                    _budget = 15.0
                _budget = min(_budget, max(5.0, _merge_left))
                _mpool = _wall_thread_pool()
                try:
                    _mf = _mpool.submit(
                        _sf.search, query, max_results=max_results,
                        engines=engines, search_proxy=search_proxy,
                        budget_s=_budget)
                    lad = _mf.result(timeout=min(120.0, max(5.0, _merge_left)))
                finally:
                    _mpool.shutdown(wait=False, cancel_futures=True)
                if isinstance(lad, dict) and lad.get("ok") and lad.get("results"):
                    have = {r.get("url") for r in results}
                    fresh = [r for r in lad["results"] if r.get("url") not in have]
                    results.extend(fresh[:max_results])
                    ladder.append(f"searx_fallback merge: +{len(fresh[:max_results])} "
                                  f"(source: {lad.get('source')})")
            except Exception as e:
                ladder.append(f"searx_fallback merge abandoned/failed: "
                              f"{str(e)[:100]} (lane wall governs)")

        for r in results:
            if isinstance(r, dict) and r.get("url"):
                r["url"] = _clean_result_url(r.get("url", ""))

        processed = []
        seen_urls = set()
        q_toks = _relevance.question_tokens(query)
        for result in results:
            url = result.get("url", "")
            domain = result.get("domain") or self._extract_domain(url)
            if not url or url in seen_urls or domain in self.excluded_domains:
                continue
            seen_urls.add(url)
            title = (result.get("title", "") or "")[:200]
            snippet = (result.get("content", "") or result.get("snippet", "") or "")[:300]
            tier = result.get("tier") or self._get_tier(domain)
            pf = _relevance.prefilter(url, title=title, snippet=snippet,
                                      domain=domain, tier=tier,
                                      tokens=q_toks, question=query)
            processed.append({
                "title": title,
                "url": url,
                "snippet": snippet,
                "domain": domain,
                "tier": tier,
                "engine": result.get("engine", ""),
                "relevance": {
                    "decision": {"accept": "accept",
                                 "deprioritize": "quarantine",
                                 "reject": "reject"}[pf["decision"]],
                    "relevance_score": int(round(pf["coverage"] * 100)),
                    "source_type": _relevance.classify_source_type(domain, tier, title),
                    "reason": pf["reason"] or "deterministic pre-filter pass",
                    "coverage": round(pf["coverage"], 2),
                    "procedural": pf["procedural"],
                },
            })
            if len(processed) >= max_results:
                break
        processed = _relevance.rank_results(
            query, processed,
            judged={r["url"]: r["relevance"] for r in processed})

        return {
            "ok": bool(processed),
            "query": query,
            "category": category,
            "results": processed,
            "ladder": ladder,
            "engines_tried": list(
                search_result.get("engines_tried")
                or []) if isinstance(search_result, dict) else [],
            "search_proxy": search_result.get("search_proxy") or "",
            # the manager's floor record rides through so the MCP search-only
            # surface stays honest about the ladder: how many rows answered
            # the question and what floor the ladder hunted toward
            **({"relevant_count": search_result["relevant_count"],
                "relevant_target": search_result["relevant_target"]}
               if "relevant_count" in search_result else {}),
            **({"floor_hunt_extension_used":
                search_result["floor_hunt_extension_used"]}
               if "floor_hunt_extension_used" in search_result else {}),
            **({"search_proxy_error": search_result.get("search_proxy_error")}
               if search_result.get("search_proxy_error") else {}),
            "last_error": search_result.get("last_error"),
            "key_backends_available": {
                "patchright": True,
                "searxng": len(self.searxng_manager.get_working_engines()) > 0,
            },
        }

    def research_deep(self,
                      question: str,
                      categories: Optional[List[str]] = None,
                      max_pages: int = 0,
                      max_chars_per_page: int = 0,
                      max_total_seconds: float = DEFAULT_BUDGET_S,
                      pinned_sources: Optional[List[str]] = None,
                      enable_semantic_judge: bool = True,
                      min_accept_score: int = _relevance.ACCEPT_SCORE,
                      progress_cb: Optional[Any] = None,
                      scrape_wall_s: int = 600,
                      engines: Optional[List[str]] = None,
                      slot: str = "",
                      search_proxy: Optional[str] = None,
                      resume_pool: Optional[List[Dict[str, Any]]] = None,
                      resume_lanes: Optional[List[Dict[str, Any]]] = None,
                      resume_pages: Optional[List[Dict[str, Any]]] = None,
                      page_cb: Optional[Any] = None,
                      site_catalog: Optional[List[Dict[str, Any]]] = None
                      ) -> Dict[str, Any]:
        def _emit(stage: str, data: Optional[Dict[str, Any]] = None) -> None:
            """Portal/progress hook: never load-bearing, never raises."""
            _hb_touch()
            _progress_write(stage, dict(data or {}))
            if progress_cb is None:
                return
            try:
                progress_cb(stage, data or {})
            except Exception:
                pass

        def _page_out(pages_out: List[Dict[str, Any]], pg_start: int) -> None:
            """Judged-page hook: the portal journals each judged batch
            verbatim under runs/pages so a resume can replay it. Never
            load-bearing, never raises."""
            if page_cb is None:
                return
            try:
                page_cb(pages_out, pg_start)
            except Exception:
                pass

        if not resume_pool:
            # on a resume search_done replays the recorded pool before
            # any searching stage would run; the stage stays silent so the
            # story stays honest about what actually happened.
            _emit("searching", {"question": question[:120]})

        """Budget-bounded deep research: search the question (merged engines),
        rank, then scrape up to max_pages within max_total_seconds. Reports
        skipped pages and per-lane outcomes honestly. No fake 'all done'.
        pinned_sources (optional) = exact primary-domain URLs the
        run fetches FIRST (search never reliably surfaces
        registry-primary design domains); each pinned page also contributes
        its top same-site topical links to the pool as primary followers.
        The pool passes a deterministic
        pre-filter; every scraped page is cleaned (page_clean) and judged
        (relevance.judge_pages). pages_fetched is the ACCEPTED corpus ONLY;
        quarantined/rejected pages are reported with reasons and never feed
        facts, prose, tables, citations, or images. Ranking uses the semantic
        score (snippet length is not a signal). Optional kwargs only, so
        frozen importers are unaffected."""
        proxy_res = _proxy_mode.prepared(search_proxy)
        start_time = time.time()
        _hb_touch()
        deadline = start_time + float(max_total_seconds)
        _budget = float(max_total_seconds)
        # the preflight pings are part of the run: they used to run BEFORE
        # the clock started, so a 12-candidate sweep (up to ~8 s each) was
        # up to ~96 s of pure silence before the budget even began (owner
        # crash incident 2026-11-23). Now it gets a bounded slice of the
        # run's wall — raised 30s -> 60s (owner 2026-11-25: the 30s cap
        # clipped 5 of 12 instance preflights once proxy-mode probes
        # started eating 5-10s each on rate-limited instances) — and a
        # clipped sweep is recorded honestly instead of silently skipped.
        _preflight_deadline = time.time() + min(0.35 * _budget, 60.0)
        # PARALLEL PREFLIGHT (owner incident 08:34 run 1d9ac6ca6fbe): the
        # sweep ran SERIALLY before the first search lane and ate its
        # 47.8s slice straight out of the search windows, so the first
        # (local-engine) lane got only ~132s of wall and died with pool 0.
        # Now the sweep runs on a daemon thread NEXT to the lanes; the
        # lanes start immediately, and the preflight's own hard cap (the
        # min(0.35*budget, 60) deadline + the per-ping clipping inside the
        # sweep) still bounds it. The join below re-attaches the result
        # before the run report is built; a sweep lost to a wedged probe
        # still records "unavailable" and the run proceeds.
        _pf_box: Dict[str, Any] = {}

        def _preflight_job() -> None:
            try:
                _pf_box["res"] = self._instance_preflight(
                    proxy_res, deadline=_preflight_deadline)
            except Exception as _pf_thread_err:  # noqa: BLE001
                _pf_box["res"] = {"alive": [], "dead": [], "candidates": [],
                                  "tried": 0, "elapsed_s": 0.0, "line": "",
                                  "unavailable": type(
                                      _pf_thread_err).__name__}

        _pf_thread = threading.Thread(target=_preflight_job, daemon=True,
                                      name="greysearch-preflight")
        _pf_thread.start()
        search_deadline = start_time + _budget * 0.40
        scrape_deadline = start_time + _budget * 0.93
        page_cap = int(max_pages) if max_pages and max_pages > 0 else DEFAULT_MAX_PAGES
        _floor_hunt_cap = floor_hunt_extensions()
        _floor_hunt_used = 0
        # the wedge guard below is per-RUN, and this method runs on a bridge
        # that get_bridge() caches for the whole process: zero it here or one
        # bad day of wedges bricks the browser scrape lane for every later
        # run in the same portal/MCP process, and the "this run" in the skip
        # note stops being true.
        self._scrape_wedges = 0
        self._http_fallback_count = 0
        self._http_fallback_last = 0.0
        self._http_fallback_used = 0
        self._http_fallback_seen = set()
        self._http_fallback_result = {}
        # HUMANIZED (owner 2026-11-30): pacing clock for public search
        # engines, reset per run
        self._last_pub_hit = 0.0

        def _floor_hunt_left() -> int:
            """This run's remaining floor-hunt allowance: the budget may be
            extended for the hunt at most the cap times across the whole
            run's search lanes, never per lane."""
            return max(0, _floor_hunt_cap - _floor_hunt_used)

        cats = categories or self._pick_categories(question)
        _sel = _split_selection(engines)

        search_plan: List[Dict[str, Any]] = []
        pool: Dict[str, Dict[str, Any]] = {}
        entity_queries = (_topic_queries(question)
                          or _decompose_query(question))
        _pool_extra_domains: set = set(pipeline.EXCLUDED)
        search_plan.append({"category": "decomposition",
                            "query": " → ".join(entity_queries)[:160],
                            "ok": bool(entity_queries), "n": len(entity_queries),
                            "ladder": entity_queries,
                            "engines": list(engines or []),
                            **({"replayed": True} if resume_pool else {})})
        if resume_pool:
            # RESUME: the durable row replays the finished search
            # verbatim, no new searches run. ok:false lanes from the
            # recorded plan re-run their exact query once (bounded 240 s
            # wall each); everything downstream of the pool (relevance
            # gate, pre-filter, rescue top-ups, pre-rank) is re-derived on
            # the merged pool deterministically, identically to a fresh
            # run. resume_pages seeds the scraped corpus after the
            # pre-rank (right where the read loop starts), so an
            # already-read page is never fetched or judged twice and its
            # pg<n> id stays stable (seeds keep their original order,
            # later pages continue the numbering).
            for _r in (resume_pool or [])[:SEARCH_POOL_MAX]:
                if not isinstance(_r, dict) or not _r.get("url"):
                    continue
                _u = str(_r["url"])
                if _pool_entry_blocked(_u, str(_r.get("title") or ""),
                                       str(_r.get("domain") or ""),
                                       _pool_extra_domains):
                    continue
                pool.setdefault(_u, {"title": str(_r.get("title") or "")[:200],
                                     "url": _u,
                                     "snippet": str(_r.get("snippet") or "")[:300],
                                     "domain": str(_r.get("domain") or ""),
                                     "tier": str(_r.get("tier") or ""),
                                     "engine": str(_r.get("engine") or "")})
            # lanes recorded in the plan replay too: ok lanes verbatim
            # (replayed marker), ok:false lanes re-run their exact query
            # exactly once, still bounded, so a search that was mid-flight
            # when the run died gets a second and final chance.
            for _lane_rec in ((resume_lanes or [])[:SEARCH_PLAN_MAX]
                              if resume_pool else []):
                if not isinstance(_lane_rec, dict):
                    continue
                _cat = str(_lane_rec.get("category") or "general")
                _lq = str(_lane_rec.get("query") or "")
                if _cat in ("decomposition", "instance-preflight",
                            "(pool topical filter)",
                            "(deterministic URL/title/coverage gate)",
                            "(gate-rejected candidates re-enter; judged "
                            "with body evidence)"):
                    continue
                if _lane_rec.get("ok"):
                    search_plan.append({**_lane_rec, "replayed": True})
                    continue
                _search_pool = _wall_thread_pool()
                try:
                    _sfut = _search_pool.submit(
                        self.research_search, _lq, category=_cat,
                        max_results=8, engines=_sel["text"],
                        search_proxy=search_proxy,
                        wall_s=240.0,
                        floor_hunt_left=_floor_hunt_left())
                    search_result = _sfut.result(timeout=240.0)
                except Exception as _sw_err:
                    search_result = {"ok": False, "results": [],
                                     "ladder": [f"resume lane re-run "
                                                f"abandoned after "
                                                f"240s wall "
                                                f"({str(_sw_err)[:60]})"]}
                finally:
                    _search_pool.shutdown(wait=False, cancel_futures=True)
                if isinstance(search_result, dict) and \
                        search_result.get("floor_hunt_extension_used"):
                    _floor_hunt_used += 1
                _results = list(search_result.get("results") or [])
                search_plan.append({"category": _cat, "query": _lq,
                                    "ok": search_result.get("ok", False),
                                    "n": len(_results),
                                    "ladder": search_result.get("ladder", []),
                                    "engines": _engine_attribution(
                                        search_result, _sel["text"]),
                                    "rerun": True})
                for result in _results:
                    if _pool_entry_blocked(str(result.get("url") or ""),
                                           str(result.get("title") or ""),
                                           str(result.get("domain") or ""),
                                           _pool_extra_domains):
                        continue
                    pool.setdefault(str(result["url"]), result)
        else:
            for i, eq in enumerate(entity_queries):
                if i and time.time() < search_deadline:
                    # HUMANIZED SEARCH RHYTHM (owner 2026-11-30): a short
                    # pause between query lanes, like one person searching
                    time.sleep(random.uniform(1.2, 3.2))
                cat_i = cats[0] if (cats and i == 0) else "general"
                _search_pool = _wall_thread_pool()
                # per-lane wall = the flat 420s cap (owner 2026-11-25: the
                # old 240s cap clipped 5 of 12 searx instance preflights —
                # a proxied lane negotiating rate-limited instances needs
                # headroom), but never more than the run's remaining SEARCH
                # budget (+15s grace): a lane that burns its full cap must
                # not also eat the time the next lanes and the scrape stage
                # still need (owner incident 04:30: sequential 150-240s
                # lanes outran the whole budget and the wall-kill lost the
                # run). Scrape walls stay separate and untouched.
                # 120s FLOOR (owner incident 08:34 run 1d9ac6ca6fbe): a
                # lane starting late must never be clamped under 120s while
                # the run budget allows it; only when even 120s would run
                # past the scrape deadline does the wall ride down (floor
                # 30s), so the total run budget is still never exceeded.
                _now_w = time.time()
                _lane_wall = min(
                    420.0,
                    max(120.0, search_deadline - _now_w + 15.0))
                _lane_wall = max(
                    30.0,
                    min(_lane_wall, max(30.0, scrape_deadline - _now_w)))
                try:
                    _sfut = _search_pool.submit(
                        self.research_search, eq, category=cat_i,
                        max_results=8, engines=_sel["text"],
                        search_proxy=search_proxy,
                        wall_s=_lane_wall,
                        floor_hunt_left=_floor_hunt_left())
                    search_result = _sfut.result(timeout=_lane_wall)
                except Exception as _sw_err:
                    search_result = {"ok": False, "results": [],
                                     "ladder": [f"search lane abandoned after "
                                                f"{int(_lane_wall)}s "
                                                f"wall ({str(_sw_err)[:60]})"]}
                finally:
                    _search_pool.shutdown(wait=False, cancel_futures=True)
                if isinstance(search_result, dict) and \
                        search_result.get("floor_hunt_extension_used"):
                    _floor_hunt_used += 1
                search_plan.append({
                    "category": cat_i,
                    "query": eq,
                    "ok": search_result.get("ok", False),
                    "n": len(search_result.get("results", [])),
                    "ladder": search_result.get("ladder", []),
                    "engines": _engine_attribution(
                        search_result, _sel["text"]),
                })
                for result in search_result.get("results", []):
                    if _pool_entry_blocked(str(result.get("url") or ""),
                                           str(result.get("title") or ""),
                                           str(result.get("domain") or ""),
                                           _pool_extra_domains):
                        continue
                    result.setdefault("lane_i", i)
                    result.setdefault("sub_query", eq)
                    pool.setdefault(str(result["url"]), result)
                if time.time() > search_deadline:
                    break

        # re-attach the parallel preflight: waits at most the remainder of
        # its own hard cap, so it can never push the run past its slice;
        # by the time any real lane loop finishes the sweep is long done.
        _pf_thread.join(max(0.0, _preflight_deadline - time.time()))
        _preflight: Dict[str, Any] = _pf_box.get("res") or {
            "alive": [], "dead": [], "candidates": [], "tried": 0,
            "elapsed_s": 0.0, "line": "", "unavailable": "not finished"}
        if _preflight.get("line"):
            search_plan.append({"category": "instance-preflight",
                                "query": "(instance pool /healthz ping)",
                                "ok": True,
                                "n": len(_preflight.get("alive") or []),
                                "ladder": [str(_preflight["line"])],
                                "tried": int(_preflight.get("tried") or 0),
                                "elapsed_s": _preflight.get(
                                    "elapsed_s", 0.0)})
        q_tokens_pinned = {t for t in re.split(r"[^a-z0-9]+", question.lower()) if len(t) > 3}
        # PINNED-WALL (owner incident 04:55): each pinned scrape can wedge on
        # captcha waits/JS; four pins with zero results then left no time
        # for the ranked pool ("difi.az.gov/file-a-complaint | time budget
        # reached" while it sat AT position 10 of the pool). Pins get a
        # bounded share (25% of budget) with per-scrape 25s joins; after the
        # share expires pins keep their POOL entry (still first in the read
        # loop) but no browser time is spent harvesting their links.
        _pin_share_end = time.time() + max(45.0, _budget * 0.25)
        for pu in list(dict.fromkeys(pinned_sources or []))[:12]:
            pu = str(pu).strip()
            if not pu:
                continue
            dom = self._extract_domain(pu)
            pool.setdefault(pu, {"title": "", "url": pu,
                                 "snippet": "pinned primary source",
                                 "domain": dom or pu,
                                 "tier": self._get_tier(dom) if dom else "primary",
                                 "engine": "pinned"})
            if time.time() > _pin_share_end:
                search_plan.append({"category": "pinned", "query": pu[:100],
                                    "ok": False, "n": 0,
                                    "ladder": ["pinned share exhausted ("
                                               "pool keeps the pin; no "
                                               "extra scrapes)"]})
                continue
            try:
                _pin_pool = _wall_thread_pool()
                _pin_ident: List[int] = []

                def _pin_job() -> Dict[str, Any]:
                    # same shed-on-owner rule as the main scrape lane: this
                    # single-use worker owns the CDP client its fetch caches
                    # under its ident, and a single-use ident never comes
                    # back to pop it later.
                    _pin_ident.append(threading.get_ident())
                    try:
                        return self.research_scrape(pu, max_chars=0)
                    finally:
                        try:
                            import browser_session as _bs_pin
                            _bs_pin.drop_connection()
                        except Exception:
                            pass

                try:
                    _pin_fut = _pin_pool.submit(_pin_job)
                    # owner fix wave 2026-11-30: 60s pin joins let four
                    # doc-site pins eat the whole 25% share before the
                    # ranked pool saw one scrape; 25s keeps the share for
                    # the pool (timed-out pins stay in the pool and get
                    # their scrape in the main lane).
                    pr = _pin_fut.result(timeout=25.0)
                except Exception as _pin_err:
                    try:
                        import browser_session as _bs_pinw
                        if _pin_ident:
                            # a wedged pin scrape's worker may still hold
                            # its connection; drop it by ident (the
                            # runner-side drop_connection() would pop
                            # nothing).
                            _bs_pinw.drop_connection_ident(_pin_ident[-1])
                        else:
                            _bs_pinw.drop_connection()
                    except Exception:
                        pass
                    search_plan.append({"category": "pinned", "query": pu[:100],
                                        "ok": False, "n": 0,
                                        "ladder": [f"pinned scrape wall "
                                                   f"(60s): "
                                                   f"{type(_pin_err).__name__} \
"
                                                   "— pool keeps the pin"]})
                    continue
                finally:
                    _pin_pool.shutdown(wait=False, cancel_futures=True)
                if not pr.get("ok"):
                    continue
                n_follow = 0
                for link in (pr.get("links") or []):
                    if n_follow >= 5:
                        break
                    lu = (link.get("href") if isinstance(link, dict)
                          else link.get("url") if isinstance(link, dict) else str(link)) or ""
                    text = (link.get("text") if isinstance(link, dict) else "") or ""
                    ldom = self._extract_domain(lu)
                    if not lu or lu in pool or ldom != dom:
                        continue
                    if sum(1 for t in q_tokens_pinned if t in text.lower()) >= 1:
                        pool[lu] = {"title": text[:120], "url": lu,
                                    "snippet": "pinned-page topical link",
                                    "domain": ldom, "tier": "primary",
                                    "engine": "pinned-link"}
                        n_follow += 1
            except Exception as e:
                search_plan.append({"category": "pinned", "query": pu[:100],
                                    "ok": False, "n": 0,
                                    "ladder": [f"pinned harvest failed: {str(e)[:80]}"]})

        _ds = None
        _site_catalog = [c for c in (site_catalog or [])
                         if isinstance(c, dict)]
        try:
            import direct_sources as _ds
        except Exception:
            _ds = None
        if _ds is not None and not _site_catalog:
            try:
                _site_catalog = _ds.load_catalog_env()
            except Exception:
                _site_catalog = []
        if _site_catalog and _ds is not None:
            _cat_added = 0
            _cat_lines: List[str] = []
            try:
                _cat = _ds.read_catalog(_site_catalog,
                                        deadline_ts=search_deadline)
                _cat_lines = [str(x) for x in (_cat.get("lines") or [])]
                for _cr in (_cat.get("rows") or []):
                    _cu = str((_cr or {}).get("url") or "")
                    if not _cu or _cu in pool:
                        continue
                    pool[_cu] = {"title": str((_cr or {}).get("title") or "")[:200],
                                 "url": _cu,
                                 "snippet": str((_cr or {}).get("snippet") or "")[:300],
                                 "domain": str((_cr or {}).get("domain") or ""),
                                 "tier": "direct-catalog",
                                 "engine": str((_cr or {}).get("engine") or "")}
                    _cat_added += 1
            except Exception as _cat_err:
                _cat_lines = [f"direct catalog: lane failed "
                              f"({type(_cat_err).__name__}: "
                              f"{str(_cat_err)[:60]})"]
            search_plan.append({"category": "site-catalog",
                                "query": ("(direct-source tier: "
                                          "named-site catalog)"),
                                "ok": bool(_cat_added),
                                "n": _cat_added,
                                "ladder": _cat_lines})

        _entity_sets = _entity_token_sets(question)
        _full_set = set(q_tokens_pinned)
        def _pool_relevant(r: Dict[str, Any]) -> bool:
            hay = " ".join([str(r.get("title", "")), str(r.get("snippet", "")),
                            str(r.get("url", ""))]).lower()
            for etoks in _entity_sets:
                matched = [t for t in etoks if t in hay]
                if len(matched) >= 2:
                    return True
            return len([t for t in _full_set if t in hay]) >= 2

        _pool_before = len(pool)
        _gate_rejected: Dict[str, Dict[str, Any]] = {
            u: r for u, r in pool.items()
            if not _pool_relevant(r) and r.get("engine") != "pinned"
            and r.get("tier") != "direct-catalog"}
        pool = {u: r for u, r in pool.items()
                if _pool_relevant(r) or r.get("engine") == "pinned"
                or r.get("tier") == "direct-catalog"}
        _pool_filtered_out = _pool_before - len(pool)
        search_plan.append({"category": "relevance-gate",
                            "query": "(pool topical filter)",
                            "ok": True,
                            "n": len(pool),
                            "filtered_out": _pool_filtered_out,
                            "ladder": []})

        _pre_before = len(pool)
        _pre_rejects: List[Dict[str, str]] = []
        _kept: Dict[str, Dict[str, Any]] = {}
        for u, r in pool.items():
            if r.get("engine") == "pinned":
                _kept[u] = r
                continue
            pf = _relevance.prefilter(
                u, title=r.get("title", ""), snippet=r.get("snippet", ""),
                domain=r.get("domain", ""), tier=r.get("tier", ""),
                question=question)
            r = dict(r)
            r["prefilter"] = pf
            if pf["decision"] == "reject":
                _pre_rejects.append({"url": u, "decision": "reject",
                                     "reason": pf["reason"]})
                continue
            _kept[u] = r
        pool = _kept
        search_plan.append({"category": "prefilter",
                            "query": "(deterministic URL/title/coverage gate)",
                            "ok": True,
                            "n": len(pool),
                            "filtered_out": _pre_before - len(pool),
                            "ladder": []})
        prefilter_rejects = _pre_rejects

        if len(pool) < 4 and _gate_rejected and time.time() < search_deadline:
            _readmitted = 0
            for u, r in _gate_rejected.items():
                if len(pool) >= 4:
                    break
                if u in pool:
                    continue
                r = dict(r)
                r["pool_rescue"] = True
                pool[u] = r
                _readmitted += 1
            if _readmitted:
                search_plan.append({
                    "category": "pool-rescue",
                    "query": "(gate-rejected candidates re-enter; judged with body evidence)",
                    "ok": True, "n": _readmitted, "ladder": []})

        if len(pool) < 4 and time.time() < search_deadline:
            try:
                rescue = self.research_search(question, category="news",
                                              max_results=12,
                                              engines=_sel["news"],
                                              search_proxy=search_proxy,
                                              wall_s=max(30.0, min(
                                                  240.0, search_deadline
                                                  - time.time())),
                                              floor_hunt_left=_floor_hunt_left())
                if rescue.get("floor_hunt_extension_used"):
                    _floor_hunt_used += 1
                _rescue_before = len(rescue.get("results", []) or [])
                _rescue_gated = {r["url"]: r for r in rescue.get("results", []) or []
                                 if _pool_relevant(r)}
                _rescue_added = 0
                for u, r in _rescue_gated.items():
                    if u not in pool:
                        pf = _relevance.prefilter(
                            u, title=r.get("title", ""), snippet=r.get("snippet", ""),
                            domain=r.get("domain", ""), tier=r.get("tier", ""),
                            question=question)
                        if pf["decision"] == "reject":
                            continue
                        pool[u] = {**r, "engine": (r.get("engine") or "") + "+rescue-news"}
                        _rescue_added += 1
                search_plan.append({
                    "category": "news-rescue", "query": question[:120],
                    "ok": bool(_rescue_gated), "n": _rescue_added,
                    "filtered_out": _rescue_before - len(_rescue_gated),
                    "ladder": rescue.get("ladder", []),
                    "engines": _engine_attribution(rescue)})
            except Exception as e:
                search_plan.append({"category": "news-rescue", "query": question[:120],
                                    "ok": False, "n": 0, "filtered_out": 0,
                                    "ladder": [f"{type(e).__name__}: {e}"]})

        q_tokens = {t for t in re.split(r"[^a-z0-9]+", question.lower()) if len(t) > 3}

        # coverage-first ranking (engine return order is not a relevance
        # signal), then breadth round-robin across sub-query lanes with a
        # per-domain cap so a single lane/domain can't own the pool.
        ordered = _pool_breadth_cap(
            sorted(pool.values(), key=lambda r: _pool_rank_key(r, q_tokens)),
            per_domain=3)
        scraped: List[Dict[str, Any]] = []
        skipped: List[Dict[str, Any]] = list(prefilter_rejects)
        rejected_by_gate: List[Dict[str, Any]] = []
        budget_hit = False
        domain_counts: Dict[str, int] = {}
        canonical_seen: set = set()
        _recovered_urls: set = set()
        _recoveries = 0
        _refill_tried: set = set()

        # Resume seeding: judged page records replayed verbatim keep
        # their verdict, their domain caps and canonical dedupe; an
        # already-read page is never fetched or judged twice. A record
        # without a verdict (never should happen, since the substrate journals
        # judged pages only) quarantines rather than auto-accepts.
        _seed_urls: set = set()
        for _rec in (resume_pages or []):
            _page = _rec.get("page") if isinstance(_rec, dict) \
                and isinstance(_rec.get("page"), dict) else None
            if not _page:
                continue
            _u = str(_page.get("url") or "")
            if not _u or _u in _seed_urls:
                continue
            _seed_urls.add(_u)
            _rel = _page.get("relevance") \
                if isinstance(_page.get("relevance"), dict) else None
            if not _rel:
                _rel = {"decision": "quarantine", "relevance_score": 50,
                        "source_type": _relevance.classify_source_type(
                            str(_page.get("domain") or ""),
                            str(_page.get("tier") or ""),
                            str(_page.get("title") or "")),
                        "reason": "resumed record without a verdict: "
                                  "quarantined, never auto-accepted",
                        "allowed_content": [], "risk_flags": []}
            _page = dict(_page)
            _page["relevance"] = _rel
            _page["_resumed"] = True
            scraped.append(_page)
            _dom = _page.get("domain") or ""
            domain_counts[_dom] = domain_counts.get(_dom, 0) + 1
            _clean = _page.get("clean") \
                if isinstance(_page.get("clean"), dict) else {}
            canonical_seen.add(str(_clean.get("canonical_url") or _u))
        _resumed_n = len(scraped)

        # The search's durable state rides this emit: the ranked pool
        # and the lane plan, slimmed one time here. It lands on the portal's
        # registry row (never the journal) and a resume replays exactly this
        # record: same pool, same lane outcomes, deterministic gating
        # re-derived downstream, seeded pages re-read verbatim.
        _pool_slim = [{"url": r.get("url") or "",
                       "title": (r.get("title") or "")[:200],
                       "snippet": (r.get("snippet") or "")[:300],
                       "domain": r.get("domain") or "",
                       "tier": r.get("tier") or "",
                       "engine": r.get("engine") or ""}
                      for r in ordered[:SEARCH_POOL_MAX] if r.get("url")]
        _plan_slim = [{"category": str(l.get("category") or "")[:48],
                       "query": str(l.get("query") or "")[:160],
                       "ok": bool(l.get("ok")),
                       "n": max(0, int(l.get("n") or 0))}
                      for l in search_plan[:SEARCH_PLAN_MAX]]

        _emit("search_done", {"pool": len(ordered),
                              "search_proxy": (proxy_res.get("mode") or "off"),
                              "plan": _plan_slim,
                              "results": _pool_slim})

        # HUMANIZED SCRAPE CONCURRENCY (owner directive 2026-11-30): a few
        # sites may be read at once, but each site gets exactly ONE worker
        # (its own fresh browser client), small timers pace the visits, and
        # one worker per domain at a time is never exceeded. Implemented as
        # look-ahead: the next up-to-2 distinct-domain candidates start
        # their fetch while the current page is judged; the in-order gate
        # pipeline below is untouched. Any browser wedge degrades the whole
        # run to strictly serial (the 11-10 wedge lesson stays in force).
        _HUMAN_SITE_GAP_S = (0.8, 2.0)
        _prefetch: List[Dict[str, Any]] = []
        _prefetch_domains: set = set()
        _prefetch_off = False

        def _prefetch_launch(from_idx: int) -> None:
            nonlocal _prefetch_off
            if _prefetch_off:
                return
            j = from_idx
            while len(_prefetch) < 2 and j < len(ordered):
                p_res = ordered[j]
                j += 1
                p_url = str(p_res.get("url") or "")
                if not p_url or p_url in _seed_urls:
                    continue
                if len(scraped) + len(_prefetch) >= page_cap:
                    break
                if time.time() > scrape_deadline:
                    break
                p_dom = str(p_res.get("domain") or "")
                if p_dom and p_dom in _prefetch_domains:
                    continue
                p_pool = _wall_thread_pool()
                p_ident: List[int] = []

                def _p_job(_u: str = p_url) -> Dict[str, Any]:
                    p_ident.append(threading.get_ident())
                    try:
                        return self.research_scrape(
                            _u,
                            max_chars=max_chars_per_page
                            if max_chars_per_page and max_chars_per_page > 0
                            else 0,
                            slot=slot, mode=proxy_res)
                    finally:
                        try:
                            import browser_session as _bs_pre
                            _bs_pre.drop_connection()
                        except Exception:
                            pass

                try:
                    p_fut = p_pool.submit(_p_job)
                except Exception:
                    p_pool.shutdown(wait=False)
                    continue
                if p_dom:
                    _prefetch_domains.add(p_dom)
                _prefetch.append({"idx": j - 1, "fut": p_fut,
                                  "pool": p_pool, "ident": p_ident,
                                  "dom": p_dom})

        def _prefetch_clear() -> None:
            # wedges degrade the WHOLE run to serial; pending look-aheads
            # are abandoned (their candidate pages still get a fresh serial
            # scrape when the loop reaches them)
            nonlocal _prefetch_off
            for e in list(_prefetch):
                try:
                    e["pool"].shutdown(wait=False, cancel_futures=True)
                except Exception:
                    pass
                if e["dom"]:
                    _prefetch_domains.discard(e["dom"])
            _prefetch.clear()
            _prefetch_off = True

        for _pool_idx, result in enumerate(ordered):
            if _pool_idx and not _prefetch_off \
                    and str(result.get("url") or "") not in _seed_urls:
                # small human pause between site visits (owner 2026-11-30)
                time.sleep(random.uniform(*_HUMAN_SITE_GAP_S))
            _prefetch_launch(_pool_idx + 1)
            if result["url"] in _seed_urls:
                # This pool entry was read and judged in the earlier
                # attempt; its record replays from runs/pages, nothing is
                # fetched or judged twice.
                skipped.append({"url": result["url"], "decision": "resumed",
                                "reason": "read in the earlier attempt; the "
                                          "judged record was replayed"})
                continue
            dom = result.get("domain") or ""
            if domain_counts.get(dom, 0) >= 2:
                skipped.append({"url": result["url"], "decision": "deprioritized",
                                "reason": "same-domain cap (2) reached"})
                continue
            if len(scraped) >= page_cap:
                skipped.append({"url": result["url"], "decision": "deprioritized",
                                "reason": f"page cap {page_cap} reached"})
                continue
            if time.time() > scrape_deadline:
                skipped.append({"url": result["url"], "decision": "deprioritized",
                                "reason": "time budget reached"})
                budget_hit = True
                continue
            if result.get("engine") != "pinned" and _relevance.judge_available():
                if not (result.get("title", "").strip()
                        or (result.get("snippet", "")
                            or result.get("content", "")).strip()):
                    skipped.append({"url": result["url"], "decision": "reject",
                                    "reason": "lane entry has no title/snippet"})
                    rejected_by_gate.append({"url": result["url"],
                                             "decision": "reject",
                                             "reason": "no title/snippet"})
                    continue
            # snippet-only evidence does not kill a candidate here: coverage
            # scores on a two-line snippet reject whole pages the run never
            # read. Every candidate goes to the scrape
            # lane; the post-scrape judge (same judge, full page body) owns
            # the verdict.
            # WEDGE-PROOF SCRAPE LANE (owner incident 11-10): two LONG-LIVED
            # scrape workers could wedge forever inside patchright's event
            # loop (py-spy: both parked in select()) and every later page
            # then read the "scrape wall" skip — the zero-page "done" runs.
            # Every scrape now runs on a FRESH single-use executor (the same
            # house pattern the resume lane already uses), bounded by its
            # wall; a wedged call is abandoned, its CDP connection dropped,
            # and repeated wedges abandon the browser lane for this run
            # WITHOUT touching the shared browser itself.
            _scrape_wedges = self._scrape_wedges
            if _scrape_wedges >= self._SCRAPE_WEDGE_MAX:
                skipped.append({"url": result["url"], "decision": "deprioritized",
                                "reason": "browser scrape lane abandoned "
                                          f"after {_scrape_wedges} wedges "
                                          "this run (no forced browser respawn)"})
                continue
            _pf_hit = next((e for e in _prefetch
                            if e["idx"] == _pool_idx), None)
            if _pf_hit:
                # HUMANIZED (2026-11-30): this page's fetch already ran as a
                # look-ahead while earlier pages were judged; join the
                # in-flight future instead of starting a duplicate.
                _scrape_pool = _pf_hit["pool"]
                _worker_ident = _pf_hit["ident"]
                _wall_fut = _pf_hit["fut"]
                if _pf_hit["dom"]:
                    _prefetch_domains.discard(_pf_hit["dom"])
                _prefetch.remove(_pf_hit)
            else:
                _scrape_pool = _wall_thread_pool()
                _worker_ident: List[int] = []
                _wall_fut = None

                def _scrape_job() -> Dict[str, Any]:
                    # the fresh worker thread owns the CDP client this scrape
                    # creates (browser_session caches it under the thread's
                    # ident), so it sheds that client itself when the job
                    # ends: single-use threads never reuse an ident, so
                    # anything left behind leaks one node driver per scrape
                    # for the process lifetime, and no runner-side drop can
                    # pop it.
                    _worker_ident.append(threading.get_ident())
                    try:
                        return self.research_scrape(
                            result["url"],
                            max_chars=max_chars_per_page
                            if max_chars_per_page and max_chars_per_page > 0
                            else 0,
                            slot=slot, mode=proxy_res)
                    finally:
                        try:
                            import browser_session as _bs_own
                            _bs_own.drop_connection()
                        except Exception:
                            pass

            if _wall_fut is None:
                _wall_fut = _scrape_pool.submit(_scrape_job)
            try:
                # the per-page wall must never outlive the run's own scrape
                # deadline: one slow page gets at most its fair slice of the
                # remaining scrape time (incidents 2026-11-23 rmg.co.uk,
                # 2026-11-25 proxy-on clamp, 2026-11-30 60s-floor starvation)
                _scrape_rem = max(1.0, scrape_deadline - time.time())
                _fair = _scrape_rem / max(1, len(ordered) - _pool_idx)
                # FAIL-FAST (owner fix wave 2026-11-30), REVERSED in part
                # 12-07 (owner: the 25s floor starves JS-heavy pages; walls
                # go back up, deadline-sharing still governs the tail):
                # every page earns at least PAGE_WALL_FLOOR of browser time
                # while budget remains, then falls to the fallback wave.
                _page_wall = min(scrape_wall_s, _scrape_rem,
                                 max(PAGE_WALL_FLOOR, _fair))
                scrape_result = _wall_fut.result(timeout=_page_wall)
            except Exception as _wall_err:
                is_timeout = "timed out" in str(_wall_err) or \
                    "TimeoutError" in type(_wall_err).__name__
                if is_timeout:
                    _scrape_wedges += 1
                    self._scrape_wedges = _scrape_wedges
                    # HUMANIZED degrade (2026-11-30): a wedged fetch aborts
                    # the whole look-ahead; the run goes strictly serial.
                    _prefetch_clear()
                    try:
                        import browser_session as _bs_d
                        if _worker_ident:
                            # the wedged worker (a fresh thread each
                            # time) may still hold its connection, and
                            # drop_connection() can only pop the
                            # CALLER's ident - so drop the worker's
                            # client by ident instead.
                            _bs_d.drop_connection_ident(_worker_ident[-1])
                        else:
                            _bs_d.drop_connection()
                    except Exception:
                        pass
                scrape_result = {"ok": False, "url": result["url"],
                                 "error": ("scrape wall ("
                                           + str(round(_page_wall))
                                           + "s effective) exceeded"
                                           if is_timeout else
                                           "scrape worker error: "
                                           + str(_wall_err)[:120])}
            finally:
                _scrape_pool.shutdown(wait=False, cancel_futures=True)
            _err_s = str(scrape_result.get("error") or "")
            if not scrape_result.get("ok") \
                    and "TargetClosedError" in _err_s \
                    and result["url"] not in _recovered_urls:
                # The browser died mid-run (TargetClosedError class). Drop
                # the stale connection (it rebuilds lazily on the next
                # page()) and give THIS candidate one immediate retry on a
                # fresh one-shot pool - the candidate's pool was already
                # shut down in the finally above. A recovery is not a
                # wedge: the 3-strike lane counter never sees it.
                _recovered_urls.add(result["url"])
                _recoveries += 1
                try:
                    import browser_session as _bs_rec
                    if _worker_ident:
                        # the failed scrape ran on its own one-shot thread;
                        # its cached connection (dead shared page included)
                        # dies with that ident, not with this runner's
                        _bs_rec.drop_connection_ident(_worker_ident[-1])
                    _bs_rec.drop_connection()
                    # re-ensure the page itself: the shared page object was
                    # the thing the eval watchdog's target close poisoned
                    _bs_rec.reset_page()
                except Exception:
                    pass
                try:
                    _rec_pool = _wall_thread_pool()
                    try:
                        _rec_fut = _rec_pool.submit(_scrape_job)
                        scrape_result = _rec_fut.result(timeout=min(
                            scrape_wall_s,
                            max(60.0, max(5.0,
                                          (scrape_deadline - time.time())))))
                    finally:
                        _rec_pool.shutdown(wait=False, cancel_futures=True)
                except Exception as _rec_err:
                    _rec_s = str(_rec_err)
                    if "timed out" in _rec_s.lower():
                        scrape_result = {"ok": False, "url": result["url"],
                                         "error": ("browser recovery "
                                                   "re-scrape timed out "
                                                   "after a dead browser: "
                                                   + _err_s[:80])}
                    else:
                        scrape_result = {"ok": False, "url": result["url"],
                                         "error": ("browser recovery "
                                                   "re-scrape failed after "
                                                   "a dead browser: "
                                                   + _err_s[:100])}
                if not scrape_result.get("ok") and \
                        "browser recovery" not in str(
                            scrape_result.get("error") or ""):
                    # the retry returned a fresh failure verdict of its own:
                    # still mark it as a recovery outcome so the skip line
                    # never hides that the inline retry was attempted
                    scrape_result = {**scrape_result,
                                     "error": ("browser recovery re-scrape "
                                               "failed after a dead "
                                               "browser: "
                                               + str(scrape_result.get("error")
                                                     or "")[:100])}
                _rec_err_s = str(scrape_result.get("error") or "")
                if "body extract failed: TargetClosedError" in _rec_err_s:
                    scrape_result = {
                        **scrape_result,
                        "error": _rec_err_s.replace(
                            "body extract failed: TargetClosedError",
                            "page-target closed by eval watchdog")}
            if not scrape_result.get("ok"):
                # HTTP FALLBACK (owner directive 2026-11-25): a wall/hang in
                # the browser render is not a page verdict - retry that page
                # once over lightweight HTTP when the failure is time-shaped
                # (never when the SITE returned 401/403-class to the
                # browser) and the run still has fallback budget.
                scrape_result = self.apply_http_fallback(
                    result["url"], scrape_result,
                    max_chars=max_chars_per_page
                    if max_chars_per_page and max_chars_per_page > 0 else 0)
            if not scrape_result.get("ok"):
                skipped.append({"url": result["url"], "decision": "reject",
                                "reason": (scrape_result.get("error") or "scrape failed")[:160]})
                rejected_by_gate.append({"url": result["url"], "decision": "reject",
                                         "reason": (scrape_result.get("error")
                                                    or "scrape failed")[:160]})
                continue
            domain_counts[dom] = domain_counts.get(dom, 0) + 1

            cleaned = _page_clean.clean_page(scrape_result)
            canon = cleaned.get("canonical_url") or result["url"]
            if canon in canonical_seen:
                reason = f"duplicate/canonical-equivalent of {canon[:80]}"
                skipped.append({"url": result["url"], "decision": "reject",
                                "reason": reason})
                rejected_by_gate.append({"url": result["url"],
                                         "decision": "reject", "reason": reason})
                continue
            canonical_seen.add(canon)
            if _page_clean.is_thin(cleaned):
                reason = (f"thin_content: {cleaned.get('main_chars', 0)} "
                          f"chars of main text (< {_page_clean.MIN_MAIN_CHARS})")
                skipped.append({"url": result["url"], "decision": "reject",
                                "reason": reason})
                rejected_by_gate.append({"url": result["url"],
                                         "decision": "reject", "reason": reason})
                continue
            if (cleaned.get("boilerplate_ratio", 0)
                    >= _page_clean.BOILERPLATE_KILL_RATIO):
                reason = (f"boilerplate_ratio {cleaned.get('boilerplate_ratio')}"
                          ": page is mostly navigation/chrome")
                skipped.append({"url": result["url"], "decision": "reject",
                                "reason": reason})
                rejected_by_gate.append({"url": result["url"],
                                         "decision": "reject", "reason": reason})
                continue

            page = {
                "url": result["url"],
                "title": scrape_result.get("title") or result.get("title", ""),
                "domain": scrape_result.get("domain", result.get("domain", "")),
                "tier": scrape_result.get("tier", "unlisted"),
                "ok": True,
                "text": scrape_result.get("text", ""),
                "raw_text": scrape_result.get("raw_text", ""),
                "links": scrape_result.get("links", []),
                "images": scrape_result.get("images", []),
                "videos": scrape_result.get("videos", []),
                "tables": scrape_result.get("tables", []),
                "headings": scrape_result.get("headings", []),
                "code_blocks": scrape_result.get("code_blocks", []),
                "injection_flags": scrape_result.get("injection_flags", []),
                "scrape_transport": scrape_result.get("scrape_transport", ""),
                "transport_note": str(scrape_result.get("transport_note") or ""),
                "via_wayback": str(scrape_result.get("via_wayback") or ""),
                "chars": scrape_result.get("chars", 0),
                "clean": cleaned,
                "relevance": None,
            }
            scraped.append(page)
            _emit("scraped", {"url": result["url"], "n": len(scraped),
                              "title": (page.get("title") or "")[:80],
                              "page": _slim_curation(page,
                                                     f"pg{len(scraped)-1}")})
            if time.time() < scrape_deadline:
                time.sleep(random.uniform(_pace("page_gap_min_s"),
                                          _pace("page_gap_max_s")))

        search_plan.append({"category": "scrape-transport",
                            "query": "(page scrapes: the slot browser is "
                                     "launched with no proxy env, so page "
                                     "scrapes never ride the search proxy)",
                            "ok": True, "n": len(scraped),
                            "http_fallbacks": self._http_fallback_used,
                            "ladder": [_proxy_mode.scrape_guard_note()]})

        # ---------- SECOND-CHANCE SWEEP (depth law 2026-12-03, owner: try
        # for as much information as possible): pages that lost their only
        # scrape to the 25s per-page wall get ONE fresh attempt with
        # whatever scrape budget remains. Time-shaped failures only — a
        # 401/403 refusal or a judge verdict is final, and the wedge
        # counter still governs the browser lane. The run's leftover wall
        # becomes captured pages instead of being left on the table.
        _sweep_used = 0
        _sweep_cap = int(os.environ.get(
            "GREYSEARCH_SECOND_CHANCE_CAP_S", "") or 6) or 6
        _swept_urls = set()
        if time.time() < scrape_deadline and _sweep_cap > 0:
            _have_urls = {p.get("url") for p in scraped}
            for _wl in list(skipped):
                if _sweep_used >= _sweep_cap \
                        or self._scrape_wedges >= self._SCRAPE_WEDGE_MAX \
                        or time.time() > scrape_deadline:
                    break
                if not isinstance(_wl, dict):
                    continue
                _u = _wl.get("url") or ""
                if not _u or _u in _have_urls or _u in _swept_urls:
                    continue
                if not is_scrape_wall_failure(_wl.get("reason")):
                    continue
                if _u in _recovered_urls:
                    continue
                _swept_urls.add(_u)
                _dom2 = self._extract_domain(_u)
                if domain_counts.get(_dom2, 0) >= 2:
                    continue
                _sweep_used += 1
                # the humanized site pace applies to retries too
                time.sleep(random.uniform(*_HUMAN_SITE_GAP_S))
                # the same wedge-proof lane shape as the main loop: a
                # one-shot executor join so a raising scraper (test stubs
                # raise TimeoutError; real patchright can wedge) can never
                # escape the run, and a slow page only costs its bounded
                # slice of the leftover scrape budget
                _sw_pool = _wall_thread_pool()
                try:
                    _sw_fut = _sw_pool.submit(self.research_scrape, _u,
                                              mode=proxy_res)
                    _res2 = _sw_fut.result(timeout=min(
                        PAGE_WALL_FLOOR,
                        max(5.0, scrape_deadline - time.time())))
                except Exception as _sw_err:
                    _res2 = {"ok": False, "url": _u,
                             "error": "second-chance scrape failed: "
                                      + str(_sw_err)[:80]}
                finally:
                    _sw_pool.shutdown(wait=False, cancel_futures=True)
                if not _res2.get("ok") and is_scrape_wall_failure(
                        _res2.get("error")):
                    _res2 = self.apply_http_fallback(_u, _res2)
                if not _res2.get("ok"):
                    continue
                _cl2 = _page_clean.clean_page(_res2)
                _canon2 = _cl2.get("canonical_url") or _u
                if _canon2 in canonical_seen:
                    skipped.append({"url": _u, "decision": "reject",
                                    "reason": "second chance: duplicate of "
                                              + str(_canon2)[:80]})
                    continue
                canonical_seen.add(_canon2)
                if _page_clean.is_thin(_cl2):
                    skipped.append({"url": _u, "decision": "reject",
                                    "reason": ("second chance: thin content"
                                               f" ({_cl2.get('main_chars', 0)}"
                                               " chars)")})
                    continue
                if _cl2.get("boilerplate_ratio", 0) \
                        >= _page_clean.BOILERPLATE_KILL_RATIO:
                    skipped.append({"url": _u, "decision": "reject",
                                    "reason": "second chance: Boilerplate "
                                              "page (mostly navigation)"})
                    continue
                domain_counts[_dom2] = domain_counts.get(_dom2, 0) + 1
                # honest row: the wall-lost page was recovered on retry
                skipped.append({"url": _u, "decision": "resumed",
                                "reason": "second-chance retry succeeded "
                                          "after the first scrape hit the "
                                          "wall"})
                scraped.append({
                    "url": _u,
                    "title": _res2.get("title") or str(_wl.get("reason") or "")[:120],
                    "domain": _dom2,
                    "tier": _res2.get("tier") or self._get_tier(_dom2),
                    "text": _res2.get("text", ""),
                    "raw_text": _res2.get("raw_text", ""),
                    "html": _res2.get("html", ""),
                    "links": _res2.get("links", []),
                    "images": _res2.get("images", []),
                    "videos": _res2.get("videos", []),
                    "audios": _res2.get("audios", []),
                    "pdfs": _res2.get("pdfs", []),
                    "tables": _res2.get("tables", []),
                    "headings": _res2.get("headings", []),
                    "code_blocks": _res2.get("code_blocks", []),
                    "injection_flags": _res2.get("injection_flags", []),
                    "scrape_transport": _res2.get("scrape_transport", ""),
                    "via_wayback": str(_res2.get("via_wayback") or ""),
                    "chars": _res2.get("chars", 0),
                    "clean": _cl2,
                    "relevance": None,
                    "second_chance": True,
                })
                _emit("scraped", {"url": _u, "n": len(scraped),
                                  "title": str(_res2.get("title") or "")[:80],
                                  "second_chance": True})
        skipped.append({"category": "second-chance-sweep", "decision": "info",
                        "reason": f"{_sweep_used} wall-lost page(s) re-scraped"
                                  " with the run's remaining scrape budget"})

        quality_warnings: List[str] = []
        judge_ran = False
        if _resumed_n:
            # The judged pages replayed from runs/pages recount
            # themselves as one judged event; the judge below starts after
            # them, so the story stays monotonic and no verdict is re-made.
            _emit("judged", {"judged_so_far": _resumed_n,
                             "of": _resumed_n,
                             "accepted_so_far": sum(
                                 1 for p in scraped[:_resumed_n]
                                 if ((p.get("relevance") or {})
                                     .get("decision")) == "accept"),
                             "start": 0,
                             "replayed": True,
                             "decisions": [str((p.get("relevance") or {})
                                               .get("decision")
                                               or "quarantine")
                                           for p in scraped[:_resumed_n]]})
        if enable_semantic_judge and scraped:
            judge_ran = _relevance.judge_available()
            if not judge_ran:
                time.sleep(2.0)
                judge_ran = _relevance.judge_available()
                if not judge_ran:
                    quality_warnings.append(
                        "judge liveness probe failed twice, all scraped "
                        "pages quarantined (flapped probe)")
            if judge_ran:
                i = _resumed_n
                while i < len(scraped):
                    if time.time() > deadline:
                        for j in range(i, len(scraped)):
                            scraped[j]["relevance"] = {
                                "decision": "quarantine",
                                "relevance_score": 50,
                                "source_type": _relevance.classify_source_type(
                                    scraped[j].get("domain", ""),
                                    scraped[j].get("tier", ""),
                                    scraped[j].get("title", "")),
                                "reason": "judge_budget_exceeded",
                                "allowed_content": [], "risk_flags": ["thin_content"],
                            }
                        budget_hit = True
                        # the tail the deadline cut off still lands in the
                        # runs/pages substrate, verdicts and all
                        _page_out(scraped[i:], i)
                        _emit("judged", {"judged_so_far": len(scraped),
                                         "of": len(scraped),
                                         "accepted_so_far": sum(
                                             1 for p in scraped
                                             if ((p.get("relevance") or {})
                                                 .get("decision")) == "accept"),
                                         "start": i,
                                         "decisions": [
                                             str((p.get("relevance") or {})
                                                 .get("decision")
                                                 or "quarantine")
                                             for p in scraped[i:]]})
                        break
                    _pg_start = i
                    batch = scraped[i:i + _relevance.JUDGE_BATCH]
                    _judge_batch(question, batch)
                    i += _relevance.JUDGE_BATCH
                    # each judged batch is journaled verbatim the moment its
                    # verdicts exist, the resume never re-reads what is
                    # already on disk
                    _page_out(scraped[_pg_start:i], _pg_start)
                    _d = [p["relevance"] or {} for p in batch]
                    _n_accept = sum(1 for d in _d if d.get("decision") == "accept")
                    _emit("judged", {"judged_so_far": i, "of": len(scraped),
                                     "accepted_so_far": _n_accept,
                                     "start": _pg_start,
                                     "decisions": [str(d.get("decision") or "")
                                                   for d in _d]})
            if not judge_ran:
                for p in scraped:
                    if isinstance(p.get("relevance"), dict):
                        # A replayed seed keeps its recorded verdict
                        continue
                    p["relevance"] = {
                        "decision": "quarantine",
                        "relevance_score": 50,
                        "source_type": _relevance.classify_source_type(
                            p.get("domain", ""), p.get("tier", ""),
                            p.get("title", "")),
                        "reason": "judge_unavailable (judge endpoint down): "
                                  "page quarantined, never auto-accepted",
                        "allowed_content": [], "risk_flags": [],
                    }
                if len(scraped) > _resumed_n:
                    _page_out(scraped[_resumed_n:], _resumed_n)
                _emit("judged", {"judged_so_far": len(scraped),
                                 "of": len(scraped), "accepted_so_far": sum(
                                     1 for p in scraped
                                     if ((p.get("relevance") or {})
                                         .get("decision")) == "accept"),
                                 "start": 0,
                                 "decisions": [str((p.get("relevance") or {})
                                                   .get("decision")
                                                   or "quarantine")
                                               for p in scraped]})

        # Hybrid assist: the rules stay the default and the model is an
        # opt-in tie-breaker (audit gate open AND the NO_MODEL kill switch
        # unset) that sees ONLY pages the deterministic judge scored into its
        # uncertain band. Clean accepts (>=ACCEPT_SCORE) and rejects (<55) are
        # never touched. A promotion must still pass the same deterministic
        # sanity gates as the primary-source exception (not thin, not
        # marketing, contamination clean); band-to-reject moves are the
        # assist's own; anything else (quarantine, unparsable reply, endpoint
        # down) leaves the deterministic verdict standing, so nothing waits on
        # the model and nothing auto-accepts. Moved pages carry "assist":
        # "llm" plus the model's reason; untouched pages stay deterministic.
        _assist_moved: List[Dict[str, Any]] = []
        _assist_tried = 0
        if judge_ran:
            _la = None
            try:
                import llm_audit as _la
            except Exception:
                _la = None
            if _la is not None and _la.model_allowed():
                for p in scraped:
                    rel = p.get("relevance") or {}
                    try:
                        _sc = int(rel.get("relevance_score") or 0)
                    except Exception:
                        _sc = 0
                    if not (_relevance.QUARANTINE_SCORE <= _sc
                            < _relevance.ACCEPT_SCORE):
                        continue
                    _assist_tried += 1
                    try:
                        _ver = _la.judge_assist(
                            question, _judge_view(p),
                            {"decision": rel.get("decision"),
                             "relevance_score": _sc,
                             "reason": rel.get("reason") or ""})
                    except Exception:
                        _ver = None
                    if not isinstance(_ver, dict):
                        continue
                    _nv = _relevance._normalize_decision(
                        _ver, "assist reply unparsable: "
                              "deterministic verdict stands")
                    _aid_reason = str(_ver.get("reason") or
                                      "band tie-break, model-assisted")
                    _moved = None
                    if _nv.get("decision") == "accept":
                        _jv = _judge_view(p)
                        if (not _relevance._page_is_thin(_jv)
                                and not _relevance._is_marketing_or_listicle(
                                    _jv, str(rel.get("source_type") or ""),
                                    list(rel.get("risk_flags") or []))
                                and not (p.get("injection_flags") or [])):
                            _moved = {
                                "decision": "accept",
                                "relevance_score": _relevance.ACCEPT_SCORE,
                                "source_type": str(rel.get("source_type")
                                                   or "unknown"),
                                "reason": ("deterministic judge scored "
                                           f"{_sc}/100 (uncertain band); "
                                           "model tie-break promoted after "
                                           "the sanity gates kept it: "
                                           + _aid_reason),
                                "allowed_content":
                                    list(rel.get("allowed_content") or []),
                                "risk_flags":
                                    list(rel.get("risk_flags") or []),
                                "judge_score": _sc,
                                "assist": "llm",
                                "assist_model": str(_ver.get("model") or ""),
                            }
                    elif _nv.get("decision") == "reject":
                        _moved = {
                            "decision": "reject",
                            "relevance_score": _nv.get("relevance_score"),
                            "source_type": str(rel.get("source_type")
                                               or "unknown"),
                            "reason": ("deterministic judge scored "
                                       f"{_sc}/100 (uncertain band); "
                                       "model tie-break rejected it: "
                                       + _aid_reason),
                            "allowed_content":
                                list(rel.get("allowed_content") or []),
                            "risk_flags": list(rel.get("risk_flags") or []),
                            "judge_score": _sc,
                            "assist": "llm",
                            "assist_model": str(_ver.get("model") or ""),
                        }
                    # a quarantine answer (or an unparsable reply) moves
                    # nothing: the record stays exactly as the judge wrote it
                    if _moved:
                        p["relevance"] = _moved
                        _assist_moved.append({
                            "url": p.get("url") or "",
                            "decision": _moved["decision"],
                            "relevance_score": _moved["relevance_score"],
                            "judge_score": _sc,
                            "reason": _aid_reason[:200],
                            "model": _moved["assist_model"],
                        })
                if _assist_moved or _assist_tried:
                    _emit("assist", {
                        "policy": "opt-in band tie-breaker",
                        "tried": _assist_tried,
                        "moved": len(_assist_moved),
                        "decisions": [m["decision"] for m in _assist_moved],
                        "pages": _assist_moved[:20],
                    })

        accepted: List[Dict[str, Any]] = []
        quarantined: List[Dict[str, Any]] = []
        rejected: List[Dict[str, Any]] = []
        for p in scraped:
            rel = p.get("relevance") or {}
            entry = {"url": p["url"], "decision": rel.get("decision", "quarantine"),
                     "reason": _cap_reason(rel.get("reason") or ""),
                     "relevance_score": rel.get("relevance_score")}
            dec = rel.get("decision")
            if dec == "accept":
                if min_accept_score != _relevance.ACCEPT_SCORE and \
                        int(rel.get("relevance_score", 0)) < int(min_accept_score):
                    quarantined.append({**entry, "reason": entry["reason"] +
                                        " (below caller min_accept_score)"})
                    continue
                accepted.append(p)
            elif dec == "quarantine":
                quarantined.append(entry)
            else:
                rejected.append(entry)
        for e in rejected_by_gate:
            rejected.append({k: e.get(k) for k in ("url", "decision", "reason")})

        # SECOND-PASS REFILL + TRANSPORT RETRY WAVE: two rescue lanes, one
        # clean→judge pipeline. (1) REFILL: when the judge killed most of
        # the scraped set (junk-heavy search pool burned the page cap),
        # re-open the cap and scrape the urls that were deprioritized by
        # cap. (2) RETRY WAVE: pages that died on the shared wall / dead
        # browser get ONE second-wave attempt while wall remains and there
        # is room under page_cap — the wave that keeps a slow-transport
        # run from ending at 0 accepted pages (owner incident 2026-11-23
        # and 2026-11-25: every candidate died on the wall, the guide was
        # an empty shell). Judged by the same rules; reason lines say
        # retry vs refill.
        if len(accepted) < (max_pages or 0):
            _cap_blocked = [s["url"] for s in skipped
                            if s.get("decision") == "deprioritized"
                            and "page cap" in str(s.get("reason") or "")]
            _wave_urls = [s["url"] for s in skipped
                          if _is_transport_reject(s)
                          and s.get("url") not in _refill_tried]
            _wave_urls = _wave_urls[:max(1, (max_pages or 0) - len(accepted))]
            _refill_budget = max(60.0, (deadline - time.time()) * 0.7)
            _refill_deadline = min(scrape_deadline, time.time() + _refill_budget)
            for _u in _cap_blocked[:max_pages * 2] + _wave_urls:
                if time.time() > _refill_deadline:
                    break
                if _u in _refill_tried:
                    continue
                _refill_tried.add(_u)
                _is_wave = _u in _wave_urls
                _prefix = "retry: " if _is_wave else "refill: "
                try:
                    _sr = self.research_scrape(_u, max_chars=max_chars_per_page
                                               if max_chars_per_page and
                                               max_chars_per_page > 0 else 0,
                                               slot=slot, mode=proxy_res)
                except Exception as _e:
                    _sr = {"ok": False, "url": _u,
                           "error": _prefix + f"scrape error: {str(_e)[:100]}"}
                if not _sr.get("ok"):
                    _sr = self.apply_http_fallback(
                        _u, _sr,
                        max_chars=max_chars_per_page
                        if max_chars_per_page and max_chars_per_page > 0
                        else 0)
                if not _sr.get("ok"):
                    skipped.append({"url": _u, "decision": "reject",
                                    "reason": (_prefix + str(_sr.get("error") or "scrape failed"))[:160]})
                    continue
                _cl = _page_clean.clean_page(_sr)
                _canon = _cl.get("canonical_url") or _u
                if _canon in canonical_seen or _cl.get("boilerplate_ratio", 0) >= _page_clean.BOILERPLATE_KILL_RATIO:
                    continue
                canonical_seen.add(_canon)
                _pg = {**_sr, "clean": _cl, "relevance": None}
                _rel2 = (_relevance.judge_pages(question, [_pg]) or [{}]) if _relevance.judge_available() else [{}]
                _pg["relevance"] = (_rel2[0] or {}) if isinstance(_rel2, list) and _rel2 else {}
                _dec2 = str((_pg["relevance"] or {}).get("decision") or "quarantine")
                if _dec2 == "accept" and ((_pg["relevance"] or {}).get("relevance_score", 0) >= (min_accept_score if min_accept_score != _relevance.ACCEPT_SCORE else 0)):
                    accepted.append(_pg)
                    skipped.append({"url": _u, "decision": "resumed",
                                    "reason": ("retry: transport-rejected page "
                                               "scraped+judged in second wave"
                                               if _is_wave else
                                               "second-pass refill scraped+judged")})
                else:
                    rejected.append({"url": _u, "decision": _dec2,
                                     "reason": _prefix + _cap_reason(((_pg['relevance'] or {}).get('reason') or 'judge reject'))[:120]})

        judged_map = {p["url"]: (p.get("relevance") or {}) for p in accepted}
        accepted = _relevance.rank_results(question, accepted, judged=judged_map)
        for p in accepted:
            if not p.get("title") and p.get("clean", {}).get("title"):
                p["title"] = p["clean"]["title"]

        facts = self._extract_facts(question, accepted)
        elapsed = round(time.time() - start_time, 2)

        if not judge_ran and scraped:
            quality_warnings.append(
                "semantic judge unavailable: all scraped pages quarantined; "
                "the guide will be thin or empty by design")
        if budget_hit:
            quality_warnings.append("run hit its time budget: later pages unjudged/unscraped")
        if _assist_moved:
            quality_warnings.append(
                f"{len(_assist_moved)} band page(s) moved by the opt-in "
                "model-assisted tie-break; every other verdict is the "
                "deterministic judge's")
        if len(accepted) < THIN_RUN_MIN_ACCEPTED:
            quality_warnings.append(
                f"thin run: only {len(accepted)} accepted page(s); the guide "
                "reports DATA NOT CAPTURED rather than padding")
        for p in accepted:
            for flag in (p.get("relevance") or {}).get("risk_flags", []):
                quality_warnings.append(
                    f"{p['url'][:80]}: risk flag '{flag}' on an accepted page")
        _skipped_pages = _dedupe_skipped(
            rejected + quarantined +
            [{k: e.get(k) for k in ("url", "decision", "reason")}
             for e in skipped])
        _all_candidates = set(pool)
        _all_candidates.update(p.get("url") for p in accepted if p.get("url"))
        _all_candidates.update(e.get("url") for e in _skipped_pages
                               if e.get("url"))
        search_ladder: List[str] = []
        _seen_lrec: set = set()
        _lane_recs: List[str] = []
        _fill_recs: List[str] = []
        for _lane in search_plan:
            if str(_lane.get("category") or "") == "decomposition":
                continue
            for _rec in (_lane.get("ladder") or []):
                _rec = str(_rec).strip()
                if not _rec or _rec in _seen_lrec:
                    continue
                _seen_lrec.add(_rec)
                if _is_lane_record(_rec):
                    _lane_recs.append(_rec)
                else:
                    _fill_recs.append(_rec)
        search_ladder = _lane_recs + _fill_recs
        _slack = SEARCH_LADDER_MAX - len(_lane_recs)
        if 0 <= _slack < len(_fill_recs):
            search_ladder = _lane_recs + _fill_recs[-_slack:]
        search_ladder = search_ladder[-SEARCH_LADDER_MAX:]
        run_report = {
            "query": question,
            "engines": list(engines or []),
            "search_proxy": proxy_res.get("mode") or "",
            "search_proxy_note": _proxy_mode.ladder_note(proxy_res),
            "scrape_transport": _proxy_mode.scrape_guard_note(),
            "search_ladder": list(search_ladder),
            "instance_preflight": _preflight,
            "candidate_count": len(_all_candidates),
            "browser_recoveries": int(_recoveries),
            "scraped_count": len(scraped),
            "accepted_count": len(accepted),
            "quarantined_count": len(quarantined),
            "rejected_count": len(rejected),
            "accepted_sources": [p["url"] for p in accepted],
            "skipped_pages": _skipped_pages,
            "quality_warnings": quality_warnings,
            "judge_assist": {"used": bool(_assist_moved),
                             "moved": len(_assist_moved),
                             "tried": _assist_tried,
                             "policy": ("opt-in band tie-breaker (rules "
                                        + "default)") if _assist_moved
                             else "rules (default)"},
        }

        _emit("done", {"accepted": len(accepted), "scraped": len(scraped),
                       "elapsed_s": round(elapsed, 1)})
        _hb_clear()
        return {
            "question": question,
            "categories": cats,
            "engines": list(engines or []),
            "search_proxy": proxy_res.get("mode") or "",
            "search_proxy_note": _proxy_mode.ladder_note(proxy_res),
            "scrape_transport": _proxy_mode.scrape_guard_note(),
            **({"search_proxy_error": proxy_res.get("error")}
               if proxy_res.get("error") else {}),
            "searches": search_plan,
            "search_ladder": list(search_ladder),
            "instance_preflight": _preflight,
            "pages_fetched": accepted,
            "search_pool": _pool_slim,
            "browser_recoveries": int(_recoveries),
            "quarantined_pages": quarantined,
            "rejected_pages": rejected,
            "all_scraped_pages": scraped,
            "skipped_pages": skipped,
            "sources": sorted({p["url"] for p in accepted}),
            "findings": facts,
            "page_cap": page_cap,
            "budget_s": max_total_seconds,
            "budget_hit": budget_hit,
            "judge_ran": judge_ran,
            "judge_assist": {"used": bool(_assist_moved),
                             "moved": len(_assist_moved),
                             "tried": _assist_tried,
                             "policy": ("opt-in band tie-breaker (rules "
                                        + "default)") if _assist_moved
                             else "rules (default)"},
            "run_report": run_report,
            "elapsed_s": elapsed,
            "note": ("pages_fetched is the ACCEPTED evidence corpus only "
                     "(relevance decision == accept, score >= "
                     f"{min_accept_score}). Quarantined and rejected pages are "
                     "listed with reasons and never feed facts, prose, tables, "
                     "citations, or images. facts carry source_urls. "
                     "skipped_pages lists every URL not scraped or not accepted, "
                     "and why; a thin result is an honest thin result, never a "
                     "claim of completeness."),
            "key_backends_available": {
                "patchright": True,
                "searxng": len(self.searxng_manager.get_working_engines()) > 0,
            },
        }

    def _politeness_wait(self, domain: str) -> None:
        _hb_touch()
        last = self._last_domain_hit.get(domain, 0.0)
        wait = _pace("politeness_s") - (time.time() - last)
        if wait > 0:
            time.sleep(min(wait, _POLITENESS_S))
        self._last_domain_hit[domain] = time.time()

    def apply_http_fallback(self, url: str, scrape_result: Dict[str, Any],
                            max_chars: int = 0) -> Dict[str, Any]:
        """Decision logic for ONE http fallback on a failed browser scrape:
        wall/hang-shaped failures (and never 401/403-class access walls,
        never the fallback's own result) get exactly one lightweight HTTP
        retry; a spent run cap notes that on the reject."""
        if scrape_result.get("ok") or scrape_result.get("http_fallback"):
            return scrape_result
        _err_s = str(scrape_result.get("error") or "")
        if "http fallback" in _err_s:
            return scrape_result
        if is_access_wall_failure(_err_s, scrape_result.get("status_code", 0)):
            return scrape_result
        if not is_scrape_wall_failure(_err_s):
            return scrape_result
        if url in self._http_fallback_seen:
            # a URL is retried over HTTP at most ONCE per run, whichever
            # lane hits the wall (main loop, retry wave): the later reject
            # still carries the earlier fallback's outcome.
            note = self._http_fallback_result.get(url, "")
            if note:
                return {**scrape_result, "error": _err_s + "; " + note}
            return scrape_result
        self._http_fallback_seen.add(url)
        _fb = self.http_fallback_scrape(url, max_chars=max_chars,
                                        browser_error=_err_s)
        if _fb is None:
            return {**scrape_result,
                    "error": (_err_s + "; http fallback unavailable: run cap "
                              f"{self._HTTP_FALLBACK_CAP} spent")}
        if _fb.get("ok"):
            self._http_fallback_used = (getattr(self, "_http_fallback_used", 0)
                                        + 1)
            self._http_fallback_result[url] = (
                "http fallback succeeded in an earlier wave")
            return _fb
        note = ("browser scrape wall exceeded; http fallback failed: "
                + str(_fb.get("error") or "")[:120])
        self._http_fallback_result[url] = note
        return {**scrape_result, "error": _err_s + "; " + note}

    def http_fallback_scrape(self, url: str, max_chars: int = 0,
                             browser_error: str = "") -> Dict[str, Any]:
        """ONE lightweight HTTP retry for a page the browser scrape walled
        out on. Returns a research_scrape-shaped dict
        (scrape_transport="http-fallback") on any outcome, or None when the
        run's fallback cap (5) is spent. Honors a fixed 3 s gap between
        attempts; 25 s socket timeout; gzip + charset-aware decode; the
        SAME clean/gate pipeline runs downstream on the result."""
        if self._http_fallback_count >= self._HTTP_FALLBACK_CAP:
            return None
        _gap = self._HTTP_FALLBACK_GAP_S - (time.time()
                                            - self._http_fallback_last)
        if _gap > 0:
            time.sleep(_gap)
        self._http_fallback_last = time.time()
        self._http_fallback_count += 1
        _t0 = time.time()
        try:
            import gzip as _gzip
            import urllib.error as _uerr
            import urllib.request as _ureq
            req = _ureq.Request(url, headers={
                "User-Agent": _HTTP_FALLBACK_UA,
                "Accept": ("text/html,application/xhtml+xml,"
                           "application/xml;q=0.9,*/*;q=0.8"),
                "Accept-Language": "en-US,en;q=0.9",
                "Accept-Encoding": "gzip",
            })
            with _ureq.urlopen(req,
                               timeout=self._HTTP_FALLBACK_TIMEOUT_S) as resp:
                status = int(getattr(resp, "status", 0) or 0)
                body = resp.read()
                ctype = str(resp.headers.get("Content-Type") or "")
                enc = str(resp.headers.get("Content-Encoding") or "")
                final_url = str(resp.geturl() or url)
            if status >= 400:
                return {"ok": False, "url": url, "status_code": status,
                        "scrape_transport": "http-fallback",
                        "error": (f"http fallback: HTTP {status} "
                                  "(browser scrape wall exceeded; "
                                  "http fallback refused)")}
            if enc.lower() == "gzip" or body[:2] == b"\x1f\x8b":
                try:
                    body = _gzip.decompress(body)
                except OSError:
                    pass
            charset = ""
            m = re.search(r"(?i)charset=([\w\-]+)", ctype)
            if m:
                charset = m.group(1)
            if not charset:
                m = re.search(r'(?i)charset=["\']?([\w\-]+)',
                              body[:4096].decode("ascii", "ignore"))
                charset = m.group(1) if m else ""
            try:
                html_text = body.decode(charset or "utf-8", "replace")
            except (LookupError, UnicodeDecodeError):
                html_text = body.decode("utf-8", "replace")
            parsed = _http_html_text(html_text)
            text_content = parsed["text"]
            if max_chars and max_chars > 0 \
                    and len(text_content) > max_chars:
                text_content = text_content[:max_chars] + "…"
            if not text_content or len(text_content) < 40:
                return {"ok": False, "url": url, "status_code": status,
                        "scrape_transport": "http-fallback",
                        "error": ("http fallback: empty/thin body text "
                                  "(bot-wall, JS-only, or blank page)")}
            return {"ok": True,
                    "url": url, "final_url": final_url,
                    "title": parsed["title"],
                    "domain": self._extract_domain(url),
                    "tier": self._get_tier(self._extract_domain(url)),
                    "scrape_transport": "http-fallback",
                    "transport_note": ("browser scrape wall exceeded; "
                                       "http fallback"),
                    "browser_error": str(browser_error or "")[:160],
                    "http_fallback": True,
                    "fetched": self._now(),
                    "chars": len(text_content), "truncated": False,
                    "status_code": status,
                    "text": text_content, "raw_text": text_content,
                    "html": html_text,
                    "html_capped": False,
                    "links": [], "images": [], "videos": [],
                    "audios": [], "pdfs": [], "canvases": [],
                    "iframes": [], "meta": {},
                    "tables": [], "headings": [], "code_blocks": [],
                    "injection_flags": [], "injection_scanned": False,
                    "elapsed_s": round(time.time() - _t0, 2),
                    "key_backends_available": {"patchright": False}}
        except Exception as _fb_err:
            code = getattr(_fb_err, "code", 0)
            return {"ok": False, "url": url,
                    "status_code": int(code or 0),
                    "scrape_transport": "http-fallback",
                    "error": ("http fallback failed: "
                              + str(_fb_err)[:120])}

    def _extract_facts(self,
                       question: str,
                       pages: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Extract question-relevant sentences with source attribution."""
        q_terms = {w for w in re.findall(r"[a-z]{4,}", (question or "").lower())}
        facts: List[Dict[str, Any]] = []

        for page in pages or []:
            if not page.get("ok"):
                continue
            text = (page.get("clean") or {}).get("body_text") or ""
            if not text:
                continue
            sentences = self._sent_split.split(text)
            for sentence in sentences:
                sentence = " ".join(sentence.split())
                if not (FACT_MIN_SENTENCE_CHARS <= len(sentence)
                        <= FACT_MAX_SENTENCE_CHARS):
                    continue
                if _NAV_NOISE.search(sentence) and len(sentence.split()) < 14:
                    continue
                if len(_NAV_NOISE.findall(sentence)) >= FACT_NAV_NOISE_MAX_HITS:
                    continue
                if _REPEATED_TOKEN.search(sentence):
                    continue
                low = sentence.lower()
                score = sum(1 for t in q_terms if t in low)
                if score >= FACT_MIN_TERM_HITS:
                    facts.append({
                        "text": sentence,
                        "source_url": page["url"],
                        "source_domain": page.get("domain", ""),
                        "tier": page.get("tier", "unlisted"),
                        "score": score,
                    })

        merged: Dict[str, Dict[str, Any]] = {}
        for fact in facts:
            key = re.sub(r'\W+', ' ', fact["text"][:240].lower()).strip()
            if key not in merged:
                merged[key] = {**fact,
                               "source_urls": [fact["source_url"]],
                               "source_domains": [fact["source_domain"]]}
            else:
                if fact["source_url"] not in merged[key]["source_urls"]:
                    merged[key]["source_urls"].append(fact["source_url"])
                if fact["source_domain"] not in merged[key]["source_domains"]:
                    merged[key]["source_domains"].append(fact["source_domain"])

        out = list(merged.values())
        out.sort(key=lambda f: (-len(f["source_urls"]),
                                f["tier"] != "primary",
                                -f["score"]))
        return out[:FACT_MAX_FACTS]

    def _extract_domain(self, url: str) -> str:
        try:
            parsed = urlparse(url)
            domain = parsed.netloc.lower()
            if domain.startswith('www.'):
                domain = domain[4:]
            return domain
        except Exception:
            return ""

    def _get_tier(self, domain: str) -> str:
        if not domain:
            return "unlisted"
        for _category, entries in self.sites_data.get("categories", {}).items():
            for entry in entries:
                if domain.endswith(entry.get("domain", "")):
                    return entry.get("tier", "unlisted")
        return "unlisted"

    def _now(self) -> str:
        return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%MZ")

    def _pick_categories(self, question: str) -> List[str]:
        """Registry categories first when the question is about web design:
        searxng_integrated normalizes unknown search categories to general ON
        THE SEARCH SIDE, while the sites.json tier system uses the registry
        category ON THE RANKING SIDE, so 'webdesign' is safe to emit."""
        q = set(re.split(r"[^a-z0-9]+", (question or "").lower()))
        design_words = {
            "typography", "font", "typeface", "whitespace", "pairing", "layout",
            "wordpress", "woocommerce", "theme", "css", "design", "ux",
            "responsive", "avif", "webp", "lqip", "srcset", "editorial",
            "showcase", "typewolf"}
        if q & design_words:
            return ["webdesign", "general"]
        return ["general"]

    def health_check(self) -> Dict[str, Any]:
        scraper_health = self.scraper.health_check()
        searxng_stats = self.searxng_manager.get_engine_stats()
        return {
            "scraper": scraper_health,
            "searxng": searxng_stats,
            "research_bridge": {
                "excluded_domains_count": len(self.excluded_domains),
                "pages_fetched_this_process": PatchrightScraper._pages_fetched,
                "politeness_s": _POLITENESS_S,
            },
            "timestamp": time.time(),
        }

_BRIDGE: Optional[ResearchScraperBridge] = None

def get_bridge() -> ResearchScraperBridge:
    global _BRIDGE
    if _BRIDGE is None:
        _BRIDGE = ResearchScraperBridge()
    return _BRIDGE

def research_scrape(url: str, max_chars: int = 0,
                    slot: str = "") -> Dict[str, Any]:
    return get_bridge().research_scrape(url, max_chars=max_chars, slot=slot)

def research_search(query: str,
                    category: str = "general",
                    max_results: int = 12,
                    time_range: str = "",
                    language: str = "",
                    engines: Optional[List[str]] = None,
                    search_proxy: Optional[str] = None,
                    wall_s: Optional[float] = None) -> Dict[str, Any]:
    return get_bridge().research_search(
        query, category=category, max_results=max_results,
        time_range=time_range, language=language, engines=engines,
        search_proxy=search_proxy, wall_s=wall_s)

def research_deep(question: str,
                  categories: Optional[List[str]] = None,
                  max_pages: int = 0,
                  max_chars_per_page: int = 0,
                  max_total_seconds: float = DEFAULT_BUDGET_S,
                  pinned_sources: Optional[List[str]] = None,
                  enable_semantic_judge: bool = True,
                  min_accept_score: int = _relevance.ACCEPT_SCORE,
                  progress_cb: Optional[Any] = None,
                  engines: Optional[List[str]] = None,
                  slot: str = "",
                  search_proxy: Optional[str] = None,
                  resume_pool: Optional[List[Dict[str, Any]]] = None,
                  resume_lanes: Optional[List[Dict[str, Any]]] = None,
                  resume_pages: Optional[List[Dict[str, Any]]] = None,
                  page_cb: Optional[Any] = None,
                  site_catalog: Optional[List[Dict[str, Any]]] = None
                  ) -> Dict[str, Any]:
    return get_bridge().research_deep(
        question, categories=categories, max_pages=max_pages,
        max_chars_per_page=max_chars_per_page,
        max_total_seconds=max_total_seconds,
        pinned_sources=pinned_sources,
        enable_semantic_judge=enable_semantic_judge,
        min_accept_score=min_accept_score, progress_cb=progress_cb,
        engines=engines, slot=slot, search_proxy=search_proxy,
        resume_pool=resume_pool,
        resume_lanes=resume_lanes, resume_pages=resume_pages,
        page_cb=page_cb, site_catalog=site_catalog)

if __name__ == "__main__":
    if len(sys.argv) > 1:
        if sys.argv[1] == "search" and len(sys.argv) > 2:
            result = research_search(" ".join(sys.argv[2:]), max_results=3)
            print(json.dumps({k: v for k, v in result.items() if k == "ok"},
                             indent=2) if False else json.dumps(
                {**{k: v for k, v in result.items() if k != "results"},
                 "results": [r["url"] for r in result["results"]]}, indent=2))
        elif sys.argv[1] == "scrape" and len(sys.argv) > 2:
            result = research_scrape(sys.argv[2])
            print(json.dumps({**{k: v for k, v in result.items()
                                 if k not in ("raw_text", "html", "text", "links")},
                              "text_head": result.get("text", "")[:400],
                              "n_links": len(result.get("links", []))}, indent=2))
        else:
            result = research_deep(" ".join(sys.argv[1:]), max_pages=3, max_total_seconds=120)
            print(json.dumps({k: result[k] for k in
                              ("question", "page_cap", "pages_ok", "elapsed_s", "budget_hit")
                              if k in result} |
                             {"pages_ok": len(result["pages_fetched"]),
                              "skipped": len(result["skipped_pages"]),
                              "sources": result["sources"][:8],
                              "findings_head": [f["text"][:80] for f in result["findings"][:5]]},
                             indent=2))
    else:
        print("Usage:\n  python research_integration.py search <query>\n"
              "  python research_integration.py scrape <url>\n"
              "  python research_integration.py <question>")