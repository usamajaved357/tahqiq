import re
from dataclasses import dataclass, field

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.arabic import has_arabic
from app.repositories.sql_text import arabic_keyword_search, english_keyword_search, arabic_phrase_search


@dataclass(frozen=True)
class GradingRecord:
    grader: str                      # English name (graders.name_en), else as stored
    grade: str                       # verbatim (stray brackets removed)
    language: str = "en"             # language the grading is written in (en/ar)
    category: str | None = None      # sahih/hasan/da_if/mawdu, None = no verdict
    grader_ar: str | None = None
    grader_id: int | None = None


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
    gradings: list[GradingRecord] = field(default_factory=list)
    collection_slug: str = ""
    kind: str = "primary"            # primary | compilation
    book_label: str | None = None    # sunnah.com book label ("introduction", "8b")
    sources: list[int] = field(default_factory=list)   # compilation entry -> the hadith it quotes
    cited_in: list[int] = field(default_factory=list)  # hadith -> compilation entries quoting it


# Which numbering a typed citation is read in, per collection, best first.
# sunnah.com's numbers are the app's numbering; Musnad Ahmad and al-Kubra use
# the Risala edition's. `fawazahmed0` (the old numbers) is only a fallback:
# for Muslim it is a different sequence ("Muslim 394" there is not Abd
# al-Baqi 394), so it must never win over a sunnah.com match.
PRIMARY_SCHEMES = {
    "ahmad": ["risala", "sunnah", "thulathiyyat"],
    "nasai_kubra": ["risala"],
}
DEFAULT_SCHEMES = ["sunnah", "sunnah_original"]
# Bukhari 1162-1171: Fath al-Bari's numbers name other hadith than
# sunnah.com's; a citation there may mean either, so both are returned
# (sunnah.com's first).
ALSO_SCHEMES = ["fath_al_bari"]
FALLBACK_SCHEMES = ["fawazahmed0"]

_NUM = re.compile(r"^(\d{1,5})\s?([a-z])?$")


class HadithRepository:
    """Hadith rows with their collection/book, translations, every attributed
    grading (both languages) and compilation links (hadith DB)."""

    def __init__(self, session: Session):
        self.session = session

    def get_many(self, ids: list[int], languages: list[str]) -> dict[int, HadithRecord]:
        if not ids:
            return {}
        rows = self.session.execute(
            text(
                "SELECT h.id, c.name, c.name_ar AS c_ar, c.slug, c.kind, b.book_number, b.book_label, "
                "b.name_en, b.name_ar, h.hadith_number, h.text_ar, h.related_hadith_ids, h.verification_status "
                "FROM hadiths h JOIN hadith_books b ON b.id = h.book_id "
                "JOIN hadith_collections c ON c.id = b.collection_id WHERE h.id = ANY(:ids)"
            ),
            {"ids": list(ids)},
        ).all()
        out = {
            r.id: HadithRecord(r.id, r.name, r.c_ar, r.book_number, r.name_en, r.name_ar, r.hadith_number,
                               r.text_ar or "", list(r.related_hadith_ids or []), r.verification_status,
                               collection_slug=r.slug or "", kind=r.kind or "primary", book_label=r.book_label)
            for r in rows
        }
        for t in self.session.execute(
            text("SELECT hadith_id, language_code, text FROM hadith_translations "
                 "WHERE hadith_id = ANY(:ids) AND language_code = ANY(:langs) AND btrim(text) <> ''"),
            {"ids": list(ids), "langs": list(languages)},
        ):
            out[t.hadith_id].translations[t.language_code] = t.text
        for g in self.session.execute(
            text("SELECT g.hadith_id, coalesce(gr.name_en, g.grader_name) AS grader, gr.name_ar AS grader_ar, "
                 "g.grader_id, coalesce(g.grade_text, g.grade) AS grade, coalesce(g.language, 'en') AS language, "
                 "g.category FROM hadith_gradings g LEFT JOIN graders gr ON gr.id = g.grader_id "
                 "WHERE g.hadith_id = ANY(:ids) ORDER BY g.hadith_id, g.language, g.position, g.id"),
            {"ids": list(ids)},
        ):
            out[g.hadith_id].gradings.append(
                GradingRecord(g.grader, g.grade, g.language, g.category, g.grader_ar, g.grader_id))
        for s in self.session.execute(
            text("SELECT hadith_id, source_hadith_id FROM hadith_sources "
                 "WHERE hadith_id = ANY(:ids) OR source_hadith_id = ANY(:ids) ORDER BY id"),
            {"ids": list(ids)},
        ):
            if s.hadith_id in out:
                out[s.hadith_id].sources.append(s.source_hadith_id)
            if s.source_hadith_id in out:
                out[s.source_hadith_id].cited_in.append(s.hadith_id)
        return out

    def keyword_search(self, query: str, limit: int) -> list[int]:
        """Arabic: every query word in the normalized Arabic text (exact phrase,
        then shorter texts — the focused report before the long composite),
        filled up by rarity-weighted any-word matches. Otherwise: English
        full-text search, rare words weighted (see sql_text)."""
        if has_arabic(query):
            return arabic_keyword_search(self.session, "hadiths h", "h.id", "h.text_ar", query, limit)
        return english_keyword_search(self.session, "hadith_translations", "hadith_id", query, limit)

    def phrase_search(self, phrase: str, limit: int) -> list[int]:
        """Hadith whose Arabic contains this exact wording (see arabic_phrase_search)."""
        return arabic_phrase_search(self.session, "hadiths h", "h.id", "h.text_ar", phrase, limit)

    def find_by_number(self, collection_slug: str, number: str) -> list[tuple[int, str]]:
        """Hadith a typed citation names, best first, as (id, scheme).

        "8" also finds the lettered labels under that printed number
        ("8 a", "8 b" — one number in Abd al-Baqi's Muslim) when no label is
        exactly "8"; "8a" / "8 a" find the label either way it is written.
        """
        m = _NUM.match(number.strip().lower())
        if not m:
            return []
        digits, letter = m.groups()
        exact = [f"{digits} {letter}", f"{digits}{letter}"] if letter else [digits]
        rows = self.session.execute(
            text("SELECT n.hadith_id, n.scheme, n.number FROM hadith_numbers n "
                 "JOIN hadith_collections c ON c.id = n.collection_id "
                 "WHERE c.slug = :c AND (n.number = ANY(:exact) OR n.number ~ :lettered) "
                 "ORDER BY n.number, n.hadith_id"),
            {"c": collection_slug, "exact": exact, "lettered": f"^{digits} ?[a-z]$"},
        ).all()
        found = pick_citation(rows, collection_slug, exact)
        if not found and letter:  # "Bukhari 5 a…": the letter was not part of the number
            return self.find_by_number(collection_slug, digits)
        return found


def pick_citation(rows, collection_slug: str, exact: list[str]) -> list[tuple[int, str]]:
    """rows: (hadith_id, scheme, number). Pure — the lookup's ranking rules."""
    bare = len(exact) == 1  # no letter typed

    def best(schemes):
        for scheme in schemes:
            hits = [r for r in rows if r[1] == scheme]
            same = [r for r in hits if r[2] in exact]
            if same:
                return [(r[0], scheme) for r in same]
            if hits and bare:  # only lettered labels under this number: all of them
                return [(r[0], scheme) for r in hits]
        return []

    out = best(PRIMARY_SCHEMES.get(collection_slug, DEFAULT_SCHEMES))
    if out:
        seen = {i for i, _ in out}
        out += [(r[0], r[1]) for r in rows if r[1] in ALSO_SCHEMES and r[2] in exact and r[0] not in seen]
    else:
        out = [(r[0], r[1]) for r in rows if r[1] in FALLBACK_SCHEMES and r[2] in exact]
    return list(dict.fromkeys(out))
