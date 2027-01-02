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


def test_a_word_that_only_starts_sentences_is_not_a_name():
    found = [{"all": [
        {"site": "a.example", "text": "However, it works. Even in Winnipeg it works. Some prefer the Mitsubishi Hyper Heat model."},
        {"site": "b.example", "text": "However, some fail. Even so, Winnipeg is cold. Some buy a Mitsubishi Hyper Heat unit. Winnipeg agrees."}]}]
    names = dr.leads(["how do heat pumps perform"], found)
    assert "Winnipeg" in names and "Mitsubishi Hyper Heat" in names
    assert not {"However", "Even", "Some"} & set(names)


def test_a_smaller_question_keeps_the_subject(monkeypatch):
    jobs, judged = [], []
    monkeypatch.setattr(dr, "search", lambda todo, *a: jobs.extend(todo) or {j[0]: dict(HITS) for j in todo})
    real = dr.evidence
    monkeypatch.setattr(dr, "evidence", lambda q, *a: judged.append(q) or real(q, *a))
    parts = ["Who can apply?", "How much of the cost is paid?", "ThinkPad X1 replacement battery price and heat pump noise"]
    out = dr.research("heat pump subsidy rules in Germany", parts, rounds=1)
    for i in (0, 1):
        assert all("heat pump subsidy" in j[1] and "Germany" in j[1] for j in jobs if j[0] == i), jobs
    assert not any("subsidy" in j[1] for j in jobs if j[0] == 2)
    assert "heat pump" in judged[0] and judged[2] == parts[2]
    assert [a["question"] for a in out["answer"]] == parts
    judged.clear()
    again = dr.from_thread(out["thread"], ("answer",))
    assert "heat pump" in judged[0] and [a["question"] for a in again["answer"]] == parts


def test_a_foreign_search_keeps_the_subject(monkeypatch):
    jobs = []
    monkeypatch.setattr(dr, "search", lambda todo, *a: jobs.extend(todo) or {j[0]: dict(HITS) for j in todo})
    german = {"cost": "Kosten", "paid": "bezahlt", "heat": "Wärme", "pump": "Pumpe", "subsidy": "Förderung", "Germany": "Deutschland"}

    def to(text, target="en", source=""):
        if target == "en":
            return text
        if "?" in text:
            return "Wie hoch ist der Anteil der Kosten, der dabei übernommen wird? (Regeln für die Förderung von Wärmepumpen in Deutschland)"
        return " ".join(german.get(w, w) for w in text.split())

    monkeypatch.setattr(dr.translate, "to", to)
    out = dr.research("heat pump subsidy rules in Germany", ["How much of the cost is paid?"], rounds=2, language="de")
    abroad = [j[1] for j in jobs if j[0] == 1]
    assert abroad and all("Förderung" in q and "Deutschland" in q for q in abroad), abroad
    assert out["answer"][1]["question"] == ("How much of the cost is paid? (German sources: Wie hoch ist der Anteil der Kosten, "
                                            "der dabei übernommen wird?)")


def test_a_curly_apostrophe_still_says_not():
    for no in ("doesn't", "doesn\u2019t", "couldn\u2019t", "haven't", "does not"):
        assert dr._TURN.search(f"The pump {no} heat below zero"), no
    assert not dr._TURN.search("The pump\u2019s tank keeps the front warm")


def test_each_half_of_a_sentence_is_checked_for_a_reversed_meaning(monkeypatch):
    from types import SimpleNamespace
    source = ("Sodium cells keep more usable capacity in severe cold, but that doesn\u2019t make them a universal replacement for "
              "lithium iron phosphate. Lithium cells lose capacity below freezing.")
    monkeypatch.setattr(dr, "Thread", lambda *a: SimpleNamespace(id="t", pages=[{"n": 1, "text": source, "passages": [source]}]))

    def verdict(claim):
        return dr.verify([claim + " [1]"], "t")["report_text"].splitlines()[2].split(":")[0]

    keep, lose = "Sodium cells keep more usable capacity in severe cold", "Sodium cells do not keep more usable capacity in severe cold"
    assert verdict(f"{keep}, but that does not make them a universal replacement for lithium iron phosphate").startswith("PASSAGE FOUND")
    assert "REVERSED" in verdict(f"{keep}, but that makes them a universal replacement for lithium iron phosphate")
    assert "REVERSED" in verdict(f"{lose}, but that does not make them a universal replacement for lithium iron phosphate")
    assert verdict(keep).startswith("PASSAGE FOUND") and "REVERSED" in verdict(lose)


def test_one_slow_server_does_not_hold_up_a_round(monkeypatch):
    import threading
    import time
    monkeypatch.undo()
    slow = threading.Event()
    row = {"url": "https://fast.example/a", "title": "heat pump noise level", "content": "heat pump noise level", "positions": [1]}
    late_row = {**row, "url": "https://late.example/a"}
    monkeypatch.setattr(dr.direct_engines, "instances", lambda q, *a: (slow.wait(20) and [late_row] or [], ["https://slow.example"]))
    monkeypatch.setattr(dr.direct_engines, "search", lambda q, *a, **k: ([row] * 4, ["bing"]))
    jobs, late = [(0, "heat pump noise level", "instances", ()), (0, "heat pump noise level", "direct", ())], []
    began = time.monotonic()
    first = dr.search(jobs, None, 1.0, late)
    assert time.monotonic() - began < 5 and [r["url"] for r in first[0].values()] == ["https://fast.example/a"]
    slow.set()
    time.sleep(0.3)
    second = dr.search([(0, "heat pump noise", "direct", ())], None, 1.0, late)
    assert "https://late.example/a" in [r["url"] for r in second[0].values()] and not late


def test_the_program_ends_without_waiting_for_a_slow_server(tmp_path):
    import os
    import subprocess
    import sys
    import time
    code = ("import sys, time; sys.path.insert(0, sys.argv[1]); import greysearch_cli as c, deep_research as d\n"
            "d.direct_engines.instances = lambda q, *a: (time.sleep(25), ([], []))[1]\n"
            "d.direct_engines.search = lambda q, *a, **k: ([], [])\n"
            "c.main = lambda *a: d.search([(0, 'heat pump', 'instances', ())], None, 0.5, []) and 3 or 3\n"
            "print('said'); c.leave(c.main())")
    began = time.monotonic()
    got = subprocess.run([sys.executable, "-c", code, str(dr.Path(dr.__file__).parent) if hasattr(dr, "Path") else os.path.dirname(dr.__file__)],
                         capture_output=True, text=True, timeout=60, env={**os.environ, "GREYSEARCH_HOME": str(tmp_path)})
    assert got.returncode == 3 and "said" in got.stdout, got.stderr[-300:]
    assert time.monotonic() - began < 15


def test_an_article_file_that_is_not_there_gets_a_plain_answer(monkeypatch, capsys, tmp_path):
    import sys
    import greysearch_cli
    monkeypatch.setattr(sys, "argv", ["greysearch", "article", "t", str(tmp_path / "gone.md")])
    assert greysearch_cli.main() == 1
    assert "Could not read" in capsys.readouterr().err
