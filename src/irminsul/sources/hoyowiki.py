"""Official HoYoWiki (wiki.hoyolab.com), HoYoverse's own wiki, via its public JSON API.

Used for three things:
- the official name lists that confirm undated Yatta weapons and artifact sets,
- officially announced characters that are not playable yet (status ANNOUNCED),
- official video collections (trailers, demos) for UI embeds,
- playable characters and weapons the game-data mirrors haven't caught up with,
- world quest pages: how a quest unlocks, where it starts and what it gives.

Announced characters only ever get an overview: kit modules (talents, constellations,
ascension) are not turned into docs, and pages flagged `beta` are skipped entirely.
Parsing is kept in pure functions so it can be tested against saved fixtures.
"""

import html
import json
import logging
import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from irminsul.schema import (
    BaseStats,
    Character,
    Constellation,
    Release,
    ReleaseStatus,
    ScalingRow,
    SourceRef,
    Talent,
    Tier,
    Video,
    Weapon,
    slugify,
)
from irminsul.sources.http import PoliteClient

log = logging.getLogger(__name__)

API = "https://sg-wiki-api-static.hoyolab.com/hoyowiki/genshin/wapi"
PAGE_URL = "https://wiki.hoyolab.com/pc/genshin/entry/{}"
HEADERS = {"x-rpc-language": "en-us", "Referer": "https://wiki.hoyolab.com/"}

# Menu ids of the entry lists (checked Oct 26 2026: 132 characters, 252 weapons, 63 sets).
MENU_CHARACTERS = "2"
MENU_WEAPONS = "4"
MENU_ARTIFACTS = "5"
MENU_QUESTS = "31"  # lists 165 world quests; Yatta has the full quest list

KIT_MODULES = {"Talents", "Constellation", "Ascend"}
# Rows of a weapon page's Attributes that aren't its passive
WEAPON_FIELDS = {"Name", "Region", "Source", "Type", "Secondary Attributes", "Version Released"}
# Hub pages that are not a playable character of their own.
NOT_CHARACTERS = {"traveler"}
_HTML_TAG = re.compile(r"<[^>]+>")
_YOUTUBE_ID = re.compile(r"(?:v=|youtu\.be/|/embed/|/shorts/)([\w-]{11})")
_REFINEMENT = re.compile(r"[\d.]+%?(?:/[\d.]+%?){4}")  # "24%/30%/36%/42%/48%", R1 to R5
_LINKED_NAME = re.compile(r"<custom-entry[^>]*\bname=\"([^\"]*)\"[^>]*>(?:</custom-entry>)?")


@dataclass
class OfficialEntry:
    entry_id: str
    name: str
    filters: dict[str, list[str]] = field(default_factory=dict)

    def first(self, key: str) -> str | None:
        values = self.filters.get(key) or []
        return values[0] if values else None


def parse_entry(raw: dict[str, Any]) -> OfficialEntry:
    filters = {
        key: list((value or {}).get("values") or [])
        for key, value in (raw.get("filter_values") or {}).items()
    }
    return OfficialEntry(entry_id=str(raw["entry_page_id"]), name=raw["name"], filters=filters)


def _component_payload(component: dict[str, Any]) -> Any:
    data = component.get("data") or ""
    try:
        return json.loads(data) if data else None
    except json.JSONDecodeError:
        return data


def _has_content(payload: Any) -> bool:
    if isinstance(payload, dict):
        return any(_has_content(v) for v in payload.values())
    if isinstance(payload, list):
        return any(_has_content(v) for v in payload)
    if isinstance(payload, str):
        return bool(payload.strip())
    return payload is not None


def page_has_kit(page: dict[str, Any]) -> bool:
    """True if any kit module (talents, constellations, ascension) has real content."""
    for module in page.get("modules") or []:
        if module.get("name") in KIT_MODULES:
            for component in module.get("components") or []:
                if component.get("component_id") == "map":
                    continue  # ascension map pins are not kit content
                if _has_content(_component_payload(component)):
                    return True
    return False


def youtube_id(url: str) -> str | None:
    m = _YOUTUBE_ID.search(url or "")
    return m.group(1) if m else None


def parse_videos(page: dict[str, Any], entity_id: str, fetched_at: datetime) -> list[Video]:
    videos: list[Video] = []
    source = SourceRef(
        source="hoyowiki",
        url=PAGE_URL.format(page.get("id")),
        tier=Tier.OFFICIAL,
        fetched_at=fetched_at,
    )
    for module in page.get("modules") or []:
        for component in module.get("components") or []:
            if component.get("component_id") != "video_collection":
                continue
            payload = _component_payload(component) or {}
            for group in payload.get("list") or []:
                for v in group.get("videos") or []:
                    if not v.get("url"):
                        continue
                    videos.append(
                        Video(
                            entity_id=entity_id,
                            group=group.get("name") or "",
                            title=v.get("title") or "",
                            url=v["url"],
                            youtube_id=youtube_id(v["url"]),
                            thumbnail=v.get("img") or None,
                            source=source,
                        )
                    )
    return videos


def announced_character(
    entry: OfficialEntry, page: dict[str, Any], fetched_at: datetime
) -> Character | None:
    """An officially revealed, not-yet-playable character. Beta pages return None."""
    if page.get("beta"):
        return None
    rarity = entry.first("character_rarity") or ""
    return Character(
        id=f"character/{slugify(entry.name)}",
        game_id=f"hoyowiki:{entry.entry_id}",
        name=entry.name,
        rarity=int(m.group()) if (m := re.search(r"\d", rarity)) else 0,
        element=entry.first("character_vision") or "",
        weapon_type=entry.first("character_weapon") or "",
        region=entry.first("character_region"),
        summary=_HTML_TAG.sub("", page.get("desc") or "").strip() or None,
        release=Release(status=ReleaseStatus.ANNOUNCED),
        source=SourceRef(
            source="hoyowiki",
            url=PAGE_URL.format(entry.entry_id),
            tier=Tier.OFFICIAL,
            fetched_at=fetched_at,
        ),
    )


def _module(page: dict[str, Any], name: str, component: str) -> list[dict[str, Any]]:
    for module in page.get("modules") or []:
        if module.get("name") == name:
            for c in module.get("components") or []:
                if c.get("component_id") == component:
                    payload = _component_payload(c)
                    return (payload or {}).get("list") or [] if isinstance(payload, dict) else []
    return []


def _clean(text: str) -> str:
    text = re.sub(r"<br\s*/?>", "\n", text or "", flags=re.I)
    return _HTML_TAG.sub("", text).strip()


def _attribute(page: dict[str, Any], key: str) -> str | None:
    for row in _module(page, "Attributes", "baseInfo"):
        if row.get("key") == key and row.get("value"):
            return _clean(row["value"][0]) or None
    return None


def _talents(page: dict[str, Any]) -> list[Talent]:
    """HoYoWiki lists Normal Attack, Skill, Burst, then passives, in that order."""
    kinds = ["normal_attack", "skill", "burst"]
    talents = []
    for i, raw in enumerate(_module(page, "Talents", "talent")):
        rows = []
        for attr in raw.get("attributes") or []:
            if attr.get("key") == "Level":
                continue
            values = attr.get("values") or []
            rows.append(ScalingRow(label=attr["key"], by_level=dict(enumerate(values, 1))))
        talents.append(
            Talent(
                kind=kinds[i] if i < len(kinds) else "passive",
                name=raw.get("title") or "",
                description=_clean(raw.get("desc")),
                scaling=rows,
            )
        )
    return talents


def _constellations(page: dict[str, Any]) -> list[Constellation]:
    return [
        Constellation(level=i, name=c.get("name") or "", description=_clean(c.get("desc")))
        for i, c in enumerate(_module(page, "Constellation", "summaryList"), 1)
    ]


def base_stats(page: dict[str, Any]) -> BaseStats | None:
    """Level-90 base stats from an official character page, or None if it has none."""
    try:
        return _base_stats(page)
    except (TypeError, ValueError, AttributeError):
        return None


def _base_stats(page: dict[str, Any]) -> BaseStats | None:
    rows = _module(page, "Ascend", "ascension")
    top = next((r for r in rows if r.get("key") == "Lv.90"), None)
    if top is None:
        return None
    stats = {}
    for row in top.get("combatList") or []:
        values = row.get("values") or []
        if row.get("key") and values:
            stats[row["key"]] = values[0]
    try:
        hp, atk, defense = (float(stats.pop(k)) for k in ("Base HP", "Base ATK", "Base DEF"))
    except (KeyError, ValueError):
        return None
    bonus_stat, bonus_value = None, None
    for key, value in stats.items():
        bonus_stat = key.removesuffix(" Bonus").strip()
        bonus_value = _ascension_bonus(rows, key, value)
    return BaseStats(
        level=90, hp=hp, atk=atk, defense=defense, bonus_stat=bonus_stat, bonus_value=bonus_value
    )


def _number(value: str) -> float:
    number = float(value.rstrip("%"))
    return number / 100 if value.endswith("%") else number


def _ascension_bonus(rows: list[dict[str, Any]], key: str, at_90: str) -> float:
    """What ascending gives, read from the whole official table instead of one cell.

    Some pages count what everyone starts with: Lyney's CRIT Rate reads 5.0% at Lv. 1 and
    24.2% at 90, for a bonus of 19.2%. And single cells have typos. Nothing changes between the
    last ascension (Lv. 80) and Lv. 90, yet Zibai's page says 38.4% then 39.4%, Neuvillette's
    33.4% then 38.4%. The bonus comes in four equal steps, so the one that fits them is right.
    """
    after = {}
    for row in rows:
        for stat in row.get("combatList") or []:
            values = stat.get("values") or []
            if stat.get("key") == key and len(values) > 1 and values[1] not in ("", "-"):
                after[row.get("key")] = _number(values[1])
    start, end = after.get("Lv.1", 0.0), _number(at_90)
    last = after.get("Lv.80", end)
    if last != end and "Lv.40" in after:  # Lv. 40 is after the first step
        steps = start + 4 * (after["Lv.40"] - start)
        end = min(end, last, key=lambda value: abs(value - steps))
    return round(end - start, 4)


def released_character(
    entry: OfficialEntry, page: dict[str, Any], fetched_at: datetime, released_at: datetime
) -> Character | None:
    """A playable character built from their official page, for when the game-data mirrors
    haven't caught up. Only for characters an official wish notice proves are live."""
    base = announced_character(entry, page, fetched_at)
    talents, constellations = _talents(page), _constellations(page)
    if base is None or not talents or len(constellations) != 6:
        return None
    return base.model_copy(
        update={
            "title": _attribute(page, "Title"),
            "base_stats": _base_stats(page),
            "talents": talents,
            "constellations": constellations,
            "release": Release(status=ReleaseStatus.RELEASED, released_at=released_at),
        }
    )


def _refinements(text: str) -> list[str]:
    """One passive text with "a/b/c/d/e" values -> its R1 to R5 texts."""
    if not _REFINEMENT.search(text):
        return []
    return [_REFINEMENT.sub(lambda m, i=i: m.group().split("/")[i], text) for i in range(5)]


def released_weapon(
    entry: OfficialEntry, page: dict[str, Any], fetched_at: datetime, released_at: datetime
) -> Weapon | None:
    """A weapon built from its official page, for when the mirrors haven't caught up. Only for
    weapons an official wish notice proves are live. The page has no stat table, so base ATK
    stays unknown until the mirrors have it; the passive is exact."""
    if page.get("beta"):
        return None
    passive, texts = None, []
    for row in _module(page, "Attributes", "baseInfo"):
        if row.get("key") not in WEAPON_FIELDS and row.get("value"):
            passive, texts = row, _refinements(_clean(row["value"][0]))
            if texts:
                break
    if not texts:
        return None
    rarity = entry.first("weapon_rarity") or ""
    return Weapon(
        id=f"weapon/{slugify(entry.name)}",
        game_id=f"hoyowiki:{entry.entry_id}",
        name=entry.name,
        rarity=int(m.group()) if (m := re.search(r"\d", rarity)) else 0,
        weapon_type=entry.first("weapon_type") or "",
        secondary_stat=_attribute(page, "Secondary Attributes"),
        passive_name=passive["key"],
        passive_by_refinement=texts,
        description=_HTML_TAG.sub("", page.get("desc") or "").strip() or None,
        release=Release(status=ReleaseStatus.RELEASED, released_at=released_at),
        source=SourceRef(
            source="hoyowiki",
            url=PAGE_URL.format(entry.entry_id),
            tier=Tier.OFFICIAL,
            fetched_at=fetched_at,
        ),
    )


def quest_page(page: dict[str, Any]) -> dict[str, str] | None:
    """A world quest's official page: region, version and its quest information as text."""
    if page.get("beta"):
        return None
    for module in page.get("modules") or []:
        if module.get("name") != "Quest Information":
            continue
        for component in module.get("components") or []:
            payload = _component_payload(component)
            body = payload.get("data") if isinstance(payload, dict) else None
            if not body:
                continue
            body = _LINKED_NAME.sub(r"\1", body)
            body = re.sub(r"</(?:p|li|tr|h\d)>", "\n", body)
            lines = (" ".join(line.split()) for line in _HTML_TAG.sub(" ", body).splitlines())
            return {
                "region": _attribute(page, "Region") or "",
                "version": _attribute(page, "Version Released") or "",
                "info": html.unescape("\n".join(line for line in lines if line)),
            }
    return None


class HoYoWikiSource:
    def __init__(self, client: PoliteClient) -> None:
        self.client = client

    def entries(self, menu_id: str, page_size: int = 50) -> list[OfficialEntry]:
        out: list[OfficialEntry] = []
        page_num = 1
        while True:
            body = {
                "filters": [],
                "menu_id": menu_id,
                "page_num": page_num,
                "page_size": page_size,
                "use_es": True,
            }
            data = self._unwrap(self.client.post_json(f"{API}/get_entry_page_list", body))
            batch = data.get("list") or []
            out += [parse_entry(raw) for raw in batch]
            if not batch or len(out) >= int(data.get("total") or 0):
                return out
            page_num += 1

    def page(self, entry_id: str) -> dict[str, Any]:
        data = self._unwrap(
            self.client.get_json(f"{API}/entry_page", params={"entry_page_id": entry_id})
        )
        return data["page"]

    @staticmethod
    def _unwrap(payload: dict[str, Any]) -> dict[str, Any]:
        if payload.get("retcode") != 0:
            raise ValueError(f"HoYoWiki retcode={payload.get('retcode')}: {payload.get('message')}")
        return payload["data"]
