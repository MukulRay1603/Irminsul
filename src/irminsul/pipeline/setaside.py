"""The search quality gate: guards against search getting worse, and repairs itself.

Usage (the daily corpus check, after the index is built):
    uv run irminsul-gate --build data/build --index data/index --previous prev \
        --min-hit 0.90 --out data/build/retrieval.json

The test questions follow the data, so a patch adds questions about its own new pages. One
bar over all of them held whole builds in December 2026 because of questions nobody had asked
before. So the gate judges the questions search has already answered, and only those the site
would ask search: exact lookups never reach it.

1. Score search. The manifest remembers every question ever answered (`search_answered`).
2. A remembered question that misses is a regression. Its culprits: pages new or changed
   since the last publish that came up instead of its source, and its source if that changed.
3. Try the build without the culprits: a new page is held back, a changed page keeps its
   published version. Only pages that bring a question back stay aside, the rest go out.
4. Fail if fewer than --min-hit of the remembered questions are still answered. They are never
   forgotten, so slow losses add up and can't slip under the bar a little each day. One or two
   lost (FEW_LOST) are reported but don't fail a build: a small set would turn on a single miss.
5. Misses on questions never answered before are logged and don't block.

With nothing remembered yet (the first run), the bar applies to every question.

Set-aside pages keep their published hash (or none, if new), so the next build sees them as
changed or new again and retries them on its own. Each keeps the date it was first set aside;
after STALE_DAYS the workflow opens one issue, because search not placing a page for a week
needs a code fix. A page only deep runs read (quests, books) is retried on the next deep run.
Story-safe leaks still fail the run outright, and the publish gate after this one (dates,
leak language, probes) checks the build exactly as before.
"""

import argparse
import json
import sys
from datetime import UTC, date, datetime
from pathlib import Path

from irminsul.retrieval.chunking import chunk_docs
from irminsul.retrieval.evaluate import CONFIGS, load_docs, needs_search, score
from irminsul.retrieval.index import HybridIndex
from irminsul.schema import Doc

GATE_CONFIG = "hybrid+rerank"
MAX_SET_ASIDE = 25  # more than this is not a few bad pages: search itself needs a look
MAX_ROUNDS = 2  # the next new page may take the place of one set aside
STALE_DAYS = 7
FEW_LOST = 2  # losing this many never fails a build: with ten questions, one miss is 10%


def changed_pages(old: dict, new: dict) -> set[str]:
    """Doc ids added or changed between the published manifest and this build's."""
    old_h, new_h = old.get("doc_hashes", {}), new.get("doc_hashes", {})
    return {d for d, h in new_h.items() if old_h.get(d) != h}


def culprits(miss: dict, today: set[str]) -> list[str]:
    """New or changed pages behind one miss: those that came up, and its source."""
    return [d for d in dict.fromkeys(miss["top"] + miss["gold"]) if d in today]


def without(docs: list[Doc], published: dict[str, Doc], ids: set[str]) -> list[Doc]:
    """The build with `ids` set aside: published version if there is one, else left out."""
    swapped = (published.get(d.doc_id) if d.doc_id in ids else d for d in docs)
    return [d for d in swapped if d is not None]


def gate(
    build: Path,
    previous: Path,
    index: HybridIndex,
    k: int = 8,
    configs: dict | None = None,
    today: date | None = None,
    embedder=None,
    only: dict[str, str] | None = None,
) -> tuple[dict, HybridIndex]:
    """(retrieval report, final index); writes the build's docs and manifest."""
    today = today or datetime.now(UTC).date()
    configs = configs or {GATE_CONFIG: CONFIGS[GATE_CONFIG]}
    name = next(iter(configs))
    old, new = _json(previous / "manifest.json"), _json(build / "manifest.json")
    known = set(old.get("search_answered", []))
    docs = load_docs([build / "docs.jsonl"])
    old_docs = previous / "docs.jsonl"
    published = {d.doc_id: d for d in load_docs([old_docs])} if old_docs.exists() else {}
    changed = changed_pages(old, new)

    def attempt(ids: set[str]) -> tuple[dict, HybridIndex]:
        trial = HybridIndex.rebuild(index, chunk_docs(without(docs, published, ids)), embedder)
        return score(trial, k, configs, only), trial

    def misses(report: dict) -> list[dict]:
        return report["configs"].get(name, {}).get("misses", [])

    report, final = score(index, k, configs, only), index
    blame: dict[str, set[str]] = {}  # question -> pages set aside for it
    trial = report
    for _ in range(MAX_ROUNDS):
        aside = set().union(*blame.values())
        found = {m["id"]: set(culprits(m, changed)) - aside for m in misses(trial)}
        found = {q: ids for q, ids in found.items() if q in known and ids}
        if not found or len(aside.union(*found.values())) > MAX_SET_ASIDE:
            break
        for q, ids in found.items():
            blame[q] = blame.get(q, set()) | ids
        trial, tried = attempt(set().union(*blame.values()))
    still = {m["id"] for m in misses(trial)}
    ids = set().union(*(pages for q, pages in blame.items() if q not in still))
    if ids:  # only the pages that brought a question back
        whole = ids == set().union(*blame.values())
        report, final = (trial, tried) if whole else attempt(ids)

    first_seen = {s["id"]: s["since"] for s in old.get("set_aside", [])}
    report["set_aside"] = [
        {
            "id": i,
            "action": "kept the published version" if i in published else "held back",
            "since": first_seen.get(i, today.isoformat()),
        }
        for i in sorted(ids)
    ]
    report["set_aside_stale"] = [
        a
        for a in report["set_aside"]
        if (today - date.fromisoformat(a["since"])).days >= STALE_DAYS
    ]
    answered = set(report["configs"].get(name, {}).get("answered", []))
    missed = {m["id"] for m in misses(report)}
    judged = (answered | missed) & known if known else answered | missed
    report["judged"] = len(judged)
    report["still_answered"] = round(len(judged & answered) / len(judged), 3) if judged else 1.0
    report["regressions"] = sorted(missed & known)
    report["new_misses"] = sorted(missed - known) if known else []

    if ids:
        docs = without(docs, published, ids)
        text = "".join(d.model_dump_json() + "\n" for d in docs)
        (build / "docs.jsonl").write_text(text, encoding="utf-8")
        new["docs"] = len(docs)
        new["doc_hashes"] = {d.doc_id: d.content_hash for d in docs}
    new["set_aside"] = report["set_aside"]
    new["search_answered"] = sorted(known | answered)
    (build / "manifest.json").write_text(json.dumps(new, indent=2), encoding="utf-8")
    return report, final


def too_many_lost(report: dict, min_hit: float) -> bool:
    """Fewer than `min_hit` of the judged questions still answered, and more than a few lost."""
    lost = round(report["judged"] * (1 - report["still_answered"]))
    return report["still_answered"] < min_hit and lost > FEW_LOST


def changelog_lines(report: dict) -> list[str]:
    lines = []
    if aside := report["set_aside"]:
        lines += ["", f"**Set aside so search keeps its answers ({len(aside)})**"]
        lines += [f"- `{a['id']}`: {a['action']} (since {a['since']})" for a in aside]
        lines += ["", "Retried automatically with the next build."]
    if new := report["new_misses"]:
        lines += ["", f"**Test questions search has never answered, not blocking ({len(new)})**"]
        lines += [f"- `{q}`" for q in new[:25]]
    return lines


def _json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--build", type=Path, required=True)
    parser.add_argument("--index", type=Path, required=True)
    parser.add_argument("--previous", type=Path, required=True)
    parser.add_argument("--min-hit", type=float, required=True)
    parser.add_argument("--k", type=int, default=8)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    index = HybridIndex.load(args.index)
    report, index = gate(args.build, args.previous, index, args.k, only=needs_search(args.build))
    if report["set_aside"]:
        index.save(args.index)
    if lines := changelog_lines(report):
        with (args.build / "CHANGELOG.md").open("a", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
    report["embed_model"] = index.embed_model
    text = json.dumps(report, indent=2)
    args.out.write_text(text, encoding="utf-8")
    print(text)
    if report.get("spoiler_leaks"):
        sys.exit(f"story-safe mode leaked past the story point: {report['spoiler_leaks']}")
    if too_many_lost(report, args.min_hit):
        for m in report["configs"][GATE_CONFIG]["misses"]:
            print(f"miss {m['id']}: wanted {m['gold']}, got {m['top'][:3]}")
        sys.exit(
            f"retrieval quality gate failed: {report['still_answered']} of "
            f"{report['judged']} questions < {args.min_hit}"
        )


if __name__ == "__main__":
    main()
