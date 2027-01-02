"""Reads a web page or PDF: a plain request first, a real browser when that is not enough."""
from __future__ import annotations

import html as _html
import ipaddress
import os
import random
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import warnings
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Dict, List, Tuple

warnings.filterwarnings("ignore", module="urllib3")
import trafilatura

import store
from ranking import flat

BROWSERS = Path(sys.prefix).parent / "patchright-browsers"
if BROWSERS.is_dir():
    os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(BROWSERS))

READERS = 8
SITE_GAP = (4.0, 8.0)
AGENT = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36")
_MARKS = re.compile(r"(?<=[.,;:!?\"”’')])(?:\[(?:\d{1,3}|[a-z]|note \d+)\])+(?=[\s.,;:]|$)|\[(?:citation needed|edit)\]")
_browsers = threading.BoundedSemaphore(4)

_BOT_CHECK = re.compile(r"verify (that )?you('re| are) (a )?human|unusual traffic|just a moment|checking your browser|"
                        r"enable javascript and cookies|are you a robot|access denied", re.I)
_LINK = re.compile(r"""(?is)<a\b[^>]*?href\s*=\s*["'](https?://[^"'#\s]+)[^"']*["'][^>]*>(.*?)</a>""")
_TRACKING = re.compile(r"^(utm_\w+|fbclid|gclid|ref|ref_src|igshid|mc_\w+)$", re.I)
_STEERING = [re.compile(p, re.I) for p in (
    r"\b(?:ignore|disregard|forget)\s+(?:all\s+|any\s+)?(?:of\s+)?(?:the\s+|your\s+)?(?:previous|prior|above|earlier)\s+(?:instructions|rules|prompts?)\b",
    r"\byou\s+are\s+now\s+(?:an?\s+|my\s+|the\s+)?(?:\w+\s+)?(?:ai|assistant|agent|bot|model|chatbot)\b",
    r"\breveal\s+your\s+(?:system\s+)?(?:prompt|instructions|rules)\b", r"\b(?:ignore|override)\s+the\s+user\b",
    r"\|\s*im_start\s*\||<\|endoftext\||<\s*/?\s*system\s*>")]

_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]|\x1b\][^\x07]*\x07")
_ZERO_WIDTH = re.compile(r"[​‌‍⁠﻿]")
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c-\x1f\x7f]")

def sanitize(text: str) -> Tuple[str, List[str]]:
    """Text without hidden characters, and any passages written to steer an AI."""
    text = _CONTROL.sub(" ", _ZERO_WIDTH.sub("", _ANSI.sub("", text)))
    return text, [flat(text[max(0, m.start() - 40):m.end() + 80], 160) for p in _STEERING if (m := p.search(text))]

def domain(url: str) -> str:
    return (urllib.parse.urlsplit(url).hostname or "").lower().removeprefix("www.")


def site(url: str) -> str:
    parts = domain(url).split(".")
    keep = 3 if len(parts) > 2 and len(parts[-1]) == 2 and len(parts[-2]) <= 3 else 2
    return ".".join(parts[-keep:])


def canonical(url: str) -> str:
    try:
        p = urllib.parse.urlsplit(url.strip())
        if p.scheme not in ("http", "https") or not p.hostname:
            return ""
        query = [(k, v) for k, v in urllib.parse.parse_qsl(p.query, keep_blank_values=True) if not _TRACKING.match(k)]
        port = f":{p.port}" if p.port and p.port not in (80, 443) else ""
        return urllib.parse.urlunsplit((p.scheme, p.hostname.lower() + port, p.path or "/", urllib.parse.urlencode(query), ""))
    except ValueError:
        return ""


def same(url: str) -> str:
    """http/https, www and a final slash do not make another page."""
    p = urllib.parse.urlsplit(url)
    return f"{(p.netloc or '').removeprefix('www.')}{p.path.rstrip('/')}?{p.query}"


def public(url: str) -> bool:
    """A web page must not be able to send us to a service on this machine or network."""
    host = urllib.parse.urlsplit(url).hostname or ""
    try:
        infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except OSError:
        return False
    return bool(infos) and all(ipaddress.ip_address(i[4][0].split("%")[0]).is_global for i in infos)


def chromium(pw: Any) -> dict:
    """Which browser to start: the one named, else the one patchright brought, else one that is installed."""
    path = os.environ.get("GREYSEARCH_CHROMIUM") or ""
    if not path and not os.path.exists(pw.chromium.executable_path):
        path = next(filter(None, map(shutil.which, ("chromium", "chromium-browser", "google-chrome"))), "")
    # Its settings, certificates and caches stay in our folder instead of the user's.
    folder = store.HOME / "browser"
    (folder / "fontconfig").mkdir(parents=True, exist_ok=True)  # else browsers starting together write ~/.fontconfig
    own = dict.fromkeys(("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME"), str(folder))
    return {"env": {**os.environ, **own}, **({"executable_path": path} if path else {"channel": "chromium"})}


class NoBrowser(RuntimeError):
    """The browser of this computer does not start, whatever the page."""


def launch(pw: Any) -> Any:
    try:
        return pw.chromium.launch(headless=True, **chromium(pw), args=["--disable-gpu", "--no-first-run", "--no-default-browser-check"])
    except Exception as e:
        lacks = re.search(r"[\w.+-]+\.so[\w.]*(?=: cannot open shared object)", str(e))
        why = f"the system library {lacks[0]} is missing" if lacks else type(e).__name__
        raise NoBrowser(f"the browser does not start ({why}); run install.sh again") from None


def browse(url: str, timeout: float = 25, cap: int = 4_000_000) -> Tuple[int, str]:
    """Status and markup of a page after its scripts ran."""
    from patchright.sync_api import sync_playwright
    with _browsers, sync_playwright() as pw:
        browser = launch(pw)
        try:
            page = browser.new_context(user_agent=AGENT, locale="en-US", viewport={"width": 1366, "height": 900}).new_page()
            answer = page.goto(url, timeout=int(timeout * 1000), wait_until="domcontentloaded")
            return answer.status if answer else 0, page.content()[:cap]
        finally:
            browser.close()

class Gaps:
    """One page at a time from any one site, with a few seconds between."""

    def __init__(self) -> None:
        self.next: Dict[str, float] = {}
        self.full: set = set()
        self.lock = threading.Lock()

    def wait(self, name: str) -> None:
        with self.lock:
            now = time.monotonic()
            at = max(now, self.next.get(name, 0))
            self.next[name] = at + random.uniform(*SITE_GAP)
        if at > now:
            time.sleep(at - now)


class _Redirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not public(newurl):
            raise ValueError("not a public web address")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _download(url: str, timeout: float = 15, cap: int = 12_000_000) -> tuple:
    if not public(url):
        raise ValueError("not a public web address")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _Redirects)
    req = urllib.request.Request(url, headers={"User-Agent": f"greysearch/{store.VERSION}" if domain(url).endswith("wikipedia.org") else AGENT, "Accept-Language": "en,*;q=0.5",
                                               "Accept": "text/html,application/pdf,text/plain,*/*;q=0.8"})
    try:
        with opener.open(req, timeout=timeout) as r:
            charset = r.headers.get_content_charset() or "utf-8"
            return r.status, r.headers.get("content-type", ""), charset, r.read(cap), r.geturl()
    except urllib.error.HTTPError as e:
        return e.code, "", "utf-8", b"", url


def pdf_text(body: bytes) -> str:
    return subprocess.run([sys.executable, str(Path(__file__).with_name("pdf_text.py"))], input=body, capture_output=True, timeout=40,
                          check=False).stdout.decode("utf-8", "replace")


def _plain(raw: str) -> Dict[str, str]:
    """Every word on the page, for when no article can be made out."""
    title = re.search(r"(?is)<title[^>]*>(.*?)</title>", raw)
    body = re.sub(r"(?is)<(script|style|noscript|svg|template)\b.*?</\1>|<!--.*?-->", " ", raw)
    body = re.sub(r"(?i)<br\s*/?>|</(?:p|div|li|h[1-6]|tr)>", "\n", re.sub(r"(?i)</t[dh]>", " | ", body))
    lines = (flat(line) for line in _html.unescape(re.sub(r"<[^>]+>", " ", body)).split("\n"))
    return {"title": flat(_html.unescape(title[1])) if title else "", "text": "\n".join(line for line in lines if line)}

def page_text(raw: str, url: str) -> Dict[str, str]:
    got: dict = {}
    for how in ({"favor_precision": True}, {"favor_recall": True}):
        try:
            found = trafilatura.bare_extraction(raw, url=url, include_tables=True, include_comments=False, with_metadata=True, **how)
            got = found.as_dict() if found else {}
        except Exception:
            got = {}
        if len(got.get("text") or "") >= 1500:
            break
    plain, text = _plain(raw), got.get("text") or ""
    if len(text) < 300 or len(text) < 0.08 * len(plain["text"]):
        text = max(text, plain["text"], key=len)
    text = _MARKS.sub("", text)
    changed = re.search(r'"dateModified"\s*:\s*"(\d{4}-\d\d-\d\d)', raw)
    return {"text": text, "title": flat(got.get("title") or plain["title"], 200), "date": changed[1] if changed else str(got.get("date") or "")[:10]}

def read_page(url: str, gaps: Gaps, least: int = 300) -> dict:
    """Plain request first."""
    if site(url) in gaps.full:
        return {"ok": False, "url": url, "why": "left alone: this site said too many requests (429)"}
    gaps.wait(site(url))
    status, why, page = 0, "", {"text": "", "title": "", "date": ""}
    raw, final = "", url
    try:
        status, kind, charset, body, final = _download(url)
        if "pdf" in kind or body[:5] == b"%PDF-":
            page["text"] = pdf_text(body)
            why = "" if page["text"].strip() else "PDF without readable text"
        elif body:
            try:
                raw = body.decode(charset, "replace")
            except LookupError:
                raw = body.decode("utf-8", "replace")
            page = page_text(raw, final)
    except Exception as e:
        why = f"{type(e).__name__}: {flat(e, 90)}"
    if status == 429:
        gaps.full.add(site(url))
    if status in (404, 410, 429, 451) or why.startswith(("ValueError", "PDF")):
        return {"ok": False, "url": url, "why": why or f"refused or gone ({status})"}
    if len(page["text"]) < 400 and not _BOT_CHECK.search(raw[:20_000]):
        gaps.wait(site(url))
        try:
            status, raw = browse(url, 20)
            page, why = page_text(raw, final), ""
        except Exception as e:
            why = str(e) if isinstance(e, NoBrowser) else f"browser: {type(e).__name__}"
    text, flags = sanitize(page["text"])
    if len(text) < 2500 and _BOT_CHECK.search(f"{page['title']} {text}"):
        return {"ok": False, "url": url, "why": "asks for a human check; left alone"}
    if len(text.strip()) < least or status >= 400:
        return {"ok": False, "url": url, "why": why or (f"refused ({status})" if status >= 400 else "no readable text")}
    links = []
    for href, label in _LINK.findall(raw)[:1500]:
        href, label = canonical(_html.unescape(href)), flat(re.sub(r"<[^>]+>", " ", _html.unescape(label)), 160)
        if href and len(label) > 3 and site(href) != site(final):
            links.append((href, label))
    title = page["title"] or flat(text.strip().split("\n", 1)[0], 120)
    return {"ok": True, "url": canonical(final) or url, "title": title, "date": page["date"],
            "text": text.strip()[:400_000], "links": links, "flags": flags}

def read_pages(rows: List[dict], gaps: Gaps, deadline: float, enough: int = 10**6) -> Tuple[List[dict], List[dict]]:
    """Reads side by side, sites taking turns, until time is up or enough pages are in."""
    good: List[dict] = []
    bad: List[dict] = []
    if not rows:
        return good, bad
    seen: Counter = Counter()
    keyed = []
    for r in rows:
        keyed.append((seen[site(r["url"])], len(keyed), r))
        seen[site(r["url"])] += 1
    pool = ThreadPoolExecutor(READERS)
    jobs = {pool.submit(read_page, r["url"], gaps): r for _, _, r in sorted(keyed, key=lambda k: k[:2])}
    try:
        for job in as_completed(list(jobs), timeout=max(1.0, deadline - time.monotonic())):
            row = jobs.pop(job)
            try:
                page = job.result()
            except Exception as e:
                page = {"ok": False, "url": row["url"], "why": type(e).__name__}
            if page["ok"]:
                good.append({**page, "title": page["title"] or row["title"], "date": page["date"] or row["date"]})
            else:
                bad.append(page)
            if len(good) >= enough:
                break
    except TimeoutError:
        bad.extend({"url": r["url"], "why": "out of time"} for r in jobs.values())
    pool.shutdown(wait=False, cancel_futures=True)
    return good, bad
