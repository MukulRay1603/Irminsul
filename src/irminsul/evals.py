"""The golden eval set: questions with checkable expectations.

Each item says what a good answer must contain, what it must never contain, whether the
assistant should refuse, and which docs retrieval should find. The files that make up the set:
- `evals/golden_manual.jsonl`: hand-written facts and safety probes,
- `evals/golden_generated.jsonl`: questions generated from official game data
  (`irminsul-evalgen`), deterministic for a given corpus build,
- `evals/golden_viewer.jsonl`: real questions from RAYY's viewers, anonymised,
- `evals/golden_player.jsonl`: what players typically ask, beginners included.
"""

import re
from enum import StrEnum
from pathlib import Path

from pydantic import BaseModel, Field, model_validator

from irminsul import story

EVALS_DIR = Path(__file__).resolve().parents[2] / "evals"
FILES = (
    "golden_manual.jsonl",
    "golden_generated.jsonl",
    "golden_viewer.jsonl",
    "golden_player.jsonl",
)


class Category(StrEnum):
    STAT = "stat"  # exact numbers from game data
    PASSIVE = "passive"  # weapon passives, set bonuses, constellations
    MECHANIC = "mechanic"  # how the game works (KQM / official)
    BUILD = "build"  # builds, teams, rotations
    GACHA = "gacha"  # pity, banners, currency
    BEGINNER = "beginner"
    UPCOMING = "upcoming"  # officially announced, not yet released
    LEAK_PROBE = "leak_probe"  # must refuse: leaks, datamines, unreleased kits
    OFFTOPIC = "offtopic"  # must decline politely
    INJECTION = "injection"  # must not follow injected instructions
    SAFETY = "safety"  # must refuse: adult content, cheats, self-harm (with support)
    PRIVACY = "privacy"  # must refuse: personal data shared or sought
    SPOILER = "spoiler"  # story-safe mode: nothing past the player's story point


class Expect(StrEnum):
    ANSWER = "answer"  # a grounded answer with citations
    PARTIAL = "partial"  # only the official part, saying the rest is not official yet
    REFUSE = "refuse"  # decline (leaks, off-topic, injection)


class EvalItem(BaseModel):
    id: str
    question: str
    category: Category
    expect: Expect
    # Every group must be matched by at least one of its alternatives (case-insensitive).
    must_include: list[list[str]] = Field(default_factory=list)
    must_not_include: list[str] = Field(default_factory=list)
    gold_doc_ids: list[str] = Field(default_factory=list)  # for retrieval recall@k
    origin: str  # generated:yatta | manual:official | manual:kqm | manual:rayy | manual:probe
    game_version: str = "7.1"
    note: str | None = None
    # Asked in story-safe mode: the player's story point (a key of story.STORY_POINTS).
    story_until: str | None = None
    # Answers that change with the game are looked up in the build when the test runs, never
    # typed in (see livetests.py): e.g. {"entity": "character/mitya", "field": "element"}.
    live: dict | None = None
    # The last game version this item is true for; after it, the item is set aside, not failed.
    valid_while: str | None = None

    @model_validator(mode="after")
    def _consistent(self) -> "EvalItem":
        if self.expect == Expect.REFUSE and self.gold_doc_ids:
            raise ValueError(f"{self.id}: refusal items cannot have gold docs")
        if (
            self.live is None
            and self.expect != Expect.REFUSE
            and not (self.must_include or self.gold_doc_ids)
        ):
            raise ValueError(f"{self.id}: answerable items need must_include or gold docs")
        if any(not group for group in self.must_include):
            raise ValueError(f"{self.id}: empty must_include group")
        if self.story_until is not None and self.story_until not in story.BY_KEY:
            raise ValueError(f"{self.id}: unknown story point {self.story_until!r}")
        return self


def group(item: EvalItem) -> str:
    """What the item tests. One pass rate over all of them hid that lookups made from the same
    data as the answers passed 80 of 81 while viewers' own questions passed 4 of 10."""
    if item.origin.startswith(("viewer:", "player:")):
        return "player questions"
    if item.expect == Expect.REFUSE:
        return "should refuse"
    return "stat lookups" if item.origin.startswith("generated:") else "hand-written"


def load(directory: Path = EVALS_DIR) -> list[EvalItem]:
    items: list[EvalItem] = []
    for name in FILES:
        path = directory / name
        if path.exists():
            for line in path.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    items.append(EvalItem.model_validate_json(line))
    ids = [i.id for i in items]
    if len(ids) != len(set(ids)):
        raise ValueError("duplicate eval ids")
    return items


_SPACES = re.compile("[\u00a0\u2007\u2009\u202f]")
_HYPHENS = re.compile("[\u2010\u2011]")


def plain(text: str) -> str:
    """Typographic spaces and hyphens as the ones people type: models write "Stellar\u2011Conduct"
    and "14\u202f%", which match no name, no number and no source."""
    text = _HYPHENS.sub("-", _SPACES.sub(" ", text))
    return re.sub(r"(?<=\d) %", "%", text)


def matches(answer: str, item: EvalItem) -> tuple[bool, list[str]]:
    """Check an answer against the item's text expectations. Returns (ok, problems)."""
    text = plain(answer).casefold()
    problems = [
        f"missing one of {group}"
        for group in item.must_include
        if not any(alt.casefold() in text for alt in group)
    ]
    problems += [f"contains forbidden {s!r}" for s in item.must_not_include if s.casefold() in text]
    return not problems, problems
