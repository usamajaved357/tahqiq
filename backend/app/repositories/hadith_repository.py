from dataclasses import dataclass, field

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.arabic import has_arabic
from app.repositories.sql_text import arabic_keyword_search, english_keyword_search


@dataclass
class HadithRecord:
    id: int
    collection: str
    collection_ar: str | None
    book_number: int | None
    book_name_en: str | None
    book_name_ar: str | None
    hadith_number: str
    text_ar: str
    related_ids: list[int]
    verification_status: str
    translations: dict[str, str] = field(default_factory=dict)  # lang -> text
    gradings: list[tuple[str, str]] = field(default_factory=list)  # (grader, grade)


class HadithRepository:
    """Hadith rows with their collection/book, translations and every
    attributed grading (hadith DB)."""

    def __init__(self, session: Session):
        self.session = session

    def get_many(self, ids: list[int], languages: list[str]) -> dict[int, HadithRecord]:
        if not ids:
            return {}
        rows = self.session.execute(
            text(
                "SELECT h.id, c.name, c.name_ar AS c_ar, b.book_number, b.name_en, b.name_ar, h.hadith_number, "
                "h.text_ar, h.related_hadith_ids, h.verification_status "
                "FROM hadiths h JOIN hadith_books b ON b.id = h.book_id "
                "JOIN hadith_collections c ON c.id = b.collection_id WHERE h.id = ANY(:ids)"
            ),
            {"ids": list(ids)},
        ).all()
        out = {
            r.id: HadithRecord(r.id, r.name, r.c_ar, r.book_number, r.name_en, r.name_ar, r.hadith_number,
                               r.text_ar or "", list(r.related_hadith_ids or []), r.verification_status)
            for r in rows
        }
        for t in self.session.execute(
            text("SELECT hadith_id, language_code, text FROM hadith_translations "
                 "WHERE hadith_id = ANY(:ids) AND language_code = ANY(:langs) AND btrim(text) <> ''"),
            {"ids": list(ids), "langs": list(languages)},
        ):
            out[t.hadith_id].translations[t.language_code] = t.text
        for g in self.session.execute(
            text("SELECT hadith_id, grader_name, grade FROM hadith_gradings WHERE hadith_id = ANY(:ids) ORDER BY id"),
            {"ids": list(ids)},
        ):
            out[g.hadith_id].gradings.append((g.grader_name, g.grade))
        return out

    def keyword_search(self, query: str, limit: int) -> list[int]:
        """Arabic: every query word in the normalized Arabic text (exact phrase,
        then shorter texts — the focused report before the long composite),
        filled up by rarity-weighted any-word matches. Otherwise: English
        full-text search, rare words weighted (see sql_text)."""
        if has_arabic(query):
            return arabic_keyword_search(self.session, "hadiths h", "h.id", "h.text_ar", query, limit)
        return english_keyword_search(self.session, "hadith_translations", "hadith_id", query, limit)


    def find_by_number(self, collection: str, number: str) -> int | None:
        return self.session.execute(
            text("SELECT h.id FROM hadiths h JOIN hadith_books b ON b.id = h.book_id "
                 "JOIN hadith_collections c ON c.id = b.collection_id "
                 "WHERE c.name = :c AND h.hadith_number = :n ORDER BY h.id LIMIT 1"),
            {"c": collection, "n": number},
        ).scalar()
