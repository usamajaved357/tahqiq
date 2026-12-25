"""Explicit references in a query: "2:255", "Surah al-Ikhlas", "Ayat al-Kursi",
"Bukhari 1", "مسلم 2699". Semantic search cannot see these (a passage's
name is not its content), so they are looked up exactly and shown first.
Pure logic — the surah-name index is passed in.
"""
import re
from dataclasses import dataclass

from app.core.arabic import has_arabic, normalize_ar


@dataclass(frozen=True)
class AyahRef:
    surah: int
    ayah_from: int | None = None  # None = whole surah
    ayah_to: int | None = None


@dataclass(frozen=True)
class HadithRef:
    collection: str  # hadith_collections.slug
    number: str      # Western digits, optional letter: "1", "8a"


# well-known names of single passages
NAMED_PASSAGES = {
    "ayat al kursi": AyahRef(2, 255, 255), "ayatul kursi": AyahRef(2, 255, 255), "ayat ul kursi": AyahRef(2, 255, 255),
    "ayah al kursi": AyahRef(2, 255, 255), "verse of the throne": AyahRef(2, 255, 255), "throne verse": AyahRef(2, 255, 255),
    "ايه الكرسي": AyahRef(2, 255, 255),
    "last two verses of al baqarah": AyahRef(2, 285, 286), "last two verses of surah al baqarah": AyahRef(2, 285, 286),
    "خواتيم البقره": AyahRef(2, 285, 286), "خواتيم سوره البقره": AyahRef(2, 285, 286),
    "ayat an nur": AyahRef(24, 35, 35), "verse of light": AyahRef(24, 35, 35), "ايه النور": AyahRef(24, 35, 35),
}

# slug -> names a citation may use (flattened: lowercase, no punctuation,
# Arabic normalized). The longest name wins where names overlap
# ("hisn al muslim 5" is not "Muslim 5"). Collections of Forty are left out:
# its three books share numbers 1-42, so "40 hadith 5" names no single hadith.
COLLECTION_ALIASES = {
    "bukhari": ["sahih al bukhari", "sahih bukhari", "bukhari", "صحيح البخاري", "البخاري"],
    "muslim": ["sahih muslim", "muslim", "صحيح مسلم", "مسلم"],
    "abudawud": ["sunan abi dawud", "sunan abu dawud", "abu dawud", "abu dawood", "abi dawud", "abudawud", "سنن ابي داود", "ابو داود", "ابي داود"],
    "tirmidhi": ["jami at tirmidhi", "jami al tirmidhi", "tirmidhi", "tirmizi", "جامع الترمذي", "سنن الترمذي", "الترمذي"],
    "nasai": ["sunan an nasai", "sunan al nasai", "nasai", "nisai", "سنن النسائي", "النسائي"],
    "ibnmajah": ["sunan ibn majah", "ibn majah", "ibn maja", "سنن ابن ماجه", "ابن ماجه"],
    # "malik" alone is left out: it is mostly part of a name ("Anas ibn Malik")
    "malik": ["muwatta imam malik", "muwatta malik", "al muwatta", "muwatta", "mota imam malik", "mota malik", "موطا امام مالك", "موطا مالك", "الموطا", "موطا"],
    "ahmad": ["musnad ahmad", "musnad", "ahmad", "مسند احمد", "المسند", "احمد"],
    "nasai_kubra": ["sunan al kubra", "al sunan al kubra", "as sunan al kubra", "al kubra", "kubra", "السنن الكبري", "الكبري"],
    "adab": ["al adab al mufrad", "adab al mufrad", "adab mufrad", "al adab", "الادب المفرد"],
    "shamail": ["shamail muhammadiyah", "ash shamail", "al shamail", "shamail", "shamail tirmidhi", "الشمائل المحمديه", "الشمائل"],
    "riyadussalihin": ["riyad as salihin", "riyad us saliheen", "riyadh us saliheen", "riyad al salihin", "riyadh as salihin", "riyadussalihin", "riyad", "رياض الصالحين"],
    "mishkat": ["mishkat al masabih", "mishkat ul masabih", "mishkat", "مشكاه المصابيح", "المشكاه"],
    "bulugh": ["bulugh al maram", "bulugh ul maram", "bulugh", "بلوغ المرام"],
    "hisn": ["hisn al muslim", "hisnul muslim", "hisn ul muslim", "fortress of the muslim", "حصن المسلم"],
    "virtues": ["special virtues of the quran", "فضائل الايات والسور"],
}
_TO_WESTERN = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")
_ALIASES = sorted(((a, slug) for slug, names in COLLECTION_ALIASES.items() for a in names), key=lambda x: -len(x[0]))


def _flat(s: str) -> str:
    """lowercase latin, punctuation -> space; Arabic normalized."""
    s = normalize_ar(s).translate(_TO_WESTERN)
    s = s.lower().replace("'", "").replace("`", "").replace("’", "")
    return re.sub(r"\s+", " ", re.sub(r"[^\w؀-ۿ:]+", " ", s)).strip()


def surah_key(name: str) -> str:
    """Spelling-tolerant surah-name key: 'Al-Ikhlaas' ~ 'ikhlas', 'Yaseen' ~
    'yasin', 'An-Noor' ~ 'nur'; Arabic without 'سورة' and the article."""
    if has_arabic(name):
        n = normalize_ar(name).replace("سوره", "").strip()
        return re.sub(r"^ال", "", n.replace(" ", ""))
    s = re.sub(r"^(surah|sura|surat)\s+", "", name.lower().strip())
    s = re.sub(r"^(al|an|ar|as|ash|at|ad|adh|az|aal)[\s-]+", "", s)
    s = re.sub(r"[^a-z]", "", s).replace("ee", "i").replace("oo", "u").replace("ou", "u")
    return re.sub(r"(.)\1+", r"\1", s)


class ReferenceParser:
    def __init__(self, surah_names: dict[int, list[str]]):
        self.surah_by_key: dict[str, int] = {}
        for n, names in surah_names.items():
            for name in names:
                if name:
                    self.surah_by_key[surah_key(name)] = n

    def parse(self, query: str) -> tuple[list[AyahRef], list[HadithRef]]:
        q = _flat(query)
        ayahs: list[AyahRef] = []
        hadith: list[HadithRef] = []
        for phrase, ref in NAMED_PASSAGES.items():
            if phrase in q:
                ayahs.append(ref)
        raw = query.translate(_TO_WESTERN)  # keeps the "-" of a range "2:285-286"
        for m in re.finditer(r"(?<![\d:])(\d{1,3})\s*:\s*(\d{1,3})(?:\s*[-–]\s*(\d{1,3}))?(?![\d:])", raw):
            s, a = int(m.group(1)), int(m.group(2))
            if 1 <= s <= 114:
                ayahs.append(AyahRef(s, a, int(m.group(3) or a)))
        for m in re.finditer(r"\b(?:surah|sura|surat|سوره)\s+(\d{1,3})(?:\s+(?:ayah|aya|verse|ايه)\s+(\d{1,3}))?", q):
            s = int(m.group(1))
            if 1 <= s <= 114:
                a = int(m.group(2)) if m.group(2) else None
                ayahs.append(AyahRef(s, a, a))
        m = re.search(r"\b(?:surah|sura|surat|سوره)\s+((?:al |an |ar |as |ash |at |ad |az |ال)?[^\d\s]+)", q)
        if m and surah_key(m.group(1)) in self.surah_by_key:
            ayahs.append(AyahRef(self.surah_by_key[surah_key(m.group(1))]))
        elif surah_key(query) in self.surah_by_key and len(q.split()) <= 3:
            ayahs.append(AyahRef(self.surah_by_key[surah_key(query)]))
        taken: list[tuple[int, int]] = []  # spans already read as a citation
        for alias, slug in _ALIASES:
            for m in re.finditer(rf"(?:^|\s)({re.escape(alias)})\s*(?:no\.?|number|hadith|#|رقم|حديث)?\s*(\d{{1,5}})(?:\s?([a-z])\b|\b)", q):
                start, end = m.span(1)
                if any(start < e and s < m.end() for s, e in taken):
                    continue
                taken.append((start, m.end()))
                hadith.append(HadithRef(slug, m.group(2) + (m.group(3) or "")))
        return list(dict.fromkeys(ayahs)), list(dict.fromkeys(hadith))
