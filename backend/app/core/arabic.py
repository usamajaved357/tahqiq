"""Arabic text normalization for search (embedding input, keyword matching).

Deliberately separate from scripts/ingestion/match_atraf.normalize: that one is
tied to already-reviewed matching output and must not change. This one only
affects how the app searches, so it can evolve with search quality.
"""
import re

# tashkeel + superscript alef + Quranic annotation marks
DIACRITICS_RE = re.compile("[\u0610-\u061A\u064B-\u065F\u0670\u06D6-\u06ED]")
TATWEEL = "ـ"
SALLALLAHU_RE = re.compile(r"[ﷺ]")
# Takhrij-edition artifacts inside hadith text: footnote markers "(١)" and
# runs of separator dots ". . . ."
FOOTNOTE_MARK_RE = re.compile(r"\(\s*[٠-٩0-9]{1,3}\s*\)")
DOT_RUN_RE = re.compile(r"(?:\s*\.\s*){3,}")
ARABIC_LETTER_RE = re.compile("[\u0621-\u064A]")


def has_arabic(s: str) -> bool:
    return bool(ARABIC_LETTER_RE.search(s or ""))


def clean_display_artifacts(s: str) -> str:
    """Remove edition artifacts that carry no meaning (footnote markers,
    separator dot runs). Keeps diacritics."""
    s = FOOTNOTE_MARK_RE.sub(" ", s or "")
    s = DOT_RUN_RE.sub(" ", s)
    return re.sub(r"\s+", " ", s).strip()


def normalize_ar(s: str) -> str:
    """Undiacritized, letter-unified Arabic for matching: strips tashkeel and
    tatweel, expands ﷺ, unifies alef/hamza forms, alef maqsura -> ya,
    ta marbuta -> ha."""
    s = clean_display_artifacts(s)
    s = SALLALLAHU_RE.sub(" صلى الله عليه وسلم ", s)
    s = DIACRITICS_RE.sub("", s).replace(TATWEEL, "")
    s = s.translate(str.maketrans({"أ": "ا", "إ": "ا", "آ": "ا", "ٱ": "ا", "ى": "ي", "ة": "ه", "ؤ": "و", "ئ": "ي"}))
    return re.sub(r"\s+", " ", s).strip()
