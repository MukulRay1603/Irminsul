"""The search quality gate, with self-repair: set aside the new pages that broke it and
publish the rest.

Usage (the daily corpus check, after the index is built):
    uv run irminsul-gate --build data/build --index data/index --previous prev \
        --min-hit 0.90 --out data/build/retrieval.json

Every build must keep search quality (hit@8) at the bar. Before, one miss held the whole
build, so every other update waited for a person: 30 Nov - 3 Dec and 16 - 19 Dec 2026 went
without new data. Now:

1. Score search. At the bar: done, nothing changes.
2. Suspects: pages added or changed since the last published build (manifest hashes).
3. Culprits: suspects a missed question got instead of its source, and missed sources that
   are new or changed today (search can't place the new text yet).
4. Set them aside: a new page is held back, a changed page keeps its published version.
   Rebuild the index (only those pages are embedded again) and score again.
5. Still below the bar, no culprit, or more than MAX_SET_ASIDE: fail as before. That isn't
   new content misbehaving but search itself, a code fault.

Set-aside pages keep their published hash (or none, if new), so the next build sees them as
changed or new again and retries them on its own. Each keeps the date it was first set
aside; after STALE_DAYS the report lists it under `set_aside_stale`, and the workflow opens
one issue, because search not placing a page for a week needs a code fix. A page only deep
runs read (quests, books) waits for the next deep run to be retried.
Story-safe leaks still fail the run outright, and the publish gate after this one (dates,
leak language, probes) checks the build exactly as before.
"""

import argparse
import json
import sys
from datetime import UTC, date, datetime
from pathlib import Path

from irminsul.retrieval.chunking import chunk_docs
from irminsul.retrieval.evaluate import CONFIGS, load_docs, score

GATE_CONFIG = "hybrid+rerank"
MAX_SET_ASIDE = 25  # more than this is not a few bad pages: fail and look at search
MAX_ROUNDS = 2  # set-aside rounds before giving up
STALE_DAYS = 7
MAX_WORDS = 300  # chunk size, as `irminsul-index build`


def suspects(old: dict, new: dict) -> tuple[set[str], set[str]]:
    """(added, changed) doc ids between the published manifest and this build's."""
    old_h, new_h = old.get("doc_hashes", {}), new.get("doc_hashes", {})
    added = set(new_h) - set(old_h)
    changed = {d for d in set(new_h) & set(old_h) if new_h[d] != old_h[d]}
    return added, changed


def culprits(misses: list[dict], added: set[str], changed: set[str]) -> list[str]:
    """New or changed pages behind the misses, in the order the misses name them."""
    today = added | changed
    found: list[str] = []
    for m in misses:
        gold = set(m["gold"])
        took_its_place = [d for d in m["top"] if d in today and d not in gold]
        lost_its_match = [d for d in m["gold"] if d in today]
        for d in took_its_place + lost_its_match:
            if d not in found:
                found.append(d)
    return found


def set_aside(build: Path, previous: Path, ids: list[str], today: date) -> list[dict]:
    """Hold back new pages and restore changed ones in docs.jsonl and the manifest."""
    prev_manifest = _json(previous / "manifest.json")
    prev_docs: dict[str, str] = {}
    if (previous / "docs.jsonl").exists():
        for line in (previous / "docs.jsonl").read_text(encoding="utf-8").splitlines():
            if line:
                prev_docs[json.loads(line)["doc_id"]] = line
    first_seen = {s["id"]: s["since"] for s in prev_manifest.get("set_aside", [])}
    manifest = _json(build / "manifest.json")
    hashes = manifest.setdefault("doc_hashes", {})
    wanted, lines, done = set(ids), [], []
    for line in (build / "docs.jsonl").read_text(encoding="utf-8").splitlines():
        if not line:
            continue
        doc_id = json.loads(line)["doc_id"]
        if doc_id not in wanted:
            lines.append(line)
            continue
        old_hash = prev_manifest.get("doc_hashes", {}).get(doc_id)
        if doc_id in prev_docs and old_hash:
            lines.append(prev_docs[doc_id])
            hashes[doc_id] = old_hash
            action = "kept the published version"
        else:
            hashes.pop(doc_id, None)
            action = "held back"
        since = first_seen.get(doc_id, today.isoformat())
        done.append({"id": doc_id, "action": action, "since": since})
    (build / "docs.jsonl").write_text("".join(f"{x}\n" for x in lines), encoding="utf-8")
    manifest["docs"] = len(lines)
    manifest["set_aside"] = [*manifest.get("set_aside", []), *done]
    (build / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return done


def gate(
    build: Path,
    previous: Path,
    index,
    min_hit: float,
    k: int = 8,
    configs: dict | None = None,
    today: date | None = None,
    embedder=None,
) -> tuple[dict, object]:
    """(retrieval report, final index). The report says what was set aside, if anything."""
    from irminsul.retrieval.index import HybridIndex

    today = today or datetime.now(UTC).date()
    configs = configs or {GATE_CONFIG: CONFIGS[GATE_CONFIG]}
    name = next(iter(configs))
    added, changed = suspects(_json(previous / "manifest.json"), _json(build / "manifest.json"))
    aside: list[dict] = []
    for round_ in range(MAX_ROUNDS + 1):
        report = score(index, k, configs)
        result = report["configs"].get(name)
        if report.get("spoiler_leaks") or result is None or result[f"hit@{k}"] >= min_hit:
            break
        done = {a["id"] for a in aside}
        ids = [d for d in culprits(result["misses"], added, changed) if d not in done]
        if round_ == MAX_ROUNDS or not ids or len(done) + len(ids) > MAX_SET_ASIDE:
            break
        aside += set_aside(build, previous, ids, today)
        chunks = chunk_docs(load_docs([build / "docs.jsonl"]), max_words=MAX_WORDS)
        index = HybridIndex.rebuild(index, chunks, embedder)
    report["set_aside"] = aside
    report["set_aside_stale"] = [
        a for a in aside if (today - date.fromisoformat(a["since"])).days >= STALE_DAYS
    ]
    return report, index


def changelog_lines(aside: list[dict]) -> list[str]:
    if not aside:
        return []
    lines = ["", "## Set aside for now (search quality)", ""]
    lines += [f"- `{a['id']}`: {a['action']} (since {a['since']})" for a in aside]
    lines += ["", "Retried automatically with the next build."]
    return lines


def _json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def main() -> None:
    from irminsul.retrieval.index import HybridIndex

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--build", type=Path, required=True)
    parser.add_argument("--index", type=Path, required=True)
    parser.add_argument("--previous", type=Path, required=True)
    parser.add_argument("--min-hit", type=float, required=True)
    parser.add_argument("--k", type=int, default=8)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    index = HybridIndex.load(args.index)
    report, index = gate(args.build, args.previous, index, args.min_hit, args.k)
    if report["set_aside"]:
        index.save(args.index)
        log = args.build / "CHANGELOG.md"
        text = log.read_text(encoding="utf-8") if log.exists() else ""
        log.write_text(text + "\n".join(changelog_lines(report["set_aside"])) + "\n", "utf-8")
    report["embed_model"] = index.embed_model
    text = json.dumps(report, indent=2)
    args.out.write_text(text, encoding="utf-8")
    print(text)
    if report.get("spoiler_leaks"):
        sys.exit(f"story-safe mode leaked past the story point: {report['spoiler_leaks']}")
    result = report["configs"].get(GATE_CONFIG)
    if result and result[f"hit@{args.k}"] < args.min_hit:
        for m in result["misses"]:
            print(f"miss {m['id']}: wanted {m['gold']}, got {m['top'][:3]}")
        sys.exit(f"retrieval quality gate failed: {result[f'hit@{args.k}']} < {args.min_hit}")


if __name__ == "__main__":
    main()
