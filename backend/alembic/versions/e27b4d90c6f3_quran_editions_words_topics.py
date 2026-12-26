"""Quran editions, tafsir coverage, word-by-word and topics

Revision ID: e27b4d90c6f3
Revises: c91d5e27fa40
Create Date: 2026-12-26

* quran_editions: who wrote a translation / tafsir / word list and where our copy
  came from, once per edition (a citation needs the author and the source).
* translations / tafsirs: edition_id, and source_ref = the ayah the source files
  the text under when that is not the ayah it belongs to (see
  scripts/ingestion/data/sunnahsource_quran_corrections.json).
* tafsir_ayahs: every ayah a comment covers. One comment often covers a passage;
  "the tafsir of 2:4" is found here, not by tafsirs.ayah_id alone.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "e27b4d90c6f3"
down_revision: Union[str, Sequence[str], None] = "c91d5e27fa40"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "quran_editions",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("language_code", sa.String(8), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("author", sa.Text()),
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("source_key", sa.Text(), nullable=False),
        sa.Column("note", sa.Text()),
        sa.UniqueConstraint("source", "source_key"),
    )
    for table in ("translations", "tafsirs"):
        op.add_column(table, sa.Column("edition_id", sa.Integer(), sa.ForeignKey("quran_editions.id")))
        op.add_column(table, sa.Column("source_ref", sa.Text()))
        op.create_index(f"ix_{table}_edition_id", table, ["edition_id"])
    op.create_table(
        "tafsir_ayahs",
        sa.Column("tafsir_id", sa.Integer(), sa.ForeignKey("tafsirs.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("ayah_id", sa.Integer(), sa.ForeignKey("ayahs.id"), primary_key=True),
    )
    op.create_index("ix_tafsir_ayahs_ayah_id", "tafsir_ayahs", ["ayah_id"])
    op.create_table(
        "quran_words",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("edition_id", sa.Integer(), sa.ForeignKey("quran_editions.id"), nullable=False),
        sa.Column("ayah_id", sa.Integer(), sa.ForeignKey("ayahs.id"), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("text_ar", sa.Text(), nullable=False),
        sa.Column("translation", sa.Text()),
        sa.Column("transliteration", sa.Text()),
        sa.UniqueConstraint("ayah_id", "edition_id", "position"),
    )
    op.create_table(
        "quran_topics",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("edition_id", sa.Integer(), sa.ForeignKey("quran_editions.id"), nullable=False),
        sa.Column("topic", sa.Text(), nullable=False),
        sa.Column("sub_topic", sa.Text(), nullable=False),
        sa.UniqueConstraint("edition_id", "topic", "sub_topic"),
    )
    op.create_table(
        "quran_topic_ayahs",
        sa.Column("topic_id", sa.Integer(), sa.ForeignKey("quran_topics.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("ayah_id", sa.Integer(), sa.ForeignKey("ayahs.id"), primary_key=True),
    )
    op.create_index("ix_quran_topic_ayahs_ayah_id", "quran_topic_ayahs", ["ayah_id"])


def downgrade() -> None:
    op.drop_table("quran_topic_ayahs")
    op.drop_table("quran_topics")
    op.drop_table("quran_words")
    op.drop_table("tafsir_ayahs")
    for table in ("tafsirs", "translations"):
        op.drop_index(f"ix_{table}_edition_id", table_name=table)
        op.drop_column(table, "source_ref")
        op.drop_column(table, "edition_id")
    op.drop_table("quran_editions")
