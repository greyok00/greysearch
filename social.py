"""Searches social sites in a browser where you signed in yourself. Grey Search never sees or stores a password."""
from __future__ import annotations

import os
import random
import re
import shutil
import subprocess
import threading
import time
import urllib.parse
from pathlib import Path
from typing import Any, List

import engine_rota
import store
from ranking import flat

SITES = {
    "x": {"name": "X", "home": "https://x.com/login", "search": "https://x.com/search?q={q}&src=typed_query",
          "more": "https://x.com/search?q={q}&src=typed_query&f=live",
          "out": ("/login", "/i/flow", "/account/access"),
          "gate": 'a[href="/login"], [data-testid="loginButton"], [data-testid="login"], input[autocomplete="username"]', "post": 'article[data-testid="tweet"]',
          "text": '[data-testid="tweetText"]', "who": '[data-testid="User-Name"]', "link": 'a[href*="/status/"]'},
    "facebook": {"name": "Facebook", "home": "https://www.facebook.com/login", "search": "https://www.facebook.com/search/posts/?q={q}",
                 "out": ("/login", "/checkpoint", "login.php"),
                 "gate": 'form#login_form, input[name="email"], [data-testid="royal_login_button"]', "post": 'div[role="feed"] > div',
                 "text": '[data-ad-rendering-role="story_message"], [data-ad-preview="message"], [data-ad-comet-preview="message"]',
                 "who": "h2, h3, h4, strong", "link": 'a[href*="/posts/"], a[href*="/permalink"], a[href*="story_fbid"], a[href*="/videos/"], '
                 'a[href*="/reel/"], a[href*="pfbid"], h2 a, h3 a, h4 a, strong a'},
}
ALIASES = {"twitter": "x", "fb": "facebook"}
GAP = (20.0, 45.0)
_one = threading.Lock()

_READ = """([post, text, who, link]) => [...document.querySelectorAll(post)].slice(0, 40).map(p => {
  const pick = s => { const e = p.querySelector(s); return e ? e.innerText : ''; };
  const a = p.querySelector(link), t = p.querySelector('time');
  return {text: pick(text), who: pick(who), url: a ? a.href : '', date: t ? (t.getAttribute('datetime') || '') : ''};
})"""


def site(name: str) -> str:
    name = (name or "").strip().lower()
    return ALIASES.get(name, name)


def profile() -> Path:
    return store.path().parent / "accounts"


def _display() -> bool:
    """These sites turn away a browser without a window, so searches use a real window wherever there is a screen."""
    return bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")) and not os.environ.get("GREYSEARCH_SOCIAL_HIDDEN")


CLASS = "greysearch-social"


def workspace() -> int:
    """The desktop workspace search windows are sent to, counted from 1; 0 leaves them where they open."""
    said = os.environ.get("GREYSEARCH_WORKSPACE") or ""
    if not said:
        try:
            said = (store.path().parent / "workspace").read_text().strip()
        except OSError:
            said = ""
    return int(said) if said.isdigit() else 0


def _park(to: int, seconds: float = 12.0) -> None:
    """Sends the search window to its workspace the moment it appears and gives the keyboard back to the window in use."""
    def run(*words: str) -> str:
        try:
            return subprocess.run(words, capture_output=True, text=True, timeout=3).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            return ""
    before, end = run("xdotool", "getactivewindow"), time.time() + seconds
    while time.time() < end:
        ids = run("xdotool", "search", "--class", CLASS).split()
        if ids:
            for wid in ids:
                run("xdotool", "set_desktop_for_window", wid, str(to - 1))
            if before and run("xdotool", "getactivewindow") in ids:
                run("xdotool", "windowactivate", before)
            end = min(end, time.time() + 1.5)
        time.sleep(0.05)


def _open(pw: Any, shown: bool, park: bool = False) -> Any:
    profile().mkdir(parents=True, exist_ok=True)
    os.chmod(profile(), 0o700)
    if shown and park and workspace() and shutil.which("xdotool"):
        threading.Thread(target=_park, args=(workspace(),), daemon=True).start()
    return pw.chromium.launch_persistent_context(
        str(profile()), headless=not shown, executable_path=os.environ.get("GREYSEARCH_CHROMIUM") or shutil.which("chromium"),
        viewport={"width": 1280, "height": 900}, locale="en-US", args=["--no-first-run", "--no-default-browser-check", "--disable-gpu", f"--class={CLASS}"])


def login(names: Any, wait_s: float = 1800) -> str:
    """Opens a browser window with a sign-in tab for each site and waits until you close it. What you sign in to stays in that browser."""
    names = [site(n) for n in ([names] if isinstance(names, str) else names)]
    if not names or any(n not in SITES for n in names):
        return f"Sites to sign in to: {', '.join(SITES)}."
    from patchright.sync_api import sync_playwright
    with _one, sync_playwright() as pw:
        try:
            window = _open(pw, True)
        except Exception as e:
            return f"Could not open a browser window: {type(e).__name__}: {flat(e, 160)}"
        for i, name in enumerate(names):
            page = window.pages[0] if not i and window.pages else window.new_page()
            try:
                page.goto(SITES[name]["home"], wait_until="domcontentloaded")
            except Exception:
                pass
        end = time.time() + wait_s
        while time.time() < end and window.pages:
            try:
                window.pages[0].wait_for_timeout(1000)
            except Exception:
                break
        try:
            window.close()
        except Exception:
            pass
    return f"The window is closed. Try: greysearch social \"some words\" --site {names[0]}"


_EXPAND = """() => { for (const b of document.querySelectorAll('div[role="feed"] div[role="button"]'))
  if (/^See more$/i.test((b.innerText || '').trim())) b.click(); }"""


def search(name: str, query: str, limit: int = 20, seconds: float = 90) -> dict:
    """Posts for a query, read from the site's own search while signed in. It keeps scrolling, and on X goes on to the newest
    posts, until it has `limit` posts on the subject or the site shows no more. Paced like a person: one search at a time."""
    limit = max(1, min(int(limit or 20), 100))
    name = site(name)
    if name not in SITES:
        return {"ok": False, "site": name, "posts": [], "why": f"sites that can be searched: {', '.join(SITES)}"}
    spec = SITES[name]
    if not (profile() / "Default").exists():
        return {"ok": False, "site": name, "posts": [], "why": f"not signed in: run `greysearch login {name}` and sign in in the window it opens"}
    wait = engine_rota.reserve(f"account {name}", *GAP)
    if wait > 60:
        return {"ok": False, "site": name, "posts": [], "why": f"searched a moment ago; the next search of {spec['name']} is in {round(wait)} s"}
    time.sleep(wait)
    from patchright.sync_api import sync_playwright
    with _one, sync_playwright() as pw:
        try:
            window = _open(pw, _display(), park=True)
        except Exception as e:
            return {"ok": False, "site": name, "posts": [], "why": f"the browser did not open: {type(e).__name__}: {flat(e, 120)}"}
        try:
            page = window.pages[0] if window.pages else window.new_page()
            kept: dict = {}
            end = time.monotonic() + seconds

            def fits() -> int:
                return sum(engine_rota.on_topic(query, {"title": "", "content": r["text"], "url": ""}) for r in kept.values())

            for turn, address in enumerate(u for u in (spec["search"], spec.get("more")) if u):
                try:
                    page.goto(address.format(q=urllib.parse.quote(query)), wait_until="domcontentloaded", timeout=30_000)
                except Exception as e:
                    if turn:
                        break
                    return {"ok": False, "site": name, "posts": [], "why": f"{spec['name']} turned the browser away ({flat(e, 70)}); "
                            f"sign in again with `greysearch login {name}`"}
                try:
                    page.wait_for_selector(spec["post"], timeout=12_000)
                except Exception:
                    pass
                if any(mark in page.url for mark in spec["out"]) or (
                        not turn and not page.query_selector(spec["post"]) and page.query_selector(spec["gate"])):
                    return {"ok": False, "site": name, "posts": [],
                            "why": f"not signed in to {spec['name']}: run `greysearch login {name}` and sign in in the window it opens"}
                still = 0
                while time.monotonic() < end and still < 3 and fits() < limit:
                    if name == "facebook":
                        page.evaluate(_EXPAND)
                        page.wait_for_timeout(400)
                    had = len(kept)
                    for r in page.evaluate(_READ, [spec["post"], spec["text"], spec["who"], spec["link"]]):
                        if r["text"].strip():
                            kept[flat(r["text"], 160)] = r
                    still = 0 if len(kept) > had else still + 1
                    page.mouse.wheel(0, 2600)
                    page.wait_for_timeout(random.randint(1800, 3200))
                if fits() >= limit or time.monotonic() >= end:
                    break
            rows = list(kept.values())
        except Exception as e:
            return {"ok": False, "site": name, "posts": [], "why": f"{type(e).__name__}: {flat(e, 120)}"}
        finally:
            try:
                window.close()
            except Exception:
                pass
    posts, seen = [], set()
    for r in rows:
        text = flat(r["text"], 1200)
        if len(text) < 15 or text in seen or not engine_rota.on_topic(query, {"title": "", "content": text, "url": ""}):
            continue
        seen.add(text)
        posts.append({"who": flat(re.sub(r"\s*·\s*(Follow|Join)\b.*", "", r["who"].replace("\n", " ")), 80), "date": r["date"][:10], "text": text, "url": re.split(r"[?&]__(?:cft|tn)__", r["url"])[0] if "facebook." in r["url"] else r["url"].split("?")[0]})
    return {"ok": bool(posts), "site": name, "posts": posts[:limit], "why": "" if posts else f"{spec['name']} showed no posts. If you are not signed in there, run `greysearch login {name}` "
                                              "and sign in in the window it opens"}


def write_up(query: str, found: List[dict]) -> str:
    out = [f"SOCIAL MEDIA: {query}", "Posts found with your own accounts. They are what people posted, not checked facts.", ""]
    for got in found:
        out.append(f"{SITES.get(got['site'], {}).get('name', got['site'])}: " + (f"{len(got['posts'])} posts" if got["ok"] else got["why"]))
        out += [f"- {p['who'] or 'someone'}{', ' + p['date'] if p['date'] else ''}: {p['text']}\n  {p['url']}" for p in got["posts"]]
        out.append("")
    return "\n".join(out).rstrip()
