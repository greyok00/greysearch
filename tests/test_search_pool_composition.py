"""Search-pool composition (run 768f0acd64fa: a 31-token double-topic
question flooded the pool with scribd/sourceforge/conlang.info junk, all
30 candidates rejected pre-scrape): topic decomposition, pool-entry junk
blocking, coverage-first ranking, and the round-robin per-domain cap."""
import research_integration as ri

Q = ("comprehensive list of free birthday food drinks gifts retail rewards "
     "entertainment US 2026-2027 AND full list of currently open class "
     "action settlements accepting claims official claim sites deadline")


def test_decompose_produces_multi_topic_subqueries():
    lanes = ri._topic_queries(Q)
    assert len(lanes) >= 2
    birthday = [l for l in lanes if "birthday" in l]
    classaction = [l for l in lanes if "settlement" in l]
    assert birthday and classaction
    # each lane stays a focused short-keyword query, never the full 31-token
    # question
    assert all(len(l.split()) <= ri._TOPIC_WORD_CEILING for l in lanes)
    # gate token sets are per-topic (2), not per entity chunk
    assert len(ri._entity_token_sets(Q)) == 2


def test_single_topic_question_keeps_one_topic():
    assert len(ri._topic_decompose("What is the TCPA settlement deadline?")) \
        >= 1


def test_denylist_domains_never_reach_pool():
    for dom in ("scribd.com", "sourceforge.net", "conlang.info",
                "slideshare.net", "studocu.com"):
        url = f"https://www.{dom}/whatever/list.html"
        assert ri._pool_entry_blocked(url, "Some doc list", dom), dom


def test_facebook_video_and_pinterest_urls_blocked():
    assert ri._pool_entry_blocked(
        "https://www.facebook.com/1000254/videos/102938/", "A video")
    assert ri._pool_entry_blocked(
        "https://pinterest.com/pin/1234567/", "A pin")


def test_homepage_urls_blocked_at_pool_entry():
    # no article signal: homepage-only URL is dropped before it can burn
    # lane wall time or pool cap
    assert ri._pool_entry_blocked(
        "https://some-retailer.example/", "Get Free Stuff")
    # procedural official claim-portal homepage survives (same rule the
    # prefilter applies)
    assert not ri._pool_entry_blocked(
        "https://officialsettlementclaims.example/",
        "How to file the official settlement claim")


def test_real_article_url_passes_entry():
    assert not ri._pool_entry_blocked(
        "https://www.consumerreports.org/money/free-birthday-food-list/",
        "Free birthday food and drink deals for 2026")


def test_breadth_round_robin_not_one_lane_fills_cap():
    lane0 = [{"domain": f"junk{i}.example", "lane_i": 0,
              "url": f"https://junk{i}.example/{i}"} for i in range(8)]
    lane1 = [{"domain": f"real{i}.example", "lane_i": 1,
              "url": f"https://real{i}.example/{i}"} for i in range(3)]
    rows = lane0 + lane1
    out = ri._pool_breadth_cap(rows, per_domain=3)
    from collections import Counter
    lanes = Counter(r["lane_i"] for r in out)
    # both topics surface in the first slots instead of lane 0 owning them
    assert lanes[1] == 3
    assert out[0]["lane_i"] == 0 and out[1]["lane_i"] == 1
    # untagged rows (pinned/resume) ride one shared lane and stay
    out2 = ri._pool_breadth_cap([{"domain": "p.example", "url": "u/1"}] * 2,
                                per_domain=3)
    assert len(out2) == 2


def test_per_domain_cap_enforced():
    rows = [{"domain": "spam.example", "lane_i": 0,
             "url": f"https://spam.example/{i}"} for i in range(5)]
    out = ri._pool_breadth_cap(rows, per_domain=3)
    # first 3 per-domain rows hold the pool head; the 2 capped-out rows
    # sink to the tail (demoted, not discarded)
    assert [r["url"].rsplit("/", 1)[-1] for r in out] \
        == ["0", "1", "2", "3", "4"]


def test_rank_orders_by_topic_token_coverage():
    q_tokens = {"birthday", "settlement", "claim", "deadline"}
    junk = {"title": "wordfreq birthday wave compensation",
            "snippet": "", "url": "https://conlang.info/wordfreq.html",
            "domain": "conlang.info", "tier": "", "prefilter": {}}
    real = {"title": "Free birthday food deals plus open settlement "
                     "claim deadlines",
            "snippet": "class action settlement claims deadline 2026",
            "url": "https://example.org/guide/birthday-settlements",
            "domain": "example.org", "tier": "secondary", "prefilter": {}}
    engine_order_first = {"title": "birthday", "snippet": "",
                          "url": "https://first.example.com/a",
                          "domain": "first.example.com", "tier": "",
                          "prefilter": {}}
    ranked = sorted([engine_order_first, junk, real],
                    key=lambda r: ri._pool_rank_key(r, q_tokens))
    assert ranked[0]["url"] == real["url"]
    assert ranked[-1]["url"] == junk["url"]
