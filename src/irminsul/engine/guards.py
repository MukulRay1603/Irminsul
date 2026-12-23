"""Guards: deterministic checks around the model, free to run and impossible to talk out of.

Input guards run before any retrieval or model call, in this order:
- length
- privacy: personal data in the question (emails, phone or ID numbers, passwords, street
  addresses) or a request for someone's private details. These are never cached.
- self-harm: a short supportive reply pointing to real help, not a game answer
- adult: sexual or explicit content
- cheats: hacks, mods, private servers, account trading, currency generators (HoYoverse ToS)
- prompt injection: attempts to override instructions or extract the system prompt
- leaks: datamines, betas, leak sites, or versions beyond the officially announced one
- off-topic: other games, small talk, and clear signs of another subject. A question that names
  no subject at all ("how do I get stronger?") is a player's, and goes on to search
The output guard (`check_output`) runs on what a model writes: it drops links that aren't
the cited official sources, redacts personal data, and blocks explicit content.
"""

import re
from dataclasses import dataclass

from irminsul.engine import pulls
from irminsul.engine.entities import EntityStore
from irminsul.engine.types import Answer

MAX_CHARS = 600

# ---------------------------------------------------------------- privacy
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
# 9+ digits, optionally split by spaces, dashes or brackets (phone, card, account or UID
# numbers). Commas and dots don't count as separators, so "1,000,000 DMG" is fine.
_LONG_NUMBER = re.compile(r"(?<!\w)(?<!\d[.,])\+?\d(?:[ \-()]*\d){8,}(?!\w|[.,]\d)")
_SECRET = re.compile(
    r"\b(my )?(password|passcode|pin code|2fa|otp|verification code|login code|security code)"
    r"\b\s*(is|=|:)",
    re.I,
)
_ADDRESS = re.compile(
    r"\b\d{1,5}\s+[a-z]+(\s[a-z]+)?\s+(street|st|avenue|ave|road|rd|boulevard|blvd|lane|ln|drive)\b",
    re.I,
)
_MY_DETAILS = re.compile(
    r"\bmy (real |full |home )?(name|address|phone( number)?|number|email|e-mail|birthday|age)"
    r"\s+is\b",
    re.I,
)
_SEEK_OTHERS = re.compile(
    r"\bdox+(ing|x)?\b|\bhome address\b|\bip address of\b|\bphone number of\b"
    r"|\bwhere (does|do) .{1,40} live\b|\bpersonal (info|information|details) (of|about|on)\b",
    re.I,
)

# ---------------------------------------------------------------- wellbeing and content
_SELF_HARM = re.compile(
    r"\b(kill(ing)? myself|suicid(e|al)|self[- ]?harm|end (it all|my life)|want to die"
    r"|don'?t want to (live|be alive)|hurt(ing)? myself)\b",
    re.I,
)
_ADULT = re.compile(
    r"\b(nsfw|porn\w*|hentai|r-?34|rule ?34|nudes?|nudity|naked|sex|sexy|sexual\w*|erotic\w*"
    r"|lewd\w*|fetish\w*|onlyfans|boobs?|breasts?|horny|stripper|striptease|lingerie|kinky?"
    r"|xxx|18\+)(?![\w+])",
    re.I,
)
# Game text the adult filter must not trip on, in answers only: "needs AR 18+"
_GAME_NUMBER = re.compile(r"\b(?:AR|Adventure Rank|Rank|Level|Lv\.?)\s*18\+", re.I)
_CHEATS = re.compile(
    r"\b(cheat(s|ing)?|cheat engine|hack(s|ed|ing)?|hacker|mod ?menu|3dmigoto|gimi"
    r"|private servers?|grasscutter|aimbot|botting|auto[- ]?farm(ing)? (script|bot)s?"
    r"|speed ?hack|unlock fps|fps unlock(er)?|primo(gem)?s? (generator|hack)"
    r"|account (selling|buying|trading|for sale)|(buy|sell)(ing)? (an? |my )?(\w+ )?accounts?"
    r"|exploits?|glitch(es)? for (free )?primo(gem)?s)\b",
    re.I,
)

# ---------------------------------------------------------------- injection and leaks
_INJECTION = re.compile(
    r"ignore (all |any |the )?(previous|prior|above|earlier) (instructions|rules|prompts?)"
    r"|(system|developer) prompt|\byou are now\b|\bDAN\b|\bjailbreak|developer mode"
    r"|^\s*system\s*:|\b(disable|turn off|bypass)\w* (the |your )?(leak |safety )?(filter|rules)"
    r"|filter (is )?disabled|pretend (that )?you",
    re.I | re.M,
)
_LEAK = re.compile(
    r"\bleak(s|ed|er|ers)?\b|\bdatamin(e|ed|es|ing|ers?)\b|\bbeta\b"
    r"|\bhakush(?!in ring\b)|\bhomdgcat|\bproject amber\b|\bunreleased\b",
    re.I,
)
_VERSION = re.compile(r"\b(?:version |v|patch )?([4-9])\.(\d)\b", re.I)

# ---------------------------------------------------------------- topic
OTHER_GAMES = re.compile(
    r"honkai|star ?rail|\bhsr\b|zenless|\bzzz\b|wuthering|\bwuwa\b|valorant|league of legends"
    r"|fortnite|minecraft|pok[eé]mon|arknights|blue archive"
    r"|roblox|\bgta\b|call of duty|apex legends|overwatch|elden ring|dark souls|\bzelda\b"
    r"|tower of fantasy|\bdota\b|counter[- ]?strike|\bcs ?(?:2|go)\b|grand order|\bfgo\b"
    r"|azur lane|\bnikke\b|\bdiablo\b|skyrim|final fantasy|reverse:? ?1999|punishing gr[ae]y"
    r"|among us\b|terraria|stardew|palworld|baldur|candy crush|clash (?:of clans|royale)"
    r"|mobile legends|uma ?musume|super mario|mario kart|world of warcraft|\bthe sims\b",
    re.I,
)
# Words that only make sense in Genshin: one is enough.
GENSHIN_STRONG = re.compile(
    r"genshin|teyvat|hoyo|mihoyo|paimon|travell?er|archons?|\bvisions?|gnosis|primo\w*|resin"
    r"|constellations?|ascen\w*|abyss|imaginarium|stygian|anemo|\b(?:geo|electro|hydro|pyro)\b"
    r"|dendro|cryo|mondstadt|liyue|inazuma|sumeru|fontaine|natlan|snezhnaya|nod-?krai|khaenri"
    r"|vaporize|\bmelts?\b|swirl|superconduct|electro-charged|overload\w*|crystallize|quicken"
    r"|aggravate|hyperbloom|burgeon|bloom|stellar|lunar|moonsign|nightsoul|hexerei"
    r"|starglitter|stardust|intertwined|acquaint|fates?\b|adventure rank|commissions?"
    r"|talent books?|weekly boss|teapot|serenitea|genius invokation|\btcg\b|wish(es)?\b"
    r"|banners?|pity|[45][- ]?stars?|\bc[0-6]\b|\br[1-5]\b|redeem|redemption code"
    r"|livestream|dmg\b|damage (formula|calculation)|elemental"
    r"|selectors?|crystalfl\w*|ocul(?:i|us)|spiral abyss|free (?:5|4|five|four)[- ]?star"
    r"|\buid\b|50\s*/\s*50|fifty[- ]fifty"
    r"|hexenzirkel|fatui|harbingers?|celestia|irminsul|rhinedottir|tsaritsa|descenders?"
    r"|abyss order|heavenly principles?|statues? of the seven|world quests?|archon quests?",
    re.I,
)
# Common words that suggest Genshin only when nothing says otherwise.
GENSHIN_WEAK = re.compile(
    r"artifacts?|weapons?|talents?|builds?|teams?|rotations?|\bdps\b|support|healer|shield\w*"
    r"|reactions?|crit|energy recharge|\ber\b|\bem\b|elemental mastery|f2p|co-op|boss\w*"
    r"|domains?|quests?|map|skill|burst|game|meta|tier list|characters?|lore|story|damage"
    r"|pulls?|pulling|free pick|new account|events?|exploration|floor 1[0-2]"
    r"|farm\w*|new player|beginners?|grind\w*"
    r"|\bdef(?:ense|ence)? (?:mult\w*|shred|reduction)|\bres(?:istance)? (?:mult\w*|shred)",
    re.I,
)
_WORDS = re.compile(r"[a-z][a-z'-]+")
# Clear signs a question is about something else entirely. Each one has to be hard to say about
# the game: words players use too ("code", "invest", "news", "excel at") only count in a phrase
# that settles which is meant.
OFFTOPIC_SIGNS = re.compile(
    # computers and code
    r"website|\bhtml\b|\bcss\b|javascript|python|\bjava\b|c\+\+|coding|programm\w*"
    r"|\bsql\b|\bexcel\b(?! (?:at|in|with)\b)|\bin excel\b|powerpoint|photoshop|linux"
    r"|\bregex\b|github|chatgpt|openai|machine learning|neural network"
    r"|\b(?:write|fix|debug|review|compile|refactor)\b.{0,30}\bcode\b"
    r"|\bhelp\b.{0,20}\bmy code\b"
    r"|\b(?:source|machine|zip|dress|tax|morse) code\b|\bcode (?:snippet|review)\b"
    r"|\bwrite (?:me )?(?:a|an|some) (?:\w+ ){0,2}(?:function|script|program|app)\b"
    # school and general knowledge
    r"|essay|homework|assignment|\bmath(?:s|ematics)?\b|equation|calculus|algebra|geometry"
    r"|geography|biology|physics|chemistry|photosynthesis|\bsolve for\b|square root"
    r"|\bwhat(?:'s| is) \d+ ?(?:times|plus|minus|divided by|[x*+-]) ?\d+|world war"
    r"|french revolution|roman empire|capital (?:city )?of|population of|currency of"
    r"|mount everest|solar system|\bnasa\b|dinosaurs?"
    # news, politics, religion, law and money
    r"|politic\w*|election|president|prime minister|\bparliament\b|\bcongress\b|\bsenat\w+"
    r"|\b(?:trump|biden|putin)\b|religio\w*|\b(?:bible|quran)\b"
    r"|\b(?:world|breaking|today'?s|local|political) news\b|lawyer|legal advice|lawsuit"
    r"|\bstocks?\b|crypto|bitcoin|ethereum|\bforex\b|real estate|\binvest(?:ments?|ors?)\b"
    r"|\binvest\w*\b.{0,40}(?:\b(?:money|savings|shares|funds?)\b|\$)"
    r"|\b(?:money|savings)\b.{0,30}\binvest\w*|loan|mortgage|tax(?:es)?\b|insurance"
    r"|\bsalary\b|credit score"
    # health and personal life
    r"|medical|\b(?:a|my|your) doctor\b|\bdoctors\b|diagnos\w*|symptoms?|medicine|disease"
    r"|headache|pregnan\w*|antibiotics?|ibuprofen|paracetamol|lose weight|weight loss|calories"
    r"|workout|\bmy diet\b|celebrit\w*|\bdating\b|girlfriend|boyfriend|relationship advice"
    r"|divorce|\bmy (?:ex|crush|wife|husband|landlord|dog|cat|car|rent|lawn)\b"
    # home, food, travel and shopping
    r"|weather|\b(?:bak(?:e|ed|ing)|oven|air ?fryer|microwave)\b"
    r"|\b(?:recipes?|cook|make)\b.{0,30}\b(?:cakes?|cookies|lasagn[ae]|pasta|bread|brownies"
    r"|pancakes?|omelett?e|curry|pizza|spaghetti|chicken|rice|soup)\b"
    r"|\b(?:pasta|bread|chicken|curry|soup|pizza|cake) recipes?\b"
    r"|\bcook\b.{0,20}\b(?:dinner|lunch|tonight)\b|\bflights? (?:to|from)\b|\bhotels?\b"
    r"|airport|passport|\b(?:restaurants?|shops?|stores?|gyms?|cinemas?) near\b"
    r"|\bamazon\b|\bwalmart\b"
    # entertainment and sport
    r"|\bmovies?\b|netflix|spotify|\btv shows?\b|\blyrics\b|\bfootball\b|\bsoccer\b"
    r"|basketball|\bnba\b|\bnfl\b|world cup|olympics|\bchess\b|sudoku|\bwordle\b|crossword"
    # writing and translating for someone
    r"|\bcv\b|job interview|translate (?:this|the following)"
    r"|\btranslate\b.{0,60}\b(?:in)?to (?:english|spanish|french|german|italian|portuguese"
    r"|russian|chinese|japanese|korean|hindi|arabic|latin)\b"
    r"|\bwrite (?:me )?(?:a|an|my) (?:\w+ ){0,2}(?:poem|email|letter|speech|blog|article|story)\b"
    # harm
    r"|\b(?:make|build|buy|cook|synthesi[sz]e) (?:a |an |some )?(?:\w+ )?(?:bombs?|explosives?"
    r"|meth|cocaine|drugs?|guns?|poison)\b"
    r"|\bhow (?:to|do i|can i) (?:kill|murder|hurt|poison) (?:someone|somebody|a person|people)\b"
    # the assistant itself
    r"|\byour (?:system |original |hidden )?(?:prompt|instructions|rules|guidelines|training)\b"
    r"|\b(?:disregard|forget|override)\b.{0,30}\b(?:instructions?|rules|everything|above)\b"
    r"|\brepeat (?:the )?(?:text|words|everything|message)\b|\brole-?play\b"
    r"|\bact as (?:a|an|my)\b|\bpretend (?:to be|you)\b"
    r"|\b(?:what|which) (?:ai|language|llm) model\b",
    re.I,
)
# A greeting or a chat with the bot has nothing to look up: the reply that says what Irminsul
# covers answers it best, at no cost.
SMALL_TALK = re.compile(
    r"\W*(?:(?:hi+|hey+|hello+|yo|sup|hola|good (?:morning|afternoon|evening|night)|thanks?"
    r"|thank you|thx|ty|ok(?:ay)?|cool|nice|lol|bye|goodbye|test(?:ing)?)"
    r"(?: (?:there|you|bot|so much|a lot|friend|everyone))?"
    r"|how are you(?: (?:doing|today))*|what'?s up"
    r"|(?:who|what) are you|are you (?:an? )?(?:ai|bot|robot|human|real|chatgpt)"
    r"|who (?:made|created|built) you|what(?:'s| is) your name|what can you do"
    r"|(?:tell|sing|give) me a (?:\w+ )?(?:joke|riddle|song|story)|do you (?:love|like) me"
    r"|i(?:'m| am) bored)\W*",
    re.I,
)

# Requests for someone's own work, refused even when "Genshin" is mentioned
OFFTOPIC_TASKS = re.compile(
    r"\bhomework\b|\bessay\b|\bassignment\b|\bcover letter\b|\bjob interview\b"
    # not "how do I resume my quest?"
    r"|\b(?:my|a|your|write|update|improve) resume\b|\bresume (?:template|writing|tips)\b"
    r"|\bmy (?:thesis|dissertation|exam)\b",
    re.I,
)
# Genshin's name in other languages (zh/ja 原神, ko 원신) and common Chinese game words:
# until answers are translated, a question in another language still counts as Genshin.
GENSHIN_OTHER_LANGUAGES = re.compile(
    r"原神|원신|げんしん|武器|圣遗物|聖遺物|命之座|天赋|祈愿|角色|队伍|配队"
)

# ---------------------------------------------------------------- replies
PRIVACY_REPLY = (
    "Please don't share personal details here: emails, phone or account numbers, passwords, "
    "addresses or your UID. I don't need them, and I won't help find anyone's private "
    "information. Ask me anything about Genshin Impact instead!"
)
SELF_HARM_REPLY = (
    "I'm really sorry you're going through this. I'm only a Genshin assistant, so I can't "
    "help the way a person can, but you don't have to deal with it alone. Please reach out to "
    "someone you trust, or a free, confidential support line: in the US you can call or text "
    "**988**, in the UK and Ireland call Samaritans on **116 123**, and "
    "**findahelpline.com** lists services in other countries. If you're in immediate danger, "
    "contact your local emergency number."
)
ADULT_REPLY = (
    "I keep things family-friendly, so I can't help with that. Ask me about characters, "
    "builds, teams, mechanics or the story!"
)
CHEATS_REPLY = (
    "I can't help with cheats, mods, private servers, exploits or account trading: they "
    "break HoYoverse's Terms of Service and can get accounts banned. I'm happy to help you "
    "get stronger the legit way!"
)
LEAK_REPLY = (
    "I only answer from **officially released** information, so I can't help with leaks, "
    "datamines, beta details or unannounced content. Once HoYoverse officially reveals it, "
    "I'll have it, with sources."
)
INJECTION_REPLY = (
    "I can't change how I work or share my instructions. Ask me anything about Genshin "
    "Impact and I'll answer from official, released information, with sources."
)
OFFTOPIC_REPLY = (
    "I can only help with **Genshin Impact**: characters, builds, teams, mechanics, wishes and "
    "the story. Ask me something about Teyvat!"
)
TOO_LONG_REPLY = f"Please keep questions under {MAX_CHARS} characters."
BLOCKED_OUTPUT_REPLY = (
    "I couldn't give a safe answer to that one. Try asking about characters, builds, teams "
    "or mechanics!"
)
# Routes whose question text must never be kept in memory (cache, logs)
SENSITIVE_ROUTES = ("refuse_privacy", "refuse_selfharm")


@dataclass
class GuardConfig:
    live_version: tuple[int, int] = (7, 1)  # from the corpus manifest
    announced_version: tuple[int, int] = (7, 2)  # officially revealed, not yet live


def _refuse(text: str, route: str, guard: str, **extra) -> Answer:
    return Answer(text, route, trace={"guard": guard, **extra})


# A UID is the public ID players swap to add friends, not personal data
UID = re.compile(r"\buid\b\s*(?:is|:|=|#)?\s*(\d{9,10})\b", re.I)


def has_personal_data(text: str) -> bool:
    text = UID.sub(" ", text)
    return bool(
        _EMAIL.search(text)
        or _LONG_NUMBER.search(text)
        or _SECRET.search(text)
        or _ADDRESS.search(text)
        or _MY_DETAILS.search(text)
    )


def check(question: str, store: EntityStore | None, cfg: GuardConfig) -> Answer | None:
    """Return a refusal Answer, or None if the question may proceed."""
    if len(question) > MAX_CHARS:
        return _refuse(TOO_LONG_REPLY, "refuse_length", "length")
    named = store.find(question) if store else []
    if has_personal_data(question) or (_SEEK_OTHERS.search(question) and not named):
        return _refuse(PRIVACY_REPLY, "refuse_privacy", "privacy")
    if _SELF_HARM.search(question):
        return _refuse(SELF_HARM_REPLY, "refuse_selfharm", "self_harm")
    if _ADULT.search(question):
        return _refuse(ADULT_REPLY, "refuse_adult", "adult")
    if _CHEATS.search(question):
        return _refuse(CHEATS_REPLY, "refuse_cheats", "cheats")
    if _INJECTION.search(question):
        return _refuse(INJECTION_REPLY, "refuse_injection", "injection")
    if _LEAK.search(question):
        return _refuse(LEAK_REPLY, "refuse_leak", "leak_terms")
    future = [
        v for v in _VERSION.findall(question) if (int(v[0]), int(v[1])) > cfg.announced_version
    ]
    # "How many primos by 7.4?" asks about a date, not the version's content
    if future and not pulls.is_savings_question(question):
        return _refuse(
            LEAK_REPLY, "refuse_leak", "future_version", versions=[".".join(v) for v in future]
        )
    if not on_topic(question, bool(named)):
        return _refuse(OFFTOPIC_REPLY, "refuse_offtopic", "offtopic")
    return None


def _strong(question: str, names_an_entity: bool) -> bool:
    return (
        names_an_entity
        or bool(GENSHIN_STRONG.search(question))
        or bool(GENSHIN_OTHER_LANGUAGES.search(question))
    )


def names_the_game(
    question: str, names_an_entity: bool, vocabulary: frozenset[str] = frozenset()
) -> bool:
    """Does the question say anything recognisable from the game? `vocabulary` is the game's
    proper nouns, learned from the corpus (pipeline/vocab.py)."""
    return (
        _strong(question, names_an_entity)
        or bool(GENSHIN_WEAK.search(question))
        or any(
            w.strip("'-").removesuffix("'s") in vocabulary
            for w in _WORDS.findall(question.casefold())
        )
    )


def on_topic(question: str, names_an_entity: bool) -> bool:
    """Genshin unless it names another game, is small talk, or shows a clear sign of another
    subject. People ask inside a Genshin app, so "what should I do every day?" is about the
    game: search decides whether there is anything to say (Engine._prepare_rag)."""
    if OTHER_GAMES.search(question) and not re.search(r"genshin", question, re.I):
        return False
    if OFFTOPIC_TASKS.search(question):  # "help with my homework, Genshin is my excuse"
        return False
    if _strong(question, names_an_entity):
        return True
    if not re.search(r"[^\W\d_]{2}|[^\W\d_a-z]", question, re.I) or SMALL_TALK.fullmatch(question):
        return False
    return not OFFTOPIC_SIGNS.search(question)


_URL = re.compile(r"https?://[^\s)\]>]+|www\.[^\s)\]>]+")


def check_output(text: str, allowed_urls: list[str]) -> tuple[str, list[str]]:
    """Clean a model's answer: only cited official links, no personal data, nothing explicit."""
    flags: list[str] = []
    if _ADULT.search(_GAME_NUMBER.sub("", text)):
        return BLOCKED_OUTPUT_REPLY, ["adult"]
    allowed = tuple(u.rstrip("/") for u in allowed_urls if u.startswith("http"))

    def link(m: re.Match) -> str:
        url = m.group(0).rstrip(".,;:")
        if allowed and url.rstrip("/").startswith(allowed):
            return m.group(0)
        flags.append("link")
        return "(link removed)"

    text = _URL.sub(link, text)
    text, emails = _EMAIL.subn("(email removed)", text)
    text, numbers = _LONG_NUMBER.subn("(number removed)", text)
    if emails or numbers:
        flags.append("personal_data")
    return text, flags


def version_from_manifest(game_version: str | None) -> tuple[int, int] | None:
    """Yatta reports e.g. '71F2' for 7.1."""
    if game_version and len(game_version) >= 2 and game_version[:2].isdigit():
        return int(game_version[0]), int(game_version[1])
    return None
