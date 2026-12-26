from ranking import Words, bm25, is_prose, tokens

WORDS = Words({w: i for i, w in enumerate(["[PAD]", "[UNK]", "[CLS]", "[SEP]", "heat", "##ing", "pump", "cafe", "?", "1959"])})


def test_words_are_cut_into_known_pieces():
    assert WORDS("Heating Café, 1959?") == [4, 5, 7, 1, 9, 8]
    ids, mask, part = WORDS.pairs("heat?", ["pump", "heating pump"])
    assert ids == [[2, 4, 8, 3, 6, 3, 0, 0], [2, 4, 8, 3, 4, 5, 6, 3]]
    assert mask[0] == [1, 1, 1, 1, 1, 1, 0, 0] and part[1] == [0, 0, 0, 0, 1, 1, 1, 1]


def test_the_text_with_the_rare_word_wins():
    docs = [tokens(t) for t in ("Heat pumps and more heat pumps", "Defrosting a heat pump", "Nothing here")]
    points = bm25(docs, tokens("heat pump defrost"))
    assert points[1] > points[0] > points[2] == 0


def test_menus_and_site_notices_are_not_prose():
    assert is_prose("The bridge was opened to traffic in 1932.")
    for text in ("Home About Us Contact Careers Support.", "Subscribe to our newsletter for more stories like this.", "opening hours and prices"):
        assert not is_prose(text)
