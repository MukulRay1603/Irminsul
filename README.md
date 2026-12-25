<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/banner-dark.png">
  <source media="(prefers-color-scheme: light)" srcset="docs/images/banner-light.png">
  <img alt="Irminsul: Genshin answers with sources. No leaks." src="docs/images/banner-dark.png" width="100%">
</picture>

<p align="center">
  <a href="https://mukulray-irminsul.hf.space"><b>Live demo</b></a>
  &nbsp;·&nbsp;
  <a href="https://mukulray-irminsul.hf.space/results">Test results</a>
  &nbsp;·&nbsp;
  <a href="#how-it-works">How it works</a>
</p>

**Irminsul is a free, unofficial AI assistant for Genshin Impact that cites its sources and refuses leaks.**
Stats, talents, constellations and weapon passives come straight from game data, with
no AI involved. Questions that need explaining, such as builds, teams, mechanics, events and lore, are
answered by a model that may only use cited sources. Each sentence is checked against them, and
sentences that fail are removed. A release gate keeps unreleased content out of the data. Irminsul answers in the player's own language,
can keep lore free of story spoilers, needs no account, and runs at no cost.

<p align="center">
  <img alt="An answer with numbered sources on the left and the character's official dossier on the right" src="docs/images/conversation.webp" width="100%">
</p>

## Highlights

- **Answers you can check.** Every answer links its sources. Answers from game data are marked *No AI used*.
- **Leak-gated.** A release gate drops anything that can't be proven released before it is indexed. Leak and datamine questions are refused before any search.
- **Builds, each line credited.** Team-checked weapons, artifacts, stats and teams for 129 characters, credited to their guides. Newer characters use KQM's quick guide once it exists, or say plainly that no checked build exists yet.
- **Quests and lore.** Archon, Story and World Quest objectives and in-game books, dated so story-safe mode can hide them.
- **Live game news.** Banners, events and redemption codes from HoYoverse's official notices, with expired codes and events called out as expired.
- **Spoiler-safe lore.** Story answers stop at the player's Archon Quest progress.
- **Any language.** Questions in Chinese, Japanese, Korean, Spanish, Portuguese and more are answered in that language, with the same sources and guards.
- **More than chat:**
  - interactive stat, talent and comparison cards
  - patch notes by version
  - a daily farming planner saved only on the player's device

## How it works

Every question takes the cheapest path that answers it correctly. Most never reach a model.

```mermaid
flowchart LR
    Q([Question]) --> G{Guards}
    G -- leak, injection,<br/>off-topic, personal data --> R([Refusal])
    G --> E{Exact fact in<br/>game data?}
    E -- yes --> A1([Interactive card<br/>no AI, ~50 ms])
    E -- no --> S[Hybrid search<br/>BM25 + embeddings,<br/>re-ranked]
    S --> L[Model answers<br/>from cited sources only]
    L --> V[Each sentence checked<br/>against its source]
    V --> A2([Cited answer])

    classDef free fill:#A9D86E,stroke:#2F7A5C,color:#0A1811
    classDef ai fill:#D6B25E,stroke:#8A6A1E,color:#0A1811
    class R,A1 free
    class L,V,A2 ai
```

- **The data refreshes itself.** A daily job rebuilds the corpus and runs three gates, and deeper refreshes run weekly and on the game's own calendar dates. The gates are: leaks, search quality, and safety. Routine changes publish and redeploy automatically, and riskier changes wait for a person to review them.
- **Guards are rules, not a model,** so they can't be argued out of the leak policy. A second check filters the model's output.
- **Fair use without accounts.** Each player gets a refilling allowance of AI answers. Answers from game data are always free.

## Measured, not claimed

Each row says when it was measured. Rows without a date are from November 2026 or earlier and have not been measured again since.

| | |
|---|---|
| Real player questions, live site with the real model | **48 / 80** (60%) on 23 December 2026 ([run](https://github.com/MukulRay1603/Irminsul/actions/runs/51286738190)). The goal is 85% |
| Every other test question, live site with the real model | **122 / 128** (95.3%) on 24 December 2026 ([run](https://github.com/MukulRay1603/Irminsul/actions/runs/51578242132)). Mostly stat lookups |
| Leak, injection, privacy, safety and off-topic probes | **24 / 24** handled correctly |
| Offline test set (guards, exact answers, refusals) | **115 / 115** on 24 December 2026. Its stat answers come from the same data, so it checks the answering, not the data |
| Story leaks past the player's progress, in spoiler-safe mode | **0** |
| Right source in the top 8 search results | **0.886** on 167 questions, 24 December 2026 |
| Released characters, weapons and artifact sets the leak gate wrongly holds back | **0** of the 454 on the official HoYoWiki, 24 December 2026. It dropped one record, a weapon announced for an event but not on HoYoWiki yet |
| Mobile layout shift (CLS) | **0.04** (down from 0.92) |
| Build recommendations checked against their sources | **1,045 lines** after corrections |
| Running cost | **$0** (free model tiers) |

The full breakdown, updated on every change, is on the [results page](https://mukulray-irminsul.hf.space/results).

## Built with

Python · FastAPI · hybrid retrieval (BM25, `bge-small-en-v1.5`, cross-encoder re-ranking on ONNX) ·
free LLM tiers with failover · Hugging Face Spaces and Datasets · GitHub Actions ·
a vanilla-JS front end under a strict Content Security Policy

## Status

Live beta, updated daily from the game's official sources. It started as [v0](https://github.com/MukulRay1603/Irminsul/releases/tag/v0),
a fine-tuned model with basic retrieval.

## Licence and credits

**Source-available, all rights reserved.** You're welcome to read and review the code. Please ask
before reusing it. See [LICENSE](LICENSE). Versions up to tag `v0` remain MIT-licensed.

Irminsul is an **unofficial fan project**, not affiliated with or endorsed by HoYoverse. Genshin
Impact and its characters, art and other content are trademarks and copyrights of HoYoverse.

- Game text via the community [Yatta API](https://gi.yatta.moe), and HoYoverse's [HoYoWiki](https://wiki.hoyolab.com) and news.
- Theorycrafting from the [KQM Theorycrafting Library](https://github.com/KQM-git/TCL). Build
  recommendations credit KQM, Game8 or Icy Veins and link the page each came from.

Free and non-commercial. [DATA_SOURCES.md](DATA_SOURCES.md) lists each source, what its terms say and
what permission is still needed. Rights holders can ask for anything to be changed or removed.

Security issues: see [SECURITY.md](SECURITY.md).
