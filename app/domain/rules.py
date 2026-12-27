"""Deterministic rules: safety, opt-out, menu keys and calling policy.

Core principle from the plan: "the model reads language, code makes
decisions". Anything in this file is plain Python and works with the model
switched off. Urgency and opt-out are checked on every customer utterance,
whatever step the call is on.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime

from app.domain.schemas import SLOT_CODES, normalize_slot

# ---------------------------------------------------------------------------
# Text normalisation
# ---------------------------------------------------------------------------


def _norm(text: str) -> str:
    """Lower-case, unify apostrophes and collapse whitespace for matching."""
    text = (text or "").lower()
    for dash in ("\u2019", "\u2018", "\u02bc"):
        text = text.replace(dash, "'")
    return " ".join(text.split())


def _contains_phrase(text: str, phrase: str) -> bool:
    """Word-boundary match for Latin phrases, substring match for Devanagari."""
    if re.search(r"[\u0900-\u097f]", phrase):
        return phrase in text
    pattern = r"(?<![a-z0-9])" + re.escape(phrase) + r"(?![a-z0-9])"
    return re.search(pattern, text) is not None


def _first_match(text: str, phrases: tuple[str, ...]) -> str | None:
    """Return the longest phrase from ``phrases`` that occurs in ``text``."""
    normalized = _norm(text)
    for phrase in sorted(phrases, key=len, reverse=True):
        if _contains_phrase(normalized, phrase):
            return phrase
    return None


_NEGATORS = frozenset(
    {
        "not",
        "never",
        "don't",
        "dont",
        "doesn't",
        "doesnt",
        "isn't",
        "isnt",
        "aren't",
        "arent",
        "won't",
        "wont",
        "can't",
        "cant",
        "cannot",
        "without",
        "nahi",
        "nahin",
        "nhi",
        "mat",
        "na",
        "bina",
        "\u0928\u0939\u0940\u0902",
        "\u0928\u0939\u0940",
        "\u0928\u093e",
        "\u092e\u0924",
    }
)

_WORD_RE = re.compile(r"[a-z0-9'\u0900-\u097f]+")


_CLAUSE_BREAK_RE = re.compile(r"[,.;!?\u0964]")


def _is_negated(text: str, start: int) -> bool:
    """True when one of the two words right before ``start`` negates the phrase.

    Negation only reaches inside the same clause: "don't cancel, yes please
    come" keeps the "yes" affirmative because the comma ends the first clause.
    """
    clause = _CLAUSE_BREAK_RE.split(text[:start])[-1]
    tokens = _WORD_RE.findall(clause)[-2:]
    return any(token in _NEGATORS for token in tokens)


def _first_affirmative_match(text: str, phrases: tuple[str, ...]) -> str | None:
    """Like ``_first_match`` but ignores phrases that are directly negated.

    "not sure" or "don't cancel" must never be read as a clear confirm/cancel.
    """
    for phrase in sorted(phrases, key=len, reverse=True):
        if re.search(r"[\u0900-\u097f]", phrase):
            start = text.find(phrase)
        else:
            match = re.search(r"(?<![a-z0-9])" + re.escape(phrase) + r"(?![a-z0-9])", text)
            start = match.start() if match else -1
        if start >= 0 and not _is_negated(text, start):
            return phrase
    return None


# ---------------------------------------------------------------------------
# Urgency (safety) keywords
# ---------------------------------------------------------------------------

URGENT_PHRASES: tuple[str, ...] = (
    # English
    "burning smell",
    "burning",
    "burnt smell",
    "burn smell",
    "smoke",
    "smoking",
    "fire",
    "on fire",
    "catching fire",
    "sparks",
    "sparking",
    "spark",
    "short circuit",
    "short-circuit",
    "electric shock",
    "shock",
    "gas leak",
    "gas leaking",
    "explosion",
    "explode",
    "melting",
    "melted smell",
    # Hinglish
    "jal raha",
    "jal rahi",
    "jal rahe",
    "jal gaya",
    "jal gayi",
    "jalne",
    "jalne ki badbu",
    "jalne ki smell",
    "aag",
    "aag lag",
    "aag lagi",
    "dhuan",
    "dhua",
    "dhuen",
    "chingari",
    "chinkari",
    "current lag",
    "current lag raha",
    "current lag gaya",
    "bijli ka jhatka",
    "jhatka lag",
    "gas leak",
    "gas rishav",
    "dhamaka",
    "dhamaaka",
    "blast",
    "pighal",
    # Hindi (Devanagari)
    "जल रहा",
    "जल रही",
    "जल रहे",
    "जल गया",
    "जल गई",
    "जलने",
    "जलने की बदबू",
    "आग",
    "आग लग",
    "धुआँ",
    "धुआं",
    "चिंगारी",
    "शॉर्ट सर्किट",
    "करंट लग",
    "करंट का झटका",
    "झटका",
    "गैस लीक",
    "गैस रिसाव",
    "धमाका",
    "ब्लास्ट",
    "पिघल",
)

# ---------------------------------------------------------------------------
# Opt-out keywords
# ---------------------------------------------------------------------------

OPT_OUT_PHRASES: tuple[str, ...] = (
    # English
    "do not call",
    "don't call",
    "dont call",
    "do not call me",
    "don't call me",
    "stop calling",
    "stop calling me",
    "never call",
    "never call me",
    "no more calls",
    "remove my number",
    "take me off",
    "unsubscribe",
    "do not contact",
    "don't contact",
    # Hinglish
    "call mat karo",
    "call mat kijiye",
    "call na karo",
    "phone mat karo",
    "phone mat kijiye",
    "dobara call mat",
    "dobara phone mat",
    "mujhe call mat",
    "number hatao",
    "number delete",
    "call band karo",
    "phone band karo",
    "mat call karo",
    "mat phone karo",
    # Hindi (Devanagari)
    "फोन मत करो",
    "फोन मत करना",
    "फ़ोन मत करो",
    "फ़ोन मत करना",
    "कॉल मत करो",
    "कॉल मत करना",
    "दोबारा फोन मत",
    "दोबारा कॉल मत",
    "कॉल न करें",
    "फोन न करें",
    "नंबर हटा",
    "नंबर डिलीट",
    "फोन बंद करो",
    "कॉल बंद करो",
)

# ---------------------------------------------------------------------------
# "I will not be home" phrases (contradiction detection)
# ---------------------------------------------------------------------------

AWAY_PHRASES: tuple[str, ...] = (
    # English
    "won't be home",
    "wont be home",
    "will not be home",
    "won't be at home",
    "will not be at home",
    "won't be there",
    "will not be there",
    "not be home",
    "not at home",
    "won't be available",
    "can't be home",
    "cannot be home",
    "cant be home",
    "can't be there",
    "cannot be there",
    "out of town",
    "out of station",
    "out of city",
    "out of the city",
    "going out",
    "travelling",
    "traveling",
    "not in town",
    "won't be in town",
    "will be away",
    "i am away",
    # Hinglish
    "ghar par nahi",
    "ghar pe nahi",
    "ghar mein nahi",
    "ghar me nahi",
    "nahi rahunga",
    "nahi rahungi",
    "bahar rahunga",
    "bahar rahungi",
    "bahar ja raha",
    "bahar ja rahi",
    "bahar jaana",
    "out of station",
    "travel kar raha",
    "travel kar rahi",
    # Hindi (Devanagari)
    "घर पर नहीं",
    "घर पे नहीं",
    "घर में नहीं",
    "नहीं रहूँगा",
    "नहीं रहूँगी",
    "बाहर रहूँगा",
    "बाहर रहूँगी",
    "बाहर जा रहा",
    "बाहर जा रही",
    "यात्रा पर",
)


# ---------------------------------------------------------------------------
# Explicit intent keywords
# ---------------------------------------------------------------------------
#: A clear "yes". Used for button-style confirmations and contradiction checks.
CONFIRM_PHRASES: tuple[str, ...] = (
    "yes",
    "yeah",
    "yep",
    "yup",
    "ya",
    "sure",
    "ok",
    "okay",
    "confirm",
    "confirmed",
    "please confirm",
    "book it",
    "book it please",
    "go ahead",
    "fine",
    "that's fine",
    "that is fine",
    "sounds good",
    "correct",
    "right",
    "haan",
    "han",
    "ha",
    "haan ji",
    "ha ji",
    "ji haan",
    "ji ha",
    "ji",
    "theek hai",
    "thik hai",
    "theek",
    "thik",
    "bilkul",
    "bilkul theek",
    "haan theek hai",
    "kar do",
    "book kar do",
    "confirm kar do",
    "chalega",
    "हाँ",
    "हां",
    "जी",
    "जी हाँ",
    "जी हां",
    "ठीक है",
    "ठीक",
    "बिल्कुल",
    "कन्फर्म",
    "कर दो",
    "हो गया",
)

CANCEL_PHRASES: tuple[str, ...] = (
    "cancel",
    "cancel it",
    "cancel my visit",
    "cancel the visit",
    "cancel please",
    "cancel kar do",
    "cancel karna hai",
    "cancel kar dein",
    "mat bhejo",
    "don't come",
    "dont come",
    "do not come",
    "not needed",
    "no visit",
    "no need",
    "skip the visit",
    "nahi chahiye",
    "nahin chahiye",
    "nhi chahiye",
    "nahi chahiye visit",
    "visit nahi chahiye",
    "cancel karo",
    "रद्द",
    "रद्द करो",
    "रद्द कर दो",
    "कैंसिल",
    "कैंसिल करो",
    "कैंसिल कर दो",
    "नहीं चाहिए",
    "मत भेजो",
    "विज़िट नहीं चाहिए",
)

RESCHEDULE_PHRASES: tuple[str, ...] = (
    "reschedule",
    "reschedule it",
    "reschedule the visit",
    "reschedule my visit",
    "change",
    "change the time",
    "change time",
    "change the slot",
    "change slot",
    "change my slot",
    "different time",
    "different slot",
    "another time",
    "another slot",
    "other time",
    "other slot",
    "some other time",
    "new time",
    "new slot",
    "postpone",
    "shift the visit",
    "shift it",
    "move the visit",
    "move it",
    "later time",
    "earlier time",
    "badal",
    "badal do",
    "badalna",
    "time badal",
    "slot badal",
    "reschedule kar do",
    "reschedule karna hai",
    "dusra time",
    "dusre time",
    "doosra time",
    "koi aur time",
    "kisi aur time",
    "alag time",
    "kal nahi",
    "baad mein",
    "रिशेड्यूल",
    "समय बदल",
    "समय बदलो",
    "समय बदल दो",
    "टाइम बदल",
    "टाइम बदलो",
    "दूसरा समय",
    "कोई और समय",
    "स्थगित",
    "कल नहीं",
)


def keyword_intent(text: str | None) -> str | None:
    """Deterministic explicit-intent check on customer words.

    Returns ``"cancel"``, ``"reschedule"``, ``"confirm"`` or ``None``. Order
    matters: an explicit cancel beats an explicit reschedule so that "don't
    come, cancel" is never read as a reschedule request.
    """
    if not text:
        return None
    normalized = _norm(text)
    if _first_affirmative_match(normalized, CANCEL_PHRASES) is not None:
        return "cancel"
    if _first_affirmative_match(normalized, RESCHEDULE_PHRASES) is not None:
        return "reschedule"
    if _first_affirmative_match(normalized, CONFIRM_PHRASES) is not None:
        return "confirm"
    return None


@dataclass(frozen=True)
class Guards:
    """Result of the urgency and opt-out check on one utterance."""

    urgent_phrase: str | None = None
    opt_out_phrase: str | None = None

    @property
    def urgent(self) -> bool:
        return self.urgent_phrase is not None

    @property
    def opt_out(self) -> bool:
        return self.opt_out_phrase is not None


def check_guards(text: str | None) -> Guards:
    """Return which safety/opt-out phrase (if any) occurs in ``text``.

    Both are reported when both occur; the caller gives urgency precedence and
    still records the opt-out. A denial such as "no burning smell" also
    matches: over-escalating is the safer error (section 14 of the plan).
    """
    if not text:
        return Guards()
    return Guards(
        urgent_phrase=_first_match(text, URGENT_PHRASES),
        opt_out_phrase=_first_match(text, OPT_OUT_PHRASES),
    )


def find_away_phrase(text: str | None) -> str | None:
    if not text:
        return None
    return _first_match(text, AWAY_PHRASES)


# ---------------------------------------------------------------------------
# Menu keys
# ---------------------------------------------------------------------------

VALID_MENU_KEYS = ("1", "2", "3")
VALID_DTMF_CHARS = set("0123456789*#")


def normalize_dtmf(value: object) -> str | None:
    """Return a single keypad character, or None when it is not a key press."""
    if value is None:
        return None
    text = str(value).strip()
    if len(text) == 1 and text in VALID_DTMF_CHARS:
        return text
    return None


def is_valid_menu_key(key: str | None) -> bool:
    return key in VALID_MENU_KEYS


# ---------------------------------------------------------------------------
# Cost-estimate guard (FAQ safety rail)
# ---------------------------------------------------------------------------

_COST_PATTERNS: tuple[str, ...] = (
    "cost",
    "costs",
    "price",
    "prices",
    "charge",
    "charges",
    "estimate",
    "quote",
    "fee",
    "fees",
    "bill",
    "how much",
    "kitna",
    "kitne",
    "paisa",
    "paise",
    "kharcha",
    "kharch",
    "lagega",
    "lagenge",
    "lagta",
    "lag sakta",
    "कितना",
    "कितने",
    "कितनी",
    "खर्च",
    "खर्चा",
    "पैसा",
    "पैसे",
    "कीमत",
    "दाम",
    "चार्ज",
    "एस्टीमेट",
    "अनुमान",
    "बिल",
)

#: Questions that explicitly ask for a listed fixed fee (FAQ / price list).
_FIXED_FEE_PHRASES: tuple[str, ...] = (
    "visit charge",
    "visit charges",
    "visiting charge",
    "visit fee",
    "visiting fee",
    "inspection fee",
    "inspection charge",
    "inspection cost",
    "service charge",
    "service charges",
    "service price",
    "service rate",
    "service rates",
    "price list",
    "rate list",
    "standard charges",
    "standard price",
    "विजिट चार्ज",
    "इंस्पेक्शन चार्ज",
    "इंस्पेक्शन फीस",
    "सर्विस चार्ज",
    "प्राइस लिस्ट",
    "रेट लिस्ट",
    "दर सूची",
)


def is_cost_estimate_question(text: str | None) -> bool:
    """True for "how much will the repair cost" style questions.

    Only questions that explicitly name a listed fixed fee (visit charge,
    inspection fee, service charge, price list) may be answered from the FAQ.
    Everything else about cost is refused with no estimate and handed off.
    """
    if not text:
        return False
    normalized = _norm(text)
    if _first_match(normalized, _FIXED_FEE_PHRASES) is not None:
        return False
    return _first_match(normalized, _COST_PATTERNS) is not None


# ---------------------------------------------------------------------------
# Small text helpers used by the conversation logic
# ---------------------------------------------------------------------------

_FILLER_TEXTS = {
    "hmm",
    "hm",
    "uh",
    "uhh",
    "uhhh",
    "uhm",
    "um",
    "umm",
    "hmmm",
    "err",
    "huh",
    "ha?",
    "huh?",
    "?",
    "??",
    "...",
    "maybe",
    "shayad",
    "pata nahi",
    "pata nahi hai",
    "don't know",
    "dont know",
    "not sure",
    "idk",
    "no idea",
    "kuch nahi",
    "शायद",
    "पता नहीं",
    "हम्म",
    "हाँ?",
    "ना?",
}


_GIBBERISH_TOKENS = {
    "asdf",
    "asdfgh",
    "qwer",
    "qwerty",
    "zxcv",
    "zxcvbn",
    "hjkl",
    "sdfg",
    "dfgh",
    "fghj",
    "erty",
    "wasd",
    "uiop",
    "ghjk",
    "xzv",
    "zzzz",
    "aaaa",
    "blah",
    "bla",
}


def meaningful_text(text: str | None) -> bool:
    """True when an utterance carries enough content to be recorded as an answer."""
    if not text:
        return False
    normalized = _norm(text).strip(" .!?,;:-")
    if len(normalized) < 3 or normalized in _FILLER_TEXTS:
        return False
    letters = [ch for ch in normalized if ch.isalpha()]
    if len(letters) < 3:
        return False
    # Reject Latin-only gibberish: keyboard rolls or tokens without any vowel.
    if re.fullmatch(r"[a-z0-9 .!?,;:'-]+", normalized):
        tokens = [tok for tok in re.split(r"[^a-z]+", normalized) if tok]
        if tokens and all(
            tok in _GIBBERISH_TOKENS or not re.search(r"[aeiouy]", tok) for tok in tokens
        ):
            return False
    return True


def is_bare_negation(text: str | None) -> bool:
    """True for a bare "no" answer, which depends on the question that was asked."""
    if not text:
        return False
    normalized = _norm(text).strip(" .!?,;:-")
    return normalized in {"no", "nope", "nahi", "nahin", "na", "नहीं", "ना", "ना नहीं", "not really"}


def detect_language(text: str | None) -> str:
    """Small heuristic used by the fake model and as a backstop."""
    if not text:
        return "en"
    if re.search(r"[\u0900-\u097f]", text):
        return "hi"
    hinglish_markers = (
        "hai",
        "hain",
        "nahi",
        "nahin",
        "haan",
        "ha ji",
        "theek",
        "thik",
        "karo",
        "kijiye",
        "karna",
        "mera",
        "meri",
        "mujhe",
        "aap",
        "aapka",
        "aapki",
        "kal",
        "abhi",
        "kya",
        "kaise",
        "kitna",
        "kyun",
        "mat",
        "nahin",
        "chahiye",
        "batao",
        "bataiye",
        "karke",
        "ho",
        "raha",
        "rahi",
        "gaya",
        "gayi",
        "wala",
        "wali",
        "ke",
        "ka",
        "ki",
        "ko",
        "se",
        "mein",
        "par",
        "aur",
        "ya",
        "toh",
        "to",
        "bhi",
        "ji",
    )
    tokens = set(re.findall(r"[a-z]+", text.lower()))
    if len(tokens & set(hinglish_markers)) >= 2:
        return "hinglish"
    return "en"


# ---------------------------------------------------------------------------
# Slots
# ---------------------------------------------------------------------------


def slot_order(slot: str) -> int:
    try:
        return SLOT_CODES.index(slot)
    except ValueError:
        return 99


def format_slots(slots: list[str]) -> str:
    return ", ".join(slots)


__all__ = [
    "AWAY_PHRASES",
    "CANCEL_PHRASES",
    "CONFIRM_PHRASES",
    "Guards",
    "OPT_OUT_PHRASES",
    "RESCHEDULE_PHRASES",
    "URGENT_PHRASES",
    "check_guards",
    "keyword_intent",
    "detect_language",
    "find_away_phrase",
    "is_bare_negation",
    "is_cost_estimate_question",
    "is_valid_menu_key",
    "meaningful_text",
    "normalize_dtmf",
    "normalize_slot",
    "slot_order",
]


# ---------------------------------------------------------------------------
# Calling window (permitted calling hours, 8 pm cut-off)
# ---------------------------------------------------------------------------


def calling_window_open(moment: datetime, start_hour: int = 9, end_hour: int = 20) -> bool:
    """True when ``moment`` falls inside the permitted calling window.

    ``end_hour`` is exclusive, so 20:00 is the 8 pm cut-off. Real telephony
    adapters must check this before dialling; the in-app simulator only records
    the evening-before preview and does not gate simulated replies on it.
    """
    return start_hour <= moment.hour < end_hour


def in_cutoff(moment: datetime, cut_off_hour: int = 20) -> bool:
    """True once the evening cut-off has passed (unresolved cases go to the manual list)."""
    return moment.hour >= cut_off_hour
