"""The part of a source the question is about, within a word budget.

The model reads a few hundred words per question in all, so long pages are shortened. Keeping
only the start hid what players ask about most: a build guide's team advice comes last, and
a constellation page stopped at C2 when the question was about C6. Here the lines that match
the question are kept, in the page's own order and wording.
"""

import re
from collections import Counter

from irminsul.engine.grounding import _stems

_CHECKED = re.compile(r"\s*\((checked [^()]*(?:\([^()]*\))?[^()]*)\)\s*$")
_LABEL = re.compile(r"\bc[1-6]\b", re.I)
_TEAM_ASK = re.compile(
    r"\bteams?\b|\bcomps?\b|\bslot\b|\b4th\b|\bfourth\b|\bparty\b|\bwith\b|\breplac\w*"
    r"|\binstead\b|\bpair\w*|\bsynerg\w*|\bsupports?\b|\bor\b",
    re.I,
)
_TEAM_LINE = re.compile(
    r"\bteams?\b|\bteammates?\b|\bpartners?\b|\bpart(?:y|ies)\b|\bbatter(?:y|ies)\b", re.I
)
_GEAR_ASK = re.compile(r"\bbuilds?\b|\bweapons?\b|\bartifacts?\b|\bsets?\b|\bstats?\b", re.I)


# The index stores a page as one long line: its bullets and headings still mark the parts
_PART = re.compile(r"\s+(?=[-*] [A-Z0-9\"'*]|#{1,4} )")


def _units(text: str) -> list[str]:
    """The page's bullets and sections. A bare heading joins the text under it."""
    out: list[str] = []
    for line in _PART.sub("\n", text).splitlines():
        line = line.strip()
        if not line:
            continue
        if out and out[-1].startswith("#") and len(out[-1].split()) <= 8 and len(out) > 1:
            out[-1] += f" {line}"  # "## C6: Name" and what it does
        else:
            out.append(line)
    return out


def _check_notes_once(units: list[str]) -> list[str]:
    """Curated lines each end with when they were checked. The note most of them share is said
    once, so it stops taking a third of the budget; a line with a different one keeps it."""
    notes = Counter(m.group(1) for line in units if (m := _CHECKED.search(line)))
    if not notes or notes.most_common(1)[0][1] < 2:
        return units
    common = notes.most_common(1)[0][0]
    short = [
        line[: m.start()] if (m := _CHECKED.search(line)) and m.group(1) == common else line
        for line in units
    ]
    return [f"{short[0]} (Unless a line says otherwise: {common})", *short[1:]]


def _ranked(units: list[str], question: str) -> list[int]:
    """Every unit after the first, the ones that fit the question first."""
    asked = {c.casefold() for c in _LABEL.findall(question)}
    words = _stems(question)
    team = bool(_TEAM_ASK.search(question)) and not _GEAR_ASK.search(question)

    def score(i: int) -> tuple[int, int]:
        points = min(3, len(words & _stems(units[i])))
        if asked & {c.casefold() for c in _LABEL.findall(" ".join(units[i].split()[:3]))}:
            points += 10
        if team and _TEAM_LINE.search(units[i]):
            points += 5
        return -points, i  # equal lines keep the page's order

    return sorted(range(1, len(units)), key=score)


def best_line(text: str, question: str) -> str:
    """The one line of a page that fits the question best, without its markup or check note."""
    units = _units(text)
    line = units[_ranked(units, question)[0]] if len(units) > 1 else (units or [""])[0]
    return re.sub(r"^(?:[-*]|#+)\s+", "", _CHECKED.sub("", line))


def focus(text: str, question: str, limit: int) -> str:
    """At most about `limit` words of `text`: its first line, then what fits the question."""
    if len(text.split()) <= limit:
        return " ".join(text.split())
    units = _check_notes_once(_units(text))
    left, keep = limit, {}
    for i in [0, *_ranked(units, question)]:
        line = units[i].split()
        if len(line) > left:
            if len(keep) > 1:
                continue  # a later, shorter line may still fit whole
            line = line[:left]
        keep[i] = " ".join(line)
        left -= len(line)
        if left <= 0:
            break
    return " ".join(keep[i] for i in sorted(keep))
