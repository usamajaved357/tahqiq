from sqlalchemy import ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class Surah(Base):
    __tablename__ = "surahs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    number: Mapped[int] = mapped_column(Integer, unique=True, nullable=False)
    name_ar: Mapped[str] = mapped_column(Text, nullable=False)
    name_en: Mapped[str] = mapped_column(Text, nullable=False)
    revelation_type: Mapped[str | None] = mapped_column(Text)


class Ayah(Base):
    __tablename__ = "ayahs"
    __table_args__ = (UniqueConstraint("surah_id", "ayah_number"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    surah_id: Mapped[int] = mapped_column(ForeignKey("surahs.id"))
    ayah_number: Mapped[int] = mapped_column(Integer, nullable=False)
    text_ar: Mapped[str] = mapped_column(Text, nullable=False)  # Uthmani, for display
    # standard orthography (Tanzil simple-clean), for search only
    text_ar_search: Mapped[str | None] = mapped_column(Text)
    juz: Mapped[int | None] = mapped_column(Integer)
    page: Mapped[int | None] = mapped_column(Integer)


class QuranEdition(Base):
    """Who wrote a translation / tafsir / word list / topic index, and where our copy came from."""

    __tablename__ = "quran_editions"
    __table_args__ = (UniqueConstraint("source", "source_key"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    kind: Mapped[str] = mapped_column(Text, nullable=False)  # translation, transliteration, tafsir, words, topics
    language_code: Mapped[str] = mapped_column(String(8), nullable=False)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    author: Mapped[str | None] = mapped_column(Text)
    source: Mapped[str] = mapped_column(Text, nullable=False)
    source_key: Mapped[str] = mapped_column(Text, nullable=False)
    note: Mapped[str | None] = mapped_column(Text)


class Translation(Base):
    __tablename__ = "translations"
    __table_args__ = (UniqueConstraint("ayah_id", "translator"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    ayah_id: Mapped[int] = mapped_column(ForeignKey("ayahs.id"))
    translator: Mapped[str] = mapped_column(Text, nullable=False)
    language_code: Mapped[str] = mapped_column(String(8), nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    # the ayah the source files this text under, when that is not this ayah
    source_ref: Mapped[str | None] = mapped_column(Text)
    edition_id: Mapped[int | None] = mapped_column(ForeignKey("quran_editions.id"), index=True)


class Tafsir(Base):
    __tablename__ = "tafsirs"
    __table_args__ = (UniqueConstraint("ayah_id", "source_name", "language_code"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    ayah_id: Mapped[int] = mapped_column(ForeignKey("ayahs.id"))
    source_name: Mapped[str] = mapped_column(Text, nullable=False)
    language_code: Mapped[str] = mapped_column(String(8), nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    # the ayah the source files this text under, when that is not this ayah
    source_ref: Mapped[str | None] = mapped_column(Text)
    edition_id: Mapped[int | None] = mapped_column(ForeignKey("quran_editions.id"), index=True)


class TafsirAyah(Base):
    """Every ayah a comment covers (one comment often covers a passage), its own ayah included."""

    __tablename__ = "tafsir_ayahs"

    tafsir_id: Mapped[int] = mapped_column(ForeignKey("tafsirs.id", ondelete="CASCADE"), primary_key=True)
    ayah_id: Mapped[int] = mapped_column(ForeignKey("ayahs.id"), primary_key=True, index=True)


class QuranWord(Base):
    """Word by word. Editions split the ayah differently, so positions compare only within one edition."""

    __tablename__ = "quran_words"
    __table_args__ = (UniqueConstraint("ayah_id", "edition_id", "position"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    edition_id: Mapped[int] = mapped_column(ForeignKey("quran_editions.id"), nullable=False)
    ayah_id: Mapped[int] = mapped_column(ForeignKey("ayahs.id"), nullable=False)
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    text_ar: Mapped[str] = mapped_column(Text, nullable=False)
    translation: Mapped[str | None] = mapped_column(Text)
    transliteration: Mapped[str | None] = mapped_column(Text)


class QuranTopic(Base):
    """Subject index as the source gives it. For browsing only; search never narrows by topic."""

    __tablename__ = "quran_topics"
    __table_args__ = (UniqueConstraint("edition_id", "topic", "sub_topic"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    edition_id: Mapped[int] = mapped_column(ForeignKey("quran_editions.id"), nullable=False)
    topic: Mapped[str] = mapped_column(Text, nullable=False)
    sub_topic: Mapped[str] = mapped_column(Text, nullable=False)


class QuranTopicAyah(Base):
    __tablename__ = "quran_topic_ayahs"

    topic_id: Mapped[int] = mapped_column(ForeignKey("quran_topics.id", ondelete="CASCADE"), primary_key=True)
    ayah_id: Mapped[int] = mapped_column(ForeignKey("ayahs.id"), primary_key=True, index=True)
