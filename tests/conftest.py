import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import direct_engines
import ranking


@pytest.fixture(autouse=True)
def _alone(monkeypatch, tmp_path):
    """Every test gets its own database, and no test loads the model or the network."""
    monkeypatch.setenv("GREYSEARCH_HOME", str(tmp_path))
    monkeypatch.setenv("GREYSEARCH_SEARXNG_URL", "http://127.0.0.1:9")
    monkeypatch.setenv("GREYSEARCH_RAG", "")
    monkeypatch.setattr(ranking.Judge, "load", classmethod(lambda cls: None))
    monkeypatch.setattr(direct_engines, "reference", lambda *a, **k: [])
