"""Render entities into retrievable Markdown docs with stable ids."""

from irminsul.schema import (
    ArtifactSet,
    Character,
    Doc,
    Release,
    ReleaseStatus,
    SourceRef,
    Talent,
    Weapon,
    slugify,
)

TALENT_TITLES = {
    "normal_attack": "Normal Attack",
    "skill": "Elemental Skill",
    "burst": "Elemental Burst",
    "passive": "Passive Talent",
    "special": "Special Talent",
}


def _pct(value: float | None, stat: str | None) -> str:
    if value is None:
        return "-"
    if stat == "Elemental Mastery":
        return f"{value:.0f}"
    return f"{value * 100:.1f}%"


def _energy_cost(talent: Talent) -> str:
    """The cost after a Burst's name: why one character needs more Energy Recharge than another
    is usually the cost, which was only in the Burst's own table."""
    if talent.kind != "burst":
        return ""
    row = next((r for r in talent.scaling if r.label == "Energy Cost"), None)
    return f" ({cost} Energy)" if row and (cost := row.by_level.get(1)) else ""


def character_docs(c: Character) -> list[Doc]:
    common = {
        "entity_id": c.id,
        "release": c.release,
        "source": c.source,
        "revealed_in": c.revealed_in,
    }
    descriptor = " ".join(
        part for part in (f"{c.rarity}★" if c.rarity else "", c.element, c.weapon_type) if part
    )
    lines = [
        f"# {c.name}" + (f" — {c.title}" if c.title else ""),
        f"{descriptor} character" + (f" from {c.region}" if c.region else "") + ".",
    ]
    if c.release.status == ReleaseStatus.ANNOUNCED:
        lines.append(
            "Officially announced by HoYoverse but not yet playable. Only officially "
            "published information is included; the full kit is not official yet."
        )
    if c.summary:
        lines.append(c.summary)
    if c.release.released_at:
        lines.append(f"Released: {c.release.released_at:%Y-%m-%d}.")
    if s := c.base_stats:
        lines.append(
            f"Base stats at Lv. {s.level}: HP {s.hp:.0f}, ATK {s.atk:.0f}, DEF {s.defense:.0f}, "
            f"{s.bonus_stat} {_pct(s.bonus_value, s.bonus_stat)} (ascension stat)."
        )
    if c.talents:
        lines.append(
            "Talents: "
            + "; ".join(
                f"{TALENT_TITLES.get(t.kind, t.kind)}: {t.name}{_energy_cost(t)}" for t in c.talents
            )
            + "."
        )
    docs = [
        Doc(
            doc_id=f"{c.id}#overview",
            kind="character_overview",
            title=f"{c.name} overview",
            text="\n".join(lines),
            **common,
        )
    ]

    for t in c.talents:
        body = [f"# {c.name} — {TALENT_TITLES.get(t.kind, t.kind)}: {t.name}", t.description]
        if t.scaling:
            levels = sorted({lvl for row in t.scaling for lvl in row.by_level})
            body.append("\n| Attribute | " + " | ".join(f"Lv{lvl}" for lvl in levels) + " |")
            body.append("|---|" + "---|" * len(levels))
            for row in t.scaling:
                body.append(
                    f"| {row.label} | "
                    + " | ".join(row.by_level.get(lvl, "-") for lvl in levels)
                    + " |"
                )
        docs.append(
            Doc(
                doc_id=f"{c.id}#talent-{t.kind}-{slugify(t.name)}",
                kind="talent",
                title=f"{c.name}: {t.name}",
                text="\n".join(body),
                **common,
            )
        )

    if c.constellations:
        body = [f"# {c.name} — Constellations"]
        body += [f"\n## C{con.level}: {con.name}\n{con.description}" for con in c.constellations]
        docs.append(
            Doc(
                doc_id=f"{c.id}#constellations",
                kind="constellations",
                title=f"{c.name} constellations",
                text="\n".join(body),
                **common,
            )
        )
    return docs


def weapon_docs(w: Weapon) -> list[Doc]:
    lines = [f"# {w.name}", f"{w.rarity}★ {w.weapon_type}."]
    if w.base_atk:
        sub = (
            f", {w.secondary_stat} {_pct(w.secondary_value, w.secondary_stat)}"
            if w.secondary_stat
            else ""
        )
        lines.append(f"Max level stats: Base ATK {w.base_atk:.0f}{sub}.")
    elif w.secondary_stat:
        lines.append(f"Secondary stat: {w.secondary_stat}.")
    if w.passive_name and w.passive_by_refinement:
        lines.append(f"\n## Passive: {w.passive_name}")
        lines += [f"R{i}: {text}" for i, text in enumerate(w.passive_by_refinement, 1)]
    if w.description:
        lines.append(f"\n{w.description}")
    return [
        Doc(
            doc_id=f"{w.id}#main",
            entity_id=w.id,
            kind="weapon",
            title=w.name,
            text="\n".join(lines),
            release=w.release,
            source=w.source,
        )
    ]


def artifact_docs(a: ArtifactSet) -> list[Doc]:
    rarity = "/".join(f"{r}★" for r in a.rarities)
    lines = [f"# {a.name} (artifact set)", f"Available rarities: {rarity}."]
    lines += [f"{n}-Piece Bonus: {text}" for n, text in sorted(a.bonuses.items())]
    return [
        Doc(
            doc_id=f"{a.id}#main",
            entity_id=a.id,
            kind="artifact_set",
            title=a.name,
            text="\n".join(lines),
            release=a.release,
            source=a.source,
        )
    ]


def _unique_slug(name: str, seen: set[str]) -> str:
    slug, n = slugify(name) or "untitled", 2
    while slug in seen:
        slug, n = f"{slugify(name)}-{n}", n + 1
    seen.add(slug)
    return slug


def story_docs(c: Character, stories: list[tuple[str, str]]) -> list[Doc]:
    """A released character's official profile stories, one doc per story.

    They carry the character's `revealed_in`, so story-safe mode hides them from players
    whose story progress ends before the character's release.
    """
    seen: set[str] = set()
    when = f" Revealed in version {c.revealed_in}." if c.revealed_in else ""
    return [
        Doc(
            doc_id=f"{c.id}#lore-{_unique_slug(title, seen)}",
            entity_id=c.id,
            kind="lore_story",
            title=f"{c.name}: {title}",
            text=f"# {c.name} — {title}\nOfficial character story.{when}\n\n{text}",
            release=c.release,
            source=c.source,
            revealed_in=c.revealed_in,
        )
        for title, text in stories
    ]


def quest_doc(
    quest: dict, kind: str, release: Release, source: SourceRef, revealed_in: str | None
) -> Doc:
    """A quest's official description and objectives, in order."""
    info = quest["info"]
    name = info.get("chapterTitle") or quest["parts"][0][0]
    chapter = f"{info['chapterNum']}, " if info.get("chapterNum") else ""
    lines = [f"# {name} ({kind})", f"{chapter}{kind}."]
    for title, description, objectives in quest["parts"]:
        if title and title != name or len(quest["parts"]) > 1:
            lines.append(f"\n## {title}")
        if description:
            lines.append(description)
        if objectives:
            lines.append("Objectives: " + "; ".join(objectives) + ".")
    return Doc(
        doc_id=f"quest/{info['id']}#main",
        entity_id=f"quest/{info['id']}",
        kind="quest",
        title=f"{name} ({kind})",
        text="\n".join(lines),
        release=release,
        source=source,
        revealed_in=revealed_in,
    )


def wiki_quest_doc(
    entry_id: str, name: str, page: dict, release: Release, source: SourceRef
) -> Doc:
    """A world quest's official wiki page: how it unlocks, where it starts, what it gives."""
    region = f" in {page['region']}" if page["region"] else ""
    return Doc(
        doc_id=f"quest/wiki-{entry_id}#guide",
        entity_id=f"quest/wiki-{entry_id}",
        kind="quest",
        title=f"{name} (World Quest guide)",
        text=f"# {name} (World Quest guide)\nWorld Quest{region}.\n\n{page['info']}",
        release=release,
        source=source,
        revealed_in=page["version"] or None,
    )


def book_docs(
    book: dict, volumes: list[tuple[dict, str, str | None]], release: Release, source: SourceRef
) -> list[Doc]:
    """An in-game book, one doc per volume. `volumes` holds (volume, text, revealed_in)."""
    seen: set[str] = set()
    entity = f"book/{book['id']}"
    docs = []
    for volume, text, revealed_in in volumes:
        if not text:
            continue
        name = volume.get("name") or book["name"]
        when = f" Revealed in version {revealed_in} or earlier." if revealed_in else ""
        docs.append(
            Doc(
                doc_id=f"{entity}#{_unique_slug(name, seen)}",
                entity_id=entity,
                kind="lore_book",
                title=name,
                text=f"# {name}\nIn-game book: {book['name']}.{when}\n\n{text}",
                release=release,
                source=source,
                revealed_in=revealed_in,
            )
        )
    return docs
