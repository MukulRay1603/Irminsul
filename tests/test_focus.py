"""What the model gets to read, and what happens to what it writes back: the causes behind the
player questions that failed the live test of 23 December 2026."""

from irminsul.engine import grounding
from irminsul.engine.engine import normalise_citations
from irminsul.engine.evaluate import score
from irminsul.engine.focus import best_line, focus
from irminsul.evals import EvalItem, matches

NOTE = "(checked 2026-12-14; applies to 7.3)"
FILLER = [
    f"- KQM rates weapon number {i} as a fair option for long fights here. {NOTE}"
    for i in range(12)
]
TEAM = "KQM lists Skirk with Furina and Escoffier, and Shenhe or Citlali in the fourth slot."
GUIDE = "\n".join(["# Skirk: team-checked builds", *FILLER, f"- {TEAM} {NOTE}"])
KIT = "# Danica — Constellations " + " ".join(
    f"## C{n}: Name {n} When she does thing {n}, "
    + "party members gain a bonus and more words " * 6
    for n in range(1, 7)
)


def test_team_advice_at_the_end_of_a_guide_reaches_the_model():
    for page in (GUIDE, " ".join(GUIDE.split())):  # as written, and as the index stores it
        seen = focus(page, "Who should be the 4th slot in a Skirk team?", 90)
        assert "Shenhe or Citlali" in seen and seen.startswith("# Skirk")
        assert len(seen.split()) <= 105
        assert seen.count("checked 2026-12-14") == 1


def test_a_question_about_c6_gets_c6():
    assert "thing 6" in focus(KIT, "Is Beidou the same as Danica at C6?", 90)
    assert "thing 6" not in focus(KIT, "What does Danica C1 do?", 90)


def test_a_short_page_is_left_whole():
    assert focus("# A\n- One.\n- Two.", "anything", 50) == "# A - One. - Two."


def test_the_best_line_is_quoted_without_its_markup():
    assert best_line(GUIDE, "Who should be the 4th slot for Skirk?") == TEAM


SOURCES = {1: "Alyosha: 4pc Heart of the Furnace is his best set in Stellar-Conduct teams."}


def kept(sentence, question="", named=None, sources=SOURCES):
    return grounding.enforce(sentence, grounding.check(sentence, sources, named, question))[0]


def test_a_players_own_c6_does_not_delete_a_true_sentence():
    said = "Alyosha C6: 4pc Heart of the Furnace is his best set in Stellar-Conduct teams [1]."
    assert not kept(said)
    assert kept(said, "best artifacts for my Alyosha C6?") == said


def test_a_number_the_player_guessed_is_still_checked():
    said = "Weapon soft pity starts at pull 66 [1]."
    assert not kept(said, "is it 66?", sources={1: "Weapon soft pity starts at pull 63."})


def test_saying_what_a_source_leaves_out_is_not_a_wrong_name():
    named = lambda text: [("Danica", "Electro")]  # noqa: E731
    said = (
        "The sources do not say which artifact set in Stellar-Conduct teams is best for Danica [1]."
    )
    assert kept(said, named=named) == said
    assert not kept("Danica wants the best set, Heart of the Furnace, in teams [1].", named=named)


def test_an_unsourced_conclusion_is_removed():
    fact = "The base rate of a 5-star is 0.6% [1]."
    sources = {1: "The base rate of a 5-star is 0.6%."}
    guess = " Therefore, a lucky friend makes a cheap result statistically plausible."
    assert kept(fact + guess, sources=sources) == fact


def item(**kw):
    base = {"id": "t", "question": "q", "category": "stat", "expect": "answer", "origin": "x"}
    return EvalItem.model_validate({**base, **kw})


def test_typographic_hyphens_and_spaces_read_as_typed_ones():
    text = "Stellar\u2011Conduct DMG up to 14\u202f%"
    assert normalise_citations(text) == "Stellar-Conduct DMG up to 14%"
    assert matches(text, item(must_include=[["Stellar-Conduct"], ["14%"]]))[0]


def test_our_fact_pages_count_by_page_and_others_by_document():
    fates = item(must_include=[["Fate"]], gold_doc_ids=["team/wishes#10"])
    assert score(fates, "Buy Fates.", "rag", {"team/wishes#11"})[0]
    kit = item(must_include=[["Fate"]], gold_doc_ids=["character/a#overview"])
    assert not score(kit, "Buy Fates.", "rag", {"character/a#constellations"})[0]
