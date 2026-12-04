#!/usr/bin/env python3
"""rescue_paid.py - the ONE-SHOT paid-search last rung.

Fires only when every free engine has starved for a given phase, and then
only once per engine per phase: it sends the search query through the
existing proxy contract (proxy_mode "on"), parses the result links, and
returns to direct for every page fetch, forever. The paid lane is never
used for anything except that single search request; the one-shot state is
persisted so a retry cannot double-bill without an owner reset.

The owner's standing law (2026-11-05 + 2026-11-25): page access NEVER
rides the proxy; the mode is armed only when the operator says the word.
An armed-but-empty result is returned honestly as an error code.

  python3 rescue_paid.py "the query"          # respects the one-shot state
  python3 rescue_paid.py --force "the query"  # owner-reset one-shot
"""
from __future__ import annotations

import html
import json
import os
import pathlib
import re
import time
import urllib.parse

import proxy_mode

STATE_FILE = pathlib.Path.home() / ".config" / "greysearch" / "rescue-oneshot.json"
SEARCH_ENDPOINTS = (
    "https://www.bing.com/search?q={q}&count=15",
    "https://html.duckduckgo.com/html/?q={q}",
)
MAX_LINKS = 15
_TTL_S = 86400.0


def _load_state() -> dict:
    try:
        return json.loads(STATE_FILE.read_text())
    except Exception:
        return {}


def _save_state(state: dict) -> None:
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps(state, indent=1))


def _key(scope: str) -> str:
    return f"{scope}:{time.strftime('%Y-%m-%d')}"


def already_spent(scope: str) -> bool:
    """True when this phase's one paid search already happened today."""
    state = _load_state()
    return bool(state.get(_key(scope)))


def arm(scope: str) -> None:
    state = _load_state()
    state[_key(scope)] = {"armed": time.time()}
    _save_state(state)


def reset_for_owner() -> None:
    _save_state({})


def one_shot_search(query: str, scope: str = "default",
                    mode: str = "on", timeout: float = 25.0) -> dict:
    """The single paid search. Returns {links: [{title, url}], spent: bool,
    engine}. Every link is cleaned; page fetches happen elsewhere, direct."""
    key = _key(scope)
    state = _load_state()
    if key in state:
        return {"ok": False, "error": "ONESHOT_SPENT", "spent": True,
                "note": "one-shot for this scope already used today"}
    if str(mode).lower() != "on":
        return {"ok": False, "error": "MODE_OFF",
                "note": "the rescue rung runs the proxy search only"}
    arm_state_ok = False
    try:
        proxy_mode.build_search_opener(proxy_mode.prepared(mode))
        arm_state_ok = True
    except proxy_mode.ProxyModeError as exc:
        return {"ok": False, "error": str(exc.code)}
    if not arm_state_ok:
        return {"ok": False, "error": "UNUSABLE"}
    links: list[dict] = []
    engine_used = None
    for endpoint in SEARCH_ENDPOINTS:
        url = endpoint.format(q=urllib.parse.quote(query, safe=""))
        try:
            # ONE search hop through the credentialed opener, exactly like
            # proxy_mode.open_search(mode=on) - and nothing after it.
            body = proxy_mode.open_search(url, timeout=timeout,
                                          mode=mode).read().decode("utf-8",
                                                                   "ignore")
        except proxy_mode.ProxyModeError as exc:
            return {"ok": False, "error": str(exc.code)}
        except Exception:
            continue
        links = _parse_links(body)
        if links:
            engine_used = urllib.parse.urlsplit(url).netloc
            break
    state = _load_state()
    state[key] = {"spent": time.time(), "query_len": len(query),
                  "links": len(links), "engine": engine_used,
                  "never_page_fetch": True}
    _save_state(state)
    return {"ok": bool(links), "links": links[:MAX_LINKS],
            "engine": engine_used, "spent": True}


def _clean_link(link: str) -> str | None:
    link = html.unescape(str(link or ""))
    parsed = urllib.parse.urlsplit(link)
    host = parsed.netloc.lower()
    if parsed.scheme not in ("http", "https") or host in (
            "www.google.com",) or host.endswith(("duckduckgo.com",
                                                 "bing.com",
                                                 "google.com")):
        return None
    if "uddg=" in parsed.query:              # DDG tracking redirect
        q = urllib.parse.parse_qs(parsed.query).get("uddg", [""])
        if q:
            link = urllib.parse.unquote(q[0])
    for junk in ("utm_", "msockid=", "mkt_tok=", "yclid=", "fbclid="):
        link = re.sub(r"[?&]" + junk + r"[^&]*", "", link)
    return link


def _parse_links(body: str) -> list[dict]:
    out: dict[str, dict] = {}
    bing_blocks = re.findall(
        r"<h2[^>]*class=\"b_algo\".{0,700}?</h2>|<li class=\"b_algo\".{0,900}?"
        r"</li>", body, re.S)
    for block in bing_blocks:
        m = re.search(r'href="(https?://[^"]+)"[^>]*>(.*?)</a>', block, re.S)
        if not m:
            continue
        link = _clean_link(m.group(1))
        title = html.unescape(re.sub(r"<[^>]+>", "", m.group(2))).strip()
        if link and title and len(title) > 12 and link not in out:
            out[link] = {"title": title[:180], "url": link}
    if not out:
        for m in re.finditer(
                r"<a[^>]+href=\"(https?://[^\"]+)\"[^>]*>(.*?)</a>",
                body, re.S):
            link = _clean_link(m.group(1))
            title = html.unescape(re.sub(r"<[^>]+>", "", m.group(2))).strip()
            if link and title and len(title) > 24 and "://" in link \
                    and link not in out and "http" not in title.lower():
                out[link] = {"title": title[:180], "url": link}
    return list(out.values())


def usage_report() -> dict:
    state = _load_state()
    return {k: v for k, v in state.items() if k.startswith("default:")
            or True}


if __name__ == "__main__":
    import sys
    args = [a for a in sys.argv[1:]]
    force = "--force" in args
    if force:
        args.remove("--force")
    if not args:
        print(json.dumps(usage_report(), indent=1))
        raise SystemExit(0)
    if force:
        reset_for_owner()
    print(json.dumps(one_shot_search(" ".join(args), scope="cli"),
                     indent=1))
