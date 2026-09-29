"""ayahs.text_ar_search (standard-orthography text for search) + embeddings (source_type, source_id) index

Revision ID: 7d2e9a41c5b3
Revises: f16acd0831a5
Create Date: 2026-09-30

text_ar is Uthmani script, which typed Arabic never matches (الصلوة vs الصلاة);
text_ar_search holds the Tanzil simple-clean text, filled by
scripts/ingestion/ingest_quran_search_text.py. The embeddings index serves
"which rows exist for this source" lookups (resumable embedding, deletes).
translations_en_fts: GIN on the exact expression English keyword search
queries (app.repositories.sql_text.english_keyword_search).
ayahs_search_norm_trgm: trigram GIN on the exact expression Arabic keyword
search queries (sql_text.AR_NORM over coalesce(text_ar_search, text_ar)).
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

from app.repositories.sql_text import AR_NORM

AYAH_SEARCH_EXPR = AR_NORM("coalesce(text_ar_search, text_ar)")

revision: str = "7d2e9a41c5b3"
down_revision: Union[str, Sequence[str], None] = "f16acd0831a5"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("ayahs", sa.Column("text_ar_search", sa.Text(), nullable=True))
    op.create_index("embeddings_source_idx", "embeddings", ["source_type", "source_id"])
    op.execute("CREATE INDEX translations_en_fts ON translations USING gin (to_tsvector('english', text)) "
               "WHERE language_code = 'en'")
    op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")
    op.execute(f"CREATE INDEX ayahs_search_norm_trgm ON ayahs USING gin (({AYAH_SEARCH_EXPR}) gin_trgm_ops)")


def downgrade() -> None:
    op.execute("DROP INDEX ayahs_search_norm_trgm")
    op.execute("DROP INDEX translations_en_fts")
    op.drop_index("embeddings_source_idx", table_name="embeddings")
    op.drop_column("ayahs", "text_ar_search")
