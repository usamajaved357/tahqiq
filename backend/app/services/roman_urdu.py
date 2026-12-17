"""Roman Urdu (Urdu typed in Latin letters) → search phrases the corpus can match.

Users in Pakistan/India often type "namaz mein haath bandhna hadees sy sabit hai?".
Neither the embedding model nor keyword search understands that, so results are
noise. This module detects such a query and rewrites it, with a fixed glossary,
into one English and one Arabic search phrase; retrieval then searches with those
instead of the raw text.

Deterministic and offline (no LLM): same input, same phrases, testable. It only
widens what is searched for — nothing is filtered out, and the phrases are
returned with the result so the user sees what was searched.

Spelling tolerance: letters are lower-cased, repeated letters collapsed
("namaaz"→"namaz", "hadess"→"hades"), and a word of 5+ letters may differ from a
glossary form by one letter ("hadis"/"hades", "jannath"/"jannat").
"""
import re
from dataclasses import dataclass, field

# words that mark a sentence as Urdu (none is an English, Turkish or Indonesian word
# a search would plausibly contain); two of them, or one plus a glossary term,
# make the query Roman Urdu
_MARKERS = {
    "hai", "hia", "hain", "hian", "hy", "hen", "ko", "sy", "mein", "mai", "kya", "kia", "kaise",
    "kaisay", "kesy", "kese", "aur", "nahi", "nahin", "nhi", "kar", "kr", "karna", "karne", "karny",
    "krna", "krne", "kahte", "kahty", "kehte", "kehty", "jisy", "jise", "jisey", "wala", "wali",
    "waly", "hota", "hoti", "hoty", "hote", "tha", "thi", "yeh", "woh", "liye", "liay", "chahiye",
    "chahye", "sabit", "tariqa", "tareeqa", "tarika", "parhna", "parhny", "parhne", "padhna",
    "parhte", "parhty", "kab", "kahan", "kyun", "kyon", "bare", "baare", "mutaliq", "ke", "ki", "ka",
    "se", "ya", "bhi", "koi", "kuch", "sakta", "sakte", "sakty", "jaiz", "jaaiz", "sath", "saath", "jata",
    "jati", "jaata", "kis", "cheez", "chiz", "kyunke", "agar", "phir", "pehle", "baad", "dauran",
}
# "ke/ki/ka/se/ya" are also Indonesian/Turkish words: they count as markers only
# next to a stronger one (see is_roman_urdu)
_WEAK = {"ke", "ki", "ka", "se", "ya"}

# glossary: Roman forms (as typed; normalized on load) → (English, Arabic).
# English "" = recognised but not a search term (e.g. "hadees", "sabit").
_GLOSSARY: list[tuple[tuple[str, ...], str, str]] = [
    (("namaz", "nimaz", "nmaz", "salat", "salah", "namazon"), "prayer", "الصلاة"),
    (("roza", "rozay", "rozey", "rozah", "roze", "rozon"), "fasting", "الصيام"),
    (("ramzan", "ramazan", "ramadan"), "Ramadan", "رمضان"),
    (("zakat", "zakaah", "zakah"), "zakat", "الزكاة"),
    (("hajj", "haj"), "Hajj", "الحج"),
    (("umrah", "umra"), "Umrah", "العمرة"),
    (("wuzu", "wazu", "wudu", "vuzu", "wozu", "wuzoo"), "ablution", "الوضوء"),
    (("ghusl", "ghusal"), "ritual bath ghusl", "الغسل"),
    (("tayammum", "tayamum"), "tayammum", "التيمم"),
    (("azan", "adhan", "azaan"), "call to prayer adhan", "الأذان"),
    (("iqamat", "iqamah", "takbeer", "takbir"), "iqamah takbir", "الإقامة"),
    (("jamaat", "jamat", "jamaah"), "congregation", "الجماعة"),
    (("sajda", "sajdah", "sijda", "sajday", "sajde", "sajdon"), "prostration", "السجود"),
    (("ruku", "rukoo", "rukuh"), "bowing ruku", "الركوع"),
    (("qiyam",), "standing in prayer", "القيام"),
    (("tashahhud", "tashahud", "attahiyat", "tahiyat"), "tashahhud", "التشهد"),
    (("durood", "darood", "durud", "darud"), "sending blessings on the Prophet", "الصلاة على النبي"),
    (("dua", "duain", "duaon"), "supplication", "الدعاء"),
    (("quran", "koran"), "Quran", "القرآن"),
    (("tilawat",), "recitation", "تلاوة"),
    (("sunnat", "sunnah", "sunat"), "sunnah", "السنة"),
    (("farz", "fard", "faraiz"), "obligatory", "فريضة"),
    (("nafl", "nawafil", "nafal"), "voluntary prayer", "التطوع"),
    (("witr", "vitr", "watr", "witar"), "witr", "الوتر"),
    (("tahajjud", "tahajud"), "night prayer tahajjud", "قيام الليل"),
    (("taraweeh", "tarawih", "taravih"), "night prayer in Ramadan tarawih", "قيام رمضان"),
    (("juma", "jumma", "jumah", "jummah"), "Friday prayer", "الجمعة"),
    (("eid", "eed"), "Eid", "العيد"),
    (("qurbani", "qurbaani"), "sacrifice udhiyah", "الأضحية"),
    (("nikah", "nikkah", "shadi"), "marriage", "النكاح"),
    (("talaq", "talak"), "divorce", "الطلاق"),
    (("khula",), "khul", "الخلع"),
    (("iddat", "iddah"), "waiting period iddah", "العدة"),
    (("mehr", "mahr"), "dowry mahr", "الصداق"),
    (("walidain", "waldain", "walideen"), "parents", "الوالدين"),
    (("ammi", "walida"), "mother", "الأم"),
    (("abbu", "walid"), "father", "الأب"),
    (("padosi", "parosi", "hamsaya", "parosion"), "neighbour", "الجار"),
    (("yateem", "yatim", "yatimon"), "orphan", "اليتيم"),
    (("sood", "sud", "riba"), "usury riba", "الربا"),
    (("sharab",), "wine intoxicant", "الخمر"),
    (("jhoot", "jhooth", "jhoota", "jhut"), "lying", "الكذب"),
    (("sachai", "sachaai", "sadaqat"), "truthfulness", "الصدق"),
    (("husn", "sulook", "sulooq", "bhalai"), "kindness", "الإحسان"),
    (("toot", "tootna", "tut", "torna", "totna"), "what breaks or invalidates it", ""),
    (("gheebat", "ghibat", "geebat", "ghibah"), "backbiting", "الغيبة"),
    (("chughli", "chugli"), "tale-bearing", "النميمة"),
    (("ghussa", "gussa", "ghusa"), "anger", "الغضب"),
    (("sabr", "sabar"), "patience", "الصبر"),
    (("shukr", "shukar"), "gratitude", "الشكر"),
    (("tauba", "tawba", "toba", "taubah"), "repentance", "التوبة"),
    (("jannat", "jannah"), "Paradise", "الجنة"),
    (("jahannam", "dozakh", "dozkh"), "Hellfire", "النار"),
    (("qabar", "qabr", "kabar"), "grave", "القبر"),
    (("qayamat", "qiyamat", "qiyamah"), "Day of Resurrection", "يوم القيامة"),
    (("dajjal",), "Dajjal", "الدجال"),
    (("isa", "eesa"), "Jesus Isa", "عيسى"),
    (("mehdi", "mahdi"), "Mahdi", "المهدي"),
    (("shirk",), "associating partners with Allah", "الشرك"),
    (("bidat", "biddat", "bidah"), "innovation bid'ah", "البدعة"),
    (("iman", "eman"), "faith", "الإيمان"),
    (("taqdeer", "taqdir"), "divine decree", "القدر"),
    (("sadqa", "sadaqa", "sadqah", "khairat"), "charity", "الصدقة"),
    (("ilm",), "knowledge", "العلم"),
    (("niyyat", "niyat", "niyyah"), "intention", "النية"),
    (("parda", "purdah", "hijab"), "covering hijab", "الحجاب"),
    (("aurat", "aurton", "auraton", "khawateen"), "women", "النساء"),
    (("safar", "musafir"), "travel", "السفر"),
    (("qasr",), "shortening the prayer while travelling", "قصر الصلاة"),
    (("bimar", "bemar", "bimari", "bemari"), "sickness", "المرض"),
    (("maut", "mout"), "death", "الموت"),
    (("janaza", "janazah"), "funeral prayer", "الجنازة"),
    (("haiz", "haez", "mahwari"), "menstruation", "الحيض"),
    (("taharat", "paki", "napaki", "najasat"), "purification", "الطهارة"),
    (("istikhara", "istikharah"), "istikhara", "الاستخارة"),
    (("ameen", "amin", "aameen"), "saying Amin", "آمين"),
    (("fatiha", "fateha"), "al-Fatiha", "فاتحة الكتاب"),
    (("naaf", "naf"), "navel", "السرة"),
    (("seena", "seenay", "seeny", "seene"), "chest", "الصدر"),
    (("masjid", "masjidon"), "mosque", "المسجد"),
    (("waqt", "wqt", "auqat", "awqat"), "times", "مواقيت"),
    (("imam",), "imam", "الإمام"),
    (("allah",), "Allah", "الله"),
    # recognised, not search terms
    (("hadees", "hadis", "hadith", "ahadees", "ahadis", "rasool", "rasul", "nabi", "huzoor", "huzur",
      "pak", "sallallahu", "saw", "pbuh", "masla", "maslah", "hukm", "hukam", "daleel", "dalil",
      "sahih", "zaeef", "zaif", "haath", "hath", "ul", "al"), "", ""),
]

# phrases: an anchor word followed within `window` words by a word starting with
# one of the prefixes → one search concept. Checked before single words.
@dataclass(frozen=True)
class _Phrase:
    anchors: frozenset[str]
    prefixes: tuple[str, ...]
    window: int
    en: str
    ar: str
    wordings: tuple[str, ...] = ()  # exact Arabic wordings the reports use — every text that has one is returned
    later: tuple[str, ...] = ()  # Arabic words of a nearby topic: such texts are listed after the rest (never removed)


# the reports on where the hands go in prayer are worded "right hand on the left";
# no report describes the hands at the sides, so that wording finds nothing extra
# (tested 2026-12-17: Bukhari 740, Abu Dawud 755/759/726, Nasa'i 888 in the top 8)
_HANDS_EN = "placing the right hand on the left in prayer"
_HANDS_AR = "يده اليمنى على ظهر كفه اليسرى"
# each checked on 2026-12-17 to match only prayer texts (exact phrase): e.g. «يمينه على شماله»
# alone also matches the ghusl reports ("he poured with his right hand on his left")
_HANDS_WORDINGS = (
    "شماله بيمينه",                    # Hulb, Wa'il: «فيأخذ شماله بيمينه»
    "قبض بيمينه على شماله",            # Wa'il (Nasa'i 887)
    "يمينه على شماله في الصلاة",       # Ghudayf, Hulb, Wa'il (Ahmad)
    "يمينه على يساره في الصلاة",
    "اليمنى على اليسرى في الصلاة",     # Sahl b. Sa'd (Ahmad), Wa'il
    "ثم وضع يده اليمنى على اليسرى",    # Wa'il (Muslim 401)
    "ووضع يده اليمنى على يده اليسرى",
    "يضع يده اليمنى على يده اليسرى",   # Tawus (Abu Dawud 759)
    "يده اليمنى على ظهر كفه اليسرى",
    "ووضع اليمنى على اليسرى",          # Jabir (Ahmad), funeral prayer (Tirmidhi 1077)
    "يضع هذه على صدره",                # Hulb (Ahmad)
    "في الصلاة تحت السرة",             # 'Ali, Abu Hurayra (Abu Dawud 756, 758)
    "الأكف على الأكف",
    "وضع اليد على اليد",               # Ibn al-Zubayr (Abu Dawud 754)
    "عن السدل",                        # the prohibition of sadl in prayer («نهى رسول الله ﷺ عن السدل»)
    "اليد اليمنى على ذراعه اليسرى",    # Sahl b. Sa'd (Bukhari 740)
    "وضع يده اليسرى على اليمنى",       # Ibn Mas'ud, Jabir: the Prophet moved the hands
)
# the tashahhud reports (hands on the knees or thighs while sitting) are close in meaning;
# they stay in the results, below the reports on standing
_HANDS_LATER = ("التشهد", "يتشهد", "ركبته", "فخذه")

_PHRASES = [
    # "haath bandh kar / chhor kar / khol kar namaz", "irsal ul yadain": where the hands go
    _Phrase(frozenset({"hath", "hat"}), ("band", "bandh", "chor", "chod", "chhod", "khol", "khul", "latk", "rakh"), 3,
            _HANDS_EN, _HANDS_AR, _HANDS_WORDINGS, _HANDS_LATER),
    _Phrase(frozenset({"irsal", "irsl", "sadl"}), ("",), 0,
            _HANDS_EN, _HANDS_AR, _HANDS_WORDINGS, _HANDS_LATER),
    # "rafa yadain", "rafa ul yadain", "rafe yadain"
    _Phrase(frozenset({"rafa", "rafe", "rafay", "raf", "rafaa"}), ("yad",), 2,
            "raising the hands in prayer at the takbir, before and after bowing",
            "رفع اليدين في الصلاة"),
    # "maa baap", "maan baap"
    _Phrase(frozenset({"ma", "man"}), ("bap",), 1, "parents", "الوالدين"),
    # "imam ke peeche (fatiha)"
    _Phrase(frozenset({"imam"}), ("pich", "pech", "pic"), 2, "reciting behind the imam", "القراءة خلف الإمام"),
    # "azab e qabar"
    _Phrase(frozenset({"azab", "azaab", "adhab"}), ("qab", "kab"), 2, "punishment of the grave", "عذاب القبر"),
    # "sila rehmi", "silah rahmi"
    _Phrase(frozenset({"sila", "silah", "sile"}), ("reh", "rah"), 1, "ties of kinship", "صلة الرحم"),
]


def _norm(word: str) -> str:
    w = re.sub(r"[^a-z]", "", word.lower())
    return re.sub(r"(.)\1+", r"\1", w)  # namaaz → namaz, hadess → hades, chhor → chor


_LOOKUP: dict[str, tuple[str, str]] = {}
for _forms, _en, _ar in _GLOSSARY:
    for _f in _forms:
        _LOOKUP.setdefault(_norm(_f), (_en, _ar))
_FUZZY_KEYS = [k for k in _LOOKUP if len(k) >= 5]


def _within_one(a: str, b: str) -> bool:
    """Levenshtein distance <= 1."""
    if abs(len(a) - len(b)) > 1:
        return False
    if len(a) > len(b):
        a, b = b, a
    i = j = edits = 0
    while i < len(a) and j < len(b):
        if a[i] == b[j]:
            i += 1
            j += 1
            continue
        edits += 1
        if edits > 1:
            return False
        if len(a) == len(b):
            i += 1
        j += 1
    return edits + (len(b) - j) <= 1


def _lookup(word: str) -> tuple[str, str] | None:
    if word in _LOOKUP:
        return _LOOKUP[word]
    if len(word) >= 5:
        for k in _FUZZY_KEYS:
            if k[0] == word[0] and _within_one(word, k):
                return _LOOKUP[k]
    return None


@dataclass
class RomanUrduRewrite:
    english: str = ""
    arabic: str = ""
    wordings: list[str] = field(default_factory=list)  # exact Arabic wordings: every hadith with one is returned
    later: list[str] = field(default_factory=list)  # texts with these words are listed last (see _Phrase.later)
    recognised: list[str] = field(default_factory=list)  # input words the glossary understood

    @property
    def queries(self) -> list[str]:
        return [q for q in (self.english, self.arabic) if q]


def _is_latin(text: str) -> bool:
    letters = [c for c in text if c.isalpha()]
    return bool(letters) and all(c.isascii() for c in letters)


def rewrite(query: str) -> RomanUrduRewrite | None:
    """Search phrases for a Roman Urdu query, or None if it is not one (or nothing
    in it is in the glossary — then the query is searched as typed)."""
    if not _is_latin(query):
        return None
    words = [_norm(w) for w in query.split()]
    words = [w for w in words if w]
    strong = sum(1 for w in words if w in {_norm(m) for m in _MARKERS - _WEAK})
    weak = sum(1 for w in words if w in _WEAK)
    out = RomanUrduRewrite()
    en_parts: list[str] = []
    ar_parts: list[str] = []
    used: set[int] = set()
    phrase_hit = False  # the phrases are Urdu-only, so one is enough to call it Roman Urdu
    for p in _PHRASES:
        for i, w in enumerate(words):
            if w not in p.anchors or i in used:
                continue
            span = words[i + 1:i + 1 + p.window] if p.window else []
            hit = next((k for k, x in enumerate(span) if x.startswith(p.prefixes)), None) if p.window else -1
            if hit is None:
                continue
            last = i + 1 + hit if p.window else i
            used.update(range(i, last + 1))
            phrase_hit = True
            out.recognised.append(" ".join(words[i:last + 1]))
            if p.en not in en_parts:
                en_parts.append(p.en)
                ar_parts.append(p.ar)
            out.wordings.extend(w for w in p.wordings if w not in out.wordings)
            out.later.extend(w for w in p.later if w not in out.later)
    for i, w in enumerate(words):
        if i in used:
            continue
        g = _lookup(w)
        if g is None:
            continue
        out.recognised.append(w)
        en, ar = g
        if en and en not in en_parts and not any(en in e for e in en_parts):
            en_parts.append(en)
        if ar and ar not in ar_parts and not any(ar in a for a in ar_parts):
            ar_parts.append(ar)
    terms = len(en_parts)
    if not terms or not (phrase_hit or strong >= 2 or (strong >= 1 and (weak or terms)) or (weak >= 2 and terms)):
        return None
    out.english = " ".join(en_parts)
    out.arabic = " ".join(ar_parts)
    return out
