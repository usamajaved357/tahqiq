from sqlalchemy import ARRAY, Boolean, Float, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base

# Schema after migration a7c4e2d91b30 (sunnah.com migration, docs/SUNNAH_MIGRATION.md).
# hadith_number is the printed label exactly as the source writes it ("8 a",
# "3722, 3723"); hadith_numbers holds every other numbering a citation may use.


class HadithCollection(Base):
    __tablename__ = "hadith_collections"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    name_ar: Mapped[str | None] = mapped_column(Text)
    total_hadith: Mapped[int | None] = mapped_column(Integer)
    slug: Mapped[str | None] = mapped_column(Text, unique=True)
    kind: Mapped[str] = mapped_column(Text, nullable=False, default="primary")  # primary | compilation
    source: Mapped[str | None] = mapped_column(Text)


class HadithBook(Base):
    __tablename__ = "hadith_books"
    __table_args__ = (
        UniqueConstraint("collection_id", "book_number"),
        UniqueConstraint("collection_id", "book_label"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    collection_id: Mapped[int] = mapped_column(ForeignKey("hadith_collections.id"))
    book_number: Mapped[int | None] = mapped_column(Integer)
    book_label: Mapped[str | None] = mapped_column(Text)  # "introduction", "35b"
    position: Mapped[int | None] = mapped_column(Integer)
    name_en: Mapped[str | None] = mapped_column(Text)
    name_ar: Mapped[str | None] = mapped_column(Text)


class HadithChapter(Base):
    __tablename__ = "hadith_chapters"
    __table_args__ = (UniqueConstraint("book_id", "chapter_key"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    book_id: Mapped[int] = mapped_column(ForeignKey("hadith_books.id", ondelete="CASCADE"), nullable=False)
    chapter_key: Mapped[str] = mapped_column(Text, nullable=False)
    number_en: Mapped[str | None] = mapped_column(Text)
    number_ar: Mapped[str | None] = mapped_column(Text)
    title_en: Mapped[str | None] = mapped_column(Text)
    title_ar: Mapped[str | None] = mapped_column(Text)
    intro_en: Mapped[str | None] = mapped_column(Text)
    intro_ar: Mapped[str | None] = mapped_column(Text)
    ending_en: Mapped[str | None] = mapped_column(Text)
    ending_ar: Mapped[str | None] = mapped_column(Text)
    position: Mapped[int | None] = mapped_column(Integer)


class Hadith(Base):
    __tablename__ = "hadiths"
    __table_args__ = (UniqueConstraint("collection_id", "hadith_number", "number_occurrence"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    collection_id: Mapped[int] = mapped_column(ForeignKey("hadith_collections.id"), nullable=False)
    book_id: Mapped[int] = mapped_column(ForeignKey("hadith_books.id"))
    chapter_id: Mapped[int | None] = mapped_column(ForeignKey("hadith_chapters.id"))
    hadith_number: Mapped[str] = mapped_column(Text, nullable=False)
    number_occurrence: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    book_sequence: Mapped[int | None] = mapped_column(Integer)
    text_ar: Mapped[str | None] = mapped_column(Text)
    matn_ar: Mapped[str | None] = mapped_column(Text)
    narrator_chain: Mapped[str | None] = mapped_column(Text)
    topic_tags: Mapped[list[str] | None] = mapped_column(ARRAY(Text))
    related_hadith_ids: Mapped[list[int] | None] = mapped_column(ARRAY(Integer))
    source_dataset: Mapped[str] = mapped_column(Text, nullable=False)
    source_ref: Mapped[str | None] = mapped_column(Text)  # sunnah.com Arabic URN
    source_note: Mapped[str | None] = mapped_column(Text)
    verification_status: Mapped[str] = mapped_column(Text, default="unverified")


class HadithNumber(Base):
    __tablename__ = "hadith_numbers"
    __table_args__ = (UniqueConstraint("hadith_id", "scheme", "number"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    hadith_id: Mapped[int] = mapped_column(ForeignKey("hadiths.id", ondelete="CASCADE"), nullable=False)
    collection_id: Mapped[int] = mapped_column(ForeignKey("hadith_collections.id"), nullable=False)
    scheme: Mapped[str] = mapped_column(Text, nullable=False)  # sunnah, risala, fawazahmed0, sunnah_original, in_book
    number: Mapped[str] = mapped_column(Text, nullable=False)
    is_primary: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)


class Grader(Base):
    __tablename__ = "graders"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name_en: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    name_ar: Mapped[str | None] = mapped_column(Text)
    note: Mapped[str | None] = mapped_column(Text)


class HadithGrading(Base):
    __tablename__ = "hadith_gradings"
    __table_args__ = (UniqueConstraint("hadith_id", "language", "position"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    hadith_id: Mapped[int] = mapped_column(ForeignKey("hadiths.id"))
    grader_id: Mapped[int | None] = mapped_column(ForeignKey("graders.id"))
    grader_name: Mapped[str] = mapped_column(Text, nullable=False)  # as the source writes it
    language: Mapped[str] = mapped_column(String(8), nullable=False, default="en")
    position: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    grade: Mapped[str] = mapped_column(Text, nullable=False)  # verbatim
    grade_text: Mapped[str | None] = mapped_column(Text)  # stray brackets removed
    category: Mapped[str | None] = mapped_column(Text)  # sahih | hasan | da_if | mawdu
    source: Mapped[str | None] = mapped_column(Text)
    source_work: Mapped[str | None] = mapped_column(Text)
    note: Mapped[str | None] = mapped_column(Text)


class HadithTranslation(Base):
    __tablename__ = "hadith_translations"
    __table_args__ = (UniqueConstraint("hadith_id", "language_code"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    hadith_id: Mapped[int] = mapped_column(ForeignKey("hadiths.id"))
    language_code: Mapped[str] = mapped_column(String(8), nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    source: Mapped[str | None] = mapped_column(Text)
    heading: Mapped[str | None] = mapped_column(Text)  # chapter heading as given with this translation


class HadithSource(Base):
    """A compilation entry (Riyad as-Salihin, Mishkat, ...) -> the hadith it quotes."""

    __tablename__ = "hadith_sources"
    __table_args__ = (UniqueConstraint("hadith_id", "source_hadith_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    hadith_id: Mapped[int] = mapped_column(ForeignKey("hadiths.id", ondelete="CASCADE"), nullable=False)
    source_hadith_id: Mapped[int] = mapped_column(ForeignKey("hadiths.id", ondelete="CASCADE"), nullable=False)
    method: Mapped[str] = mapped_column(Text, nullable=False)  # sunnah_link | reference_text | text_match
    score: Mapped[float | None] = mapped_column(Float)
    reviewed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    note: Mapped[str | None] = mapped_column(Text)


class Narrator(Base):
    __tablename__ = "narrators"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    sunnah_id: Mapped[int | None] = mapped_column(Integer, unique=True)
    name_ar: Mapped[str] = mapped_column(Text, nullable=False)
    name_en: Mapped[str | None] = mapped_column(Text)


class HadithNarrator(Base):
    __tablename__ = "hadith_narrators"

    hadith_id: Mapped[int] = mapped_column(ForeignKey("hadiths.id", ondelete="CASCADE"), primary_key=True)
    position: Mapped[int] = mapped_column(Integer, primary_key=True)
    narrator_id: Mapped[int | None] = mapped_column(ForeignKey("narrators.id"))
    role: Mapped[str] = mapped_column(Text, nullable=False)  # first | chain | sahabi
    name_in_text: Mapped[str | None] = mapped_column(Text)


class HadithQuranRef(Base):
    __tablename__ = "hadith_quran_refs"
    __table_args__ = (UniqueConstraint("hadith_id", "surah", "ayah_start", "ayah_end"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    hadith_id: Mapped[int] = mapped_column(ForeignKey("hadiths.id", ondelete="CASCADE"), nullable=False)
    surah: Mapped[int] = mapped_column(Integer, nullable=False)
    ayah_start: Mapped[int] = mapped_column(Integer, nullable=False)
    ayah_end: Mapped[int] = mapped_column(Integer, nullable=False)
    found_by: Mapped[str | None] = mapped_column(Text)
