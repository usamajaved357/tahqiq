from dataclasses import dataclass, field

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.arabic import has_arabic
from app.repositories.sql_text import arabic_keyword_search, english_keyword_search

# The English translation we show and embed. The others are searched as their own list.
MAIN_ENGLISH = "Saheeh International"


@dataclass
class AyahRecord:
    id: int
    surah_number: int
    surah_name_ar: str
    surah_name_en: str
    ayah_number: int
    text_ar: str
    translations: dict[str, tuple[str, str]] = field(default_factory=dict)  # lang -> (translator, text)


class AyahRepository:
    """Quran ayahs + translations (primary DB)."""

    def __init__(self, session: Session):
        self.session = session

    def get_many(self, ids: list[int], languages: list[str]) -> dict[int, AyahRecord]:
        if not ids:
            return {}
        rows = self.session.execute(
            text(
                "SELECT a.id, s.number, s.name_ar, s.name_en, a.ayah_number, a.text_ar "
                "FROM ayahs a JOIN surahs s ON s.id = a.surah_id WHERE a.id = ANY(:ids)"
            ),
            {"ids": list(ids)},
        ).all()
        out = {r.id: AyahRecord(r.id, r.number, r.name_ar, r.name_en, r.ayah_number, r.text_ar) for r in rows}
        for t in self.session.execute(
            text(
                "SELECT ayah_id, language_code, translator, text FROM translations "
                "WHERE ayah_id = ANY(:ids) AND language_code = ANY(:langs) AND btrim(text) <> '' ORDER BY id"
            ),
            {"ids": list(ids), "langs": list(languages)},
        ):
            out[t.ayah_id].translations.setdefault(t.language_code, (t.translator, t.text))
        return out

    def surah_names(self) -> dict[int, list[str]]:
        return {r.number: [r.name_en, r.name_ar] for r in self.session.execute(text("SELECT number, name_en, name_ar FROM surahs"))}

    def find_ids(self, surah: int, ayah_from: int | None, ayah_to: int | None, max_ayahs: int) -> list[int]:
        lo, hi = (ayah_from, ayah_to) if ayah_from else (1, 10_000)
        return [r.id for r in self.session.execute(
            text("SELECT a.id FROM ayahs a JOIN surahs s ON s.id = a.surah_id WHERE s.number = :s "
                 "AND a.ayah_number BETWEEN :lo AND :hi ORDER BY a.ayah_number LIMIT :k"),
            {"s": surah, "lo": lo, "hi": hi, "k": max_ayahs},
        )]

    def keyword_search(self, query: str, limit: int) -> list[int]:
        """Arabic: every query word in the (normalized) Arabic text, the exact
        phrase first, filled up by rarity-weighted any-word matches.
        Otherwise: English full-text search, rare words weighted (see sql_text)."""
        if has_arabic(query):
            # standard-orthography text: Uthmani text_ar never matches typed Arabic
            return arabic_keyword_search(self.session, "ayahs a", "a.id", "coalesce(a.text_ar_search, a.text_ar)", query, limit)
        return english_keyword_search(self.session, "translations", "ayah_id", query, limit,
                                      only=f"t.translator = '{MAIN_ENGLISH}'")

    def keyword_search_other_english(self, query: str, limit: int) -> list[int]:
        """The same search over the other English translations: another translator's word
        ("usury", "veils") finds ayahs the main one words differently. A separate list,
        because mixing them in one ranking let a word that means something else in one
        translation push good matches of the main one out."""
        if has_arabic(query):
            return []
        return english_keyword_search(self.session, "translations", "ayah_id", query, limit,
                                      only=f"t.translator <> '{MAIN_ENGLISH}'")
