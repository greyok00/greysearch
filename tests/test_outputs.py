"""What comes back: the answer alone unless a wiki article or the library is asked for."""
import pytest

import deep_research as dr
import greysearch_mcp
import library
from test_research import FACT, HITS, PAGES

ASK = "Model X heat pump capacity at minus 25 degrees"


@pytest.fixture(autouse=True)
def _offline(monkeypatch, tmp_path):
    monkeypatch.setenv("GREYSEARCH_WIKI_DIR", str(tmp_path / "wiki"))
    monkeypatch.setattr(dr, "search", lambda jobs, *a: {j[0]: dict(HITS) for j in jobs})
    monkeypatch.setattr(dr, "_quick_hits", lambda asks, *a: {i: dict(HITS) for i in range(len(asks))})
    monkeypatch.setattr(dr, "read_pages", lambda rows, *a: ([
        {"ok": True, "url": r["url"], "title": "Model X heat pump test", "date": "2026-11-02", "text": PAGES[r["url"]], "links": [], "flags": []}
        for r in rows], []))


def test_what_is_wanted_is_read_from_plain_words():
    assert dr.wants(None) == ["answer"] and dr.wants("wiki,rag") == ["wiki", "rag"]
    assert dr.wants(["all"]) == ["answer", "wiki", "pdf", "rag"] and dr.wants("Library and article") == ["rag", "wiki"]


def test_a_wiki_article_is_a_file_with_lead_sections_and_references(tmp_path):
    out = dr.research("Model X heat pump", ["How much capacity does the Model X keep at minus 25 degrees?",
                                           "Who measured the Model X heat pump?"], output=["answer", "wiki"])
    text = open(out["wiki"]["path"], encoding="utf-8").read()
    assert text.startswith("# Model X heat pump\n") and "85 percent" in text.split("## Contents")[0]
    assert text.index("## Contents") < text.index("## 1. How much capacity") < text.index("## References") < text.index("<https://site")
    assert "WIKI ARTICLE: " + out["wiki"]["path"] in out["report_text"] and "ANSWER" in out["report_text"]
    again = dr.research("Model X heat pump", thread=out["thread"], output="wiki")
    assert again["wiki"]["path"].endswith("-2.md") and "ANSWER" not in again["report_text"]


def test_earlier_research_becomes_a_wiki_article_without_searching(monkeypatch):
    first = dr.research(ASK, ["How much capacity does the Model X keep at minus 25 degrees?"], thread="t")
    monkeypatch.setattr(dr, "search", lambda *a: pytest.fail("searched again"))
    made = dr.from_thread("t", "wiki")
    assert "wiki" not in first and "## Details" in open(made["wiki"]["path"], encoding="utf-8").read()
    assert not dr.from_thread("nothing-here")["ok"]


def test_the_library_keeps_the_pages_and_finds_them_again(monkeypatch, tmp_path):
    monkeypatch.setenv("GREYSEARCH_LIBRARY", str(tmp_path / "kept"))
    out = dr.research(ASK, output="rag", db="heat")
    count = len(out["used"])
    assert out["rag"]["ok"] and (out["rag"]["added"], out["rag"]["pages"]) == (count, count)
    assert f"LIBRARY heat: {count} pages added, 0 renewed, {count} in it now" in out["report_text"]
    again = dr.research(ASK, output="rag", db="heat")["rag"]
    assert (again["added"], again["renewed"], again["pages"]) == (0, count, count)
    assert library.names() == ["heat"]
    found = library.find(ASK, "heat")
    assert found and FACT[:40] in " ".join(f["text"] for f in found)
    assert "LIBRARY heat: " in greysearch_mcp.greysearch({"query": ASK, "db": "heat"})
    assert library.find("zebra", "heat") == []


def test_a_rag_on_this_computer_gets_the_pages_too(monkeypatch, tmp_path):
    taker = tmp_path / "taker.py"
    taker.write_text("import json, os, sys\na = json.load(sys.stdin)\nprint('loading')\nprint(json.dumps({'records_added': len(a['used']), "
                     "'records_after': 9, 'asked': [a['db'], a['thread'], os.environ['GREYSEARCH_HOME']]}))\n")
    monkeypatch.setenv("GREYSEARCH_LIBRARY", str(tmp_path / "kept"))
    monkeypatch.setenv("GREYSEARCH_RAG", str(taker))
    out = dr.research(ASK, output="rag", db="heat")
    assert out["rag"]["ok"] and out["rag"]["handed"]["asked"] == ["heat", out["thread"], str(tmp_path)]
    assert f"RAG heat: {len(out['used'])} records added, 9 in it now" in out["report_text"]
    taker.write_text("import sys\nsys.exit('the model is missing')\n")
    said = dr.research(ASK, output="rag", db="heat")["report_text"]
    assert "RAG: nothing added, the model is missing" in said and "LIBRARY heat: " in said


def test_a_library_that_cannot_be_used_says_why(monkeypatch, tmp_path):
    monkeypatch.setenv("GREYSEARCH_LIBRARY", str(tmp_path / "kept"))
    assert "nothing kept" in dr.research(ASK, output="rag", db="bad name")["report_text"]
    with pytest.raises(ValueError, match="no library called cold"):
        library.find("words", "cold")


def test_the_tool_takes_output_and_asks_for_a_library_name():
    assert "needs db=" in greysearch_mcp.greysearch({"query": ASK, "output": ["rag"]})
    said = greysearch_mcp.greysearch({"query": ASK, "output": ["wiki"], "thread": "t"})
    assert "WIKI ARTICLE: " in said
    assert "WIKI ARTICLE: " in greysearch_mcp.greysearch({"thread": "t", "output": ["answer", "wiki"]})
    assert FACT[:40] not in said and "SOURCES" in said


def test_the_article_prints_as_a_page_with_linked_sources():
    import wiki
    page = wiki.html("# T\n\nLead here. [3]\n\n*Compiled.*\n\n## References\n\n- [3] A & B. site.org, 2026. <https://site.org/a?x=1&y=2>\n")
    assert '<p class="lead">Lead here.<sup><a href="#ref-3">[3]</a></sup></p>' in page
    assert '<li id="ref-3"><b>[3]</b> A &amp; B.' in page and 'href="https://site.org/a?x=1&amp;y=2"' in page


def test_another_language_is_asked_too_and_answers_come_translated(monkeypatch):
    import translate
    monkeypatch.setattr(translate, "to", lambda text, target="en", source="": f"<{target}> {text}")
    out = dr.research(ASK, language="de")
    assert [a["question"] for a in out["answer"]] == [ASK, f"{ASK} (German sources: <de> {ASK})"]
    assert out["answer"][1]["statements"][0]["english"].startswith("<en> ") and "In English: <en> " in out["report_text"]


def test_social_search_says_how_to_sign_in():
    import social
    got = social.search("twitter", "anything")
    assert not got["ok"] and "greysearch login x" in got["why"] and not social.search("myspace", "x")["ok"]


def test_an_article_written_by_the_asker_is_saved_only_when_its_sentences_are_found():
    dr.research(ASK, thread="t")
    good = "# Model X in the cold\n\nThe Model X heat pump keeps 85 percent of its heating capacity at minus 25 degrees. [1]\n"
    bad = good + "\nThe Model X heat pump keeps 95 percent of its heating capacity at minus 25 degrees. [1]\n"
    no = dr.written("t", bad)
    assert not no["ok"] and "NOT SAVED" in no["report_text"] and "95" in no["report_text"] and "wiki" not in no
    yes = dr.written("t", good + "\n## References\n\n- made up\n")
    text = open(yes["wiki"]["path"], encoding="utf-8").read()
    assert yes["ok"] and "made up" not in text and "<https://site0.org/a>" in text and "checked by Grey Search" in text
    assert not dr.written("t", "No numbers here at all, only an unsupported sentence.")["ok"]
    assert "article= needs the thread=" in greysearch_mcp.greysearch({"article": good})
