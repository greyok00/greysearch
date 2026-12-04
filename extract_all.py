#!/usr/bin/env python3
"""extract_all.py - EXTRACT, NEVER SCRAPE (owner law 2026-11-30).

For one query, extract EVERY result SearXNG returns across ALL categories
- general, images, videos, music, files, social media - as structured
lists. No page fetches here, ever: extraction is JSON from the SearXNG
API only. Unscrapable-but-visible content is captured later by the PDF
print fallback (pdf_export), not by scraping.

Output: {query, categories: {name: [results]}, domains: [...], counts}

  python3 extract_all.py --query "the topic" [--out FILE.json]
      [--categories general,images,videos,music,files,social media]
"""
from __future__ import annotations

import argparse
import json
import pathlib
import time
import urllib.parse
import urllib.request

SEARXNG = "http://127.0.0.1:8888/search"
ALL_CATEGORIES = ("general", "images", "videos", "music", "files",
                  "social media")
CATEGORY_Q = {"general": "general", "images": "images", "videos": "videos",
              "music": "music", "files": "files", "social media": "social"}


def _get(url: str, timeout: float = 20.0):
    request = urllib.request.Request(url, headers={"User-Agent": "greysearch"})
    with urllib.request.urlopen(request, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", "ignore"))


def extract(query: str, categories=ALL_CATEGORIES,
            max_per_category: int = 60) -> dict:
    out = {"query": query, "extracted_at": time.strftime("%F %H:%M"),
           "categories": {}, "domains": [], "counts": {},
           "unresponsive": {}}
    domains: dict[str, int] = {}
    for category in categories:
        searx_cat = CATEGORY_Q.get(category, "general")
        params = urllib.parse.urlencode({"q": query, "format": "json",
                                         "categories": searx_cat,
                                         "safesearch": 0, "language": "en"})
        try:
            data = _get(f"{SEARXNG}?{params}")
        except Exception as exc:
            out["categories"][category] = {"error": str(exc)[:200],
                                           "results": []}
            continue
        rows = []
        for result in (data.get("results") or [])[:max_per_category]:
            row = {"title": result.get("title"),
                   "url": result.get("url"),
                   "engine": result.get("engine"),
                   "category": category}
            for key in ("img_src", "thumbnail", "audio_src", "iframe_src",
                        "embedded_url", "seeders", "filesize", "author",
                        "publishedDate", "length", "views"):
                if result.get(key):
                    row[key] = result[key]
            rows.append(row)
            host = urllib.parse.urlsplit(row.get("url") or "").netloc
            if host:
                domains[host] = domains.get(host, 0) + 1
        resp = data.get("unresponsive_engines") or []
        if resp:
            out["unresponsive"][category] = [str(r)[0] for r in resp][:8]
        out["categories"][category] = {"results": rows}
        out["counts"][category] = len(rows)
    out["domains"] = sorted(domains, key=domains.get, reverse=True)
    out["total"] = sum(int(v) for v in out["counts"].values())
    return out


def save(payload: dict, path: pathlib.Path) -> pathlib.Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=1, ensure_ascii=False))
    return path


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--query", required=True)
    parser.add_argument("--out", default="")
    parser.add_argument("--categories", default=",".join(ALL_CATEGORIES))
    parser.add_argument("--max", type=int, default=60)
    args = parser.parse_args()
    cats = [c.strip() for c in args.categories.split(",")]
    payload = extract(args.query, cats, args.max)
    target = (pathlib.Path(args.out) if args.out else
              pathlib.Path("/tmp") /
              f"extract-{int(time.time())}.json")
    save(payload, target)
    print(json.dumps({"out": str(target), "counts": payload["counts"],
                      "total": payload["total"],
                      "top_domains": payload["domains"][:10]}, indent=1))
