from typing import Literal

from pydantic import BaseModel, Field

GradeCategory = Literal["sahih", "hasan", "da_if", "mawdu", "ungraded"]


class SearchRequest(BaseModel):
    query: str = Field(min_length=1, max_length=500)
    language: str = "en"
    # None = every grade, graded or not; the app never narrows on its own
    grade_filter: list[GradeCategory] | None = None


class Grading(BaseModel):
    grader: str
    grade: str
    category: str | None
    language: str = "en"  # language the grading is written in


class AyahOut(BaseModel):
    ayah_id: int
    surah: int
    ayah: int
    surah_name_ar: str
    surah_name_en: str
    text_ar: str
    translation: str | None
    translation_language: str | None
    translator: str | None
    score: float
    matched_by: list[str]


class HadithVersionOut(BaseModel):
    hadith_id: int
    collection: str
    collection_ar: str | None
    book_number: int | None
    book_name: str | None
    hadith_number: str
    text_ar: str
    translation: str | None
    translation_language: str | None
    gradings: list[Grading]
    verification_status: str
    direct_hit: bool
    score: float
    matched_by: list[str]
    collection_slug: str
    kind: str  # "primary" | "compilation" (quotes the books; shown inside their report)
    book_label: str | None


class HadithGroupOut(BaseModel):
    """One report, each book's version with its own citation and gradings."""
    versions: list[HadithVersionOut]
    score: float


class SearchResponse(BaseModel):
    query: str
    language: str
    grade_filter: list[str] | None
    answer: str | None  # Phase 4 (generation) — None until then
    quran: list[AyahOut]
    hadith: list[HadithGroupOut]
    searched_as: list[str] = []  # the phrases searched when the query was rewritten (Roman Urdu)
