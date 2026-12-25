"""Pull math: wish odds from pity, and free-Primogem estimates. Code does the sums, not a model.

Rates: official consolidated odds and guarantees, with the community-measured soft pity
(0.6% then +6% a pull from 74 on character banners; 0.7% then +7% from 63 on weapon banners).
Capturing Radiance is folded into HoYoverse's stated 55% consolidated chance on a 50/50.

Savings estimates add only recurring free sources, so they are a floor: events, exploration
and achievements come on top. Version dates follow the 42-day cadence and are estimates. An
estimate for a future version says nothing about what that version contains.
"""

import re
from dataclasses import dataclass
from datetime import date, timedelta

import numpy as np

WISH_PRICE = 160
WIN_5050 = 0.55  # official consolidated chance, Capturing Radiance included
WEAPON_CHOSEN = 0.375  # 75% promotional, split between two weapons; else 1 Fate Point
MAX_WISHES = 3000

# Recurring free Primogems (team research, Oct 2026)
DAILY = 60
ABYSS = 800  # 16th of each month
THEATER = 800  # 1st of each month
PER_VERSION = {
    # Read from the newest Update Details notice at boot (use_calendar); this is only the value
    # until then
    "update compensation": 600,
    "livestream codes": 300,
    "Stygian": 450,
    "trials": 80,
    "Battle Pass missions": 60,
}
# What a version usually adds on top, from the 7.2 breakdown: an estimate, shown separately
TYPICAL_VERSION = {"events and quests": 2880, "exploration": 900, "achievements": 240}
SHOP_FATES = 5  # Paimon's Bargains, 1st of each month, for Masterless Stardust

CADENCE_DAYS = 42
# Used only until the official calendar is loaded (use_calendar): the last start date known
# when this was written. Every date after it comes from the notices or the cadence.
ANCHOR_VERSION = (7, 2)
ANCHOR_DATE = date(2026, 11, 4)
MINORS_PER_MAJOR = 8  # x.0 to x.7 since 5.x
PHASE_DAYS = 21
UPDATE_COMPENSATION = PER_VERSION["update compensation"]  # until a notice says otherwise

# The official calendar: each version's start (its Update Details notice) and each phase-2
# start (its wish notice), from the build's banners.json. Loaded at boot by use_calendar().
_STARTS: dict[tuple[int, int], date] = {}
_PHASE2: dict[tuple[int, int], date] = {}


def _key(version: str) -> tuple[int, int] | None:
    major, _, minor = str(version).partition(".")
    return (int(major), int(minor)) if major.isdigit() and minor.isdigit() else None


def use_calendar(feed: dict | None) -> None:
    """Take version and phase dates from the official notices instead of the cadence."""
    _STARTS.clear()
    _PHASE2.clear()
    PER_VERSION["update compensation"] = UPDATE_COMPENSATION
    for version, day in ((feed or {}).get("versions") or {}).items():
        if (v := _key(version)) and day:
            _STARTS[v] = date.fromisoformat(day)
    for banner in (feed or {}).get("banners") or []:
        if banner.get("phase") == 2 and banner.get("start") and (v := _key(banner["version"])):
            _PHASE2[v] = date.fromisoformat(banner["start"])
    # What the newest update notice gives as compensation is what the next one will likely give
    given = {_key(v): n for v, n in ((feed or {}).get("compensation") or {}).items() if _key(v)}
    if given:
        PER_VERSION["update compensation"] = given[max(given)]


def anchor() -> tuple[tuple[int, int], date]:
    """The newest version with an official start date: estimates count on from it."""
    if _STARTS:
        version = max(_STARTS)
        return version, _STARTS[version]
    return ANCHOR_VERSION, ANCHOR_DATE


def _rates(banner: str) -> np.ndarray:
    """Chance of a 5-star on pull n since the last one (index 0 is pull 1)."""
    base, soft, step, hard = (0.007, 63, 0.07, 80) if banner == "weapon" else (0.006, 74, 0.06, 90)
    n = np.arange(1, hard + 1)
    rates = base + step * np.maximum(n - soft + 1, 0)
    rates[-1] = 1.0
    return np.minimum(rates, 1.0)


def five_star_wait(banner: str, pity: int) -> np.ndarray:
    """Chance the next 5-star lands exactly k pulls from now (index 0 is k = 0, always 0)."""
    rates = _rates(banner)[pity:]
    left = np.concatenate(([1.0], np.cumprod(1 - rates)[:-1]))
    return np.concatenate(([0.0], rates * left))


def _combine(a: np.ndarray, b: np.ndarray, limit: int) -> np.ndarray:
    return np.convolve(a, b)[: limit + 1]


def _pad(a: np.ndarray, limit: int) -> np.ndarray:
    return np.pad(a[: limit + 1], (0, max(0, limit + 1 - len(a))))


def target_wait(banner: str, pity: int, guaranteed: bool, copies: int, limit: int) -> np.ndarray:
    """Chance the last of `copies` wanted items lands exactly k pulls from now, up to `limit`."""
    win = WEAPON_CHOSEN if banner == "weapon" else WIN_5050
    fresh = five_star_wait(banner, 0)
    first = five_star_wait(banner, pity)
    one = _pad(win * fresh, limit) + (1 - win) * _pad(_combine(fresh, fresh, limit), limit)
    if guaranteed:
        total = _pad(first, limit)
    else:
        total = win * _pad(first, limit) + (1 - win) * _pad(_combine(first, fresh, limit), limit)
    for _ in range(copies - 1):
        total = _pad(_combine(total, one, limit), limit)
    return total


@dataclass
class Odds:
    chance: float  # of getting all the wanted copies within the wishes
    expected: float  # average wishes needed
    worst: int  # most wishes it can take


def odds(
    wishes: int, banner: str = "character", pity: int = 0, guaranteed: bool = False, copies: int = 1
) -> Odds:
    hard = 80 if banner == "weapon" else 90
    pity = max(0, min(pity, hard - 1))
    copies = max(1, min(copies, 7))
    wishes = max(0, min(wishes, MAX_WISHES))
    worst = (hard - pity) + (0 if guaranteed else hard) + 2 * hard * (copies - 1)
    wait = target_wait(banner, pity, guaranteed, copies, worst)
    expected = float((np.arange(len(wait)) * wait).sum())
    return Odds(float(wait[: wishes + 1].sum()), expected, worst)


def wishes_from(primos: int = 0, fates: int = 0) -> int:
    return fates + primos // WISH_PRICE


# ---- free-Primogem estimates --------------------------------------------------------------


def version_start(version: tuple[int, int], phase: int = 1) -> date:
    """The official date when the notices have one, else the usual cadence from the newest
    official start."""
    if phase == 2 and version in _PHASE2:
        return _PHASE2[version]
    if version in _STARTS:
        return _STARTS[version] + timedelta(days=PHASE_DAYS if phase == 2 else 0)
    (major, minor), start = anchor()
    steps = (version[0] * MINORS_PER_MAJOR + version[1]) - (major * MINORS_PER_MAJOR + minor)
    return start + timedelta(days=CADENCE_DAYS * steps + (PHASE_DAYS if phase == 2 else 0))


def _monthly(start: date, end: date, day: int) -> int:
    """How many times the given day of the month falls after `start`, up to `end`."""
    count, y, m = 0, start.year, start.month
    while date(y, m, 1) <= end:
        if start < date(y, m, day) <= end:
            count += 1
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return count


@dataclass
class Income:
    until: date
    days: int
    lines: list[tuple[str, int]]
    shop_fates: int
    typical: int = 0  # events, exploration, achievements: likely, not guaranteed

    @property
    def primos(self) -> int:
        return sum(amount for _, amount in self.lines)

    @property
    def wishes(self) -> int:
        return self.primos // WISH_PRICE + self.shop_fates

    @property
    def likely(self) -> int:
        return self.primos + self.typical

    @property
    def likely_wishes(self) -> int:
        return self.likely // WISH_PRICE + self.shop_fates


def income(today: date, until: date, welkin: bool = False) -> Income:
    days = max(0, (until - today).days)
    abyss, theater = _monthly(today, until, 16), _monthly(today, until, 1)
    versions = 0
    step = anchor()[1]
    while step <= until:
        if step > today:
            versions += 1
        step += timedelta(days=CADENCE_DAYS)
    lines = [
        ("Daily Commissions", DAILY * days),
        ("Spiral Abyss resets", ABYSS * abyss),
        ("Imaginarium Theater resets", THEATER * theater),
        (
            "Version rewards (compensation, codes, Stygian, trials)",
            sum(PER_VERSION.values()) * versions,
        ),
    ]
    if welkin:
        lines.append(("Welkin Moon", 90 * days))
    typical = round(sum(TYPICAL_VERSION.values()) * days / CADENCE_DAYS)
    return Income(until, days, lines, SHOP_FATES * theater, typical)


# ---- reading a player's question ----------------------------------------------------------

_NUM = r"(\d[\d,]*)"
_PRIMOS = re.compile(_NUM + r"\s*(?:primo\w*|gems?)\b", re.I)
_FATES = re.compile(_NUM + r"\s*(?:intertwined\s*)?(?:fates?)\b", re.I)
_WISHES = re.compile(_NUM + r"\s*(?:wish(?:es)?|pulls?|rolls?)\b", re.I)
_PITY = re.compile(r"\b(?:" + _NUM + r"\s*pity|pity\s*(?:is|at|of|=|:)?\s*" + _NUM + r")", re.I)
_GUARANTEED = re.compile(r"\bguarantee[d]?\b|\blost (?:my|the|a) (?:50|fifty)", re.I)
_NOT_GUARANTEED = re.compile(r"\b(?:not|no|isn'?t|without)\s+(?:a\s+)?guarantee", re.I)
_ASKS_GUARANTEE = re.compile(r"\b(?:for|to|until|till|get|reach)\s+(?:a |the )?guarantee", re.I)
_NO_FEATURED = re.compile(r"\b(?:standard|permanent|wanderlust|chronicled|lightrace)\b", re.I)
_COPIES = re.compile(r"\bc([1-6])\b", re.I)
_REFINE = re.compile(r"\br([2-5])\b", re.I)
_WEAPON_ASK = re.compile(
    r"\bweapon banner\b|\bepitome\b|\bweapon\b.*\bbanner\b|\bfate points?\b", re.I
)
_ODDS_ASK = re.compile(
    r"\bchances?\b|\bodds\b|\bprobability\b|\bhow likely\b|\benough\b|\bcan i (?:get|afford)\b"
    r"|\bwill i (?:get|have)\b|\bwhat are my\b",
    re.I,
)
_TELLING = re.compile(
    r"\b(?:i have|i've got|ive got|i got|i'?m at|im at|i am at|my pity|i saved|i'?ve saved)\b",
    re.I,
)
_RESULT = re.compile(r"\b(lost|won)\b[^.?!]*\b(?:50\s*/?\s*50|fifty[- ]fifty)\b", re.I)
_SAVINGS_ASK = re.compile(
    r"\bhow (?:many|much)\b.*\b(?:primo\w*|wish(?:es)?|pulls?|gems?)\b"
    r"|\b(?:save|saving|savings|estimate|budget|free primo\w*)\b",
    re.I,
)
_VERSION = re.compile(r"\b(?:version |v|patch )?([4-9])\.(\d)\b", re.I)
_PHASE = re.compile(r"\b(?:phase|half)\s*([12])\b|\b(first|second) half\b", re.I)


def _int(text: str | None) -> int:
    return int(text.replace(",", "")) if text else 0


@dataclass
class Stash:
    wishes: int
    pity: int
    guaranteed: bool
    copies: int
    banner: str
    primos: int = 0
    fates: int = 0


def read_stash(question: str) -> Stash | None:
    """The numbers in 'I have 8000 primos, 20 fates, pity 40, guaranteed', if there are any."""
    primos, fates, pulls = (
        _PRIMOS.search(question),
        _FATES.search(question),
        _WISHES.search(question),
    )
    pity = _PITY.search(question)
    if not (primos or fates or pulls or pity):
        return None
    wishes = wishes_from(_int(primos and primos.group(1)), _int(fates and fates.group(1)))
    wishes += _int(pulls and pulls.group(1))
    weapon = bool(_WEAPON_ASK.search(question) or _REFINE.search(question))
    copy = _COPIES.search(question)
    refine = _REFINE.search(question)
    copies = int(copy.group(1)) + 1 if copy else int(refine.group(1)) if refine else 1
    guaranteed = bool(_GUARANTEED.search(question)) and not _NOT_GUARANTEED.search(question)
    if _ASKS_GUARANTEE.search(question) and not _HAS_GUARANTEE.search(question):
        guaranteed = False  # "is 80 pity enough for a guaranteed?" wants one, has none
    return Stash(
        wishes,
        _int(pity and (pity.group(1) or pity.group(2))),
        guaranteed,
        copies,
        "weapon" if weapon else "character",
        _int(primos and primos.group(1)),
        _int(fates and fates.group(1)),
    )


_HAS_GUARANTEE = re.compile(
    r"\b(?:i'?m|i am|already|currently|have (?:a|the|my))\s+guarantee"
    r"|\blost (?:my|the|a) (?:50|fifty)",
    re.I,
)


def read_guarantee(question: str, weapon: bool = False) -> Stash:
    """The state behind 'how many wishes to guarantee...?'. There "guarantee" is the goal, not
    something the player has, unless they say so ("I'm guaranteed")."""
    pity, copy, refine = (p.search(question) for p in (_PITY, _COPIES, _REFINE))
    weapon = weapon or bool(re.search(r"\bweapons?\b", question, re.I) or refine)
    return Stash(
        0,
        _int(pity and (pity.group(1) or pity.group(2))),
        bool(_HAS_GUARANTEE.search(question)),
        int(copy.group(1)) + 1 if copy else int(refine.group(1)) if refine else 1,
        "weapon" if weapon else "character",
    )


def target_version(question: str) -> tuple[tuple[int, int], int] | None:
    """The version (and phase) a question names, if any."""
    m = _VERSION.search(question)
    if not m:
        return None
    p = _PHASE.search(question)
    phase = 2 if p and (p.group(1) == "2" or (p.group(2) or "").lower() == "second") else 1
    return (int(m.group(1)), int(m.group(2))), phase


def is_savings_question(question: str) -> bool:
    return bool(_SAVINGS_ASK.search(question)) and target_version(question) is not None


def is_odds_question(question: str) -> bool:
    stash = read_stash(question)
    if stash is None:
        return False
    if not stash.wishes and _NO_FEATURED.search(question):
        return False  # those wishes have no featured character to give the odds of
    if _ODDS_ASK.search(question):
        return True
    # "My friend got C6 in 100 pulls" is a story. Telling us means real numbers about yourself.
    return bool(_TELLING.search(question)) and bool(stash.primos or stash.fates or stash.pity)


def wants_saved_stash(question: str) -> bool:
    """'What are my chances?' with no numbers: use what the player told us before."""
    return bool(_ODDS_ASK.search(question)) and read_stash(question) is None


def saved_text(saved: dict) -> str:
    guaranteed = ", guaranteed" if saved.get("guaranteed") else ""
    return (
        f"(I have {saved.get('primos', 0)} primos, {saved.get('fates', 0)} fates, "
        f"pity {saved.get('pity', 0)}{guaranteed})"
    )


def wish_result(question: str) -> dict | None:
    """'I lost my 50/50 at 72' or 'won the 50/50': the new pity and guarantee, to remember."""
    m = _RESULT.search(question)
    if not m:
        return None
    return {"pity": 0, "guaranteed": m.group(1).lower() == "lost"}


def stash_memory(s: Stash) -> dict:
    """What the page keeps on the device from a player's own words."""
    return {"primos": s.primos, "fates": s.fates, "pity": s.pity, "guaranteed": s.guaranteed}


def odds_text(s: Stash) -> str:
    o = odds(s.wishes, s.banner, s.pity, s.guaranteed, s.copies)
    want = f"{s.copies} cop{'y' if s.copies == 1 else 'ies'} of the featured "
    want += "weapon you chose" if s.banner == "weapon" else "character"
    state = f"pity {s.pity}" + (", guaranteed" if s.guaranteed else "")
    if not s.wishes:  # they said where their pity is, not what they've saved
        weapon = s.banner == "weapon"
        within = odds(0, s.banner, s.pity, True).worst
        win = WEAPON_CHOSEN if weapon else WIN_5050
        wanted = "the weapon you chose" if weapon else "the featured character"
        chance = "it's guaranteed" if s.guaranteed else f"there's about a {win:.0%} chance it's"
        chance += f" to be {wanted}" if s.guaranteed else f" {wanted}"
        wishes = "1 wish" if within == 1 else f"{within} wishes"
        return (
            f"**Your next 5-star comes within {wishes}, and {chance}** ({state}).\n\n"
            f"- To get {want}, it takes about **{o.expected:.0f} wishes** on average.\n"
            f"- At the very worst it takes **{o.worst} wishes**, which is guaranteed.\n\n"
            "Based on official rates and the community-measured soft pity. If you stop now, your "
            "pity carries over to the next banner of the same type."
        )
    return (
        f"**About {o.chance:.0%} to get {want} with {s.wishes} wishes** ({state}).\n\n"
        f"- On average it takes about **{o.expected:.0f} wishes**.\n"
        f"- At the very worst it takes **{o.worst} wishes**, which is guaranteed.\n\n"
        "Based on official rates and the community-measured soft pity, so treat it as a good "
        "estimate. Odds are odds: no number here promises a result."
    )


def income_text(today: date, version: tuple[int, int], phase: int) -> str | None:
    until = version_start(version, phase)
    if until <= today or until > today + timedelta(days=CADENCE_DAYS * 12):
        return None
    est = income(today, until)
    rows = "\n".join(f"- {label}: {amount:,}" for label, amount in est.lines if amount)
    fates = (
        f"\n- Plus {est.shop_fates} Intertwined Fates from the Stardust shop"
        if est.shop_fates
        else ""
    )
    return (
        f"**About {est.likely:,} free Primogems ({est.likely_wishes} wishes) from today until "
        f"{version[0]}.{version[1]} Phase {phase}**, around "
        f"{until.strftime('%b')} {until.day}, {until.year}. At least {est.primos:,} of that "
        f"({est.wishes} wishes) is recurring and reliable.\n\n{rows}{fates}\n"
        f"- Events, quests, exploration and achievements (usual amount, an estimate): "
        f"{est.typical:,}\n\n"
        "That's simple addition, assuming you clear the Abyss and Theater and do your dailies. "
        "Add it to what you've saved. The date is an estimate from the 42-day update cycle, "
        "and says nothing about what that version contains."
    )
