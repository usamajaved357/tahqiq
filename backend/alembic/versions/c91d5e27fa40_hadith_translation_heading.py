"""hadith_translations.heading: the chapter heading as given with a translation

Revision ID: c91d5e27fa40
Revises: a7c4e2d91b30
Create Date: 2026-12-23

Sunnah Source gives an Urdu chapter heading with each Urdu hadith. Its chapter
divisions are not sunnah.com's (one of our chapters can carry several Urdu
headings), so the heading belongs to the translation, not to hadith_chapters.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "c91d5e27fa40"
down_revision: Union[str, Sequence[str], None] = "a7c4e2d91b30"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("hadith_translations", sa.Column("heading", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("hadith_translations", "heading")
