"""Search engines asked on their own result pages."""
import base64

import pytest

import direct_engines as d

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

def test_named_says_who_stayed_silent(monkeypatch):
    page = f'<h2><a href="{REAL}">Heat pump guide</a></h2>'
    monkeypatch.setattr(d, "browse", lambda url, **k: (200, page if "bing" in url else "<title>Captcha</title>"))
    out = d.named("heat pump", ["bing", "google", "nosuch"], base_url="http://127.0.0.1:9")
    assert out["ok"] and out["engines_answered"] == ["bing"] and set(out["engines_silent"]) == {"google", "nosuch"}

def test_quick_puts_the_fitting_link_first(monkeypatch):
    good = {"title": "Heat pump defrost cycle explained", "url": REAL, "content": "how a heat pump defrosts", "engine": "bing"}
    other = {"title": "Heat pump prices", "url": "https://example.com/p", "content": "defrost not covered", "engine": "bing"}
    monkeypatch.setattr(d, "_hands", lambda *a: ([other], ["bing"]))
    monkeypatch.setattr(d, "search", lambda *a: ([good], ["yahoo"]))
    assert [r["url"] for r in d.quick("heat pump defrost cycle", 2)["results"]] == [REAL, "https://example.com/p"]

def test_public_servers_that_fail_are_left_out(monkeypatch):
    server = {"network_type": "normal", "http": {"status_code": 200}, "timing": {"search": {"all": 1}}}
    known = {"https://a.org/": server, "https://b.org/": {**server, "timing": {"search": {"error": "x"}}}, "http://c.onion/": server}
    monkeypatch.setattr(d, "_json", lambda url: {"instances": known})
    monkeypatch.setattr(d, "_servers", (0.0, []))
    assert d.public_servers() == ["https://a.org"]
