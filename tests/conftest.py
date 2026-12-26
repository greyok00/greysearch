import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import ranking


@pytest.fixture(autouse=True)
def _alone(monkeypatch, tmp_path):
    """Every test gets its own database, and no test loads the model or the network."""
    monkeypatch.setenv("GREYSEARCH_HOME", str(tmp_path))
    monkeypatch.setattr(ranking.Judge, "load", classmethod(lambda cls: None))
