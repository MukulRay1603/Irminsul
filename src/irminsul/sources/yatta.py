"""Official in-game data via the Yatta API (gi.yatta.moe).

Yatta serves datamined *live* client data. The default endpoints carry only the
current live version (reported by /static/version), so presence here means
"in the live game". Characters also carry an official release timestamp.
Parsing is kept in pure functions so it can be tested against saved fixtures.
"""

import logging
import re
from collections.abc import Iterable, Iterator
from datetime import UTC, datetime
from typing import Any

from irminsul.pipeline.planner import character_materials, weapon_materials
from irminsul.schema import (
    ArtifactSet,
    BaseStats,
    Character,
    Constellation,
    Release,
    ReleaseStatus,
    ScalingRow,
    SourceRef,
    Talent,
    Tier,
    Weapon,
    slugify,
)
from irminsul.sources.http import PoliteClient
from irminsul.text import clean, fill_params

log = logging.getLogger(__name__)

API = "https://gi.yatta.moe/api/v2"
SITE = "https://gi.yatta.moe/en"

ELEMENTS = {
    "Fire": "Pyro",
    "Water": "Hydro",
    "Wind": "Anemo",
    "Electric": "Electro",
    "Grass": "Dendro",
    "Ice": "Cryo",
    "Rock": "Geo",
}
WEAPON_TYPES = {
    "WEAPON_SWORD_ONE_HAND": "Sword",
    "WEAPON_CLAYMORE": "Claymore",
    "WEAPON_POLE": "Polearm",
    "WEAPON_BOW": "Bow",
    "WEAPON_CATALYST": "Catalyst",
}
STATS = {
    "FIGHT_PROP_HP_PERCENT": "HP%",
    "FIGHT_PROP_ATTACK_PERCENT": "ATK%",
    "FIGHT_PROP_DEFENSE_PERCENT": "DEF%",
    "FIGHT_PROP_CRITICAL": "CRIT Rate",
    "FIGHT_PROP_CRITICAL_HURT": "CRIT DMG",
    "FIGHT_PROP_CHARGE_EFFICIENCY": "Energy Recharge",
    "FIGHT_PROP_ELEMENT_MASTERY": "Elemental Mastery",
    "FIGHT_PROP_HEAL_ADD": "Healing Bonus",
    "FIGHT_PROP_PHYSICAL_ADD_HURT": "Physical DMG Bonus",
    "FIGHT_PROP_FIRE_ADD_HURT": "Pyro DMG Bonus",
    "FIGHT_PROP_WATER_ADD_HURT": "Hydro DMG Bonus",
    "FIGHT_PROP_WIND_ADD_HURT": "Anemo DMG Bonus",
    "FIGHT_PROP_ELEC_ADD_HURT": "Electro DMG Bonus",
    "FIGHT_PROP_GRASS_ADD_HURT": "Dendro DMG Bonus",
    "FIGHT_PROP_ICE_ADD_HURT": "Cryo DMG Bonus",
    "FIGHT_PROP_ROCK_ADD_HURT": "Geo DMG Bonus",
}
FLAT_STATS = {"FIGHT_PROP_ELEMENT_MASTERY"}  # everything else in STATS is a fraction
REGIONS = {
    "MONDSTADT": "Mondstadt",
    "LIYUE": "Liyue",
    "INAZUMA": "Inazuma",
    "SUMERU": "Sumeru",
    "FONTAINE": "Fontaine",
    "NATLAN": "Natlan",
    "SNEZHNAYA": "Snezhnaya",
    "NODKRAI": "Nod-Krai",
    "MAINACTOR": None,
    "RANGER": None,
    "OMNI_SCOURGE": None,
}
TALENT_LEVELS = (1, 6, 9, 10, 13)
ASSET_NAME = re.compile(r"[A-Za-z0-9_]{1,80}")


def stat_name(prop: str | None) -> str | None:
    if not prop:
        return None
    return STATS.get(prop, prop.removeprefix("FIGHT_PROP_").replace("_", " ").title())


def asset_name(name: Any) -> str | None:
    """An official image name such as "UI_AvatarIcon_Furina", or None if it isn't one.

    Records keep only these names, never images. The web app turns a name into an image
    URL on a fixed host, so anything that could change the path is rejected here.
    """
    if isinstance(name, str) and ASSET_NAME.fullmatch(name) and name != "UI_Icon_Item_Temp":
        return name
    return None


def _curve_value(curves: dict[str, Any], level: int, curve_type: str) -> float:
    return curves[str(level)]["curveInfos"][curve_type]


def compute_stats(upgrade: dict[str, Any], curves: dict[str, Any], level: int) -> dict[str, float]:
    """Stat values at `level`, max ascension: base * growth curve + ascension bonuses."""
    out: dict[str, float] = {}
    for prop in upgrade.get("prop") or []:
        out[prop["propType"]] = prop["initValue"] * _curve_value(curves, level, prop["type"])
    # addProps are cumulative totals per ascension phase, so only the highest phase reached
    # counts. A phase is reached once the level cap before it is below `level`.
    promotes = sorted(upgrade.get("promote") or [], key=lambda p: p.get("promoteLevel", 0))
    reached = [
        p
        for prev, p in zip(promotes, promotes[1:], strict=False)
        if prev.get("unlockMaxLevel", 0) < level
    ]
    if reached:
        for prop, value in (reached[-1].get("addProps") or {}).items():
            out[prop] = out.get(prop, 0.0) + value
    return out


def _talent_kind(t: dict[str, Any], seen_type0: int) -> str:
    if t["type"] == 1:
        return "burst"
    if t["type"] == 2:
        return "passive"
    return ("normal_attack", "skill")[seen_type0] if seen_type0 < 2 else "special"


def parse_talents(raw: dict[str, Any]) -> list[Talent]:
    talents: list[Talent] = []
    seen_type0 = 0
    for _, t in sorted(raw.items(), key=lambda kv: int(kv[0])):
        if not t.get("name"):
            continue
        kind = _talent_kind(t, seen_type0)
        if t["type"] == 0:
            seen_type0 += 1
        scaling: list[ScalingRow] = []
        promote = t.get("promote") or {}
        if promote:
            labels = promote.get("1", {}).get("description") or []
            for row in labels:
                if not row or "|" not in row:
                    continue
                label, template = row.split("|", 1)
                by_level = {
                    lvl: fill_params(template, promote[str(lvl)].get("params") or [])
                    for lvl in TALENT_LEVELS
                    if str(lvl) in promote
                }
                scaling.append(ScalingRow(label=clean(label), by_level=by_level))
        talents.append(
            Talent(
                kind=kind,
                name=clean(t["name"]),
                description=clean(t.get("description")),
                scaling=scaling,
                icon=asset_name(t.get("icon")),
            )
        )
    return talents


def parse_character(
    data: dict[str, Any], curves: dict[str, Any], fetched_at: datetime, game_version: str | None
) -> Character:
    stats = compute_stats(data.get("upgrade") or {}, curves, 90)
    special = data.get("specialProp")
    bonus = stats.get(special) if special else None
    base = BaseStats(
        level=90,
        hp=round(stats.get("FIGHT_PROP_BASE_HP", 0.0)),
        atk=round(stats.get("FIGHT_PROP_BASE_ATTACK", 0.0)),
        defense=round(stats.get("FIGHT_PROP_BASE_DEFENSE", 0.0)),
        bonus_stat=stat_name(special),
        bonus_value=round(bonus, 4) if bonus is not None else None,
    )
    released_at = datetime.fromtimestamp(data["release"], UTC) if data.get("release") else None
    name = data["name"]
    route = data.get("route") or name
    element = ELEMENTS.get(data.get("element") or "", data.get("element") or "None")
    # The Traveler has one entry per element and twin (e.g. "10000005-cryo"); the kits are
    # identical across twins, so each element gets its own id: character/traveler-cryo.
    if "-" in str(data["id"]):
        name = f"{name} ({element})"
    return Character(
        id=f"character/{slugify(name)}",
        game_id=str(data["id"]),
        name=name,
        rarity=int(data.get("rank") or 0),
        element=element,
        weapon_type=WEAPON_TYPES.get(data.get("weaponType") or "", data.get("weaponType") or ""),
        region=REGIONS.get(data.get("region") or "", (data.get("region") or "").title() or None),
        title=clean((data.get("fetter") or {}).get("title")) or None,
        base_stats=base,
        talents=parse_talents(data.get("talent") or {}),
        constellations=[
            Constellation(
                level=int(k) + 1,
                name=clean(c["name"]),
                description=clean(c.get("description")),
                icon=asset_name(c.get("icon")),
            )
            for k, c in sorted((data.get("constellation") or {}).items(), key=lambda kv: int(kv[0]))
        ],
        icon=asset_name(data.get("icon")),
        namecard=asset_name(((data.get("other") or {}).get("nameCard") or {}).get("icon")),
        release=Release(status=ReleaseStatus.RELEASED, released_at=released_at),
        source=SourceRef(
            source="yatta",
            url=f"{SITE}/archive/avatar/{route}",
            tier=Tier.OFFICIAL,
            fetched_at=fetched_at,
            game_version=game_version,
        ),
    )


def parse_weapon(
    data: dict[str, Any], curves: dict[str, Any], fetched_at: datetime, game_version: str | None
) -> Weapon:
    rarity = int(data.get("rank") or 0)
    max_level = 90 if rarity >= 3 else 70
    upgrade = data.get("upgrade") or {}
    stats = compute_stats(upgrade, curves, max_level)
    special = data.get("specialProp")
    secondary = stats.get(special) if special and special != "FIGHT_PROP_NONE" else None
    affixes = list((data.get("affix") or {}).values())
    passive = affixes[0] if affixes else {}
    refinements = [
        clean(passive["upgrade"][k]) for k in sorted((passive.get("upgrade") or {}), key=int)
    ]
    wtype = data.get("type") or ""
    return Weapon(
        id=f"weapon/{slugify(data['name'])}",
        game_id=str(data["id"]),
        name=data["name"],
        rarity=rarity,
        weapon_type=WEAPON_TYPES.get(wtype, wtype),
        base_atk=round(stats.get("FIGHT_PROP_BASE_ATTACK", 0.0)) or None,
        secondary_stat=stat_name(special) if secondary is not None else None,
        secondary_value=round(secondary, 4) if secondary is not None else None,
        passive_name=clean(passive.get("name")) or None,
        passive_by_refinement=refinements,
        description=clean(data.get("description")) or None,
        icon=asset_name(data.get("icon")),
        # Presence in Yatta's live data = in the live game. Weapons carry no release date,
        # so the gate cross-checks them against HoYoWiki before they can be served.
        release=Release(status=ReleaseStatus.RELEASED),
        source=SourceRef(
            source="yatta",
            url=f"{SITE}/archive/weapon/{data['id']}",
            tier=Tier.OFFICIAL,
            fetched_at=fetched_at,
            game_version=game_version,
        ),
    )


def parse_artifact_set(
    data: dict[str, Any], fetched_at: datetime, game_version: str | None
) -> ArtifactSet:
    effects = [clean(v) for _, v in sorted((data.get("affixList") or {}).items())]
    # 1-piece sets (e.g. Prayers) have one effect; regular sets list the 2pc then the 4pc bonus.
    counts = [1] if len(effects) == 1 else [2, 4]
    return ArtifactSet(
        id=f"artifact/{slugify(data['name'])}",
        game_id=str(data["id"]),
        name=data["name"],
        rarities=list(data.get("levelList") or []),
        bonuses=dict(zip(counts, effects, strict=False)),
        icon=asset_name(data.get("icon")),
        release=Release(status=ReleaseStatus.RELEASED),
        source=SourceRef(
            source="yatta",
            url=f"{SITE}/archive/reliquary/{data['id']}",
            tier=Tier.OFFICIAL,
            fetched_at=fetched_at,
            game_version=game_version,
        ),
    )


class YattaSource:
    def __init__(self, client: PoliteClient, lang: str = "en") -> None:
        self.client = client
        self.lang = lang
        # Item ids each parsed character / weapon uses, keyed by entity id, for the planner.
        self.character_materials: dict[str, dict[str, Any]] = {}
        self.weapon_materials: dict[str, dict[str, Any]] = {}

    def _get(self, path: str) -> Any:
        payload = self.client.get_json(f"{API}/{path}")
        if payload.get("response") != 200:
            raise ValueError(f"Yatta returned response={payload.get('response')} for {path}")
        return payload["data"]

    def game_version(self) -> str:
        return str(self._get("static/version").get("vh"))

    def characters(self, fetched_at: datetime, version: str) -> Iterator[Character]:
        curves = self._get("static/avatarCurve")
        seen: set[str] = set()
        for game_id in self._get(f"{self.lang}/avatar")["items"]:
            try:
                data = self._get(f"{self.lang}/avatar/{game_id}")
                character = parse_character(data, curves, fetched_at, version)
            except Exception:
                log.exception("failed to parse character %s", game_id)
                continue
            if character.id not in seen:  # Traveler twins share one entry per element
                seen.add(character.id)
                self.character_materials[character.id] = character_materials(data)
                yield character

    def weapons(self, fetched_at: datetime, version: str) -> Iterator[Weapon]:
        curves = self._get("static/weaponCurve")
        for game_id, item in self._get(f"{self.lang}/weapon")["items"].items():
            if item.get("isWeaponSkin"):
                continue
            try:
                data = self._get(f"{self.lang}/weapon/{game_id}")
                weapon = parse_weapon(data, curves, fetched_at, version)
            except Exception:
                log.exception("failed to parse weapon %s", game_id)
                continue
            self.weapon_materials[weapon.id] = weapon_materials(data)
            yield weapon

    def daily_schedule(self) -> dict[str, Any]:
        """Domain variants open on each weekday and their rewards (for the planner)."""
        return self._get(f"{self.lang}/dailyDungeon")

    def artifact_sets(self, fetched_at: datetime, version: str) -> Iterator[ArtifactSet]:
        for game_id, item in self._get(f"{self.lang}/reliquary")["items"].items():
            try:
                yield parse_artifact_set(item, fetched_at, version)
            except Exception:
                log.exception("failed to parse artifact set %s", game_id)

    # ---- lore (story-safe mode) --------------------------------------------------------
    def changelog(self) -> dict[str, Any]:
        """Which version added each item: the source of every doc's `revealed_in`."""
        return self._get("static/changelog")

    def character_stories(self, game_id: str) -> list[tuple[str, str]]:
        return parse_stories(self._get(f"{self.lang}/avatarFetter/{game_id}"))

    def quests(self, newest: Iterable[str] = ()) -> Iterator[dict[str, Any]]:
        """Every Archon, Story and World Quest with its objectives. One request per quest.

        `newest` is the quests the changelog says the live version added. A deep run once got
        a list without them, so each is asked for by id if the list leaves it out.
        """
        items = self._get(f"{self.lang}/quest")["items"]
        for quest_id, item in items.items():
            if item.get("type") not in QUEST_TYPES:
                continue
            if _NOT_A_QUEST.search(item.get("chapterTitle") or ""):
                continue
            try:
                quest = parse_quest(self._get(f"{self.lang}/quest/{quest_id}"))
            except Exception:
                log.exception("failed to fetch quest %s", quest_id)
                continue
            if quest:
                yield quest
        for quest_id in newest:
            if quest_id in items:
                continue
            try:
                quest = parse_quest(self._get(f"{self.lang}/quest/{quest_id}"))
            except Exception:  # the changelog also lists sub-quests with no page of their own
                continue
            title = (quest or {}).get("info", {}).get("chapterTitle") or ""
            if (
                quest
                and quest["info"].get("type") in QUEST_TYPES
                and not _NOT_A_QUEST.search(title)
            ):
                log.info("quest %s was missing from the list: read by id", quest_id)
                yield quest

    def books(self) -> Iterator[tuple[dict[str, Any], list[tuple[dict[str, Any], str]]]]:
        """Each in-game book with its volumes' full text. One request per volume."""
        for book_id in self._get(f"{self.lang}/book")["items"]:
            try:
                data = self._get(f"{self.lang}/book/{book_id}")
                volumes = [
                    (v, clean(self._get(f"{self.lang}/readable/Book{v['storyId']}")))
                    for v in data.get("volume") or []
                    if v.get("storyId")
                ]
            except Exception:
                log.exception("failed to fetch book %s", book_id)
                continue
            yield data, volumes


QUEST_TYPES = {"aq": "Archon Quest", "lq": "Story Quest", "wq": "World Quest"}
# Developer leftovers in the quest list
_NOT_A_QUEST = re.compile(r"^\(test\)|\$HIDDEN|\bbeta test", re.I)


def parse_quest(data: dict[str, Any]) -> dict[str, Any] | None:
    """One quest as parts of (title, description, objectives). Dialogue is left out: players
    ask what to do, and the script is the spoiler. None if there's nothing to show."""
    parts = []
    for _, story in sorted((data.get("storyList") or {}).items(), key=lambda kv: int(kv[0])):
        info = story.get("info") or {}
        steps = sorted((story.get("story") or {}).items(), key=lambda kv: int(kv[0]))
        objectives: list[str] = []
        for _, step in steps:
            text = clean(step.get("title"))
            if text and not step.get("isHidden") and text not in objectives[-1:]:
                objectives.append(text)
        if objectives or clean(info.get("description")):
            parts.append((clean(info.get("title")), clean(info.get("description")), objectives))
    return {"info": data.get("info") or {}, "parts": parts} if parts else None


def parse_stories(data: dict[str, Any]) -> list[tuple[str, str]]:
    """Official profile stories: "Character Details", "Character Story 1".."5", and so on.

    Some entries carry a second version of the text (`title2`/`text2`), kept as its own story.
    """
    out: list[tuple[str, str]] = []
    for _, s in sorted((data.get("story") or {}).items(), key=lambda kv: int(kv[0])):
        title = clean(s.get("title"))
        for t, text in ((title, s.get("text")), (clean(s.get("title2")) or title, s.get("text2"))):
            if t and (body := clean(text)) and (t, body) not in out:
                out.append((t, body))
    return out
