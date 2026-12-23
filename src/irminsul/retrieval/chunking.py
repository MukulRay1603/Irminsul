"""Split docs into retrievable chunks that keep their provenance.

Most docs are already section-sized. Longer ones are split on paragraph boundaries into
windows of about `max_words`, and every chunk repeats the doc title so it stays
self-explanatory when retrieved on its own.

Pages of checked facts and builds are lists of separate statements. Those are searched one
line at a time and read whole: ten facts in one passage blur into a passage about nothing,
so "I lost the 50/50" found a character's 50% chance instead of the wish rules.
"""

import re
from collections.abc import Iterable

from pydantic import BaseModel

from irminsul.schema import Doc


class Chunk(BaseModel):
    chunk_id: str  # "<doc_id>::<n>"
    doc_id: str
    entity_id: str | None
    title: str
    text: str
    tier: str
    release_status: str
    source_url: str
    game_version: str | None = None
    revealed_in: str | None = None  # story-safe mode, see irminsul.story
    passage: str | None = None  # the passage this line is from: what a search returns


LISTS = {"team_facts", "team_builds"}  # doc kinds whose lines each stand alone
_NOTE = re.compile(r"\s*\((?:checked|read from)\b[^)]*\)\s*$")  # "(checked ...; applies to ...)"


def _windows(paragraphs: list[str], max_words: int, overlap: int) -> list[str]:
    out: list[str] = []
    current: list[str] = []
    for para in paragraphs:
        words = para.split()
        if current and len(current) + len(words) > max_words:
            out.append(" ".join(current))
            current = current[-overlap:] if overlap else []
        while len(words) > max_words:  # a single huge paragraph
            out.append(" ".join(current + words[: max_words - len(current)]))
            words = words[max_words - len(current) :]
            current = []
        current += words
    if current:
        out.append(" ".join(current))
    return out


def chunk_doc(doc: Doc, max_words: int = 300, overlap: int = 40) -> list[Chunk]:
    lines = doc.text.splitlines()
    header = lines[0] if lines and lines[0].startswith("# ") else f"# {doc.title}"
    body = "\n".join(lines[1:] if lines and lines[0] == header else lines)
    # Paragraphs keep their line breaks so tables and lists survive inside a window.
    paragraphs = [p.strip() for p in body.split("\n\n") if p.strip()]
    pieces = []
    for para in paragraphs:
        if len(para.split()) <= max_words:
            pieces.append(para)
        else:
            pieces += [line for line in para.splitlines() if line.strip()]
    texts = _windows(pieces, max_words, overlap) or [""]
    chunks = [
        Chunk(
            chunk_id=f"{doc.doc_id}::{n}",
            doc_id=doc.doc_id,
            entity_id=doc.entity_id,
            title=doc.title,
            text=f"{header}\n{text}".strip(),
            tier=doc.source.tier,
            release_status=doc.release.status,
            source_url=doc.source.url,
            game_version=doc.source.game_version,
            revealed_in=doc.revealed_in,
        )
        for n, text in enumerate(texts)
    ]
    return [line for c in chunks for line in _lines(c)] if doc.kind in LISTS else chunks


def _lines(chunk: Chunk) -> list[Chunk]:
    """One chunk per "- ..." line, titled with the topic alone, each knowing its passage."""
    header, _, body = chunk.text.partition("\n")
    topic = header.partition(":")[0]
    facts = [f.strip() for f in re.split(r"(?:^|\s)- (?=[A-Z0-9\"“'(])", body)[1:]]
    if len(facts) < 2:
        return [chunk]
    return [
        chunk.model_copy(
            update={
                "chunk_id": f"{chunk.chunk_id}.{n}",
                "text": f"{topic}\n{_NOTE.sub('', fact)}",
                "passage": chunk.text,
            }
        )
        for n, fact in enumerate(facts)
    ]


def chunk_docs(docs: Iterable[Doc], max_words: int = 300, overlap: int = 40) -> list[Chunk]:
    return [c for d in docs for c in chunk_doc(d, max_words, overlap)]
