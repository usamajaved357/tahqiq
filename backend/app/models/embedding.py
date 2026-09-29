from pgvector.sqlalchemy import BIT
from sqlalchemy import Integer, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.core.embedding_client import EMBEDDING_DIM

# bge-m3 vectors stored as their sign bits (bit(1024), 128 bytes), searched by
# Hamming distance — see app/core/embedding_client.py for the measurements.


class Embedding(Base):
    __tablename__ = "embeddings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    source_type: Mapped[str] = mapped_column(Text, nullable=False)
    source_id: Mapped[int] = mapped_column(Integer, nullable=False)
    embedding: Mapped[str | None] = mapped_column(BIT(EMBEDDING_DIM))
    metadata_: Mapped[dict | None] = mapped_column("metadata", JSONB)
