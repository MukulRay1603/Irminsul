"""Check each sentence of an AI answer against the sources it cites.

Citations make answers look trustworthy even when they are wrong, so every sentence that cites
[n] is checked against the text of source n (the same text the model was given):
- every number in the sentence must appear in a cited source (20%, 1,000 and 5.0s count as
  20, 1000 and 5), and
- enough of its content words must appear there too (MIN_OVERLAP, tuned on examples in
  tests/test_grounding.py: paraphrases of a source score 0.67 and up, claims the source
  doesn't make score 0.33 or less).
Factual-looking sentences with no citation are checked against all of the answer's sources
and flagged when none of them backs the sentence.

Two more checks use the game's own records: a character, weapon or set the sentence names must
appear in the source it cites, and "Citlali (Hydro)" must match Citlali's real element.

`enforce` then acts on the report: a sentence that fails is removed, so a wrong line never
stays on the page with a warning next to it. It is still a screen, not proof: a number that
appears anywhere in the cited source passes (a 2-piece bonus quoted with the 4-piece number
would not be caught), and wording alone can't tell a good paraphrase from a subtle error.

Deterministic, no model calls: a typical answer takes well under a millisecond.
"""

import re
from collections.abc import Callable
from dataclasses import asdict, dataclass, field

MIN_OVERLAP = 0.5
MIN_FACT_WORDS = 4  # an uncited sentence needs a number or this many content words to count
MIN_CHECKED_WORDS = 3  # "Rarity: 5-star" is too short for word overlap to mean anything
# Below this a sentence is removed. Claims a source doesn't make score 0.33 or less;
# between here and MIN_OVERLAP it stays, marked in the page, if its names and numbers hold.
REMOVE_BELOW = 0.4
# The model's own reasoning, with no source: "Therefore a C6 in 100 pulls is plausible"
CONCLUSION = re.compile(r"\W*(?:therefore|thus|hence|so|conclusion|overall|in short)\b", re.I)
HARD_FAILURES = {"number", "name", "element"}
ELEMENTS = "anemo|geo|electro|dendro|hydro|pyro|cryo"
PARTIAL_NOTE = "I could only verify part of an answer to this. Here's what the sources state:"

CITE = re.compile(r"\[(\d+(?:\s*,\s*\d+)*)\]")
NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?")
WORD = re.compile(r"[a-z][a-z']+")
# A sentence ends at . ! or ? (plus any closing bold and citations) before a capital letter,
# a quote or bold. Decimals ("5.0s") and abbreviations ("Lv. 90", "e.g. Ayaka") do not end one.
END = re.compile(
    r"[.!?]+(?:\*{1,2})?(?:\s*\[\d+(?:\s*,\s*\d+)*\])*(?:\*{1,2})?(?=\s+[\"*A-Z]|\s*$)"
)
ABBREVIATIONS = {"lv", "e.g", "i.e", "vs", "approx", "etc", "no", "st", "mr", "ms", "dr"}
LIST_MARK = re.compile(r"^\s*(?:[-·*]|\d+[.)]|>)\s+")
SYNONYMS = {
    "cooldown": "cd",
    "damage": "dmg",
    "attack": "atk",
    "attacks": "atk",
    "defense": "def",
    "er": "energy recharge",
    "em": "elemental mastery",
    "lasts": "duration",
    "last": "duration",
    "lasting": "duration",
    "seconds": "",  # a unit: the number check already covers "5 seconds" vs "5.0s"
    "second": "",
    "sec": "",
    "percent": "",
    "star": "",
}
HEDGES = ("don't have", "do not have", "not sure", "no verified", "isn't in", "is not in")
_STOPWORDS = """
a about above after again against all also am an and any are as at be because been
before being below between both but by can cannot could did do does doing down during
each few for from further had has have having he her here hers him his how if in into is
it its itself just let me more most my no nor not of off on once only or other our out
over own same she should so some such than that the their them then there these they
this those through to too under until up very was we were what when where which while
who whom why will with would you your yours get gets got make makes use uses used using
one ones also still well much many may might must shall per via
"""
STOPWORDS = frozenset(_STOPWORDS.split())


@dataclass
class Sentence:
    i: int
    text: str  # plain text: no Markdown, no citation markers (the UI finds it in the page)
    cites: list[int] = field(default_factory=list)
    status: str = "skip"  # supported | unsupported | uncited | skip (not a factual claim)
    reason: str | None = None  # number | words | no_citation
    overlap: float | None = None
    missing_numbers: list[str] = field(default_factory=list)
    absence: bool = False  # only says what the sources leave out
    raw: str = ""  # as written in the answer, for removing it


def _plain(text: str) -> str:
    text = CITE.sub(" ", text)
    text = re.sub(r"[*`_]+", "", text)
    return " ".join(text.split()).strip()


def _numbers(text: str) -> set[str]:
    out = set()
    for raw in NUMBER.findall(text):
        n = raw.replace(",", "").rstrip(".")
        if "." in n:
            n = n.rstrip("0").rstrip(".")
        out.add(n)
    return out


def _stems(text: str) -> set[str]:
    """Content words, cut to five letters so "elemental" and "element" match.

    Game shorthand and its spelled-out form count as the same word (CD and cooldown).
    """
    words = WORD.findall(text.casefold().replace("’", "'"))
    out = set()
    for w in words:
        w = SYNONYMS.get(w, w)
        if w and w not in STOPWORDS:
            out.update(x[:5] for x in w.split())
    return out


def split(answer: str) -> list[tuple[str, list[int]]]:
    """Split a Markdown answer into (raw sentence, cited source numbers).

    Headings and table header/separator rows are left out; a table row counts as one sentence.
    """
    units: list[str] = []
    header_row = True
    for line in answer.splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            header_row = True
            continue
        if s.startswith("|") and s.endswith("|"):
            cells = [c.strip() for c in s[1:-1].split("|")]
            if all(re.fullmatch(r":?-{2,}:?", c) for c in cells):
                continue
            if not header_row:
                units.append(" ".join(cells))
            header_row = False
            continue
        header_row = True
        s = LIST_MARK.sub("", s)
        start = 0
        for m in END.finditer(s):
            word = re.findall(r"[\w.]+$", s[start : m.start()])
            if word and word[0].casefold().rstrip(".") in ABBREVIATIONS:
                continue
            units.append(s[start : m.end()])
            start = m.end()
        if s[start:].strip():
            units.append(s[start:])
    out = []
    for u in units:
        cites = sorted({int(n) for g in CITE.findall(u) for n in re.split(r"\s*,\s*", g)})
        out.append((u.strip(), cites))
    return out


LABEL = re.compile(r"\b[cr]([0-6])\b", re.I)  # C6, R5
# Where a page lists what each one does: "C2: Steelbreaker ...", "## C2", "R5: Increases ..."
LISTED = re.compile(r"\b([CR][1-6])(?=\s*:)|#\s*([CR][1-6])\b")
# What the sources leave out can't be found in them
_SAYS = (
    r"(?:say|tell|state|give|list|name|show|mention|cover|include|contain|explain|describe|"
    r"compare|rank|rate|confirm|verify|check|settle|recommend|support|have)"
)
_NOT = r"(?:(?:do|does|did)(?: not|n't)|can(?: not|not|'t))"
_SOURCES = r"\b(?:sources?|guides?|excerpts?|notices?)\b"
ABSENCE = re.compile(
    rf"\bno (?:\w+ )?sources?\b|\bnone of (?:the|these|my) (?:\w+ )?sources?\b"
    rf"|{_SOURCES}(?: \w+)? {_NOT} (?:\w+ )?{_SAYS}\b"
    rf"|{_SOURCES} (?:\w+ )?{_SAYS}s? (?:no|none|nothing)\b"
    rf"|{_SOURCES}[^,;:]{{0,60}}\b(?:not|isn't|aren't) (?:listed|mentioned|covered|stated)\b",
    re.I,
)
# Before a "C6": the sentence is about what it does, not about who has it
_CLAIMS_IT = re.compile(r"\b(?:at|from|after|before|until|by|her|his|their|its|the|only)\s*$", re.I)
# In the same sentence, after that: "so they can't say which", "so the choice can't be settled"
_FOLLOWS = re.compile(
    rf"^(?:\W*\w+)? ?(?:they|i|it) {_NOT}"
    r" (?:say|tell|confirm|verify|compare|rank|rate|check|settle)\b"
    r"|\bcan't be (?:confirmed|settled|verified|compared)\b",
    re.I,
)
# Words that bring a claim into such a clause: "don't mention that Venti freezes every boss"
_SMUGGLES = re.compile(
    r"\b(?:that|other than|apart from|except|besides|beyond|outside|only|even though)\b", re.I
)
_CLAUSE = re.compile(
    r"[;:]\s+|,\s+(?=(?:so|and|which)\b)"
    r"|,?\s+(?=(?:but|since|because|while|though|although)\b)",
    re.I,
)
_PRONOUN = re.compile(r"\b(?:she|he|her|his|hers|him|they|their|its|it)\b", re.I)
REPAIR_OVERLAP = 0.6  # another source must back a sentence this well to take over its citation


def _check(text: str, source: str) -> tuple[bool, str | None, float, list[str]]:
    missing = sorted(_numbers(text) - _numbers(source))
    words = _stems(text)
    overlap = len(words & _stems(source)) / len(words) if words else 1.0
    if missing:
        return False, "number", overlap, missing
    if overlap < MIN_OVERLAP and len(words) >= MIN_CHECKED_WORDS:
        return False, "words", overlap, []
    return True, None, overlap, []


def _listed(source: str) -> dict[str, str]:
    """What a page says under each constellation or refinement it lists: {"c2": "...", ...}."""
    marks = list(LISTED.finditer(source))
    if len(marks) < 2:
        return {}  # one mention isn't a list
    ends = [m.start() for m in marks[1:]] + [len(source)]
    out: dict[str, str] = {}
    for m, end in zip(marks, ends, strict=True):
        key = (m.group(1) or m.group(2)).casefold()
        out[key] = f"{out.get(key, '')} {source[m.end() : end]}"
    return out


def _wrong_label(text: str, source: str) -> list[str]:
    """Numbers a sentence gives to one constellation or refinement that the page gives only to
    another: "C6 ignores 60% DEF" when it's C2 that does."""
    labels = {m.group(0).casefold() for m in LABEL.finditer(text)}
    listed = _listed(source)
    if len(labels) != 1 or not (mine := listed.get(next(iter(labels)))):
        return []
    here = _numbers(mine)
    elsewhere = set().union(*(_numbers(part) for part in listed.values())) - here
    before = _numbers(source[: LISTED.search(source).start()])
    return sorted(_numbers(LABEL.sub("", text)) & elsewhere - before)


def _claims(text: str, question: str) -> tuple[str, bool]:
    """(the part of a sentence a source has to back, whether it also says what's missing).

    "The sources don't rank them, but Odette deals 300%": the first half is about the sources
    and can't be found in them, the second is a claim like any other. A number stays in unless
    the player brought it up: "they don't say if 66 is right" repeats the question."""
    asked = _numbers(question)
    kept, absent = [], False
    for clause in _CLAUSE.split(text.replace("\u2019", "'")):
        silent = ABSENCE.search(clause) or (absent and _FOLLOWS.search(clause))
        if silent and not _SMUGGLES.search(clause):
            absent = True
            kept += sorted(_numbers(LABEL.sub("", clause)) - asked)
        else:
            kept.append(clause)
    return " ".join(kept), absent


def _repeats(text: str, question: str) -> str:
    """The text without numbers of the player's that it turns down or hands back: "63, not 66",
    "your 75". No source has them, and neither says they're right."""
    asked = _numbers(question)
    return re.sub(
        r"\b(not|your) (\d[\d.,]*\d|\d)(?![\d%])",
        lambda m: m[1] if _numbers(m[2]) <= asked else m[0],
        text,
    )


def _owned(text: str, labels: set[str]) -> str:
    """The text without the player's own "C6" where it only says what they have ("C6 Alyosha",
    "Alyosha C6", "your C6"). "At C6", "her C6" and "C6 restores" say what it does: a claim."""

    def drop(m: re.Match) -> str:
        if m.group(0).casefold() not in labels:
            return m.group(0)
        before, after = text[: m.start()], text[m.end() :]
        if _CLAIMS_IT.search(before):
            return m.group(0)
        beside = re.match(r"\s+[A-Z][a-z]", after) or re.search(
            r"(?<!['\u2019]s)(?<=[a-z])\s$", before
        )
        named = re.search(r"\b[A-Z][\w-]*\s$|\byour\s$", before)
        return "" if re.match(r"\s+[A-Z][a-z]", after) or (beside and named) else m.group(0)

    return LABEL.sub(drop, text)


def _factual(text: str) -> bool:
    low = text.casefold()
    if any(h in low for h in HEDGES):
        return False
    return bool(_numbers(text)) or len(_stems(text)) >= MIN_FACT_WORDS


def _records(text: str, source: str, named: list[tuple[str, str | None]]) -> str | None:
    """What the game's records contradict in a sentence: "element", "name" or nothing.

    `named` is (name, element) for each character, weapon or set the sentence names.
    """
    folded = source.casefold().replace("’", "'")
    for name, element in named:
        claim = re.search(rf"{re.escape(name)}\W{{1,3}}({ELEMENTS})\b", text, re.I)
        if claim and element and claim.group(1).casefold() != element.casefold():
            return "element"
        words = [w for w in name.casefold().replace("’", "'").split() if len(w) > 3]
        if words and not any(w in folded for w in words):
            return "name"
    return None


def check(
    answer: str,
    sources: dict[int, str],
    named: Callable[[str], list[tuple[str, str | None]]] | None = None,
    question: str = "",
) -> dict:
    """Grounding report for an answer, given the source text for each citation number.

    `named` finds the game records a sentence names (see `_records`). A player's own "C6" or
    "R5" in the `question` may be repeated: it says what they have, and no source states that.
    Bare numbers get no such pass ("is soft pity 66?" must not make 66 true).
    """
    given = {m.group(0).casefold() for m in LABEL.finditer(question)}

    def own(text: str, source: str) -> str:
        # A page that lists constellations says what each does: there the label is the claim
        kinds = {key[0] for key in _listed(source)}
        mine = {label for label in given if label[0] not in kinds}
        return _owned(text, mine)

    def judge(text: str, source: str) -> tuple[bool, str | None, float, list[str], bool]:
        text = _repeats(text, question)
        claim, absent = _claims(text, question)
        ok, reason, overlap, missing = _check(own(claim, source), source)
        if absent:  # never judged harder than the whole sentence would be
            whole = _check(own(text, source), source)[2]
            overlap = 1.0 if not _stems(claim) else max(overlap, whole)
            if not missing:
                ok = overlap >= MIN_OVERLAP or len(_stems(claim)) < MIN_CHECKED_WORDS
                reason = None if ok else "words"
        return ok, reason, overlap, missing, absent and not _stems(claim)

    sentences: list[Sentence] = []
    everything = "\n".join(sources.values())
    for i, (raw, cites) in enumerate(split(answer)):
        s = Sentence(i, _plain(raw), [n for n in cites if n in sources], raw=raw)
        if s.cites:
            cited = "\n".join(sources[n] for n in s.cites)
            ok, s.reason, overlap, s.missing_numbers, s.absence = judge(s.text, cited)
            if ok and len(s.cites) == 1 and (moved := _wrong_label(s.text, cited)):
                ok, s.reason, s.missing_numbers = False, "number", moved
            s.status, s.overlap = ("supported" if ok else "unsupported"), round(overlap, 2)
            claim = _claims(s.text, question)[0]  # "no source covers Venti" may name him
            if named and claim and (wrong := _records(claim, cited, named(claim))):
                s.status, s.reason = "unsupported", wrong
        elif _factual(s.text):
            ok, _, overlap, s.missing_numbers, s.absence = judge(s.text, everything)
            s.overlap = round(overlap, 2)
            s.status, s.reason = ("supported", None) if ok else ("uncited", "no_citation")
            claim = _claims(s.text, question)[0]
            if named and claim and (wrong := _records(claim, everything, named(claim))):
                s.status, s.reason = "uncited", wrong
        sentences.append(s)
    return {
        "checked": sum(1 for s in sentences if s.cites),
        "unsupported": [s.i for s in sentences if s.status == "unsupported"],
        "uncited": [s.i for s in sentences if s.status == "uncited"],
        "sentences": [asdict(s) for s in sentences],
    }


def recite(
    answer: str,
    sources: dict[int, str],
    named: Callable[[str], list[tuple[str, str | None]]] | None = None,
    question: str = "",
) -> str:
    """Point a sentence that cites the wrong source at the one that says it.

    Only a source that passes the same check, with most of the wording, takes the citation;
    if none does, the sentence keeps its number and is judged on that. A page about someone
    only takes a sentence that names them: "She deals 300%" could be about anyone."""
    if named is None:
        return answer
    for s in check(answer, sources, named, question)["sentences"]:
        if s["status"] != "unsupported" or s["reason"] == "element":
            continue
        who = {name for name, _ in named(s["text"])}
        if not who and _PRONOUN.search(s["text"]):
            continue
        backing = []
        for n in sources:
            about = {name for name, _ in named(sources[n].partition("\n")[0])}
            if n in s["cites"] or (about and not about & who):
                continue
            if LABEL.search(s["text"]) and _listed(sources[n]):
                continue  # which constellation does it is the claim, and words can't settle that
            moved = CITE.sub("", s["raw"]) + f" [{n}]"
            got = check(moved, {n: sources[n]}, named, question)["sentences"]
            if got and all(g["status"] == "supported" for g in got):
                overlap = min(g["overlap"] for g in got)
                if overlap >= REPAIR_OVERLAP and not any(g["absence"] for g in got):
                    backing.append((overlap, -n))
        if backing and s["raw"] in answer:
            first = iter([f"[{-max(backing)[1]}]"])
            fixed = CITE.sub(lambda m, first=first: next(first, ""), s["raw"])
            answer = answer.replace(s["raw"], fixed, 1)
    return answer


def best_quote(claims: list[str], source: str, limit: int = 200) -> str | None:
    """The line of a source that best backs these claims, short enough to be a quotation."""
    wanted = set().union(*(_stems(c) for c in claims)) if claims else set()
    best, score = None, 0
    for line in re.split(r"(?<=[.!?])\s+|\n+", source):
        line = re.sub(r"[#*`|]+", " ", line)
        line = " ".join(line.split())
        hits = len(_stems(line) & wanted)
        if hits > score and len(line) > 20:
            best, score = line, hits
    if best is None:
        return None
    return best if len(best) <= limit else best[: limit - 1].rsplit(" ", 1)[0] + "…"


def _fails(s: dict, strict: bool) -> bool:
    if s["status"] not in ("unsupported", "uncited"):
        return False
    if s["reason"] in HARD_FAILURES or s["missing_numbers"]:
        return True
    if s["status"] == "uncited" and CONCLUSION.match(s["text"]) and not ABSENCE.search(s["text"]):
        return True
    return strict and s["overlap"] is not None and s["overlap"] < REMOVE_BELOW


def _cut(text: str, raw: str) -> str:
    if raw in text:
        return text.replace(raw, "", 1)
    # A table row was checked as its cells joined up: remove the row
    lines = text.splitlines()
    keep = [
        line
        for line in lines
        if not (
            line.strip().startswith("|") and " ".join(re.split(r"\s*\|\s*", line)).strip() == raw
        )
    ]
    return "\n".join(keep)


def enforce(answer: str, report: dict, strict: bool = True) -> tuple[str, list[str]]:
    """Remove every sentence that failed. Returns (the answer, what was removed), and "" when
    nothing factual is left. `strict` is off for answers in another language, where word
    overlap with English sources means nothing and only numbers and records can be checked."""
    failed = [s for s in report["sentences"] if _fails(s, strict)]
    if not failed:
        return answer, []
    text = answer
    for s in failed:
        text = _cut(text, s["raw"])
    lines = []
    for line in text.splitlines():
        if LIST_MARK.sub("", line).strip(" *") or not line.strip():
            lines.append(line.rstrip())
    text = re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()
    kept = [
        s
        for s in report["sentences"]
        # Only "the sources don't say" left: the caller has something better to show
        if s not in failed and (s["status"] == "supported" or not strict) and not s["absence"]
    ]
    if not kept:
        return "", [s["text"] for s in failed]
    if report["sentences"][0] in failed:  # the headline went: don't let a bullet pose as it
        text = f"{PARTIAL_NOTE}\n\n{text}"
    return text, [s["text"] for s in failed]
