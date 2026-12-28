"""Translation for questions and answers, so research can be done in other languages. Short texts only; each is asked for once."""
from __future__ import annotations

import hashlib
import json
import re
import urllib.parse
import urllib.request
from typing import List

import store

NAMES = {"ar": "Arabic", "zh": "Chinese", "cs": "Czech", "da": "Danish", "nl": "Dutch", "en": "English", "fi": "Finnish", "fr": "French",
         "de": "German", "el": "Greek", "he": "Hebrew", "hi": "Hindi", "hu": "Hungarian", "id": "Indonesian", "it": "Italian",
         "ja": "Japanese", "ko": "Korean", "no": "Norwegian", "pl": "Polish", "pt": "Portuguese", "ro": "Romanian", "ru": "Russian",
         "es": "Spanish", "sv": "Swedish", "th": "Thai", "tr": "Turkish", "uk": "Ukrainian", "vi": "Vietnamese"}
PIECE = 450
_SENTENCE = re.compile(r"(?<=[.!?。！？])\s+")


def name(language: str) -> str:
    return NAMES.get((language or "")[:2].lower(), language)


def _pieces(text: str) -> List[str]:
    out, now = [], ""
    for part in _SENTENCE.split(text.strip()):
        for i in range(0, len(part), PIECE):
            bit = part[i:i + PIECE]
            if now and len(now) + len(bit) + 1 > PIECE:
                out.append(now)
                now = ""
            now = f"{now} {bit}".strip()
    return out + [now] if now else out


def _ask(text: str, source: str, target: str) -> str:
    url = "https://api.mymemory.translated.net/get?" + urllib.parse.urlencode({"q": text, "langpair": f"{source or 'autodetect'}|{target}"})
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "greysearch"}), timeout=15) as r:
        got = json.load(r)
    said = str((got.get("responseData") or {}).get("translatedText") or "")
    if got.get("quotaFinished") or str(got.get("responseStatus")) != "200" or "MYMEMORY WARNING" in said.upper():
        return ""
    return said


def to(text: str, target: str = "en", source: str = "") -> str:
    """The text in another language, or nothing when the translator did not answer or its daily allowance is used up."""
    text, target, source = " ".join(str(text or "").split()), (target or "en")[:2].lower(), (source or "")[:2].lower()
    if not text or source == target:
        return text
    key = hashlib.sha1(f"{source}|{target}|{text}".encode()).hexdigest()
    with store.db() as conn:
        conn.execute("CREATE TABLE IF NOT EXISTS said (key TEXT PRIMARY KEY, text TEXT NOT NULL)")
        row = conn.execute("SELECT text FROM said WHERE key = ?", (key,)).fetchone()
    if row:
        return row[0]
    try:
        parts = [_ask(piece, source, target) for piece in _pieces(text)[:6]]
    except Exception:
        return ""
    if not all(parts):
        return ""
    out = " ".join(parts)
    with store.db() as conn:
        conn.execute("INSERT OR REPLACE INTO said VALUES (?, ?)", (key, out))
    return out
