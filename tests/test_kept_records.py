"""Yatta sometimes serves a pre-patch copy: records we already published must not vanish."""

import json
from datetime import UTC, datetime, timedelta

from irminsul.pipeline.build import keep_planner, kept_records
from irminsul.schema import ArtifactSet, Release, ReleaseStatus, SourceRef, Tier

NOW = datetime(2026, 12, 22, 3, tzinfo=UTC)


def artifact(slug, game_id, source="yatta", status=ReleaseStatus.RELEASED):
    return ArtifactSet(
        id=f"artifact/{slug}",
        game_id=game_id,
        name=slug.title(),
        rarities=[5],
        bonuses={"2": "ATK +18%."},
        release=Release(status=status),
        source=SourceRef(source=source, url="https://x.test", tier=Tier.OFFICIAL, fetched_at=NOW),
    )


def previous(tmp_path, records, since=None):
    rows = "".join(r.model_dump_json() + "\n" for r in records)
    (tmp_path / "artifact_sets.jsonl").write_text(rows, encoding="utf-8")
    (tmp_path / "manifest.json").write_text(json.dumps({"kept_records": since or {}}))
    return tmp_path


OLD, NEW = artifact("old", "1"), artifact("new", "2")


def test_a_published_record_yatta_leaves_out_is_kept(tmp_path):
    kept, since = kept_records(previous(tmp_path, [OLD, NEW]), {"artifact_sets": [OLD]}, NOW)
    assert [r.id for r in kept["artifact_sets"]] == ["artifact/new"]
    assert since == {"artifact/new": NOW.isoformat()}


def test_a_kept_record_is_let_go_after_a_week(tmp_path):
    for days, expected in ((6, ["artifact/new"]), (8, [])):
        first = (NOW - timedelta(days=days)).isoformat()
        prev = previous(tmp_path, [OLD, NEW], {"artifact/new": first})
        _, since = kept_records(prev, {"artifact_sets": [OLD]}, NOW)
        assert list(since) == expected
        assert not since or since["artifact/new"] == first  # the clock doesn't restart


def test_renamed_unreleased_and_wiki_records_are_not_kept(tmp_path):
    renamed = artifact("newer", "2")
    soon = artifact("soon", "3", status=ReleaseStatus.ANNOUNCED)
    wiki = artifact("wiki", "hoyowiki:4", source="hoyowiki")
    prev = previous(tmp_path, [OLD, NEW, soon, wiki])
    assert kept_records(prev, {"artifact_sets": [OLD, renamed]}, NOW) == ({}, {})
    assert kept_records(None, {"artifact_sets": [OLD]}, NOW) == ({}, {})


def test_a_kept_character_stays_in_the_planner(tmp_path):
    entry = {"id": "character/anastasya", "name": "Anastasya", "books": ["9"]}
    gone = {"id": "character/gone", "name": "Gone", "books": ["8"]}
    old = {"characters": [entry, gone], "books": {"9": {"name": "Hope"}, "8": {}}}
    (tmp_path / "planner.json").write_text(json.dumps(old))
    planner = {"characters": [], "books": {}, "weapons": [], "weapon_materials": {}}
    keep_planner(planner, tmp_path, {"character/anastasya"})
    assert planner["characters"] == [entry] and planner["books"] == {"9": {"name": "Hope"}}
