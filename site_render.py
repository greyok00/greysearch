#!/usr/bin/env python3
"""site_render.py - the multi-page report renderer.

One shared menu, one theme (auto dark via the 85035 token set), one page
template: eyebrow + site title at the top of the sticky left menu, the
chapter outline under it, then Provenance + the data layer. Pages are
never numbered anywhere; chapter names are the topic's own words. Media
is woven into the body: square image figures, video cards, inline audio
players, and OSINT rows with square avatars.
"""
from __future__ import annotations

import html
import pathlib
import re

SECTIONS = (("images", "Images"), ("videos", "Video"), ("music", "Audio"),
            ("files", "Files"), ("social media", "Social media"),
            ("general", "Web pages"))


def _menu(title: str, site_title: str, today: str, extra="") -> str:
    nav = ['<nav id="menu">',
           '<div class="eyebrow">Research report</div>',
           f'<div class="menu-title">{html.escape(site_title)}</div>',
           f'<div class="menu-date">{html.escape(today)}</div>',
           '<a href="index.html">Full report</a>']
    nav.append(extra or "")
    nav.append("</nav>")
    return "\n".join(x for x in nav if x)


def page(title: str, site_title: str, today: str, body: str,
         menu_links: str = "", slug: str = "index") -> str:
    doc = ("<!doctype html><html><head><meta charset='utf-8'>"
           "<meta name='viewport' content='width=device-width,initial-scale=1'>"
           f"<title>{html.escape(title)} | {html.escape(site_title)}</title>"
           f"<style>{style()}</style></head><body>"
           f"<div id='layout'>{_menu(title, site_title, today, menu_links)}"
           f"<div id='main'>{body}</div></div>"
           "</body></html>")
    return doc


def prose_block(paras: list[str]) -> str:
    return "\n".join(f"<p>{html.escape(str(p))}</p>" for p in paras if p)


def figure(item: dict, local: str = "") -> str:
    t = html.escape(str(item.get("title") or "(untitled)"))
    url = html.escape(str(item.get("url") or ""))
    if not local:
        return (f"<div class='card nothumb'><div class='title'>"
                f"<a href='{url}'>{t}</a></div></div>")
    src = html.escape(local, quote=True)
    return (f"<figure class='fig'><a href='{url}'>"
            f"<img loading='lazy' decoding='async' src='{src}' alt='{t}'></a>"
            f"<figcaption><a href='{url}'>{t}</a></figcaption></figure>")


def video_card(item: dict, local: str = "") -> str:
    t = html.escape(str(item.get("title") or "(untitled)"))
    url = html.escape(str(item.get("url") or ""))
    eng = html.escape(str(item.get("engine") or ""))
    thumb = (f"<img loading='lazy' decoding='async' src='{html.escape(local, quote=True)}'"
             f" alt='{t}'>" if local else "")
    return (f"<div class='card video'>{thumb}"
            f"<div class='title'><a href='{url}'>{t}</a></div>"
            f"<div class='meta'>{eng}</div></div>")


def audio_row(item: dict) -> str:
    t = html.escape(str(item.get("title") or "(untitled)"))
    url = html.escape(str(item.get("url") or ""))
    src = str(item.get("audio_src") or item.get("url") or "")
    player = ""
    if src and re.search(r"\.(mp3|ogg|wav|m4a|flac)(\?|$)", src, re.I):
        player = f"<audio controls preload='none' src='{html.escape(src)}'></audio>"
    return (f"<div class='row audio'><div class='t'><a href='{url}'>{t}</a>"
            f"</div>{player}</div>")


def osint_row(name: str, links: str) -> str:
    import hashlib
    initials = "".join(w[0] for w in str(name).split()[:2]).upper() or "?"
    hue = int(hashlib.sha1(name.encode()).hexdigest()[:4], 16) % 360
    svg = (f"data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' "
           f"viewBox='0 0 64 64'%3E%3Crect width='64' height='64' rx='8' "
           f"fill='hsl({hue},38%25,42%25)'/%3E%3Ctext x='32' y='42' "
           f"font-family='sans-serif' font-size='26' fill='white' "
           f"text-anchor='middle'%3E{initials}%3C/text%3E%3C/svg%3E")
    return (f"<div class='row osint'><img class='avatar' loading='lazy' "
            f"src='{svg}' alt=''><div><div class='t'>{html.escape(name)}</div>"
            f"<div class='links'>{links}</div></div></div>")


def style() -> str:
    return """*{box-sizing:border-box}html,body{margin:0;padding:0}
:root{--ink:#14181D;--quiet:#5A6572;--line:#D8DDE3;--paper:#F2F4F6;
 --card:#FFFFFF;--accent:#2a78d6;--note:#EEF3F8;--warn:#C25B33;
 --warn-bg:#FAEEEA;--ok:#2F7D53;--menu-bg:#171A1E;--menu-ink:#E9EDF1;
 --menu-quiet:#9AA5B1;--menu-line:#343A41}
body{font:15.5px/1.6 system-ui,-apple-system,"Segoe UI",sans-serif;
 color:var(--ink);background:var(--paper);text-align:left}
a{color:var(--accent);text-decoration:none}a:hover{text-decoration:underline}
#menu{position:fixed;left:0;top:0;bottom:0;width:250px;overflow-y:auto;
 background:var(--menu-bg);color:var(--menu-ink);padding:20px 16px;z-index:10}
#menu .eyebrow{font-size:10.5px;letter-spacing:.14em;text-transform:uppercase;
 color:var(--menu-quiet);margin:0 0 6px}
#menu .menu-title{font-size:16px;font-weight:700;letter-spacing:-.02em;
 color:var(--menu-ink);margin:0 0 4px;line-height:1.3}
#menu .menu-date{font-size:12px;color:var(--menu-quiet);margin:0 0 14px;
 padding-bottom:10px;border-bottom:1px solid var(--menu-line)}
#menu a{display:block;color:var(--menu-ink);padding:6px 8px;border-radius:6px;
 font-size:13.5px}
#menu a:hover{background:#23282f;text-decoration:none}
#menu a.here{background:#2a3037;color:#fff}
#main{margin-left:250px;padding:0 1in 2in 0.6in;max-width:none;text-align:left}
h1{font-size:1.9rem;letter-spacing:-.02em;margin:24px 0 16px;color:var(--ink)}
h2{border-bottom:1px solid var(--line);padding-bottom:6px;margin-top:38px;
 font-size:1.35rem;letter-spacing:-.02em;color:var(--ink)}
p{margin:0 0 1em;max-width:none}
.figs{display:grid;grid-template-columns:repeat(auto-fill,minmax(220px,1fr));
 gap:14px;margin:14px 0 10px}
.fig{background:var(--card);border:1px solid var(--line);border-radius:6px;
 padding:10px;margin:0}
.fig img{width:100%;aspect-ratio:1/1;object-fit:cover;border-radius:3px;
 display:block;background:var(--note)}
.fig figcaption{font-size:12.5px;color:var(--quiet);margin-top:6px;
 line-height:1.35}
.cards{display:grid;grid-template-columns:repeat(auto-fill,minmax(240px,1fr));
 gap:14px;margin:14px 0 10px}
.card{background:var(--card);border:1px solid var(--line);border-radius:6px;
 padding:12px;overflow:hidden}
.card img{width:100%;aspect-ratio:1/1;object-fit:cover;border-radius:3px;
 display:block;margin-bottom:8px;background:var(--note)}
.card .title{font-size:14px;font-weight:600}
.card .meta{font-size:11.5px;color:var(--quiet);word-break:break-all}
.row{border-bottom:1px solid var(--line);padding:10px 0;display:flex;gap:12px;
 align-items:flex-start}
.row .avatar{width:44px;height:44px;border-radius:8px;flex:0 0 44px}
.row .t{font-weight:600}
.row .links, .row .m{font-size:12.5px;color:var(--quiet);word-break:break-all}
.row.audio{display:block}
audio{width:100%;margin-top:6px;height:34px}
details{border:1px solid var(--line);border-radius:5px;padding:8px 12px;
 margin:10px 0;background:var(--card)}
details summary{cursor:pointer;font-weight:600;font-size:14.5px}
.incomplete{background:var(--warn-bg);color:var(--warn);border:1px solid;
 border-radius:5px;padding:10px;font-size:14px;margin:10px 0}
.chapters{display:grid;grid-template-columns:repeat(auto-fill,minmax(230px,1fr));
 gap:12px;margin:16px 0}
.chapters a{display:block;background:var(--card);border:1px solid var(--line);
 border-radius:6px;padding:14px;font-weight:600;color:var(--accent)}
.pager{margin-top:34px;border-top:1px solid var(--line);padding-top:12px;
 font-size:14px;color:var(--quiet)}
.pager a{margin-right:18px}
@media (max-width:900px){#menu{position:static;width:auto}#main{margin-left:0}}
@media print{#menu{display:none}#main{margin-left:0;padding:0 1in}
 body{background:#fff;color:#14181D}.fig,.card,.row{page-break-inside:avoid}}
@page{size:auto;margin:0.5in}
@media (prefers-color-scheme:dark){:root:not([data-theme=light]){
 --ink:#E9EDF1;--quiet:#9AA5B1;--line:#343A41;--paper:#111418;
 --card:#171A1E;--accent:#5598e7;--note:#1F242B;--warn:#E5875F;
 --warn-bg:#2B1D15;--ok:#63B585}}
:root[data-theme=dark]{--ink:#E9EDF1;--quiet:#9AA5B1;--line:#343A41;
 --paper:#111418;--card:#171A1E;--accent:#5598e7;--note:#1F242B;
 --warn:#E5875F;--warn-bg:#2B1D15;--ok:#63B585}"""
