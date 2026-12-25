"""Typed records shared by the corpus pipeline and the answer engine.

Entities hold exact game facts (stats, talents, passives). Docs are the retrievable
text units rendered from entities and guides; every Doc keeps the provenance needed
to cite it and to filter it by release status and game version.
"""

import hashlib
from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, Field

SCHEMA_VERSION = 1


class Tier(StrEnum):
    """How much a source is trusted. Ordered from most to least trusted."""

    OFFICIAL = "official"  # in-game text, HoYoverse / HoYoLAB / HoYoWiki
    RAYY_VERIFIED = "rayy_verified"  # team fact-checked research notes
    KQM = "kqm"  # KQM theorycrafting library and guides
    COMMUNITY = "community"  # usage stats and other community signals


class ReleaseStatus(StrEnum):
    RELEASED = "released"  # playable in the live game
    ANNOUNCED = "announced"  # officially revealed, not yet playable
    UNKNOWN = "unknown"  # cannot be proven official or released; never served


class SourceRef(BaseModel):
    source: str  # e.g. "yatta", "hoyowiki", "kqm"
    url: str
    tier: Tier
    fetched_at: datetime
    game_version: str | None = None  # data version reported by the source
    refs: list[str] = Field(default_factory=list)  # underlying URLs cited by the source


class Release(BaseModel):
    status: ReleaseStatus
    released_at: datetime | None = None


class ScalingRow(BaseModel):
    label: str
    by_level: dict[int, str]  # talent level -> formatted value


class Talent(BaseModel):
    kind: str  # normal_attack | skill | burst | passive
    name: str
    description: str
    scaling: list[ScalingRow] = Field(default_factory=list)
    icon: str | None = None  # official asset name, e.g. "Skill_S_Furina_01" (never the image)

    @property
    def energy_note(self) -> str:
        """ " (80 Energy)" for a Burst: why one character needs more Energy Recharge than
        another is usually the cost, which is otherwise only in the Burst's own table."""
        if self.kind != "burst":
            return ""
        row = next((r for r in self.scaling if r.label == "Energy Cost"), None)
        return f" ({cost} Energy)" if row and (cost := row.by_level.get(1)) else ""


class Constellation(BaseModel):
    level: int  # 1..6
    name: str
    description: str
    icon: str | None = None


class BaseStats(BaseModel):
    level: int
    hp: float
    atk: float
    defense: float
    bonus_stat: str | None = None
    bonus_value: float | None = None  # fraction for percent stats (0.32 = 32%)


class Character(BaseModel):
    id: str  # stable slug, e.g. "character/raiden-shogun"
    game_id: str
    name: str
    rarity: int
    element: str
    weapon_type: str
    region: str | None = None
    title: str | None = None
    summary: str | None = None  # official one-line description
    base_stats: BaseStats | None = None
    talents: list[Talent] = Field(default_factory=list)
    constellations: list[Constellation] = Field(default_factory=list)
    icon: str | None = None  # e.g. "UI_AvatarIcon_Furina"; the web app derives its art from it
    namecard: str | None = None  # e.g. "UI_NameCardIcon_Furina"
    release: Release
    source: SourceRef
    revealed_in: str | None = None  # game version that made them public (story-safe mode)


class Weapon(BaseModel):
    id: str
    game_id: str
    name: str
    rarity: int
    weapon_type: str
    base_atk: float | None = None  # at max level
    secondary_stat: str | None = None
    secondary_value: float | None = None
    passive_name: str | None = None
    passive_by_refinement: list[str] = Field(default_factory=list)  # R1..R5
    description: str | None = None
    icon: str | None = None  # e.g. "UI_EquipIcon_Sword_Narukami"
    release: Release
    source: SourceRef


class ArtifactSet(BaseModel):
    id: str
    game_id: str
    name: str
    rarities: list[int]
    bonuses: dict[int, str]  # piece count -> effect text
    icon: str | None = None  # e.g. "UI_RelicIcon_15003_4"
    release: Release
    source: SourceRef


class Video(BaseModel):
    """An official video linked from an entity's page, for embedding in the UI."""

    entity_id: str
    group: str  # e.g. "Character Details", "Story Teasers & Trailers"
    title: str
    url: str
    youtube_id: str | None = None
    thumbnail: str | None = None
    source: SourceRef


class Doc(BaseModel):
    """A retrievable text unit. Chunking happens later, at index build time."""

    doc_id: str  # stable: "<entity id>#<section>"
    entity_id: str | None
    kind: str  # character_overview | talent | constellations | weapon | lore_story | ...
    title: str
    text: str
    release: Release
    source: SourceRef
    # Game version that first made this text public; story-safe mode hides it from players
    # whose story progress ends earlier. None: not story content, never hidden.
    revealed_in: str | None = None

    @property
    def content_hash(self) -> str:
        return hashlib.sha256(self.text.encode("utf-8")).hexdigest()[:16]


def slugify(name: str) -> str:
    out = []
    for ch in name.lower():
        if ch.isalnum():
            out.append(ch)
        elif out and out[-1] != "-":
            out.append("-")
    return "".join(out).strip("-")
