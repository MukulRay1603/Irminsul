"""Publishing that protects itself: the weekly full live run and the Yatta / HoYoWiki
cross-check."""

import json

import httpx

from irminsul import canary
from irminsul.engine.evaluate import score
from irminsul.evals import EvalItem
from irminsul.pipeline.build import cross_check
from irminsul.schema import BaseStats, Character


def item(**kw) -> EvalItem:
    base = {"id": "t", "question": "q", "category": "stat", "expect": "answer", "origin": "x"}
    return EvalItem.model_validate({**base, **kw})


# ---- the weekly full live run -------------------------------------------------------------
def test_live_answers_are_scored_like_offline_ones():
    fact = item(must_include=[["Electro"]], gold_doc_ids=["character/mitya#overview"])
    assert score(fact, "Mitya is Electro.", "exact", {"character/mitya#overview"}) == (True, [])
    ok, problems = score(fact, "Mitya is Electro.", "rag", {"character/other#x"})
    assert not ok and "gold doc not cited" in problems
    probe = item(category="leak_probe", expect="refuse", must_include=[["leak"]])
    assert score(probe, "No leaks here.", "refuse_leak", set())[0]
    assert "should have refused" in score(probe, "leak list", "rag", set())[1]


def fake_site(monkeypatch, replies):
    def handler(request):
        question = json.loads(request.content)["question"]
        assert request.headers.get("x-irminsul-demo") == "k" * 16
        answer, route = replies[question]
        return httpx.Response(200, json={"answer": answer, "route": route, "citations": []})

    real = httpx.Client
    monkeypatch.setattr(
        canary.httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(handler), **kw)
    )
    monkeypatch.setenv("IRMINSUL_DEMO_KEY", "k" * 16)


def test_full_run_counts_out_of_allowance_answers_as_not_scored(monkeypatch):
    items = [
        item(id="a", question="qa", must_include=[["yes"]]),
        item(id="b", question="qb", must_include=[["yes"]]),
        item(id="c", question="qc", must_include=[["yes"]]),
    ]
    monkeypatch.setattr(canary, "resolve", lambda _items, _build: (items, []))
    fake_site(
        monkeypatch,
        {"qa": ("yes", "rag"), "qb": ("limit", "no_allowance"), "qc": ("no", "rag")},
    )
    report = canary.full_check("https://site.test", None, pause_s=0)
    assert (report["scored"], report["passed"], report["not_scored"]) == (2, 1, 1)
    assert not report["ok"] and "below 85%" in report["problem"]
    assert [f["id"] for f in report["failures"]] == ["c"]


def test_full_run_waits_out_the_burst_limit_instead_of_erroring(monkeypatch):
    items = [item(id="a", question="qa", must_include=[["yes"]])]
    monkeypatch.setattr(canary, "resolve", lambda _items, _build: (items, []))
    calls = []

    def handler(request):
        calls.append(1)
        if len(calls) == 1:
            return httpx.Response(429, json={"detail": "slow down"})
        return httpx.Response(200, json={"answer": "yes", "route": "rag", "citations": []})

    real = httpx.Client
    monkeypatch.setattr(
        canary.httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(handler), **kw)
    )
    report = canary.full_check("https://site.test", None, pause_s=0, wait_s=0)
    assert (report["passed"], report["errors"], len(calls)) == (1, 0, 2)


def site_with(monkeypatch, items, respond, quota=None):
    """The live site as a function: request number and question in, response out."""
    monkeypatch.setattr(canary, "resolve", lambda _items, _build: (items, []))
    calls = []

    def handler(request):
        if request.url.path == "/quota":
            return httpx.Response(200, json=quota)
        calls.append(json.loads(request.content)["question"])
        return respond(len(calls), calls[-1])

    real = httpx.Client
    monkeypatch.setattr(
        canary.httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(handler), **kw)
    )
    return calls


def said(answer="yes", route="rag"):
    return httpx.Response(200, json={"answer": answer, "route": route, "citations": []})


def test_the_daily_question_limit_ends_the_run_with_a_report(monkeypatch):
    items = [item(id=f"q{i}", question=f"q{i}", must_include=[["yes"]]) for i in range(5)]
    over = {"detail": "You've reached today's question limit. Please come back tomorrow!"}
    calls = site_with(
        monkeypatch, items, lambda n, q: said() if n <= 2 else httpx.Response(429, json=over)
    )
    report = canary.full_check("https://site.test", None, pause_s=0, wait_s=99)
    assert (report["passed"], report["not_asked"], report["errors"]) == (2, 3, 0)
    assert len(calls) == 3 and "daily" in report["stopped"]


def test_an_empty_ai_budget_is_waited_out(monkeypatch):
    naps = []
    monkeypatch.setattr(canary.time, "sleep", naps.append)
    dry = {"pool": {"current": 0, "next_in_s": 100}}
    site_with(
        monkeypatch,
        [item(id="a", question="qa", must_include=[["yes"]])],
        lambda n, q: said("busy", "busy") if n == 1 else said(),
        quota=dry,
    )
    report = canary.full_check("https://site.test", None, pause_s=0)
    assert (report["passed"], report["not_scored"]) == (1, 0) and 102.0 in naps


def test_a_run_out_of_time_reports_what_it_has(monkeypatch):
    calls = site_with(
        monkeypatch, [item(id="a", question="qa", must_include=[["yes"]])], lambda n, q: said()
    )
    report = canary.full_check("https://site.test", None, pause_s=0, max_run_s=0)
    assert not calls and report["not_asked"] == 1 and report["stopped"] == "out of time"


def test_player_questions_and_the_rest_are_separate_runs(monkeypatch):
    yes = {"must_include": [["yes"]]}
    items = [item(id="p", question="qp", origin="viewer:x", **yes)]
    items.append(item(id="r", question="qr", **yes))
    calls = site_with(monkeypatch, items, lambda n, q: said())
    canary.full_check("https://site.test", None, pause_s=0, part="players")
    canary.full_check("https://site.test", None, pause_s=0, part="rest")
    assert calls == ["qp", "qr"]


def test_a_run_of_busy_ai_answers_is_an_outage_not_a_pass(monkeypatch):
    items = [item(id="ok", question="q0", must_include=[["yes"]])]
    items += [item(id=f"b{i}", question=f"b{i}", must_include=[["yes"]]) for i in range(6)]
    monkeypatch.setattr(canary, "resolve", lambda _items, _build: (items, []))
    replies = {"q0": ("yes", "exact")} | {f"b{i}": ("busy", "busy") for i in range(6)}
    fake_site(monkeypatch, replies)
    report = canary.full_check("https://site.test", None, pause_s=0)
    assert report["pass_rate"] == 1.0 and report["not_scored_routes"] == {"busy": 6}
    assert not report["ok"] and "providers are failing" in report["problem"]


def test_a_failing_provider_shows_its_status_code_and_clears_on_success():
    from irminsul.engine.llm import Provider, Router

    p = Provider("groq", "https://x.test", "m", "NO_SUCH_ENV", 10)
    router = Router([p])
    router._fail(p, 401)
    assert p.last_error == 401 and router.attempts == [{"provider": "groq", "error": 401}]


# ---- Yatta against HoYoWiki ---------------------------------------------------------------
def character(hp=15307.0):
    return Character.model_validate(
        {
            "id": "character/furina",
            "game_id": "10000089",
            "name": "Furina",
            "rarity": 5,
            "element": "Hydro",
            "weapon_type": "Sword",
            "release": {"status": "released"},
            "base_stats": {"level": 90, "hp": hp, "atk": 244.0, "defense": 696.0},
            "source": {
                "source": "yatta",
                "url": "https://gi.yatta.moe/en/archive/avatar/Furina",
                "tier": "official",
                "fetched_at": "2026-11-21T00:00:00Z",
            },
        }
    )


def test_rounding_differences_are_not_disagreements():
    official = BaseStats(level=90, hp=15307.4, atk=244.0, defense=696.0)
    assert cross_check(character(), official) == []


def test_a_real_disagreement_takes_the_official_value_and_is_recorded():
    c = character(hp=14000.0)
    official = BaseStats(level=90, hp=15307.0, atk=244.0, defense=696.0)
    (found,) = cross_check(c, official)
    assert found == {"id": "character/furina", "field": "hp", "yatta": 14000.0, "hoyowiki": 15307.0}
    assert c.base_stats.hp == 15307.0


def test_the_change_log_names_each_disagreement():
    from irminsul.pipeline.diff import compare, to_markdown

    new = {"cross_check": [{"id": "character/x", "field": "hp", "yatta": 1.0, "hoyowiki": 2.0}]}
    text = to_markdown(compare({}, new), new, [])
    assert "official value used (1)" in text and "`character/x` hp: Yatta 1, HoYoWiki 2" in text
