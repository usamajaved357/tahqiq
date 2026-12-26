"""Reading material: Sirah, prophets, Companions, wives of the Prophet, duas, kalimas, names.

Not Quran and not hadith: search does not read these tables. Most of it names no
author and no source (Article.note). A citation inside it links to our own ayah or
hadith; show that text, not the wording quoted here, which is often a rough
machine translation."""
from sqlalchemy import CheckConstraint, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class Article(Base):
    __tablename__ = "articles"
    __table_args__ = (UniqueConstraint("section", "slug"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    section: Mapped[str] = mapped_column(Text, nullable=False)  # sirah, prophets, companions, wives
    slug: Mapped[str] = mapped_column(Text, nullable=False)
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    source: Mapped[str] = mapped_column(Text, nullable=False)
    source_key: Mapped[str] = mapped_column(Text, nullable=False)
    note: Mapped[str | None] = mapped_column(Text)


class ArticleBlock(Base):
    """An article is its blocks in order, per language; position 0 is the title."""

    __tablename__ = "article_blocks"
    __table_args__ = (UniqueConstraint("article_id", "language_code", "position"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    article_id: Mapped[int] = mapped_column(ForeignKey("articles.id", ondelete="CASCADE"), nullable=False)
    language_code: Mapped[str] = mapped_column(String(8), nullable=False)
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    kind: Mapped[str] = mapped_column(Text, nullable=False)  # title, heading, paragraph, point, citation
    level: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")  # headings: 1, 2, 3
    label: Mapped[str | None] = mapped_column(Text)  # a point's title; a citation's type ("Quranic Narrative")
    text: Mapped[str] = mapped_column(Text, nullable=False)


class ArticleCitation(Base):
    __tablename__ = "article_citations"
    __table_args__ = (CheckConstraint("num_nonnulls(ayah_id, hadith_id) = 1", name="ck_article_citations_one_target"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    block_id: Mapped[int] = mapped_column(ForeignKey("article_blocks.id", ondelete="CASCADE"), nullable=False, index=True)
    ayah_id: Mapped[int | None] = mapped_column(ForeignKey("ayahs.id"), index=True)
    hadith_id: Mapped[int | None] = mapped_column(ForeignKey("hadiths.id"), index=True)
    reference: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False)  # matches, unconfirmed


class DuaSection(Base):
    __tablename__ = "dua_sections"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    position: Mapped[int] = mapped_column(Integer, nullable=False, unique=True)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    source: Mapped[str] = mapped_column(Text, nullable=False)
    source_file: Mapped[str | None] = mapped_column(Text)


class Dua(Base):
    """reference_status: what checking the reference against our own Quran and hadith showed.
    confirmed: the text is where the reference says (for "Vol./Pg." references: in that book).
    similar: that book has it in slightly different words, at reference_checked.
    corrected: the right book (or the Quran) but the wrong number; reference_checked has the right one.
    found_elsewhere: these words are in reference_checked, and not in the book it is credited to
    (or that is a book we do not hold).
    not_found: not in any book we hold. not_tested: too short to tell.
    Show reference_given as a source only when the status is confirmed."""

    __tablename__ = "duas"
    __table_args__ = (UniqueConstraint("section_id", "position"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    section_id: Mapped[int] = mapped_column(ForeignKey("dua_sections.id"), nullable=False)
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    title: Mapped[str | None] = mapped_column(Text)
    text_ar: Mapped[str] = mapped_column(Text, nullable=False)
    transliteration: Mapped[str | None] = mapped_column(Text)
    recommended_use: Mapped[str | None] = mapped_column(Text)
    also_recommended_for: Mapped[str | None] = mapped_column(Text)
    reference_given: Mapped[str] = mapped_column(Text, nullable=False)
    reference_status: Mapped[str] = mapped_column(Text, nullable=False)
    reference_checked: Mapped[str | None] = mapped_column(Text)


class DuaTranslation(Base):
    __tablename__ = "dua_translations"
    __table_args__ = (UniqueConstraint("dua_id", "language_code"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    dua_id: Mapped[int] = mapped_column(ForeignKey("duas.id", ondelete="CASCADE"), nullable=False)
    language_code: Mapped[str] = mapped_column(String(8), nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    source: Mapped[str | None] = mapped_column(Text)


class DuaSource(Base):
    """The ayahs or hadith in our own text that contain the dua."""

    __tablename__ = "dua_sources"
    __table_args__ = (CheckConstraint("num_nonnulls(ayah_id, hadith_id) = 1", name="ck_dua_sources_one_target"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    dua_id: Mapped[int] = mapped_column(ForeignKey("duas.id", ondelete="CASCADE"), nullable=False, index=True)
    ayah_id: Mapped[int | None] = mapped_column(ForeignKey("ayahs.id"), index=True)
    hadith_id: Mapped[int | None] = mapped_column(ForeignKey("hadiths.id"), index=True)


class Kalima(Base):
    __tablename__ = "kalimas"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    position: Mapped[int] = mapped_column(Integer, nullable=False, unique=True)
    slug: Mapped[str] = mapped_column(Text, nullable=False)
    text_ar: Mapped[str] = mapped_column(Text, nullable=False)
    transliteration: Mapped[str | None] = mapped_column(Text)
    names: Mapped[dict] = mapped_column(JSONB, nullable=False)  # language -> text, here and below
    translations: Mapped[dict] = mapped_column(JSONB, nullable=False)
    source: Mapped[str] = mapped_column(Text, nullable=False)


class AllahName(Base):
    __tablename__ = "allah_names"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    number: Mapped[int] = mapped_column(Integer, nullable=False, unique=True)
    name_ar: Mapped[str] = mapped_column(Text, nullable=False)
    transliteration: Mapped[str | None] = mapped_column(Text)
    meanings: Mapped[dict] = mapped_column(JSONB, nullable=False)
    source: Mapped[str] = mapped_column(Text, nullable=False)


class BabyName(Base):
    __tablename__ = "baby_names"
    __table_args__ = (UniqueConstraint("gender", "position"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    gender: Mapped[str] = mapped_column(Text, nullable=False)  # boy, girl
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    name_ar: Mapped[str] = mapped_column(Text, nullable=False)
    transliteration: Mapped[str] = mapped_column(Text, nullable=False)
    meanings: Mapped[dict] = mapped_column(JSONB, nullable=False)
    source: Mapped[str] = mapped_column(Text, nullable=False)
