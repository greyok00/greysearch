"""Which search engines a search may ask right now."""
from __future__ import annotations

import base64
import json
import math
import random
import re
import threading
import time
import urllib.parse
import urllib.request
from typing import Any, Dict, Iterable, List, Optional, Tuple

import store

HAND = 3
WEB_GAP = (25.0, 55.0)
API_GAP = (4.0, 8.0)
INSTANCE_GAP = (60.0, 120.0)
MAX_WAIT = 30.0
TRIES = 3
TRY_AGAIN = 7 * 86400.0

_REST = {"captcha": (12 * 3600, 72 * 3600), "refused": (6 * 3600, 48 * 3600), "too many": (3600, 12 * 3600),
         "broken": (1800, 24 * 3600), "slow": (600, 6 * 3600)}

_API = set("""wikipedia wikidata wikibooks wikiquote wikisource wikiversity wikivoyage wikinews wiktionary arxiv crossref
europepmc pubmed openalex pdbe github gitlab codeberg stackoverflow askubuntu superuser hackernews huggingface npm pypi
crates.io mdn openlibrary""".split()) | {"semantic scholar", "docker hub", "arch linux wiki", "microsoft learn"}

_BEST = {"general": ["google", "bing", "duckduckgo", "brave", "startpage", "mojeek", "qwant", "yahoo", "yandex"],
         "news": ["google news", "bing news", "reuters", "duckduckgo news", "brave.news", "yahoo news", "qwant news",
                  "startpage news", "mojeek news", "wikinews"],
         "science": ["arxiv", "pubmed", "semantic scholar", "crossref", "europepmc", "openalex", "google scholar"]}

_NOT_WEB = {"currency", "tineye", "libretranslate", "lingva", "mozhi", "dictzone", "mymemory translated", "openlibrary",
            "wikispecies", "ddg definitions", "cloudflareai", "wolframalpha", "yacy", "wikibooks", "wikiquote", "wikisource",
            "wikiversity", "wikivoyage", "google cse", "duckduckgo web", "wikidata"}
_LOCAL_LANGUAGE = {"360search", "abcnyheter", "baidu", "bpb", "quark", "sogou", "sogou wechat", "naver", "naver news",
                   "seznam", "searchch", "tagesschau", "ansa", "il post", "vuhuv", "gmx", "fireball", "fireball news"}

_catalog: Dict[str, Tuple[float, Dict[str, List[str]]]] = {}
_guard = threading.Lock()

def catalog(base_url: str) -> Dict[str, List[str]]:
    """Category -> engines, as the SearXNG server itself lists them."""
    with _guard:
        at, known = _catalog.get(base_url, (0.0, {}))
        if known and time.time() - at < 1800:
            return known
    out: Dict[str, List[str]] = {}
    try:
        with urllib.request.urlopen(f"{base_url.rstrip('/')}/config", timeout=6) as r:
            for engine in json.load(r).get("engines") or []:
                if engine.get("enabled"):
                    for category in engine.get("categories") or []:
                        out.setdefault(category, []).append(engine["name"])
    except Exception:
        return {}
    with _guard:
        _catalog[base_url] = (time.time(), out)
    return out

_HOME = re.compile(r"^(360search|acfun|baidu|bilibili|iqiyi|quark|sogou|naver|niconico|seznam|vuhuv|gmx|fireball|yandex music)\b")


def _candidates(base_url: str, category: str, query: str, language: str = "") -> List[str]:
    """Engines of the category. Ones that answer in one language only are asked when the question or language= is foreign."""
    category = category or "general"
    names = catalog(base_url).get(category, [])
    foreign = bool(re.search(r"[^\x00-\u024f\u2000-\u20cf]", query)) or (language or "en")[:2].lower() != "en"
    if category in ("general", "news"):
        names = [n for n in names if n not in _NOT_WEB]
    return names if foreign else [n for n in names if n not in _LOCAL_LANGUAGE and not _HOME.match(n)]

def _gap(name: str) -> float:
    return random.uniform(*(API_GAP if name in _API else INSTANCE_GAP if name.startswith("http") else WEB_GAP))

def never_answered(good: int, bad: int) -> bool:
    return not good and bad >= TRIES

def in_use(names: List[str]) -> List[str]:
    """Without the engines that never answered, which get one try a week once others do answer."""
    with store.db() as conn:
        rows = {r[0]: r[1:] for r in conn.execute("SELECT name, good, bad, seen FROM engines")}
    if not any(rows[n][0] for n in names if n in rows):
        return names
    return [n for n in names if n not in rows or not never_answered(*rows[n][:2]) or time.time() - rows[n][2] > TRY_AGAIN]

def _take(conn, names: List[str], count: int, best: List[str], now: float) -> Tuple[List[str], float]:
    rows = {r[0]: r[1:] for r in conn.execute("SELECT name, next_at, rest_until, good, bad FROM engines")}
    ready, soonest = [], float("inf")
    for name in names:
        next_at, rest_until, good, bad = rows.get(name, (0.0, 0.0, 0, 0))
        at = max(next_at, rest_until)
        if at > now:
            soonest = min(soonest, at)
            continue
        worth = (good + 1) / (good + bad + 2) * (1.6 if name in best else 1.0)
        ready.append((worth + random.uniform(0, 0.35), name))
    hand = [name for _, name in sorted(ready, reverse=True)[:count]]
    for name in hand:
        conn.execute("INSERT INTO engines (name, next_at) VALUES (?, ?) ON CONFLICT(name) DO UPDATE SET next_at = excluded.next_at",
                     (name, now + _gap(name)))
    return hand, soonest

def deal(base_url: str, category: str = "general", query: str = "", names: Iterable[str] = (), count: int = HAND,
         enough: int = 2, max_wait: float = MAX_WAIT, language: str = "", over: Optional[threading.Event] = None) -> List[str]:
    """A hand of rested engines, reserved for the caller; "over" ends the wait early."""
    wanted = list(names) or in_use(_candidates(base_url, category, query, language))
    if not wanted:
        return []
    enough = min(enough, len(wanted))
    end = time.time() + max_wait
    hand: List[str] = []
    while True:
        now = time.time()
        with store.db() as conn:
            more, soonest = _take(conn, [n for n in wanted if n not in hand], count - len(hand),
                                  _BEST.get(category or "general", []), now)
        hand += more
        if len(hand) >= enough or min(soonest, end) >= end:
            return hand
        if (over or threading.Event()).wait(min(max(0.2, soonest - now), max(0.2, end - now))):
            return hand

def _reason(error: str) -> str:
    e = error.lower()
    if "captcha" in e:
        return "captcha"
    if "too many" in e or "429" in e:
        return "too many"
    if "denied" in e or "403" in e or "refused" in e:
        return "refused"
    return "slow" if "timeout" in e or "timed out" in e else "broken"

def report(asked: Iterable[str], failed: Dict[str, str], answered: Iterable[str]) -> None:
    """What came of a search: refusals earn a rest that doubles each time in a row."""
    answered = set(answered)
    now = time.time()
    with store.db() as conn:
        for name in asked:
            if name in failed:
                kind = _reason(failed[name])
                first, longest = _REST[kind]
                row = conn.execute("SELECT strikes FROM engines WHERE name = ?", (name,)).fetchone()
                strikes = (row[0] if row else 0) + 1
                rest = min(longest, first * 2 ** min(strikes - 1, 8)) * random.uniform(0.9, 1.2)
                conn.execute("""INSERT INTO engines (name, rest_until, strikes, bad, why, seen) VALUES (?, ?, 1, 1, ?, ?)
                                ON CONFLICT(name) DO UPDATE SET rest_until = excluded.rest_until, strikes = strikes + 1,
                                bad = bad + 1, why = excluded.why, seen = excluded.seen""",
                             (name, now + rest, failed[name][:120], now))
            else:
                good = 1 if name in answered else 0
                conn.execute("""INSERT INTO engines (name, good, bad, seen) VALUES (?, ?, ?, ?) ON CONFLICT(name) DO UPDATE SET
                                strikes = 0, good = good + excluded.good, bad = bad + excluded.bad, why = '',
                                seen = excluded.seen""", (name, good, 1 - good, now))

def rest(name: str, error: str = "captcha") -> None:
    report([name], {name: error}, ())

def resting(name: str) -> float:
    """Seconds this one is still to be left alone after a refusal or no answer."""
    with store.db() as conn:
        row = conn.execute("SELECT rest_until FROM engines WHERE name = ?", (name,)).fetchone()
    return max(0.0, row[0] - time.time()) if row else 0.0

def reserve(name: str, low: float, high: float, within: float = float("inf")) -> float:
    """Book the next turn at something, unless it is further off than `within`; returns the seconds to wait for it."""
    now = time.time()
    with store.db() as conn:
        row = conn.execute("SELECT next_at FROM engines WHERE name = ?", (name,)).fetchone()
        at = max(now, row[0] if row else 0.0)
        if at - now > within:
            return at - now
        conn.execute("INSERT INTO engines (name, next_at) VALUES (?, ?) ON CONFLICT(name) DO UPDATE SET next_at = excluded.next_at",
                     (name, at + random.uniform(low, high)))
    return at - now

def give_back(name: str, at: float, low: float) -> None:
    """Free the turn booked for `at`, unless somebody has queued up behind it; the pause before it still holds."""
    with store.db() as conn:
        conn.execute("UPDATE engines SET next_at = ? WHERE name = ? AND next_at < ?", (at, name, at + 2 * low))

def waits(names: List[str], count: int) -> List[str]:
    """The `count` engines of these that are free soonest."""
    with store.db() as conn:
        at = dict(conn.execute("SELECT name, next_at FROM engines"))
    now = time.time()
    return sorted(names, key=lambda n: (max(0.0, at.get(n, 0.0) - now), random.random()))[:count]

def stats(names: Optional[Iterable[str]] = None) -> Dict[str, Dict[str, Any]]:
    """What real searches showed."""
    now, wanted = time.time(), set(names) if names is not None else None
    with store.db() as conn:
        rows = conn.execute("SELECT name, rest_until, good, bad, why, seen FROM engines WHERE seen > 0").fetchall()
    return {n: {"working": until <= now, "error": why or None, "rate_limited": until > now,
                "rests_for_s": max(0, round(until - now)), "answers": good, "refusals": bad, "response_time": 0,
                "last_tested": seen}
            for n, until, good, bad, why, seen in rows if wanted is None or n in wanted}

def address(link: str) -> str:
    """The real address behind an engine's click counter, or nothing when it cannot be told."""
    link = f"https:{link}" if link.startswith("//") else link
    try:
        part = urllib.parse.urlsplit(link)
        host = part.hostname or ""
    except ValueError:
        return ""
    query = urllib.parse.parse_qs(part.query)
    if "uddg" in query:
        return query["uddg"][0]
    if host.endswith("bing.com") and part.path.startswith("/ck/"):
        code = (query.get("u") or [""])[0].removeprefix("a1")
        try:
            found = base64.urlsafe_b64decode(code + "=" * (-len(code) % 4)).decode("utf-8", "ignore")
        except ValueError:
            return ""
        return re.sub(r"[?&]msockid=[0-9a-f]+$", "", found)
    if host.endswith("search.yahoo.com") and "/RU=" in part.path:
        return urllib.parse.unquote(part.path.split("/RU=", 1)[1].split("/RK=", 1)[0])
    if host == "url" or part.path == "/url":
        inside = [v for key in ("q", "url") for v in query.get(key, []) if v.startswith("http")]
        if inside or host in ("", "url") or "google." in host:
            return inside[0] if inside else ""
    return link

def _rows(data: Dict[str, Any]) -> List[dict]:
    """Results and info boxes alike: Wikipedia answers with a box and no result."""
    boxes = [{**b, "title": b.get("infobox"), "url": next((u for u in [b.get("id"), *(x.get("url") for x in b.get("urls") or [])]
                                                           if str(u).startswith("http")), ""), "positions": [1]} for b in data.get("infoboxes") or []]
    return [*(data.get("results") or []), *boxes]

def search(base_url: str, query: str, category: str = "general", names: Iterable[str] = (), count: int = HAND,
           timeout: float = 30.0, max_wait: float = MAX_WAIT, language: str = "", enough: int = 2,
           over: Optional[threading.Event] = None) -> Tuple[List[dict], List[str]]:
    """One paced search on the local SearXNG."""
    hand = deal(base_url, category, query, names, count, enough, max_wait, language, over)
    if not hand:
        return [], []
    params = {"q": query, "format": "json", "engines": ",".join(hand), **({"language": language} if language else {})}
    try:
        with urllib.request.urlopen(f"{base_url.rstrip('/')}/search?" + urllib.parse.urlencode(params), timeout=timeout) as r:
            data = json.load(r)
    except Exception:
        return [], hand
    note(hand, data, query)
    rows = [{**r, "url": address(str(r.get("url") or ""))} for r in _rows(data)]
    return [r for r in rows if r["url"]], hand

_FILLER = set("the and for how what when where which who why does did can with from are was were this that you your best get way".split())

def on_topic(query: str, row: dict) -> bool:
    words = {w for w in re.findall(r"[a-z0-9]{3,}", query.lower())}
    words = words - _FILLER or words
    text = f"{row.get('title')} {row.get('content')} {row.get('url')}".lower()
    # An error code or a model name is the point of the question: "error" and "mean" alone do not answer it.
    codes, joined = {w for w in words if re.search(r"[a-z]", w) and re.search(r"[0-9]", w)}, re.sub(r"[^a-z0-9]", "", text)
    if codes and not any(c in joined for c in codes):
        return False
    return sum(w in text or w in codes and w in joined for w in words) >= min(len(words), max(2, math.ceil(len(words) * 0.5)))

def note(hand: Iterable[str], data: Dict[str, Any], query: str) -> None:
    """Learn from a SearXNG answer: who refused, and who answered with filler."""
    hand = list(hand)
    if not hand:
        return
    failed = {str(u[0]): str(u[1]) for u in data.get("unresponsive_engines") or [] if len(u) > 1}
    report(hand, {n: failed[n] for n in hand if n in failed},
           {e for r in _rows(data) if on_topic(query, r) for e in r.get("engines") or [r.get("engine")]})
