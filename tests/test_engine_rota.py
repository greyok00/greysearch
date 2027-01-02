"""The pace: engines take turns, and one that refused is left alone."""
import time

import pytest

import engine_rota as rota

@pytest.fixture(autouse=True)
def _engines(monkeypatch):
    monkeypatch.setattr(rota, "catalog", lambda base: {"general": ["google", "bing", "brave", "yahoo", "baidu", "currency"]})

def test_two_searches_never_ask_the_same_engine_at_once():
    first = rota.deal("x", count=2, max_wait=0)
    second = rota.deal("x", count=2, max_wait=0)
    assert len(first) == len(second) == 2 and not set(first) & set(second)
    assert rota.deal("x", count=2, max_wait=0) == []

def test_foreign_and_non_web_engines_are_left_out_unless_they_fit():
    assert not {"baidu", "currency"} & set(rota.deal("x", query="heat pump", count=6, max_wait=0))
    assert "baidu" in rota._candidates("x", "general", "电动汽车")

def test_a_captcha_rests_the_engine_for_hours_and_longer_the_second_time():
    rota.report(["google"], {"google": "CAPTCHA"}, ())
    first = rota.resting("google")
    assert 10 * 3600 < first < 15 * 3600
    rota.report(["google"], {"google": "CAPTCHA"}, ())
    assert rota.resting("google") > 1.4 * first
    assert "google" not in rota.deal("x", count=6, max_wait=0)

def test_an_answer_clears_the_strikes():
    rota.report(["bing"], {"bing": "timeout"}, ())
    rota.report(["bing"], {}, ["bing"])
    rota.report(["bing"], {"bing": "timeout"}, ())
    assert rota.resting("bing") < 800

def test_filler_answers_count_against_an_engine():
    rota.note(["bing"], {"results": [{"title": "Solid", "content": "a state of matter", "url": "u", "engines": ["bing"]}]},
              "solid state battery cars mass production")
    assert rota.stats()["bing"]["answers"] == 0 and rota.stats()["bing"]["refusals"] == 1

def test_reserve_spaces_turns_out():
    assert rota.reserve("lane", 1000, 1000) == 0
    assert 900 < rota.reserve("lane", 1000, 1000) <= 1000

def test_waits_for_the_next_free_engine():
    began = time.time()
    rota.reserve("google", 0.5, 0.5)
    assert rota.deal("", names=["google"], count=1, max_wait=3) == ["google"]
    assert time.time() - began >= 0.5


def test_one_language_engines_wait_for_a_foreign_question(monkeypatch):
    monkeypatch.setattr(rota, "catalog", lambda url: {"videos": ["bilibili", "sogou videos", "youtube", "vuhuv videos"]})
    assert rota._candidates("u", "videos", "heat pump install") == ["youtube"]
    assert len(rota._candidates("u", "videos", "heat pump install", "zh")) == 4
    assert len(rota._candidates("u", "videos", "热泵热水器")) == 4


def _history(name, good, bad, days_ago=0.0):
    with rota.store.db() as conn:
        conn.execute("INSERT INTO engines (name, good, bad, seen) VALUES (?, ?, ?, ?)", (name, good, bad, time.time() - days_ago * 86400))


def test_an_engine_that_never_answered_gets_one_try_a_week():
    _history("google", 1, 0)
    _history("brave", 0, 4)
    assert "brave" not in rota.deal("x", count=6, max_wait=0)
    with rota.store.db() as conn:
        conn.execute("UPDATE engines SET seen = ?, next_at = 0", (time.time() - 8 * 86400,))
    assert "brave" in rota.deal("x", count=6, max_wait=0)


def test_an_engine_the_caller_names_is_asked_whatever_its_record():
    _history("brave", 0, 4)
    assert rota.deal("x", names=["brave"], count=1, max_wait=0) == ["brave"]


def test_when_no_engine_ever_answered_they_all_stay_in():
    for name in ("google", "bing", "brave", "yahoo"):
        _history(name, 0, 4)
    assert len(rota.deal("x", count=6, max_wait=0)) == 4


def test_a_well_known_name_does_not_outrank_a_better_record(monkeypatch):
    monkeypatch.setattr(rota, "catalog", lambda base: {"general": ["bing", "fynd"]})
    _history("bing", 1, 40)
    _history("fynd", 40, 1)
    for _ in range(20):
        with rota.store.db() as conn:
            conn.execute("UPDATE engines SET next_at = 0")
        assert rota.deal("x", count=1, enough=1, max_wait=0) == ["fynd"]


def test_an_info_box_is_an_answer(monkeypatch):
    import io
    import json
    box = {"infobox": "Heat pump", "id": "https://en.wikipedia.org/wiki/Heat_pump", "content": "A heat pump moves heat.",
           "engine": "wikipedia", "engines": ["wikipedia"], "urls": [{"title": "Wikipedia", "url": "https://en.wikipedia.org/wiki/Heat_pump"}]}
    monkeypatch.setattr(rota.urllib.request, "urlopen", lambda *a, **k: io.BytesIO(json.dumps({"results": [], "infoboxes": [box]}).encode()))
    rows, _ = rota.search("x", "heat pump", names=["wikipedia"])
    assert [(r["title"], r["url"]) for r in rows] == [("Heat pump", "https://en.wikipedia.org/wiki/Heat_pump")]
    assert rota.stats()["wikipedia"]["answers"] == 1


def test_silent_engines_do_not_come_back_while_a_hand_fills_up(monkeypatch):
    monkeypatch.setattr(rota, "catalog", lambda base: {"general": ["fynd", "brave", "mojeek"]})
    monkeypatch.setattr(rota, "WEB_GAP", (0.3, 0.3))
    _history("fynd", 5, 0)
    _history("brave", 0, 4)
    _history("mojeek", 0, 4)
    assert rota.deal("x", count=3, enough=2, max_wait=1) == ["fynd"]


def test_health_tells_engines_that_answer_from_those_that_never_did():
    import greysearch_mcp
    _history("bing", 5, 1)
    _history("wikipedia", 0, 9)
    lines = greysearch_mcp.greysearch_health({}).splitlines()
    assert next(line for line in lines if line.startswith("Engines working")) == "Engines working: bing"
    assert any("never answered" in line and "wikipedia" in line for line in lines)


def test_a_question_leaves_engines_for_the_next_one(monkeypatch):
    monkeypatch.setattr(rota, "catalog", lambda base: {"general": ["a", "b", "c", "d", "e", "f"]})
    first, second = (rota.deal("x", max_wait=0) for _ in range(2))
    assert len(first) == len(second) == 3 and not set(first) & set(second)


def test_a_turn_is_not_given_back_when_somebody_queues_behind_it():
    rota.reserve("bing", 5, 5)
    mine = time.time() + rota.reserve("bing", 30, 40)
    rota.reserve("bing", 30, 40)
    rota.give_back("bing", mine, 30)
    assert rota.reserve("bing", 0, 0, within=0) > 60


def test_a_code_in_the_question_has_to_be_in_the_answer():
    ask = "what does error 0x80070005 mean"
    assert not rota.on_topic(ask, {"title": "RE:Can't export VMs", "content": "this error does not necessarily mean that", "url": "https://a.example/1"})
    assert rota.on_topic(ask, {"title": "Fix Windows Error 0x80070005", "content": "Access is denied", "url": "https://a.example/2"})
    assert rota.on_topic("rtx4090 power draw", {"title": "RTX 4090 power use", "content": "draw at the wall", "url": "https://a.example/3"})
    assert rota.on_topic("ffmpeg h264 or h265 file size", {"title": "ffmpeg file size", "content": "H.265 is smaller", "url": "https://a.example/4"})
    assert rota.on_topic("best laptops 2027 battery", {"title": "The best laptops", "content": "battery life", "url": "https://a.example/5"})
