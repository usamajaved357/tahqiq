"""embeddings: bge-m3 sign bits, bit(1024) + HNSW Hamming index

Revision ID: 3b8e61d0f4a2
Revises: 7d2e9a41c5b3
Create Date: 2026-09-30

multilingual-e5-small halfvec(384) -> BAAI/bge-m3 stored as its 1024 sign
bits (128 bytes/row, Hamming distance). Measurements in
app/core/embedding_client.py and docs/SEARCH.md section 5.

Vectors of one model are meaningless to the other, so the column is not
converted: the migration refuses to run while embeddings has rows (it is
empty on Supabase until Phase 2 loads it; re-embed after upgrading).
"""
from typing import Sequence, Union

from alembic import op

revision: str = "3b8e61d0f4a2"
down_revision: Union[str, Sequence[str], None] = "7d2e9a41c5b3"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_REFUSE_IF_ROWS = """
DO $$ BEGIN
  IF EXISTS (SELECT 1 FROM embeddings) THEN
    RAISE EXCEPTION 'embeddings has rows from another model — empty it deliberately before changing the model';
  END IF;
END $$"""


def upgrade() -> None:
    op.execute(_REFUSE_IF_ROWS)
    op.execute("DROP INDEX IF EXISTS embeddings_embedding_idx")
    op.execute("ALTER TABLE embeddings ALTER COLUMN embedding TYPE bit(1024) USING NULL")
    op.execute("CREATE INDEX embeddings_embedding_idx ON embeddings USING hnsw (embedding bit_hamming_ops)")


def downgrade() -> None:
    op.execute(_REFUSE_IF_ROWS)
    op.execute("DROP INDEX IF EXISTS embeddings_embedding_idx")
    op.execute("ALTER TABLE embeddings ALTER COLUMN embedding TYPE halfvec(384) USING NULL")
    op.execute("CREATE INDEX embeddings_embedding_idx ON embeddings USING hnsw (embedding halfvec_cosine_ops)")
