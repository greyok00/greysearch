"""Ask a search engine on its own page, with no SearXNG in between."""
from __future__ import annotations

import gzip
import html as _html
import json
import os
import random
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from typing import Dict, Iterable, List, Optional, Tuple

import engine_rota
import store
from page_reader import NoBrowser, _browsers, browse, launch
from ranking import bm25, tokens

PAGES = {
    "duckduckgo": "https://html.duckduckgo.com/html/?q={q}",
    "bing": "https://www.bing.com/search?q={q}",
    "brave": "https://search.brave.com/search?q={q}",
    "yahoo": "https://search.yahoo.com/search?p={q}",
    "google": "https://www.google.com/search?q={q}",
    "startpage": "https://www.startpage.com/do/search?query={q}",
    "mojeek": "https://www.mojeek.com/search?q={q}",
    "yandex": "https://yandex.com/search/?text={q}",
}
USUAL = ("duckduckgo", "bing", "brave", "yahoo")
LATE_S = 40.0
_OWN = {"duckduckgo": "duckduckgo.com", "bing": "bing.com|microsoft.com|msn.com", "brave": "brave.com",
        "yahoo": "yahoo.com|yimg.com", "google": "google.com|gstatic.com|googleusercontent.com",
        "startpage": "startpage.com", "mojeek": "mojeek.com", "yandex": "yandex.com|yandex.ru|yandex.net"}
_WALL = re.compile(r"unusual traffic|/sorry/index|verify (that )?you('re| are) (a )?human|smartcaptcha|"
                   r"anomaly-modal|cf-challenge|<title>\s*(captcha|verification|just a moment)", re.I)
_LINK = re.compile(r"""(?is)<a\b[^>]*?href\s*=\s*["']([^"']+)["'][^>]*>(.*?)</a>""")
_AD = re.compile(r"/aclk|duckduckgo\.com/y\.js|googleadservices|bing\.com/aclick|cbclk|r\.search\.yahoo\.com/cbclk", re.I)

SERVER_LIST = "https://searx.space/data/instances.json"
_servers: Tuple[float, List[str]] = (0.0, [])

def local_url() -> str:
    return (os.environ.get("GREYSEARCH_SEARXNG_URL") or "http://127.0.0.1:8888").rstrip("/")

def _text(markup: str) -> str:
    return re.sub(r"\s+", " ", _html.unescape(re.sub(r"<!--.*?-->|<[^>]+>", " ", markup))).strip()

def _brave_rows(page: str) -> List[Tuple[str, str, str]]:
    """Brave hides the addresses in its links; the page's own data has them."""
    text = r'"((?:[^"\\]|\\.)*)"'
    rows = []
    for m in re.finditer(rf"title:{text},url:{text}(.{{0,2500}})", page, re.S):
        found = re.search(rf"description:{text}", m[3])
        try:
            rows.append((json.loads(f'"{m[2]}"'), _text(json.loads(f'"{m[1]}"')),
                         _text(json.loads(f'"{found[1]}"')) if found else ""))
        except ValueError:
            continue
    return rows

def parse(engine: str, page: str, limit: int = 20) -> List[dict]:
    """Result links are the ones with a heading; the text up to the next one is the snippet."""
    page = page if engine == "brave" else re.sub(r"(?is)<(script|style|svg|noscript)\b.*?</\1>", " ", page)
    if engine == "brave":
        raw = _brave_rows(page)
    else:
        links = []
        for m in _LINK.finditer(page):
            before = page[max(0, m.start() - 400):m.start()].lower()
            heading = re.search(r"(?is)<h[23]\b[^>]*>(.*?)</h[23]>", m[2])
            inside = max(before.rfind("<h2"), before.rfind("<h3")) > max(before.rfind("</h2"), before.rfind("</h3"))
            if not (heading or inside or "result__a" in page[m.start():m.start() + 200]) or _AD.search(m[1]):
                continue
            links.append((m.start(), m.end(), engine_rota.address(_html.unescape(m[1])), _text(heading[1] if heading else m[2])))
        raw = [(url, title, _text(page[end:links[i + 1][0] if i + 1 < len(links) else end + 3000].rsplit("<", 1)[0]))
               for i, (_, end, url, title) in enumerate(links)]
    own = re.compile(rf"(^|\.)({_OWN[engine].replace('.', chr(92) + '.')})$")
    out: Dict[str, dict] = {}
    for url, title, snippet in raw:
        host = urllib.parse.urlsplit(url).hostname or ""
        if url.startswith("http") and title and not own.search(host) and not _AD.search(url):
            row = out.setdefault(url, {"title": title[:300], "url": url, "content": snippet[:500], "engine": engine,
                                       "engines": [engine], "positions": [len(out) + 1]})
            if len(snippet) > len(row["content"]):
                row["content"] = snippet[:500]
    return list(out.values())[:limit]

OFFLINE = "no internet connection"


def online() -> bool:
    """Tells a computer without a connection from an engine that does not answer."""
    try:
        urllib.request.urlopen(urllib.request.Request("https://en.wikipedia.org/", method="HEAD", headers={"User-Agent": f"greysearch/{store.VERSION}"}), timeout=8).close()
    except urllib.error.HTTPError:
        pass
    except OSError:
        return False
    return True


def ask(engine: str, query: str, limit: int = 20, patience: float = 45.0,
        over: Optional[threading.Event] = None) -> Tuple[List[dict], str]:
    """One engine, one search; `over` is set once nobody needs the answer any more."""
    engine = engine.strip().lower()
    if engine not in PAGES:
        return [], "no direct page known"
    lane = f"direct {engine}"
    left = engine_rota.resting(lane)
    if left:
        return [], f"resting {left / 3600:.1f} h after it refused or did not answer"
    wait = engine_rota.reserve(engine, *engine_rota.WEB_GAP, within=patience)
    if wait > patience:
        return [], f"asked too recently, free in {wait:.0f} s"
    turn = time.time() + wait
    if (over or threading.Event()).wait(max(0.0, wait)):
        engine_rota.give_back(engine, turn, engine_rota.WEB_GAP[0])
        return [], "not needed any more"
    try:
        status, page = browse(PAGES[engine].format(q=urllib.parse.quote_plus(query)))
    except NoBrowser as e:
        return [], str(e)
    except Exception as e:
        if not online():
            return [], OFFLINE
        engine_rota.rest(lane, "timeout" if "imeout" in type(e).__name__ else "no answer")
        return [], type(e).__name__
    rows = parse(engine, page, limit)
    if not rows and _WALL.search(page):
        engine_rota.rest(lane, "captcha")
        return [], "asked for a human check; left alone"
    if status == 429 or status in (401, 403):
        engine_rota.rest(lane, "too many requests" if status == 429 else "access denied")
        return [], f"refused ({status})"
    engine_rota.report([lane], {}, [lane] if any(engine_rota.on_topic(query, r) for r in rows) else [])
    return rows, "" if rows else "no results"

def ask_instance(base: str, query: str, limit: int = 20, patience: float = 40.0) -> Tuple[List[dict], str]:
    """One search on a public SearXNG server the way a visitor does it: open the page, let its bot check finish, type, press Enter."""
    from patchright.sync_api import sync_playwright
    base = base.rstrip("/")
    host = urllib.parse.urlsplit(base).hostname or base
    box = "input[name='q'], #q"
    try:
        with _browsers, sync_playwright() as pw:
            browser = launch(pw)
            try:
                page = browser.new_context(locale="en-US", viewport={"width": 1366, "height": 900}).new_page()
                answer = page.goto(base + "/", timeout=25_000, wait_until="domcontentloaded")
                status = answer.status if answer else 0
                if status >= 400 and status not in (403, 503):
                    engine_rota.rest(base, "too many requests" if status == 429 else "refused")
                    return [], f"refused ({status})"
                try:
                    page.wait_for_selector(box, timeout=int(patience * 1000))
                except Exception:
                    engine_rota.rest(base, "refused: its bot check did not let us in")
                    return [], "its bot check did not let us in"
                page.wait_for_timeout(random.uniform(2500, 5000))
                page.locator(box).first.press_sequentially(query, delay=random.uniform(45, 90))
                page.keyboard.press("Enter")
                page.wait_for_selector("article.result, #urls .dialog-error, .dialog-error-block", timeout=25_000)
                rows = page.evaluate("""() => [...document.querySelectorAll('article.result')].map(a => {
                    const l = a.querySelector('h3 a') || a.querySelector('a[href]');
                    return {title: l ? l.innerText.trim() : '', url: l ? l.href : '',
                            content: ((a.querySelector('.content') || {}).innerText || '').trim()}; })""")
            finally:
                browser.close()
    except NoBrowser as e:
        return [], str(e)
    except Exception as e:
        if not online():
            return [], OFFLINE
        engine_rota.rest(base, "timeout" if "imeout" in type(e).__name__ else "no answer")
        return [], type(e).__name__
    rows = [{**r, "url": engine_rota.address(r["url"])} for r in rows]
    rows = [{**r, "engine": host, "engines": [host], "positions": [i + 1]} for i, r in enumerate(rows)
            if r["url"].startswith("http") and r["title"] and engine_rota.on_topic(query, r)][:limit]
    if rows:
        engine_rota.report([base], {}, [base])
    else:
        engine_rota.rest(base, "no useful results")
    return rows, "" if rows else "no useful results"

def _json(url: str) -> dict:
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": f"greysearch/{store.VERSION}", "Accept-Encoding": "gzip"}), timeout=10) as r:
        body = r.read()
    return json.loads(gzip.decompress(body) if body[:2] == b"\x1f\x8b" else body)

def public_servers() -> List[str]:
    """Public SearXNG servers that answered searches lately, from the project's own list."""
    global _servers
    if time.time() - _servers[0] > 3600:
        known = _json(SERVER_LIST).get("instances") or {}
        good = [url.rstrip("/") for url, info in known.items()
                if url.startswith("https://") and info.get("network_type") == "normal" and (info.get("http") or {}).get("status_code") == 200
                and not ((info.get("timing") or {}).get("search") or {"error": 1}).get("error")]
        _servers = (time.time(), good)
    return _servers[1]

def instances(query: str, limit: int = 20, tries: int = 2) -> Tuple[List[dict], List[str]]:
    """Public SearXNG servers, a different one each time, until one answers."""
    asked: List[str] = []
    try:
        pool = engine_rota.in_use(public_servers())
    except (OSError, ValueError):
        return [], asked
    for _ in range(tries):
        hand = engine_rota.deal("", names=[u for u in pool if u not in asked], count=1, max_wait=0)
        if not hand:
            break
        asked += hand
        rows, _why = ask_instance(hand[0], query, limit)
        if rows:
            return rows, asked
    return [], asked

def turns(count: int = 2) -> Tuple[List[str], Dict[str, str]]:
    """The engines whose turn is next, soonest first, and why others are left out."""
    left = {e: engine_rota.resting(f"direct {e}") for e in USUAL}
    return (engine_rota.waits([e for e in USUAL if not left[e]], count),
            {e: f"resting {s / 3600:.1f} h after it refused or did not answer" for e, s in left.items() if s})

def search(query: str, limit: int = 20, count: int = 2) -> Tuple[List[dict], List[str]]:
    return together(query, turns(count)[0], limit)[:2]

def together(query: str, names: List[str], limit: int) -> Tuple[List[dict], List[str], Dict[str, str]]:
    if not names:
        return [], [], {}
    with ThreadPoolExecutor(min(4, len(names))) as pool:
        answers = dict(zip(names, pool.map(lambda n: ask(n, query, limit), names)))
    merged: Dict[str, dict] = {}
    for place in range(limit):
        for rows, _ in answers.values():
            if place < len(rows):
                row = rows[place]
                old = merged.setdefault(row["url"], row)
                if old is not row:
                    old["engines"] = sorted({*old["engines"], *row["engines"]})
                    old["positions"] = old["positions"] + row["positions"]
    return list(merged.values()), names, {n: why for n, (_, why) in answers.items() if why}

def named(query: str, names: Iterable[str], limit: int = 20, base_url: str = "") -> dict:
    """The engines the caller picked, through the local SearXNG where it has them, else on their own page."""
    names = [n for n in dict.fromkeys(str(n).strip().lower() for n in names) if n]
    base_url = base_url or local_url()
    known = {n for group in engine_rota.catalog(base_url).values() for n in group}
    local = [n for n in names if n in known and not engine_rota.resting(n)]
    rows: List[dict] = []
    if local:
        rows, _ = engine_rota.search(base_url, query, names=local, count=len(local), max_wait=60)
    answered = {e for r in rows for e in r.get("engines") or [r.get("engine")]}
    missing = [n for n in names if n not in answered]
    more, _, why = together(query, [n for n in missing if n in PAGES], limit)
    seen = {r.get("url") for r in rows}
    rows = list(rows) + [r for r in more if r["url"] not in seen]
    answered |= {e for r in more for e in r["engines"]}
    for n in missing:
        if n not in answered and n not in why:
            left = engine_rota.resting(n)
            why[n] = (f"resting {left / 3600:.1f} h after it refused or did not answer" if left else "gave no results" if n in known
                      else "not a known engine; see " + base_url + "/preferences")
    return {"ok": bool(rows), "query": query, "engines_asked": names, "engines_answered": sorted(answered & set(names)),
            "engines_silent": {n: w for n, w in why.items() if n not in answered},
            "results": [{"title": r.get("title"), "url": r.get("url"), "snippet": r.get("content") or "",
                         "engine": ", ".join(r.get("engines") or [])} for r in rows[:limit]]}

def reference(query: str, code: bool = False, limit: int = 5) -> List[dict]:
    """Wikipedia, and for technical questions Stack Overflow, through their own search."""
    q = urllib.parse.quote_plus(query)
    rows: List[dict] = []
    try:
        if code and not engine_rota.resting("stackexchange"):
            found = _json(f"https://api.stackexchange.com/2.3/search/advanced?order=desc&sort=relevance&site=stackoverflow&accepted=True&pagesize={limit}&q={q}")
            rows += [(r["link"], _html.unescape(r["title"]), ", ".join(r.get("tags") or [])) for r in found.get("items") or []]
            if found.get("backoff") or found.get("quota_remaining", 9) < 5:
                engine_rota.rest("stackexchange", "too many requests")
    except (OSError, ValueError, KeyError):
        pass
    try:
        found = _json(f"https://en.wikipedia.org/w/api.php?action=query&list=search&format=json&srlimit={limit}&srsearch={q}")
        rows += [("https://en.wikipedia.org/wiki/" + urllib.parse.quote(r["title"].replace(" ", "_")), r["title"], _text(r["snippet"]))
                 for r in found["query"]["search"]]
    except (OSError, ValueError, KeyError):
        pass
    return [{"url": u, "title": t, "content": s, "engine": "stackoverflow" if "stackoverflow" in u else "wikipedia",
             "engines": ["stackoverflow" if "stackoverflow" in u else "wikipedia"], "positions": [3 + i]} for i, (u, t, s) in enumerate(rows)]

MEDIA = ("img_src", "thumbnail_src", "thumbnail", "resolution", "img_format", "filesize", "source", "iframe_src", "length",
         "author", "authors", "publishedDate", "latitude", "longitude", "boundingbox", "address", "magnetlink", "seed",
         "leech", "files", "doi", "pdf_url", "journal", "publisher", "isbn", "price", "views", "template")

def _hands(base_url: str, query: str, category: str, enough: int, end: float, last: float, over: threading.Event,
           language: str = "") -> Tuple[List[dict], List[str]]:
    """Deal the local SearXNG fresh engines until enough rows fit the question; the first hand may come late."""
    rows: List[dict] = []
    asked: List[str] = []
    while (left := (end if rows else last) - time.monotonic()) > 1 and len(rows) < enough and not over.is_set():
        got, hand = engine_rota.search(base_url, query, category, timeout=max(2.0, left), max_wait=0.5 if rows else max(0.5, left - 4),
                                       language=language, enough=1, over=over)
        if not hand:
            break
        asked += hand
        rows += [r for r in got if r.get("url") and engine_rota.on_topic(query, r)]
    return rows, asked

def _page(name: str, query: str, limit: int, patience: float, over: threading.Event) -> Tuple[List[dict], List[str], Dict[str, str]]:
    rows, why = ask(name, query, limit, patience, over)
    return rows, [name], {name: why} if why else {}

def quick(query: str, limit: int = 12, category: str = "general", patience: float = 14.0, language: str = "") -> dict:
    """The local SearXNG and two engine pages side by side: links in seconds."""
    base_url = local_url()
    category = category or "general"
    names, silent = turns(len(USUAL)) if category == "general" and not language else ([], {})
    began = time.monotonic()
    enough, end, last = min(limit, 8), began + patience, began + max(patience, LATE_S)  # late links are better than none
    settle, over, encyclopedia = end - patience / 2, threading.Event(), category == "general" and not language
    pool = ThreadPoolExecutor(2 + len(names))
    jobs = {pool.submit(_hands, base_url, query, category, enough, end, last, over, language): "local"}
    # Each engine on its own, so that one still pausing does not hold back the other; the next one steps in for an empty answer.
    jobs.update({pool.submit(_page, name, query, limit, last - began - 5, over): "pages" for name in names[:2]})
    lists, ladder, waiting, spare, useful = [], [], set(jobs), names[2:], False
    if (category != "general" or language) and not engine_rota.catalog(base_url):
        silent["your SearXNG"] = f"none at {base_url}; a category or a language needs it"
    while waiting and (now := time.monotonic()) < (end if useful else last):
        done, waiting = wait(waiting, timeout=max(0.1, (settle if now < settle else end if now < end else last) - now), return_when=FIRST_COMPLETED)
        for job in done:
            rows, asked, *why = ([], []) if job.exception() else job.result()
            silent.update(*why)
            rows = [r for r in rows if engine_rota.on_topic(query, r)]
            ladder.append(f"{jobs[job]}: {len(rows)} results ({', '.join(asked) or 'no engine was free'})")
            lists.append(rows)
            # An encyclopedia page that only shares words with the question must not end the wait for the engines.
            useful |= any(jobs[job] != "reference" or engine_rota.on_topic(query, {"title": r.get("title"), "content": "", "url": ""}) for r in rows)
            if jobs[job] == "pages" and not rows and spare and last - time.monotonic() > 5:
                more = pool.submit(_page, spare.pop(0), query, limit, last - time.monotonic() - 5, over)
                jobs[more] = "pages"
                waiting.add(more)
        short = sum(map(len, lists)) < enough
        if encyclopedia and short and (time.monotonic() >= settle or not any(jobs[job] == "local" for job in waiting)):
            encyclopedia = False
            more = pool.submit(lambda: (reference(query, limit=limit), ["wikipedia"]))  # open to programs, so never used up
            jobs[more] = "reference"
            waiting.add(more)
        if not short and (len(lists) == len(jobs) or time.monotonic() > settle):
            break
    over.set()
    pool.shutdown(wait=False, cancel_futures=True)
    if not any(lists) and any(jobs[job] == "pages" for job in waiting):
        silent["search engines"] = f"no answer within {last - began:.0f} seconds; try again in a minute"
    found: Dict[str, dict] = {}
    for r in (r for rows in lists for r in rows):
        row = found.setdefault(r["url"].rstrip("/"), {"title": r.get("title") or "", "url": r["url"], "snippet": "", "names": set(), "place": 0.0})
        row["snippet"] = max(row["snippet"], r.get("content") or "", key=len)
        row["names"] |= {str(e) for e in r.get("engines") or [r.get("engine")] if e}
        for key in MEDIA:
            if r.get(key) not in (None, "", [], {}) and key not in row.setdefault("more", {}):
                row["more"][key] = r[key]
        row["place"] += sum(1 / (5 + int(p)) for p in r.get("positions") or [10])
    rows = list(found.values())
    words = bm25([tokens(f"{r['title']} {r['title']} {r['snippet']}") for r in rows], tokens(query))
    top = max(words, default=0) or 1
    order = sorted(range(len(rows)), key=lambda i: -(words[i] / top + 2 * rows[i]["place"]))
    best = [rows[i] for i in order][:limit]
    return {"ok": len(best) >= min(limit, 5), "query": query, "category": category,
            "results": [{"title": r["title"], "url": r["url"], "snippet": r["snippet"], "engine": ", ".join(sorted(r["names"])), **r.get("more", {})} for r in best],
            "ladder": ladder, "engines_silent": silent, "engines_tried": sorted({n for r in best for n in r["names"]})}

__all__ = ["PAGES", "USUAL", "ask", "ask_instance", "instances", "named", "parse", "quick", "search"]
