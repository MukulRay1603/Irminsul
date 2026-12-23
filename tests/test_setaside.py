"""The search gate sets aside the new pages that broke it, and publishes the rest."""

import json
from datetime import date

from test_retrieval import FakeEmbedder, doc

from irminsul import evals
from irminsul.pipeline import setaside
from irminsul.retrieval import evaluate
from irminsul.retrieval.chunking import chunk_docs
from irminsul.retrieval.index import HybridIndex

TODAY = date(2026, 12, 19)
BM25 = {"bm25": {"mode": "bm25"}}


def item(id_, question, gold):
    base = {"category": "stat", "expect": "answer", "origin": "x"}
    return evals.EvalItem.model_validate(
        {**base, "id": id_, "question": question, "gold_doc_ids": [gold]}
    )


def write(folder, docs, **extra):
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "docs.jsonl").write_text(
        "".join(d.model_dump_json() + "\n" for d in docs), encoding="utf-8"
    )
    hashes = {d.doc_id: d.content_hash for d in docs}
    manifest = {"docs": len(docs), "doc_hashes": hashes, **extra}
    (folder / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")


RAIDEN = doc("raiden", "# Raiden\nRaiden electro energy recharge for the burst.")
PITY = doc("pity", "# Pity\nHard pity on the banner is 90 wishes.")
SPAM = doc("spam", "# Notes\nRaiden raiden raiden electro electro energy energy.")
FINE = doc("fine", "# Mora\nLey lines give mora.")
BOTH = {"search_answered": ["q-pity", "q-raiden"]}


def setup(tmp_path, monkeypatch, build_docs, prev_docs=(RAIDEN, PITY), **prev_extra):
    items = [item("q-raiden", "raiden electro energy", "raiden"), item("q-pity", "pity", "pity")]
    monkeypatch.setattr(evaluate, "load", lambda: items)
    prev, build = tmp_path / "prev", tmp_path / "build"
    write(prev, prev_docs, **prev_extra)
    write(build, build_docs)
    index = HybridIndex.build(chunk_docs(build_docs), embedder=FakeEmbedder())
    return prev, build, index


def run(prev, build, index):
    report, index = setaside.gate(
        build, prev, index, k=1, configs=BM25, today=TODAY, embedder=FakeEmbedder()
    )
    return report, index, json.loads((build / "manifest.json").read_text())


def test_only_the_new_page_that_pushed_out_a_source_is_held_back(tmp_path, monkeypatch):
    parts = setup(tmp_path, monkeypatch, [RAIDEN, PITY, SPAM, FINE], **BOTH)
    report, index, manifest = run(*parts)
    assert report["set_aside"] == [{"id": "spam", "action": "held back", "since": "2026-12-19"}]
    assert report["still_answered"] == 1.0 and report["regressions"] == []
    assert {c.doc_id for c in index.chunks} == {"raiden", "pity", "fine"}
    assert set(manifest["doc_hashes"]) == {"raiden", "pity", "fine"}  # spam is new again tomorrow
    assert manifest["docs"] == 3 and '"spam"' not in (parts[1] / "docs.jsonl").read_text()


def test_a_changed_page_that_lost_its_match_keeps_the_published_version(tmp_path, monkeypatch):
    edited = doc("raiden", "# Shogun\nThe ruler of Inazuma.")  # no longer matches the question
    parts = setup(tmp_path, monkeypatch, [edited, PITY], **BOTH)
    report, _, manifest = run(*parts)
    assert report["set_aside"][0]["action"] == "kept the published version"
    assert manifest["doc_hashes"]["raiden"] == RAIDEN.content_hash  # changed again tomorrow
    assert "electro energy" in (parts[1] / "docs.jsonl").read_text()


def test_a_question_never_answered_before_does_not_block_or_hide_pages(tmp_path, monkeypatch):
    # Release day: the new character's own pages outrank its overview (Anastasya, 7.3)
    parts = setup(tmp_path, monkeypatch, [RAIDEN, PITY, SPAM], search_answered=["q-pity"])
    report, index, manifest = run(*parts)
    assert report["still_answered"] == 1.0 and report["set_aside"] == []
    assert report["new_misses"] == ["q-raiden"]
    assert "spam" in {c.doc_id for c in index.chunks}
    assert manifest["search_answered"] == ["q-pity"]
    assert "`q-raiden`" in "\n".join(setaside.changelog_lines(report))


def test_a_regression_no_new_page_explains_counts_against_the_bar(tmp_path, monkeypatch):
    docs = [RAIDEN, PITY, SPAM]
    report, _, manifest = run(*setup(tmp_path, monkeypatch, docs, docs, **BOTH))
    assert report["still_answered"] == 0.5 and report["set_aside"] == []
    assert manifest["search_answered"] == ["q-pity", "q-raiden"]  # losses add up


def test_pages_that_do_not_bring_the_question_back_are_published(tmp_path, monkeypatch):
    # SPAM is already public and is what beats the source; the new copy is not the cause
    copy = doc("copy", SPAM.text)
    parts = setup(tmp_path, monkeypatch, [copy, RAIDEN, PITY, SPAM], [RAIDEN, PITY, SPAM], **BOTH)
    report, index, _ = run(*parts)
    assert report["set_aside"] == [] and "copy" in {c.doc_id for c in index.chunks}


def test_the_first_run_judges_every_question(tmp_path, monkeypatch):
    report, _, manifest = run(*setup(tmp_path, monkeypatch, [RAIDEN, PITY, SPAM]))
    assert report["still_answered"] == 0.5 and report["set_aside"] == []
    assert manifest["search_answered"] == ["q-pity"]


def test_a_page_set_aside_for_a_week_is_reported_as_stale(tmp_path, monkeypatch):
    earlier = [{"id": "spam", "action": "held back", "since": "2026-12-10"}]
    parts = setup(tmp_path, monkeypatch, [RAIDEN, PITY, SPAM], set_aside=earlier, **BOTH)
    report, _, _ = run(*parts)
    assert report["set_aside"][0]["since"] == "2026-12-10"
    assert [a["id"] for a in report["set_aside_stale"]] == ["spam"]


def test_rebuild_embeds_only_the_chunks_it_has_not_seen():
    calls = []

    class Counting(FakeEmbedder):
        def passage_embed(self, texts, batch_size=64):
            calls.append(len(texts))
            return super().passage_embed(texts, batch_size)

    old = HybridIndex.build(chunk_docs([RAIDEN, PITY]), embedder=Counting())
    new = HybridIndex.rebuild(old, chunk_docs([RAIDEN, SPAM]), Counting())
    assert calls == [2, 1]  # 2 at build, then only the new chunk
    assert [c.doc_id for c in new.chunks] == ["raiden", "spam"] and new.vectors.shape[0] == 2


def test_one_or_two_lost_questions_do_not_hold_a_build():
    def lost(judged, still):
        return setaside.too_many_lost({"judged": judged, "still_answered": still}, 0.90)

    assert not lost(8, 0.875) and not lost(8, 0.75)
    assert lost(8, 0.625) and lost(60, 0.85)
    assert not lost(60, 0.95)


def test_only_questions_the_site_would_search_are_judged(tmp_path, monkeypatch):
    prev, build, index = setup(tmp_path, monkeypatch, [RAIDEN, PITY], **BOTH)
    report, _ = setaside.gate(
        build, prev, index, k=1, configs=BM25, today=TODAY, only={"q-pity": "banner pity"}
    )
    assert report["judged"] == 1 and report["still_answered"] == 1.0
