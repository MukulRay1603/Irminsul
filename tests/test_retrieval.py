"""Retrieval tests with a tiny corpus and a fake embedder (no model downloads in CI)."""

from datetime import UTC, datetime

import numpy as np

from irminsul.retrieval.chunking import chunk_doc, chunk_docs
from irminsul.retrieval.index import HybridIndex
from irminsul.schema import Doc, Release, ReleaseStatus, SourceRef, Tier

NOW = datetime(2026, 10, 26, tzinfo=UTC)
VOCAB = ["raiden", "electro", "energy", "pity", "banner", "sword", "cryo", "stellar"]


class FakeEmbedder:
    """Bag-of-words vectors over a fixed vocabulary: deterministic and dependency-free."""

    def _vec(self, text: str) -> np.ndarray:
        words = text.lower().split()
        return np.array([sum(w.startswith(v) for w in words) for v in VOCAB], dtype=np.float32)

    def passage_embed(self, texts, batch_size=64):
        return [self._vec(t) for t in texts]

    def query_embed(self, texts):
        return [self._vec(t) for t in texts]


def doc(doc_id: str, text: str) -> Doc:
    return Doc(
        doc_id=doc_id,
        entity_id=None,
        kind="test",
        title=doc_id,
        text=text,
        release=Release(status=ReleaseStatus.RELEASED),
        source=SourceRef(
            source="t", url=f"https://example.org/{doc_id}", tier=Tier.OFFICIAL, fetched_at=NOW
        ),
    )


DOCS = [
    doc("raiden", "# Raiden Shogun\nElectro polearm. Her Burst restores Energy to the party."),
    doc("pity", "# Pity\nThe character event banner has a hard pity of 90 wishes."),
    doc("stellar", "# Stellar Conduct\nCryo and Electro make Stellar-Conduct."),
    doc("sword", "# Sacrificial Sword\nA 4-star sword that can reset its Skill cooldown."),
]


def test_short_docs_are_one_chunk_with_provenance():
    chunks = chunk_docs(DOCS)
    assert [c.chunk_id for c in chunks] == [f"{d.doc_id}::0" for d in DOCS]
    assert chunks[0].source_url == "https://example.org/raiden" and chunks[0].tier == "official"


def test_long_docs_split_with_title_on_every_chunk():
    body = "\n\n".join(f"Paragraph {i} " + "word " * 120 for i in range(6))
    chunks = chunk_doc(doc("long", f"# Long doc\n{body}"), max_words=300, overlap=40)
    assert len(chunks) > 1
    assert all(c.text.startswith("# Long doc") for c in chunks)
    assert len({c.chunk_id for c in chunks}) == len(chunks)


def test_modes_find_the_right_doc(tmp_path):
    index = HybridIndex.build(chunk_docs(DOCS), embedder=FakeEmbedder())
    for mode in ("bm25", "dense", "hybrid"):
        assert index.search("hard pity on the banner", k=2, mode=mode)[0].chunk.doc_id == "pity"
    assert index.search("Raiden energy", k=1, mode="hybrid")[0].chunk.doc_id == "raiden"

    index.save(tmp_path / "idx")
    loaded = HybridIndex.load(tmp_path / "idx")
    loaded._embed = FakeEmbedder()
    assert loaded.search("stellar cryo", k=1)[0].chunk.doc_id == "stellar"
    assert len(loaded.chunks) == 4 and loaded.vectors.shape == (4, len(VOCAB))


def test_score_skips_questions_whose_gold_docs_are_not_indexed():
    from irminsul.retrieval.evaluate import score

    index = HybridIndex.build(chunk_docs(DOCS), embedder=FakeEmbedder())
    report = score(index, k=3, configs={"bm25": {"mode": "bm25"}})
    assert report["questions"] == 0 and report["configs"] == {}
    assert len(report["skipped_missing_gold"]) > 50


def test_score_names_each_miss_and_what_came_back(monkeypatch):
    from irminsul import evals
    from irminsul.retrieval import evaluate

    def item(id_, question, gold):
        base = {"category": "stat", "expect": "answer", "origin": "x"}
        return evals.EvalItem.model_validate(
            {**base, "id": id_, "question": question, "gold_doc_ids": [gold]}
        )

    items = [item("hit", "hard pity banner", "pity"), item("miss", "hard pity banner", "raiden")]
    monkeypatch.setattr(evaluate, "load", lambda: items)
    index = HybridIndex.build(chunk_docs(DOCS), embedder=FakeEmbedder())
    report = evaluate.score(index, k=1, configs={"bm25": {"mode": "bm25"}})
    (miss,) = report["configs"]["bm25"]["misses"]
    assert miss == {"id": "miss", "gold": ["raiden"], "top": ["pity"]}
    assert report["configs"]["bm25"]["hit@1"] == 0.5


def test_excluded_tiers_never_come_back():
    kqm = doc("pity-kqm", "# Pity guide\nHard pity on the banner is 90 wishes.")
    kqm.source.tier = Tier.KQM
    index = HybridIndex.build(chunk_docs([*DOCS, kqm]), embedder=FakeEmbedder())
    hits = index.search("pity banner", k=5, mode="hybrid")
    assert "pity-kqm" in {h.chunk.doc_id for h in hits}
    hits = index.search("pity banner", k=5, mode="hybrid", exclude_tiers=frozenset({"kqm"}))
    assert hits and all(h.chunk.tier != "kqm" for h in hits)
    assert hits[0].chunk.doc_id == "pity"


def test_fact_lines_are_found_alone_and_read_whole():
    facts = [
        "- Lose the 50/50 and the next 5-star is guaranteed. (checked 2026-10-26; applies to 7.1)",
        "- One wish costs 160 Primogems. (checked 2026-10-26; applies to 7.1; topics: fates)",
    ]
    text = "# Wishes: team-checked facts\nSource: https://x/wish\n" + "\n".join(facts)
    base = doc("team/wishes#1", text)
    chunks = chunk_doc(base.model_copy(update={"kind": "team_facts"}))
    assert [c.text for c in chunks] == [
        "# Wishes\nLose the 50/50 and the next 5-star is guaranteed.",
        "# Wishes\nOne wish costs 160 Primogems.",
    ]
    assert len({c.chunk_id for c in chunks}) == 2
    index = HybridIndex.build(chunks, embedder=FakeEmbedder())
    (hit,) = index.search("wish 50/50 Primogems", k=8, mode="bm25")  # both lines, one passage
    assert "guaranteed" in hit.chunk.text and "160 Primogems" in hit.chunk.text
    assert "checked 2026-10-26" in hit.chunk.text and hit.chunk.chunk_id == "team/wishes#1::0"
