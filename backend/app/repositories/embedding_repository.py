from dataclasses import dataclass

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.embedding_client import EMBEDDING_DIM, to_bits


@dataclass(frozen=True)
class VectorHit:
    source_id: int
    lang: str
    similarity: float  # cosine of the sign vectors: 1 - 2 * hamming / dims


class EmbeddingRepository:
    """Vector search over `embeddings` (primary DB): sign bits, Hamming distance."""

    def __init__(self, session: Session):
        self.session = session

    def search(self, vector: list[float], source_type: str, limit: int) -> list[VectorHit]:
        # The HNSW index covers all source types; with a WHERE filter pgvector
        # (>= 0.8) needs iterative scanning or it can return fewer than `limit`
        # rows once the other type's neighbours are filtered out.
        self.session.execute(text("SET LOCAL hnsw.iterative_scan = relaxed_order"))
        self.session.execute(text(f"SET LOCAL hnsw.ef_search = {max(40, min(1000, limit * 2))}"))
        rows = self.session.execute(
            text(
                f"SELECT source_id, metadata->>'lang' AS lang, embedding <~> CAST(:q AS bit({EMBEDDING_DIM})) AS dist "
                "FROM embeddings WHERE source_type = :t "
                f"ORDER BY embedding <~> CAST(:q AS bit({EMBEDDING_DIM})) LIMIT :k"
            ),
            {"q": to_bits(vector), "t": source_type, "k": limit},
        ).all()
        return [VectorHit(r.source_id, r.lang, 1 - 2 * float(r.dist) / EMBEDDING_DIM) for r in rows]
