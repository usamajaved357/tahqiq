"""hadith: sunnah.com schema (numbers, chapters, graders, sources, narrators)

Revision ID: a7c4e2d91b30
Revises: 3b8e61d0f4a2
Create Date: 2026-12-17

Schema for the sunnah.com migration (docs/SUNNAH_MIGRATION.md, "H6 design"):

* hadith numbers are the printed label exactly as the source writes it
  ("8 a", "3722, 3723"); some labels are shared by several narrations, so
  uniqueness is (collection, label, number_occurrence). `hadith_numbers`
  stores every other numbering a citation may use.
* gradings carry language, position, category and a `graders` row, so the
  same scholar's verdict can be shown in Arabic and English.
* `hadith_chapters`, `narrators` + `hadith_narrators`, `hadith_quran_refs`
  keep structure sunnah.com provides; `hadith_sources` links a compilation
  entry (Riyad as-Salihin, Mishkat, ...) to the hadith it quotes.

Additive except two unique constraints, which are replaced. Existing rows are
backfilled (collection_id, number_occurrence, grading position) so the
migration also runs on the current hadith database.
"""
from typing import Sequence, Union

from alembic import op

revision: str = "a7c4e2d91b30"
down_revision: Union[str, Sequence[str], None] = "3b8e61d0f4a2"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


UPGRADE = [
    # collections: stable slug (sunnah.com's collection name) and kind
    """ALTER TABLE hadith_collections
         ADD COLUMN slug text,
         ADD COLUMN kind text NOT NULL DEFAULT 'primary',
         ADD COLUMN source text""",
    "ALTER TABLE hadith_collections ADD CONSTRAINT hadith_collections_slug_key UNIQUE (slug)",
    """ALTER TABLE hadith_collections ADD CONSTRAINT hadith_collections_kind_check
         CHECK (kind IN ('primary', 'compilation'))""",

    # books: sunnah.com book labels are not all integers ("introduction", "35b")
    "ALTER TABLE hadith_books ADD COLUMN book_label text, ADD COLUMN position integer",
    "UPDATE hadith_books SET book_label = book_number::text, position = book_number",
    """ALTER TABLE hadith_books
         ADD CONSTRAINT hadith_books_collection_id_book_label_key UNIQUE (collection_id, book_label)""",

    """CREATE TABLE hadith_chapters (
         id serial PRIMARY KEY,
         book_id integer NOT NULL REFERENCES hadith_books(id) ON DELETE CASCADE,
         chapter_key text NOT NULL,
         number_en text, number_ar text,
         title_en text, title_ar text,
         intro_en text, intro_ar text,
         ending_en text, ending_ar text,
         position integer,
         UNIQUE (book_id, chapter_key))""",

    # hadiths
    """ALTER TABLE hadiths
         ADD COLUMN collection_id integer REFERENCES hadith_collections(id),
         ADD COLUMN chapter_id integer REFERENCES hadith_chapters(id),
         ADD COLUMN number_occurrence integer NOT NULL DEFAULT 1,
         ADD COLUMN book_sequence integer,
         ADD COLUMN source_ref text,
         ADD COLUMN matn_ar text,
         ADD COLUMN source_note text""",
    "UPDATE hadiths h SET collection_id = b.collection_id FROM hadith_books b WHERE b.id = h.book_id",
    "ALTER TABLE hadiths ALTER COLUMN collection_id SET NOT NULL",
    """UPDATE hadiths h SET number_occurrence = r.n
         FROM (SELECT id, row_number() OVER (PARTITION BY collection_id, hadith_number ORDER BY id) AS n
               FROM hadiths) r
        WHERE r.id = h.id AND r.n > 1""",
    "ALTER TABLE hadiths DROP CONSTRAINT hadiths_book_id_hadith_number_key",
    """ALTER TABLE hadiths ADD CONSTRAINT hadiths_collection_id_hadith_number_occurrence_key
         UNIQUE (collection_id, hadith_number, number_occurrence)""",
    """CREATE UNIQUE INDEX hadiths_source_ref_key ON hadiths (source_dataset, source_ref)
         WHERE source_ref IS NOT NULL""",
    "CREATE INDEX hadiths_book_id_idx ON hadiths (book_id)",
    "CREATE INDEX hadiths_chapter_id_idx ON hadiths (chapter_id)",

    # every numbering a citation may use
    """CREATE TABLE hadith_numbers (
         id serial PRIMARY KEY,
         hadith_id integer NOT NULL REFERENCES hadiths(id) ON DELETE CASCADE,
         collection_id integer NOT NULL REFERENCES hadith_collections(id),
         scheme text NOT NULL,
         number text NOT NULL,
         is_primary boolean NOT NULL DEFAULT false,
         UNIQUE (hadith_id, scheme, number))""",
    "CREATE INDEX hadith_numbers_lookup_idx ON hadith_numbers (collection_id, number)",

    # graders and gradings
    """CREATE TABLE graders (
         id serial PRIMARY KEY,
         name_en text NOT NULL UNIQUE,
         name_ar text,
         note text)""",
    """ALTER TABLE hadith_gradings
         ADD COLUMN grader_id integer REFERENCES graders(id),
         ADD COLUMN language varchar(8) NOT NULL DEFAULT 'en',
         ADD COLUMN position integer NOT NULL DEFAULT 1,
         ADD COLUMN grade_text text,
         ADD COLUMN category text,
         ADD COLUMN source text""",
    """UPDATE hadith_gradings g SET position = r.n
         FROM (SELECT id, row_number() OVER (PARTITION BY hadith_id ORDER BY id) AS n
               FROM hadith_gradings) r
        WHERE r.id = g.id AND r.n > 1""",
    "ALTER TABLE hadith_gradings DROP CONSTRAINT hadith_gradings_hadith_id_grader_name_key",
    """ALTER TABLE hadith_gradings ADD CONSTRAINT hadith_gradings_hadith_id_language_position_key
         UNIQUE (hadith_id, language, position)""",
    "CREATE INDEX hadith_gradings_category_idx ON hadith_gradings (category)",

    "ALTER TABLE hadith_translations ADD COLUMN source text",

    # compilation entry -> the hadith it quotes
    """CREATE TABLE hadith_sources (
         id serial PRIMARY KEY,
         hadith_id integer NOT NULL REFERENCES hadiths(id) ON DELETE CASCADE,
         source_hadith_id integer NOT NULL REFERENCES hadiths(id) ON DELETE CASCADE,
         method text NOT NULL CHECK (method IN ('sunnah_link', 'reference_text', 'text_match')),
         score real,
         reviewed boolean NOT NULL DEFAULT false,
         note text,
         UNIQUE (hadith_id, source_hadith_id),
         CHECK (hadith_id <> source_hadith_id))""",
    "CREATE INDEX hadith_sources_source_hadith_id_idx ON hadith_sources (source_hadith_id)",

    # isnad structure
    """CREATE TABLE narrators (
         id serial PRIMARY KEY,
         sunnah_id integer UNIQUE,
         name_ar text NOT NULL,
         name_en text)""",
    """CREATE TABLE hadith_narrators (
         hadith_id integer NOT NULL REFERENCES hadiths(id) ON DELETE CASCADE,
         position integer NOT NULL,
         narrator_id integer REFERENCES narrators(id),
         role text NOT NULL CHECK (role IN ('first', 'chain', 'sahabi')),
         name_in_text text,
         PRIMARY KEY (hadith_id, position))""",
    "CREATE INDEX hadith_narrators_narrator_id_idx ON hadith_narrators (narrator_id)",

    """CREATE TABLE hadith_quran_refs (
         id serial PRIMARY KEY,
         hadith_id integer NOT NULL REFERENCES hadiths(id) ON DELETE CASCADE,
         surah integer NOT NULL CHECK (surah BETWEEN 1 AND 114),
         ayah_start integer NOT NULL,
         ayah_end integer NOT NULL,
         found_by text,
         UNIQUE (hadith_id, surah, ayah_start, ayah_end),
         CHECK (ayah_end >= ayah_start))""",
    "CREATE INDEX hadith_quran_refs_ayah_idx ON hadith_quran_refs (surah, ayah_start)",
]

DOWNGRADE = [
    "DROP TABLE hadith_quran_refs",
    "DROP TABLE hadith_narrators",
    "DROP TABLE narrators",
    "DROP TABLE hadith_sources",
    "ALTER TABLE hadith_translations DROP COLUMN source",
    "DROP INDEX hadith_gradings_category_idx",
    "ALTER TABLE hadith_gradings DROP CONSTRAINT hadith_gradings_hadith_id_language_position_key",
    """ALTER TABLE hadith_gradings
         DROP COLUMN grader_id, DROP COLUMN language, DROP COLUMN position,
         DROP COLUMN grade_text, DROP COLUMN category, DROP COLUMN source""",
    # fails if a hadith now has two gradings by one grader (e.g. en + ar) — intended
    """ALTER TABLE hadith_gradings ADD CONSTRAINT hadith_gradings_hadith_id_grader_name_key
         UNIQUE (hadith_id, grader_name)""",
    "DROP TABLE graders",
    "DROP TABLE hadith_numbers",
    "DROP INDEX hadiths_chapter_id_idx",
    "DROP INDEX hadiths_book_id_idx",
    "DROP INDEX hadiths_source_ref_key",
    "ALTER TABLE hadiths DROP CONSTRAINT hadiths_collection_id_hadith_number_occurrence_key",
    """ALTER TABLE hadiths
         DROP COLUMN collection_id, DROP COLUMN chapter_id, DROP COLUMN number_occurrence,
         DROP COLUMN book_sequence, DROP COLUMN source_ref, DROP COLUMN matn_ar,
         DROP COLUMN source_note""",
    # fails if two hadith of one book share a printed number — intended
    "ALTER TABLE hadiths ADD CONSTRAINT hadiths_book_id_hadith_number_key UNIQUE (book_id, hadith_number)",
    "DROP TABLE hadith_chapters",
    "ALTER TABLE hadith_books DROP CONSTRAINT hadith_books_collection_id_book_label_key",
    "ALTER TABLE hadith_books DROP COLUMN book_label, DROP COLUMN position",
    "ALTER TABLE hadith_collections DROP CONSTRAINT hadith_collections_kind_check",
    "ALTER TABLE hadith_collections DROP CONSTRAINT hadith_collections_slug_key",
    "ALTER TABLE hadith_collections DROP COLUMN slug, DROP COLUMN kind, DROP COLUMN source",
]


def upgrade() -> None:
    for sql in UPGRADE:
        op.execute(sql)


def downgrade() -> None:
    for sql in DOWNGRADE:
        op.execute(sql)
