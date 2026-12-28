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
    assert rota.reserve("lane", 10, 10) == 0
    assert 9 < rota.reserve("lane", 10, 10) <= 10

def test_waits_for_the_next_free_engine():
    rota.reserve("google", 0.5, 0.5)
    began = time.time()
    assert rota.deal("", names=["google"], count=1, max_wait=3) == ["google"]
    assert 0.3 < time.time() - began < 2


def test_one_language_engines_wait_for_a_foreign_question(monkeypatch):
    monkeypatch.setattr(rota, "catalog", lambda url: {"videos": ["bilibili", "sogou videos", "youtube", "vuhuv videos"]})
    assert rota._candidates("u", "videos", "heat pump install") == ["youtube"]
    assert len(rota._candidates("u", "videos", "heat pump install", "zh")) == 4
    assert len(rota._candidates("u", "videos", "热泵热水器")) == 4
