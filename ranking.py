"""Which text answers a question: by its words, then by a small model that reads both, on the processor only."""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import threading
import unicodedata
import urllib.request
from collections import Counter
from typing import Any, Dict, List, Optional

import store

MODEL_URL = "https://huggingface.co/Xenova/ms-marco-MiniLM-L-6-v2/resolve/a09144355adeed5f58c8ed011d209bf8ee5a1fec/"
MODEL_FILES = {"judge.onnx": ("onnx/model_quantized.onnx", "e9d8ebf845c413e981c175bfe49a3bfa9b3dcce2a3ba54875ee5df5a58639fbe"),
               "judge.json": ("tokenizer.json", "d241a60d5e8f04cc1b2b3e9ef7a4921b27bf526d9f6050ab90f9267a1f9e5c66")}

_PIECE = re.compile(r"[\u3400-\u9fff]|(?:[^\W_]|[€£¥°±×→®™©])+|[^\w\s]|_")
_WORD = re.compile(r"[a-z0-9][a-z0-9.+#-]*[a-z0-9+#]|[a-z0-9]")
STOP = set("""a an and are as at be been but by can could did do does for from had has have how i if in into is it its
me my of on or our should so than that the their them then there these they this those to us was we were what when where
which who whom whose why will with would you your about vs versus most more much many very just also any all between
find tell show explain compare research look best way ways use used using get between during per""".split())
_PROSE_START = re.compile(r"[A-Z0-9\"“'‘$€£]")
_SITE_TALK = re.compile(r"\b(?:click|tap) here\b|sponsored|advertis|affiliate|subscribe|newsletter|sign up|log ?in|cookies?\b|"
                        r"privacy policy|all rights reserved|^photo:|^image:|about this (?:guide|article)|table of contents", re.I)

def _stem(word: str) -> str:
    for end in ("ization", "ations", "ation", "ings", "ing", "ies", "ed", "es", "s"):
        if len(word) - len(end) >= 4 and word.endswith(end):
            return word[:-len(end)]
    return word


def tokens(text: str) -> List[str]:
    return [_stem(w) for w in _WORD.findall(text.lower()) if w not in STOP]


def flat(text: Any, limit: int = 0) -> str:
    out = re.sub(r"\s+", " ", str(text or "")).strip()
    return out[:limit].rstrip() + "…" if limit and len(out) > limit else out

def short_query(question: str, words: int = 9) -> str:
    """A short question goes as it is; a long one is cut down to its keywords."""
    said = re.findall(r"[^\s?!,;:()\"]+", question)
    if len(said) <= words + 1:
        return " ".join(said) or question
    kept = [w for w in re.findall(r"[^\s?!,;:()\"]+", question) if w.lower().strip(".'’") not in STOP]
    return " ".join(kept[:words]) or question


def bm25(docs: List[List[str]], query: List[str], k1: float = 1.4, b: float = 0.6) -> List[float]:
    if not docs:
        return []
    terms = set(query)
    counts = [Counter(t for t in d if t in terms) for d in docs]
    df = Counter(t for c in counts for t in c)
    avg = sum(map(len, docs)) / len(docs) or 1
    idf = {t: math.log(1 + (len(docs) - n + 0.5) / (n + 0.5)) for t, n in df.items()}
    return [sum(idf[t] * f * (k1 + 1) / (f + k1 * (1 - b + b * len(d) / avg)) for t, f in c.items())
            for d, c in zip(docs, counts)]


def is_prose(sentence: str) -> bool:
    """A whole sentence that says something, not a menu, a row of headings or a site notice."""
    s = re.sub(r"^(?:\[\d+\]\s*)+", "", sentence.strip())
    words = re.findall(r"[^\W\d_]{2,}", s)
    if len(words) < 5 or not _PROSE_START.match(s) or s[-1] not in ".!?\"”)" or "|" in s or "↑" in s or _SITE_TALK.search(s):
        return False
    return not s.isascii() or sum(w.islower() for w in words[1:]) >= 0.5 * (len(words) - 1)

def fetch_model() -> bool:
    """Downloads the judging model once (23 MB) and checks it."""
    folder = store.HOME / "model"
    folder.mkdir(parents=True, exist_ok=True)
    for name, (remote, digest) in MODEL_FILES.items():
        file = folder / name
        if file.is_file():
            continue
        part = folder / f"{name}.{os.getpid()}.part"
        try:
            seen = hashlib.sha256()
            with urllib.request.urlopen(MODEL_URL + remote, timeout=60) as r, open(part, "wb") as f:
                while chunk := r.read(1 << 20):
                    seen.update(chunk)
                    f.write(chunk)
            if seen.hexdigest() != digest:
                return False
            part.replace(file)
        except OSError:
            return False
        finally:
            part.unlink(missing_ok=True)
    return True

class Words:
    """Cuts text into the word pieces the model knows (BERT, lower case)."""

    def __init__(self, vocab: Dict[str, int]) -> None:
        self.vocab, self.known = vocab, {}

    def _word(self, word: str) -> List[int]:
        ids, at = [], 0
        while at < len(word):
            for end in range(len(word), at, -1):
                piece = self.vocab.get(("##" if at else "") + word[at:end])
                if piece is not None:
                    ids.append(piece)
                    at = end
                    break
            else:
                return [self.vocab["[UNK]"]]
        return ids if len(word) <= 100 else [self.vocab["[UNK]"]]

    def __call__(self, text: str) -> List[int]:
        text = "".join(c for c in unicodedata.normalize("NFD", text.lower()) if unicodedata.category(c) != "Mn")
        out: List[int] = []
        for word in _PIECE.findall(text):
            if word not in self.known:
                self.known[word] = self._word(word)
            out += self.known[word]
        return out

    def pairs(self, question: str, texts: List[str], limit: int = 320) -> List[List[List[int]]]:
        """Ids, mask and which part each piece belongs to, all rows equally long."""
        start, stop = self.vocab["[CLS]"], self.vocab["[SEP]"]
        asked = [start, *self(question)[:limit // 2], stop]
        rows = [self(t)[:limit - len(asked) - 1] + [stop] for t in texts]
        width = len(asked) + max(map(len, rows))
        ids = [asked + r + [0] * (width - len(asked) - len(r)) for r in rows]
        mask = [[1] * (len(asked) + len(r)) + [0] * (width - len(asked) - len(r)) for r in rows]
        part = [[0] * len(asked) + [1] * len(r) + [0] * (width - len(asked) - len(r)) for r in rows]
        return [ids, mask, part]

class Judge:
    """Reads a question with a text and says how well the text answers it: above 5 well, below 0 not at all."""
    _lock = threading.Lock()
    _model: Optional[tuple] = None

    def __init__(self) -> None:
        self.cache: Dict[tuple, float] = {}

    @classmethod
    def load(cls) -> Optional[tuple]:
        with cls._lock:
            if cls._model is None:
                try:
                    os.environ["ORT_DISABLE_TELEMETRY"] = "1"  # read once, while it is being imported
                    import onnxruntime
                    if not fetch_model():
                        return None
                    how = onnxruntime.SessionOptions()
                    how.intra_op_num_threads = max(2, min(8, (os.cpu_count() or 4) // 2))
                    how.enable_cpu_mem_arena = False
                    how.add_session_config_entry("session.intra_op.allow_spinning", "0")
                    vocab = json.loads((store.HOME / "model" / "judge.json").read_text(encoding="utf-8"))["model"]["vocab"]
                    cls._model = (onnxruntime.InferenceSession(str(store.HOME / "model" / "judge.onnx"), how,
                                                               providers=["CPUExecutionProvider"]), Words(vocab))
                except Exception:
                    return None
        return cls._model

    def __call__(self, question: str, texts: List[str]) -> Optional[List[float]]:
        new = sorted({t for t in texts if (question, t) not in self.cache}, key=len)
        if new:
            loaded = self.load()
            if not loaded:
                return None
            import numpy as np
            model, words = loaded
            for i in range(0, len(new), 32):
                feed = dict(zip(("input_ids", "attention_mask", "token_type_ids"),
                                (np.array(rows, dtype=np.int64) for rows in words.pairs(question, new[i:i + 32]))))
                for text, row in zip(new[i:i + 32], model.run(None, feed)[0]):
                    self.cache[question, text] = float(row[0])
        return [self.cache[question, t] for t in texts]

def scaled(values: List[float]) -> List[float]:
    low, high = min(values, default=0), max(values, default=0)
    return [(v - low) / (high - low) if high > low else 0.0 for v in values]

def rank(question: str, texts: List[str], judge: Judge, shortlist: int = 60) -> List[tuple]:
    """(index, score 0..1, the judge's points or None), best first."""
    words = bm25([tokens(t) for t in texts], tokens(question))
    order = [i for i in sorted(range(len(texts)), key=lambda i: -words[i])[:shortlist] if words[i] > 0]
    if not order:
        return []
    points = judge(question, [texts[i] for i in order])
    if points is None:
        return [(i, words[i] / words[order[0]], None) for i in order]
    return sorted(((i, 1 / (1 + math.exp((2 - p) / 2.5)), p) for i, p in zip(order, points)), key=lambda row: -row[1])
