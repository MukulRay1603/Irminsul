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


def write(folder, docs, hashes, **extra):
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "docs.jsonl").write_text(
        "".join(d.model_dump_json() + "\n" for d in docs), encoding="utf-8"
    )
    manifest = {"docs": len(docs), "doc_hashes": hashes, **extra}
    (folder / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")


RAIDEN = doc("raiden", "# Raiden\nRaiden electro energy recharge for the burst.")
PITY = doc("pity", "# Pity\nHard pity on the banner is 90 wishes.")
SPAM = doc("spam", "# Notes\nRaiden raiden raiden electro electro energy energy.")


def setup(tmp_path, monkeypatch, build_docs, build_hashes, prev_extra=None):
    items = [item("q-raiden", "raiden electro energy", "raiden"), item("q-pity", "pity", "pity")]
    monkeypatch.setattr(evaluate, "load", lambda: items)
    prev, build = tmp_path / "prev", tmp_path / "build"
    write(prev, [RAIDEN, PITY], {"raiden": "r1", "pity": "p1"}, **(prev_extra or {}))
    write(build, build_docs, build_hashes)
    index = HybridIndex.build(chunk_docs(build_docs), embedder=FakeEmbedder())
    return prev, build, index


def run(build, prev, index, today=TODAY):
    return setaside.gate(
        build, prev, index, 1.0, k=1, configs=BM25, today=today, embedder=FakeEmbedder()
    )


def test_a_new_page_that_pushes_out_a_source_is_held_back(tmp_path, monkeypatch):
    hashes = {"raiden": "r1", "pity": "p1", "spam": "s1"}
    prev, build, index = setup(tmp_path, monkeypatch, [RAIDEN, PITY, SPAM], hashes)
    assert evaluate.score(index, 1, BM25)["configs"]["bm25"]["hit@1"] == 0.5  # spam wins
    report, index = run(build, prev, index)
    assert report["configs"]["bm25"]["hit@1"] == 1.0
    assert report["set_aside"] == [{"id": "spam", "action": "held back", "since": "2026-12-19"}]
    assert {c.doc_id for c in index.chunks} == {"raiden", "pity"}
    manifest = json.loads((build / "manifest.json").read_text())
    assert "spam" not in manifest["doc_hashes"] and manifest["docs"] == 2  # retried tomorrow
    assert "spam" not in (build / "docs.jsonl").read_text()


def test_a_changed_page_that_lost_its_match_keeps_the_published_version(tmp_path, monkeypatch):
    edited = doc("raiden", "# Shogun\nThe ruler of Inazuma.")  # no longer matches the question
    hashes = {"raiden": "r2", "pity": "p1"}
    prev, build, index = setup(tmp_path, monkeypatch, [edited, PITY], hashes)
    report, index = run(build, prev, index)
    assert report["configs"]["bm25"]["hit@1"] == 1.0
    assert report["set_aside"][0]["action"] == "kept the published version"
    manifest = json.loads((build / "manifest.json").read_text())
    assert manifest["doc_hashes"]["raiden"] == "r1"  # tomorrow's build sees it as changed again
    assert "electro energy" in (build / "docs.jsonl").read_text()


def test_a_page_set_aside_for_a_week_is_reported_as_stale(tmp_path, monkeypatch):
    hashes = {"raiden": "r1", "pity": "p1", "spam": "s1"}
    earlier = {"set_aside": [{"id": "spam", "action": "held back", "since": "2026-12-10"}]}
    prev, build, index = setup(tmp_path, monkeypatch, [RAIDEN, PITY, SPAM], hashes, earlier)
    report, _ = run(build, prev, index)
    assert report["set_aside"][0]["since"] == "2026-12-10"
    assert [a["id"] for a in report["set_aside_stale"]] == ["spam"]


def test_a_miss_with_no_new_page_behind_it_still_fails(tmp_path, monkeypatch):
    # Nothing changed since the last publish: search itself is at fault, nothing to set aside
    prev, build, index = setup(
        tmp_path,
        monkeypatch,
        [RAIDEN, PITY, SPAM],
        {"raiden": "r1", "pity": "p1", "spam": "s1"},
        {"doc_hashes": {"raiden": "r1", "pity": "p1", "spam": "s1"}},
    )
    report, _ = run(build, prev, index)
    assert report["configs"]["bm25"]["hit@1"] == 0.5 and report["set_aside"] == []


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
