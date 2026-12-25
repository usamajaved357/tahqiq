"""Hadith-text heuristics used by search.

A back-reference stub is a row that is only a chain plus "بهذا الإسناد مثله /
نحوه / بمعناه" (English: "As above", "A similar hadith") — it points at the
previous report and has no content of its own (~860 rows, mostly Musnad Ahmad
and Sahih Muslim). The row is real and stays in the data (it is shown within
its report); it is only kept out of the semantic index, where its near-empty
text would sit close to unrelated queries.
"""
import re

from app.core.arabic import normalize_ar

_REF_AR = re.compile(
    r"بمعناه|بمثله|مثله|نحوه|بنحوه|بهذا الاسناد|باسناده|بهذا الحديث|مثل ذلك|فذكر الحديث|فذكر نحوه|فذكر معناه|فذكره|معناه|مثل حديث|نحو حديث"
)
_REF_EN = re.compile(r"\b(as above|similar (hadith|narration|tradition)|same (chain|narration|tradition)|another chain|this (hadith|tradition) has been (narrated|transmitted|reported))\b", re.I)
# "...عن أنس، بهذا." — a bare "with this / with that" closing the chain (6 rows, e.g. Bukhari 402.2, 127)
_REF_AR_LAST_WORD = {"بهذا", "بذلك"}
MAX_STUB_WORDS = 25


def is_reference_stub(text_ar: str | None, text_en: str | None = None) -> bool:
    ar = normalize_ar(text_ar or "")
    words = len(ar.split())
    letters = re.sub(r"[^\u0621-\u064A ]", " ", ar).split()
    refers = _REF_AR.search(ar) or (letters and letters[-1] in _REF_AR_LAST_WORD)
    if words and words <= MAX_STUB_WORDS and refers and not re.search(r'"|«|“', text_ar or ""):
        return True
    return bool(not words and text_en and len(text_en.split()) <= 40 and _REF_EN.search(text_en))


# Translation-field cleanup (display only; the stored text is unchanged).
# Scraped-site markup left in ~20 Urdu rows: empty heading/Arabic/underline
# tags and Tanzil links.
_MARKUP_RE = re.compile(r"</?(?:ہیڈنگ\s*\d*|عربی|انڈر لائن)\s*>|<http\s*:\s*//tanzil\.net[^<>]*>")
# The Turkish field often carries more than the translation: Ibn Hajar's Fath
# al-Bari commentary (1,647 Bukhari rows), Davudoğlu's commentary and Nawawi
# page pointers (Muslim), "AÇIKLAMA :" commentary (Ibn Majah, Abu Dawud) and
# "... İÇİN BURAYA TIKLAYIN" ("click here") link text. Each starts with an
# explicit header after the translation; the text is cut there. Counted over
# every Turkish row 2026-09-30: 2,200 cut, none with a header inside the
# translation itself.
_TR_COMMENTARY_RE = re.compile(
    r"\s*(?:Fethu'l-Bari Açıklaması\s*:"
    r"|(?:AHMED\s+)?DAV[UI]DOĞLU\b"
    r"|\bAÇIKLAMA\s*:"
    r"|\bNEVEVİ ŞERHİ"
    r"|(?:[A-ZÇĞİÖŞÜÂÎÛ’'-]+\s+){0,8}AÇIKLAMA(?:SI)? İÇİN BURAYA TIKLAYIN)"
)
MIN_TRANSLATION_CHARS = 20  # a header earlier than this is not after a translation — keep the text whole


# Turkish Muslim rows open with an edition marker: "{…}" / "{….}" / "{m-137}" / "{M-1-2}" / "{v-51}" (~1,540 rows)
_TR_MARKER_RE = re.compile(r"\{\s*(?:…\.?|\.{3,4}|[mMvV]-?\d*(?:-\d+)*)\s*\}")


# Urdu (Sunnah Source): "۱؎" signs of footnotes that are not in the data
_UR_FOOTNOTE_RE = re.compile(r"\s*[۰-۹0-9]*؎")


def clean_translation(language: str, text: str | None) -> str:
    s = _MARKUP_RE.sub(" ", text or "")
    if language == "ur":
        s = _UR_FOOTNOTE_RE.sub("", s)
    if language == "tr":
        s = _TR_MARKER_RE.sub(" ", s)
        m = _TR_COMMENTARY_RE.search(s)
        if m and len(s[:m.start()].strip()) >= MIN_TRANSLATION_CHARS:
            s = s[:m.start()]
    return re.sub(r"[ \t]+", " ", s).strip()
