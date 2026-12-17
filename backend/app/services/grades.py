"""Grade categories for the user-controlled grade filter.

Raw gradings come from many scholars in many spellings ("Hasan Sahih",
"Isnaad Hasan", "Sahih Muslim (1480)", "Very Daif", "da'if", ...). The filter
works on four categories (sahih, hasan, da_if, mawdu). The raw grade and its
grader are always what the user is shown — the category is only used to decide
whether a hadith passes the filter, never displayed as the verdict.
"""
import re
import unicodedata

from app.core.arabic import DIACRITICS_RE, TATWEEL

CATEGORIES = ("sahih", "hasan", "da_if", "mawdu")
UNGRADED = "ungraded"

_MAWDU = re.compile(r"mawdu|maudu|batil|fabricat|موضوع|باطل", re.I)
# mursal (companion missing) and ma'lul (hidden defect) are weak by definition.
# "ليس بالقوي" / "not strong" negate qawi and must be caught before _STRONG;
# "Da'of" is a source typo (Darussalam, Ibn Majah) whose note gives the weakness.
_DAIF = re.compile(r"da'?\s?if|dai'?f|da'of|d'?eef|daeef|dhaif|munkar|shadh|weak|mursal|ma'?lool|ma'?lul|not strong"
                   r"|ضعيف|منكر|شاذ|مرسل|معلول|ليس ب(?:ال)?قوي|ليس بذاك", re.I)
# "muttafaqun 'alayh" / "agreed upon" = reported by both al-Bukhari and Muslim
_SAHIH = re.compile(r"sahih|saheeh|صحيح|mutawatir|muttafaq|agreed upon|متفق عليه", re.I)
_HASAN = re.compile(r"hasan|حسن", re.I)
# "qawi" (strong) and "jayyid" (good) are terms of ACCEPTANCE. al-Suyuti, Tadrib
# al-Rawi (the terms used for maqbul hadith: al-jayyid, al-qawi, ...): Ibn al-Salah
# and al-Bulqini treat jayyid as sahih; Ibn Hajar: a critic says jayyid instead of
# sahih when the hadith rose above hasan li-dhatihi but he hesitates to call it
# sahih -> between hasan and sahih. The filter maps them to "hasan" (accepted, at
# least hasan) without claiming the "sahih" the grader chose not to give; the
# grader's own words are always what is shown. Decided 2026-12-03.
_STRONG = re.compile(r"\bqawi\b|\bqawiy\b|jayyid|\bقوي\b|\bجيد\b", re.I)

# spellings the patterns above should not have to know: transliteration marks
# (Ṣaḥīḥ, Ḍaʿīf), curly / modifier apostrophes (Da’if, Daʿif) and the
# Persian/Urdu letter forms used in some Arabic grades (صحیح, إسنادہ)
_APOSTROPHES = str.maketrans({"’": "'", "‘": "'", "ʿ": "'", "ʾ": "'", "`": "'", "´": "'",
                              "ی": "ي", "ى": "ي", "ہ": "ه", "ۃ": "ة", "ک": "ك"})


def _fold(raw: str) -> str:
    # Arabic: drop harakat and tatweel (صَحِيحٌ, صـحـيـح -> صحيح); Latin: drop
    # combining marks only (Ṣ -> S, ī -> i); Arabic letters themselves are kept
    raw = DIACRITICS_RE.sub("", raw).replace(TATWEEL, "")
    decomposed = unicodedata.normalize("NFKD", raw.translate(_APOSTROPHES))
    out = "".join(c for c in decomposed
                  if not (unicodedata.combining(c) and "̀" <= c <= "ͯ"))
    return unicodedata.normalize("NFC", out)


def grade_category(raw: str | None) -> str | None:
    """Category of one raw grading, or None when it states no verdict
    ("-", "0", "Maqtu" alone). Order matters: a weakness term wins over a
    positive one ("Daif Isnaad", "Munkar"), and Tirmidhi's "Hasan Sahih"
    counts as sahih."""
    if not raw or not raw.strip():
        return None
    raw = _fold(raw)
    if _MAWDU.search(raw):
        return "mawdu"
    if _DAIF.search(raw):
        return "da_if"
    if _SAHIH.search(raw):
        return "sahih"
    if _HASAN.search(raw) or _STRONG.search(raw):
        return "hasan"
    return None


def passes_grade_filter(raw_grades: list[str], grade_filter: list[str] | None) -> bool:
    """No filter = everything, graded or not (the app never narrows on its
    own). With a filter, a hadith passes if ANY of its gradings falls in the
    selected set; "ungraded" in the filter admits hadith with no verdict."""
    return passes_category_filter([grade_category(g) for g in raw_grades], grade_filter)


def passes_category_filter(categories: list[str | None], grade_filter: list[str] | None) -> bool:
    """passes_grade_filter for gradings already categorized (hadith_gradings.category)."""
    if not grade_filter:
        return True
    cats = {c for c in categories if c}
    if not cats:
        return UNGRADED in grade_filter
    return bool(cats & set(grade_filter))
