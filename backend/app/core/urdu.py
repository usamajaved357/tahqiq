"""Urdu text preparation for semantic search (embedding input only; stored and
displayed text is never changed).

Measured 2026-12-26 on 45 everyday Urdu questions against 2,540 Urdu hadith
(rank of the hadith that answers, sign-bit search):
  Arabic normalization (alef/hamza letters unified)   first 17, top five 33
  Urdu letters kept as written                        first 20, top five 34
  ... and the narrator chain left out                 first 24, top five 36
"""
import re

from app.core.arabic import DIACRITICS_RE, clean_display_artifacts

# Letters Arabic does not have: tteh, ddal, rreh, noon ghunna, heh goal, heh
# doachashmee, yeh barree, gaf, peh, tcheh, keheh, farsi yeh
URDU_LETTER_RE = re.compile("[\u0679\u0688\u0691\u06BA\u06C1\u06BE\u06D2\u06AF\u067E\u0686\u06A9\u06CC]")

# "رضی اللہ (تعالیٰ) عنہ/عنہا/..." or its one-character sign
_HONORIFIC_RE = re.compile("رضی ?اللہ ?(?:تعالیٰ|تعالی)? ?عن|\u0613")
_CHAIN_VERB_RE = re.compile("بیان کیا|بیان کی|خبر دی|روایت کی|روایت ہے|حدیث سنائی|نے کہا|سے سنا|حدثنا")
MIN_CHAIN_CHARS = 60
MAX_CHAIN_SHARE = 0.75   # a first honorific later than this is not the end of the chain
MIN_REPORT_WORDS = 10
NAME_WORDS = 4           # kept before the honorific: the Companion's name


def has_urdu(s: str) -> bool:
    return bool(URDU_LETTER_RE.search(s or ""))


def normalize_ur(s: str) -> str:
    """Letters as written; vowel marks, joiners and edition marks removed, ﷺ spelled out."""
    s = clean_display_artifacts(s).replace("\uFDFA", " صلی اللہ علیہ وسلم ").replace("\u200c", " ")
    return re.sub(r"\s+", " ", DIACRITICS_RE.sub("", s)).strip()


def without_chain(s: str) -> str:
    """The report from its Companion on, when a real chain of narrators comes
    before the first Companion named; otherwise the text unchanged."""
    s = (s or "").replace("\u200c", "")
    m = _HONORIFIC_RE.search(s)
    if not m or not MIN_CHAIN_CHARS < m.start() < MAX_CHAIN_SHARE * len(s):
        return s
    if len(_CHAIN_VERB_RE.findall(s[:m.start()])) < 2 or len(s[m.end():].split()) < MIN_REPORT_WORDS:
        return s
    return " ".join(s[:m.start()].split()[-NAME_WORDS:]) + " " + s[m.start():]
