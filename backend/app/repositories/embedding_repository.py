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

    # Exact: every row is compared. Measured 2026-12-26 on 110 questions over
    # 188,023 rows: 12 ms, where the HNSW index (3 ms) returned only 81% of the
    # true nearest hadith on average (36% at worst) and changed its answers
    # whenever unrelated rows were added. "+ 0" keeps the planner off that index;
    # the source_id tie-break makes equal distances come back in a fixed order.
    _SELECT = (f"SELECT source_id, metadata->>'lang' AS lang, (embedding <~> CAST(:q AS bit({EMBEDDING_DIM}))) + 0 AS dist "
               "FROM embeddings WHERE source_type = :t AND ")
    _ORDER = " ORDER BY dist, source_id LIMIT :k"

    def _hits(self, condition: str, params: dict) -> list[VectorHit]:
        rows = self.session.execute(text(self._SELECT + condition + self._ORDER), params).all()
        return [VectorHit(r.source_id, r.lang, 1 - 2 * float(r.dist) / EMBEDDING_DIM) for r in rows]

    def search(self, vector: list[float], source_type: str, limit: int, languages: tuple[str, ...]) -> list[VectorHit]:
        """Nearest texts written in one of `languages`."""
        return self._hits("metadata->>'lang' = ANY(:langs)",
                          {"q": to_bits(vector), "t": source_type, "k": limit, "langs": list(languages)})

    def search_preferring(self, vector: list[float], source_type: str, limit: int, language: str) -> list[VectorHit]:
        """Nearest sources, each judged by its text in `language` when it has one
        and by its other texts only when it does not."""
        return self._hits("(metadata->>'lang' = :lang OR source_id NOT IN "
                          "(SELECT source_id FROM embeddings WHERE source_type = :t AND metadata->>'lang' = :lang))",
                          {"q": to_bits(vector), "t": source_type, "k": limit, "lang": language})
