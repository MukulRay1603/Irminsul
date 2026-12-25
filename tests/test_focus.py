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


def test_a_constellation_is_only_credited_with_its_own_effect():
    page = {1: "Raiden Shogun constellations C2: Attacks ignore 60% of DEF. C4: ATK +30% for 10s."}
    wrong = "At C4, Raiden Shogun's attacks ignore 60% of opponents' DEF [1]."
    right = "At C2, Raiden Shogun's attacks ignore 60% of opponents' DEF [1]."
    absent = "At C6, Raiden Shogun's attacks ignore 60% of opponents' DEF [1]."
    assert not kept(wrong, "What does Raiden Shogun C4 do?", sources=page)
    assert kept(right, "What does Raiden Shogun C2 do?", sources=page) == right
    # The page lists constellations and C6 isn't one of them: asking about it proves nothing
    assert not kept(absent, "What does Raiden Shogun C6 do?", sources=page)


def test_a_refinement_is_only_credited_with_its_own_numbers():
    page = {1: "The Stringless passive R1: Skill and Burst DMG +24%. R5: Skill and Burst DMG +48%."}
    ask = "Is R5 Stringless good?"
    assert not kept(
        "At R5, The Stringless raises Skill and Burst DMG by 24% [1].", ask, sources=page
    )
    assert kept("At R5, The Stringless raises Skill and Burst DMG by 48% [1].", ask, sources=page)


def people(text):
    names = ("Danica", "Odette", "Venti", "Mizuki")
    return [(n, None) for n in names if n in text]


GACHA = {
    1: "Pity count carries over to the next banner of the same wish type.",
    2: "Artifact domains (Blessing) open at Adventure Rank 22.",
    3: "KQM's Odette guide pairs Odette with Mizuki. Odette deals 300% of her ATK.",
}


def test_saying_what_the_sources_leave_out_is_not_a_false_claim():
    for said in (
        "The sources don't give a Columbina rerun date.",
        "The sources give no R2 values, so the choice can't be settled from them.",
        "The sources don't rank Danica against Odette, so they can't say which to pull [3].",
        "The sources don't say if 66 is right [1].",
    ):
        full = f"Pity count carries over to the next banner of the same wish type [1]. {said}"
        assert kept(full, "is soft pity 66?", sources=GACHA) == full


def test_a_claim_beside_what_is_missing_is_still_checked():
    base = "Pity count carries over to the next banner of the same wish type [1]."
    for said in (
        "The sources don't rank them, but Odette deals 450% of her ATK [3].",  # wrong number
        "The sources don't rank them, but Venti freezes every boss instantly forever [3].",
        "The sources don't mention the 0.9% rate it really has [1].",  # a number of its own
    ):
        assert kept(f"{base} {said}", "who is better?", sources=GACHA).count("[") == 1


def test_a_wrong_citation_moves_to_the_source_that_says_it():
    said = "Artifact domains (Blessing) open at Adventure Rank 22 [1]."
    assert grounding.recite(said, GACHA, people) == said.replace("[1]", "[2]")
    for lie in ("Artifact domains (Blessing) open at Adventure Rank 30 [1].", "Pity is 22 [3]."):
        assert grounding.recite(lie, GACHA, people) == lie


def test_an_answer_with_nothing_left_but_absences_is_empty():
    said = "The sources don't give a rerun date. Columbina returns on 14 March [1]."
    assert kept(said, "When will Columbina rerun?", sources=GACHA) == ""


REVIEW = {
    1: "Danica guide\nDanica is an Electro support who raises party ATK and restores "
    "Energy for teammates.",
    2: "Wishes\nWeapon soft pity starts at pull 63.",
    3: "Odette kit\nOdette deals 300% of her ATK as Hydro DMG with her Elemental Burst, which has "
    "a 15s cooldown.",
    4: "KQM on Danica\nFrom C2, Danica's attacks ignore 60% of enemy DEF.",
    5: "Danica constellations\nC1: Restores Energy. C2: Attacks ignore 60% of enemy DEF. C6: Heal.",
}


def after(said, question=""):
    text = grounding.recite(said, REVIEW, people, question)
    return kept(text, question, people, REVIEW)


def test_what_the_sources_leave_out_is_no_cover_for_a_claim():
    for lie, question in (
        ("It does not have a cooldown and can be cast forever without limits [3].", ""),
        ("They don't give any Energy to teammates outside of Freeze [1].", ""),
        ("I can't recommend Danica because her damage falls off after ten seconds [1].", ""),
        ("The sources don't mention that Venti freezes every boss instantly forever [3].", ""),
        (
            "The sources do not say weapon soft pity starts anywhere other than pull 66 [2].",
            "is soft pity 66?",
        ),
        ("The sources don't rank them, but Venti deals 300% of ATK with the Burst [3].", ""),
        ("The sources don't rank them, but Venti wins [3].", ""),
    ):
        assert "[" not in after(lie, question), lie


def test_a_citation_never_moves_to_someone_elses_page():
    for lie in (
        "She deals 300% of her ATK with her Elemental Burst [1].",
        "Danica: her Elemental Burst deals 300% of her ATK as Hydro DMG [1].",
    ):
        assert after(lie, "How is Danica?") == ""


def test_a_constellation_the_player_owns_is_not_proof_of_what_it_does():
    for lie in (
        "Only at C6 does Danica restore Energy for teammates [1].",
        "Danica's C6 restores Energy for teammates [1].",
        "At C6, Danica's attacks ignore 60% of enemy DEF [5].",
    ):
        assert after(lie, "is C6 Danica good?") == "", lie
    said = "Your C6 Danica restores Energy for teammates [1]."
    assert after(said, "is C6 Danica good?") == said


def test_a_number_the_player_got_wrong_can_be_turned_down():
    said = "Weapon soft pity starts at pull 63, not 66 [2]."
    assert after(said, "is weapon soft pity 66?") == said
    assert after("Weapon soft pity starts at pull 66 [2].", "is weapon soft pity 66?") == ""
