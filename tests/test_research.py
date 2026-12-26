"""Research without the network: made-up pages, real ranking and bookkeeping."""
import pytest

import deep_research as dr
import store

FACT = "The Model X heat pump keeps 85 percent of its heating capacity at minus 25 degrees, the maker's test report says."
PAGES = {f"https://site{i}.org/a": f"{FACT} Measured in house number {i}, by a separate team with its own meters. " * 4 for i in range(6)}
HITS = {dr.same(u): {"url": u, "title": "Model X heat pump test", "snippet": FACT, "date": "", "score": 1.0} for u in PAGES}


@pytest.fixture(autouse=True)
def _offline(monkeypatch):
    monkeypatch.setattr(dr, "search", lambda jobs, *a: {j[0]: dict(HITS) for j in jobs})
    monkeypatch.setattr(dr, "_quick_hits", lambda asks, *a: {i: dict(HITS) for i in range(len(asks))})
    monkeypatch.setattr(dr, "read_pages", lambda rows, *a: ([
        {"ok": True, "url": r["url"], "title": "Model X heat pump test", "date": "2026-11-02", "text": PAGES[r["url"]], "links": [], "flags": []}
        for r in rows], []))


@pytest.mark.parametrize("quick", [True, False])
def test_answer_comes_first_then_findings_then_sources(quick):
    out = dr.research("Model X heat pump capacity at minus 25 degrees", quick=quick)
    text = out["report_text"]
    assert out["ok"] and "85 percent" in out["answer"][0]["statements"][0]["text"]
    assert text.index("ANSWER") < text.index("WHAT IT FOUND") < text.index("SOURCES") < text.index("https://site")


def test_only_the_database_is_written(tmp_path):
    dr.research("Model X heat pump capacity at minus 25 degrees")
    assert [p.name for p in tmp_path.rglob("*") if p.is_file()] == ["greysearch.db"]


def test_a_thread_is_continued_and_forgotten_after_two_weeks():
    first = dr.research("Model X heat pump capacity at minus 25 degrees", thread="t")
    assert dr.research("Model X heat pump heating capacity", thread="t")["pages_before"] == first["pages_read"]
    with store.db() as conn:
        conn.execute("UPDATE pages SET at = at - 15 * 86400")
    store.forget_old()
    assert not dr.Thread("t", "").pages


def test_verify_never_vouches_and_catches_the_obvious():
    dr.research("Model X heat pump capacity at minus 25 degrees", thread="t")
    said = dr.verify(["The Model X heat pump keeps 85 percent of its heating capacity at minus 25 degrees [1]",
                      "The Model X heat pump keeps 95 percent of its heating capacity at minus 25 degrees [1]",
                      "The Model X heat pump stops heating at minus 25 degrees [1]",
                      "Bananas are cheap in winter [77]"], "t")["report_text"]
    assert "PASSAGE FOUND" in said and "NUMBER NOT FOUND (95)" in said and "REVERSED" in said and "NO SUCH SOURCE [77]" in said
    assert not dr.verify(["x"], "nothing-here")["ok"]


def test_nothing_found_is_said_plainly(monkeypatch):
    monkeypatch.setattr(dr, "search", lambda jobs, *a: {})
    out = dr.research("nothing to find here")
    assert not out["ok"] and "Nothing found that answers this." in out["report_text"]


def test_menus_are_not_evidence():
    assert dr._menu("Home Products Heating Cooling About Us Careers Contact Support Login Register")
    assert not dr._menu(FACT)


def test_sites_agree_only_when_the_new_numbers_match():
    row = lambda text: {"words": set(dr.tokens(text)), "new": dr._numbers(text) - {"2022"}}  # noqa: E731
    a, b = row("Argentina won the 2022 final 4-2 on penalties"), row("In 2022 Argentina won the final on penalties, 4-2")
    assert dr._alike(a, b) and not dr._alike(a, row("Argentina won the 2022 quarter-final 4-3 on penalties"))


def test_search_words():
    assert dr.short_query("Why is the sky blue?") == "Why is the sky blue"
    long = "What is the best way to insulate an old attic without making it damp in the winter?"
    assert dr.short_query(long) == "insulate old attic without making damp winter"
