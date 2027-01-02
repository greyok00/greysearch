"""Search engines asked on their own result pages."""
import io
import json
import base64
import threading
import time

import pytest

import direct_engines as d
import engine_rota

REAL = "https://example.org/heat-pump"
BING = "https://www.bing.com/ck/a?!&amp;&amp;u=a1" + base64.urlsafe_b64encode(REAL.encode()).decode().rstrip("=") + "&amp;ntb=1"

@pytest.mark.parametrize("engine,page", [
    ("duckduckgo", '<h2><a class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.org%2Fheat%2Dpump&amp;rut=1">'
                   'Heat <b>pump</b></a></h2><a class="result__snippet" href="#">works in the cold</a>'),
    ("bing", f'<li class="b_algo"><h2><a href="{BING}">Heat <strong>pump</strong></a></h2><p>works in the cold</p></li>'),
    ("yahoo", f'<a href="{REAL}"><span>Example</span><h3>Heat pump</h3></a><p>works in the cold</p>'),
    ("brave", f'<script>x={{title:"Heat pump",url:"{REAL}",a:1,description:"works in the \\u003Cb>cold"}}</script>'),
])
def test_parse(engine, page):
    rows = d.parse(engine, page)
    assert [(r["title"], r["url"]) for r in rows] == [("Heat pump", REAL)]
    assert "works in the" in rows[0]["content"] and "cold" in rows[0]["content"]

def test_ads_and_the_engines_own_links_are_dropped():
    page = ('<h2><a class="result__a" href="https://duckduckgo.com/y.js?ad_domain=x.com">Ad</a></h2>'
            '<h2><a href="https://duckduckgo.com/about">About</a></h2>')
    assert d.parse("duckduckgo", page) == []

def test_a_human_check_is_left_alone_and_not_asked_again(monkeypatch):
    calls = []
    monkeypatch.setattr(d, "browse", lambda url, **k: calls.append(url) or (200, "<title>Captcha</title>"))
    assert "human check" in d.ask("google", "heat pump")[1]
    assert "resting" in d.ask("google", "heat pump")[1]
    assert len(calls) == 1

def test_a_browser_that_does_not_start_is_not_the_engines_fault(monkeypatch):
    def broken(url, **k):
        raise d.NoBrowser("the browser does not start")
    monkeypatch.setattr(d, "browse", broken)
    assert d.ask("bing", "heat pump") == ([], "the browser does not start")
    assert not engine_rota.resting("direct bing")

@pytest.mark.parametrize("online, said, rests", [(False, "no internet connection", False), (True, "TimeoutError", True)])
def test_an_engine_rests_only_when_the_connection_is_there(monkeypatch, online, said, rests):
    def slow(url, **k):
        raise TimeoutError
    monkeypatch.setattr(d, "browse", slow)
    monkeypatch.setattr(d, "online", lambda: online)
    assert d.ask("bing", "heat pump") == ([], said) and bool(engine_rota.resting("direct bing")) == rests


def test_named_says_who_stayed_silent(monkeypatch):
    page = f'<h2><a href="{REAL}">Heat pump guide</a></h2>'
    monkeypatch.setattr(d, "browse", lambda url, **k: (200, page if "bing" in url else "<title>Captcha</title>"))
    out = d.named("heat pump", ["bing", "google", "nosuch"], base_url="http://127.0.0.1:9")
    assert out["ok"] and out["engines_answered"] == ["bing"] and set(out["engines_silent"]) == {"google", "nosuch"}

def test_quick_puts_the_fitting_link_first(monkeypatch):
    good = {"title": "Heat pump defrost cycle explained", "url": REAL, "content": "how a heat pump defrosts", "engine": "bing"}
    other = {"title": "Heat pump prices", "url": "https://example.com/p", "content": "defrost not covered", "engine": "bing"}
    monkeypatch.setattr(d, "_hands", lambda *a: ([other], ["bing"]))
    monkeypatch.setattr(d, "turns", lambda count: (["yahoo", "brave"], {}))
    monkeypatch.setattr(d, "ask", lambda name, *a: ([good], "") if name == "yahoo" else ([], "refused (429)"))
    out = d.quick("heat pump defrost cycle", 2)
    assert [r["url"] for r in out["results"]] == [REAL, "https://example.com/p"] and out["engines_silent"] == {"brave": "refused (429)"}

def test_an_engine_still_pausing_does_not_hold_back_the_free_one(monkeypatch):
    monkeypatch.setattr(d, "browse", lambda url, **k: (200, f'<h2><a href="{REAL}">Heat pump guide</a></h2>'))
    for engine in set(d.USUAL) - {"bing"}:
        engine_rota.reserve(engine, 100, 100)
    began = time.monotonic()
    out = d.quick("heat pump")
    assert [r["url"] for r in out["results"]] == [REAL] and time.monotonic() - began < 10
    assert "asked too recently" in " ".join(out["engines_silent"].values())
    assert all(engine_rota.reserve(e, 0, 0, within=0) <= 100 for e in d.USUAL)  # a turn that is not used is not booked


def test_the_next_engine_steps_in_for_an_empty_answer(monkeypatch):
    row = {"title": "Heat pump", "url": REAL, "content": "", "engine": "yahoo"}
    monkeypatch.setattr(d, "turns", lambda count: (["brave", "bing", "yahoo"], {}))
    monkeypatch.setattr(d, "ask", lambda name, *a: ([row], "") if name == "yahoo" else ([], "refused (429)"))
    out = d.quick("heat pump")
    assert [r["url"] for r in out["results"]] == [REAL] and set(out["engines_silent"]) == {"brave", "bing"}


def test_a_search_right_after_another_waits_for_the_next_free_engine(monkeypatch):
    monkeypatch.setattr(d, "browse", lambda url, **k: (200, f'<h2><a href="{REAL}">Heat pump guide</a></h2>'))
    for engine in d.USUAL:
        engine_rota.reserve(engine, 2, 2)
    assert [r["url"] for r in d.quick("heat pump", patience=0.3)["results"]] == [REAL]


def test_a_search_that_runs_out_of_time_says_so(monkeypatch):
    monkeypatch.setattr(d, "_hands", lambda *a: ([], []))
    monkeypatch.setattr(d, "ask", lambda *a: (time.sleep(1), ([], ""))[1])
    monkeypatch.setattr(d, "LATE_S", 0.5)
    assert "no answer within" in d.quick("heat pump", patience=0.3)["engines_silent"]["search engines"]


def test_a_category_without_a_searxng_says_what_is_missing():
    out = d.quick("red fox", category="images")
    assert not out["results"] and "needs it" in out["engines_silent"]["your SearXNG"]


def test_public_servers_that_fail_are_left_out(monkeypatch):
    server = {"network_type": "normal", "http": {"status_code": 200}, "timing": {"search": {"all": 1}}}
    known = {"https://a.org/": server, "https://b.org/": {**server, "timing": {"search": {"error": "x"}}}, "http://c.onion/": server}
    monkeypatch.setattr(d, "_json", lambda url: {"instances": known})
    monkeypatch.setattr(d, "_servers", (0.0, []))
    assert d.public_servers() == ["https://a.org"]


@pytest.mark.parametrize("link, real", [
    ("http://url/?opi=89978449&sa=U&url=https%3A%2F%2Fexample.org%2Fa%3Fb%3D1&ved=x", "https://example.org/a?b=1"),
    ("https://www.google.com/url?q=https://example.org/b&sa=U", "https://example.org/b"),
    ("/url?q=https://example.org/c&sa=U", "https://example.org/c"),
    ("http://url/?opi=89978449&sa=U", ""),
    ("https://example.org/url?q=words", "https://example.org/url?q=words"),
    ("https://example.org/?a=1&copy=2", "https://example.org/?a=1&copy=2"),
])
def test_a_click_counter_never_stands_in_for_the_real_address(link, real):
    assert engine_rota.address(link) == real


def test_wikipedia_steps_in_when_the_engines_are_used_up(monkeypatch):
    row = {"title": "Heat pump", "url": REAL, "content": "", "engine": "wikipedia"}
    monkeypatch.setattr(d, "_hands", lambda *a: ([], []))
    monkeypatch.setattr(d, "turns", lambda count: ([], {}))
    monkeypatch.setattr(d, "reference", lambda query, *a, **k: [row])
    out = d.quick("heat pump", patience=2)
    assert [r["url"] for r in out["results"]] == [REAL] and any(line.startswith("reference: 1") for line in out["ladder"])


def test_wikipedia_is_left_alone_when_the_engines_gave_enough(monkeypatch):
    rows = [{"title": "Heat pump", "url": f"{REAL}{i}", "content": "", "engine": "bing"} for i in range(9)]
    monkeypatch.setattr(d, "_hands", lambda *a: (rows, ["bing"]))
    monkeypatch.setattr(d, "turns", lambda count: ([], {}))
    monkeypatch.setattr(d, "reference", lambda *a, **k: 1 / 0)
    out = d.quick("heat pump", patience=2)
    assert len(out["results"]) == 9 and len(out["ladder"]) == 1


def test_public_servers_that_never_answered_are_not_asked_again_soon(monkeypatch):
    asked = []
    monkeypatch.setattr(d, "public_servers", lambda: ["https://good.example", "https://dead.example"])
    monkeypatch.setattr(d, "ask_instance", lambda base, *a: asked.append(base) or ([], "no useful results"))
    engine_rota.report(["https://good.example"], {}, ["https://good.example"])
    for _ in range(3):
        engine_rota.report(["https://dead.example"], {}, [])
    d.instances("heat pump")
    assert asked == ["https://good.example"]


def test_a_question_waits_for_the_next_free_engine_within_its_time(monkeypatch):
    row = {"title": "Heat pump", "url": REAL, "content": "", "engine": "bing"}
    monkeypatch.setattr(engine_rota, "catalog", lambda base: {"general": ["bing"]})
    monkeypatch.setattr(engine_rota.urllib.request, "urlopen", lambda *a, **k: io.BytesIO(json.dumps({"results": [row]}).encode()))
    monkeypatch.setattr(d, "turns", lambda count: ([], {}))
    engine_rota.reserve("bing", 1.5, 1.6)
    out = d.quick("heat pump", patience=6)
    assert [r["url"] for r in out["results"]] == [REAL]


def test_a_late_free_engine_is_better_than_no_links(monkeypatch):
    row = {"title": "Heat pump", "url": REAL, "content": "", "engine": "bing"}
    monkeypatch.setattr(engine_rota, "catalog", lambda base: {"general": ["bing"]})
    monkeypatch.setattr(engine_rota.urllib.request, "urlopen", lambda *a, **k: io.BytesIO(json.dumps({"results": [row]}).encode()))
    monkeypatch.setattr(d, "turns", lambda count: ([], {}))
    monkeypatch.setattr(d, "LATE_S", 14)
    engine_rota.reserve("bing", 5, 5.1)
    out = d.quick("heat pump", patience=4)
    assert [r["url"] for r in out["results"]] == [REAL]


def test_wikipedia_does_not_wait_for_a_busy_engine(monkeypatch):
    row = {"title": "Heat pump", "url": "https://en.wikipedia.org/wiki/Heat_pump", "content": "", "engine": "wikipedia", "engines": ["wikipedia"], "positions": [3]}
    monkeypatch.setattr(engine_rota, "catalog", lambda base: {"general": ["bing"]})
    monkeypatch.setattr(d, "turns", lambda count: ([], {}))
    monkeypatch.setattr(d, "reference", lambda *a, **k: [row])
    monkeypatch.setattr(d, "LATE_S", 14)
    engine_rota.reserve("bing", 100, 101)
    began = time.monotonic()
    out = d.quick("heat pump", patience=4)
    assert [r["url"] for r in out["results"]] == [row["url"]] and time.monotonic() - began < 6


def test_wikipedia_answers_while_an_engine_is_still_being_waited_for(monkeypatch):
    row = {"title": "Heat pump", "url": "https://en.wikipedia.org/wiki/Heat_pump", "content": "", "engine": "wikipedia", "engines": ["wikipedia"], "positions": [3]}
    monkeypatch.setattr(engine_rota, "catalog", lambda base: {"general": ["bing"]})
    monkeypatch.setattr(engine_rota.urllib.request, "urlopen", lambda *a, **k: 1 / 0)
    monkeypatch.setattr(d, "turns", lambda count: ([], {}))
    monkeypatch.setattr(d, "reference", lambda *a, **k: [row])
    monkeypatch.setattr(d, "LATE_S", 14)
    engine_rota.reserve("bing", 8, 8.1)
    began = time.monotonic()
    out = d.quick("heat pump", patience=4)
    assert [r["url"] for r in out["results"]] == [row["url"]] and time.monotonic() - began < 6


def test_an_unrelated_wikipedia_page_does_not_end_the_wait_for_an_engine(monkeypatch):
    actor = {"title": "Robson Green", "url": "https://en.wikipedia.org/wiki/Robson_Green", "content": "Northern Lights", "engine": "wikipedia"}
    row = {"title": "Why northern lights are green", "url": REAL, "content": "", "engine": "bing"}
    monkeypatch.setattr(d, "_hands", lambda *a: ([], ["wiby"]))
    monkeypatch.setattr(d, "turns", lambda count: (["bing"], {}))
    monkeypatch.setattr(d, "reference", lambda *a, **k: [actor])
    monkeypatch.setattr(d, "ask", lambda *a: (time.sleep(3), ([row], ""))[1])
    out = d.quick("What causes northern lights to be green?", patience=1.5)
    assert REAL in [r["url"] for r in out["results"]]


def test_the_next_local_engine_is_waited_for_when_the_first_found_nothing(monkeypatch):
    row = {"title": "Heat pump", "url": REAL, "content": "", "engine": "bing"}
    answers = {"wiby": [], "bing": [row]}
    monkeypatch.setattr(engine_rota, "catalog", lambda base: {"general": ["wiby", "bing"]})
    monkeypatch.setattr(engine_rota.urllib.request, "urlopen", lambda url, **k: io.BytesIO(json.dumps(
        {"results": [r for name in answers if name in str(url) for r in answers[name]]}).encode()))
    engine_rota.reserve("bing", 3, 3.1)
    now = time.monotonic()
    rows, asked = d._hands("http://127.0.0.1:1", "heat pump", "general", 8, now + 2, now + 12, threading.Event())
    assert [r["url"] for r in rows] == [REAL] and asked == ["wiby", "bing"]


def test_an_engine_still_waiting_its_turn_is_not_asked_once_the_answer_is_there(monkeypatch):
    asked = []
    row = {"title": "Heat pump", "url": REAL, "content": "", "engine": "local"}
    monkeypatch.setattr(d, "browse", lambda url, **k: asked.append(url) or (200, ""))
    monkeypatch.setattr(d, "turns", lambda count: (["bing"], {}))
    monkeypatch.setattr(d, "_hands", lambda *a: ([dict(row, url=f"{REAL}/{i}") for i in range(9)], ["local"]))
    monkeypatch.setattr(engine_rota, "WEB_GAP", (30.0, 40.0))
    engine_rota.reserve("bing", 3, 3)
    before = set(threading.enumerate())
    assert len(d.quick("heat pump", patience=1.0)["results"]) == 9
    for left in set(threading.enumerate()) - before:
        left.join(15)
        assert not left.is_alive()
    assert asked == []
    assert 1 < engine_rota.reserve("bing", 0, 0, within=10) <= 3  # the turn is free again, the pause before it still holds
