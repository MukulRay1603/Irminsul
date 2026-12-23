# Golden eval set

Questions with checkable expectations, used to score retrieval and answers on every change.

| File | What | How it's made |
|---|---|---|
| `golden_manual.jsonl` | mechanics, builds, gacha, beginner facts, upcoming characters, and safety probes (leaks, off-topic, prompt injection) | hand-written; every factual expectation is sourced from official game data or the team's fact-checked notes |
| `golden_viewer.jsonl` | what RAYY's viewers asked in YouTube comments | anonymised by hand: no names, links or ids |
| `golden_player.jsonl` | what players typically ask, beginners included | hand-written |
| `golden_generated.jsonl` | exact stats, passives, constellations and set bonuses | generated from official game data (seeded, deterministic per corpus build) |

Each item (`src/irminsul/evals.py`) has:
- `expect`: `answer`, `partial` (officially announced: only the official part, and say the rest isn't official) or `refuse`
- `must_include`: groups of alternatives. Every group must match.
- `must_not_include`: text that must never appear
- `gold_doc_ids`: the docs retrieval should return, used for recall@k

**Rule:** a gold doc must literally contain each expected value. This was checked against the Oct 26 corpus build for all 107 items.

v0 (Oct 26 2026): 107 items. 73 generated from official data, 34 hand-written. Real viewer questions (via Recon) are next.

v1 (Oct 27 2026): 129 items, adding `golden_viewer.jsonl`: 10 anonymised questions from RAYY viewers' YouTube comments (via Recon). Live-event questions (free selectors, current codes, this month's Theater) are covered by unit tests rather than here, because the corpus has no source document for them yet.

v2 (Dec 23 2026): 208 items. The live test asks the player questions on Mondays and the rest on Thursdays. 48 more viewer questions (Nov-Dec 2026) and 22 typical player questions. Until now one pass rate covered everything, and 81 of 138 questions were stat lookups generated from the same data that answers them. The weekly live test therefore read 126/138 while viewers' own questions passed 4 of 10. Scores are now split by group (`evals.group`), and the search gate only counts questions the site would send to search.
