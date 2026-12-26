"""Sirah, prophets, Companions, wives of the Prophet; duas, kalimas, names

Revision ID: f3a8c61e7b25
Revises: e27b4d90c6f3
Create Date: 2026-12-26

Reading material from Sunnah Source, in its own tables. Nothing here is Quran or
hadith, and search does not read these tables: most of it names no author and no
source (articles.note says so). Where a text cites an ayah or a hadith, the link
points to OUR text and says whether the citation held up when checked against it.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "f3a8c61e7b25"
down_revision: Union[str, Sequence[str], None] = "e27b4d90c6f3"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "articles",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("section", sa.Text(), nullable=False),
        sa.Column("slug", sa.Text(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("source_key", sa.Text(), nullable=False),
        sa.Column("note", sa.Text()),
        sa.UniqueConstraint("section", "slug"),
    )
    op.create_table(
        "article_blocks",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("article_id", sa.Integer(), sa.ForeignKey("articles.id", ondelete="CASCADE"), nullable=False),
        sa.Column("language_code", sa.String(8), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("level", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("label", sa.Text()),
        sa.Column("text", sa.Text(), nullable=False),
        sa.UniqueConstraint("article_id", "language_code", "position"),
    )
    op.create_table(
        "article_citations",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("block_id", sa.Integer(), sa.ForeignKey("article_blocks.id", ondelete="CASCADE"), nullable=False, index=True),
        sa.Column("ayah_id", sa.Integer(), sa.ForeignKey("ayahs.id"), index=True),
        sa.Column("hadith_id", sa.Integer(), sa.ForeignKey("hadiths.id"), index=True),
        sa.Column("reference", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.CheckConstraint("num_nonnulls(ayah_id, hadith_id) = 1", name="ck_article_citations_one_target"),
    )
    op.create_table(
        "dua_sections",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("position", sa.Integer(), nullable=False, unique=True),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("source_file", sa.Text()),
    )
    op.create_table(
        "duas",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("section_id", sa.Integer(), sa.ForeignKey("dua_sections.id"), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("title", sa.Text()),
        sa.Column("text_ar", sa.Text(), nullable=False),
        sa.Column("transliteration", sa.Text()),
        sa.Column("recommended_use", sa.Text()),
        sa.Column("also_recommended_for", sa.Text()),
        sa.Column("reference_given", sa.Text(), nullable=False),
        sa.Column("reference_status", sa.Text(), nullable=False),
        sa.Column("reference_checked", sa.Text()),
        sa.UniqueConstraint("section_id", "position"),
    )
    op.create_table(
        "dua_translations",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("dua_id", sa.Integer(), sa.ForeignKey("duas.id", ondelete="CASCADE"), nullable=False),
        sa.Column("language_code", sa.String(8), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("source", sa.Text()),
        sa.UniqueConstraint("dua_id", "language_code"),
    )
    op.create_table(
        "dua_sources",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("dua_id", sa.Integer(), sa.ForeignKey("duas.id", ondelete="CASCADE"), nullable=False, index=True),
        sa.Column("ayah_id", sa.Integer(), sa.ForeignKey("ayahs.id"), index=True),
        sa.Column("hadith_id", sa.Integer(), sa.ForeignKey("hadiths.id"), index=True),
        sa.CheckConstraint("num_nonnulls(ayah_id, hadith_id) = 1", name="ck_dua_sources_one_target"),
    )
    op.create_table(
        "kalimas",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("position", sa.Integer(), nullable=False, unique=True),
        sa.Column("slug", sa.Text(), nullable=False),
        sa.Column("text_ar", sa.Text(), nullable=False),
        sa.Column("transliteration", sa.Text()),
        sa.Column("names", JSONB(), nullable=False),
        sa.Column("translations", JSONB(), nullable=False),
        sa.Column("source", sa.Text(), nullable=False),
    )
    op.create_table(
        "allah_names",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("number", sa.Integer(), nullable=False, unique=True),
        sa.Column("name_ar", sa.Text(), nullable=False),
        sa.Column("transliteration", sa.Text()),
        sa.Column("meanings", JSONB(), nullable=False),
        sa.Column("source", sa.Text(), nullable=False),
    )
    op.create_table(
        "baby_names",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("gender", sa.Text(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("name_ar", sa.Text(), nullable=False),
        sa.Column("transliteration", sa.Text(), nullable=False),
        sa.Column("meanings", JSONB(), nullable=False),
        sa.Column("source", sa.Text(), nullable=False),
        sa.UniqueConstraint("gender", "position"),
    )


def downgrade() -> None:
    for t in ("baby_names", "allah_names", "kalimas", "dua_sources", "dua_translations", "duas", "dua_sections",
              "article_citations", "article_blocks", "articles"):
        op.drop_table(t)
