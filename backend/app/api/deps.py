from collections.abc import Iterator

from app.core.db import HadithSessionLocal, SessionLocal
from app.core.embedding_client import get_embedder
from app.repositories.ayah_repository import AyahRepository
from app.repositories.embedding_repository import EmbeddingRepository
from app.repositories.hadith_repository import HadithRepository
from app.services.retrieval_service import RetrievalService
from app.services.search_orchestration_service import SearchOrchestrationService


def get_search_service() -> Iterator[SearchOrchestrationService]:
    """One session per database per request; read-only."""
    primary, hadith = SessionLocal(), HadithSessionLocal()
    try:
        retrieval = RetrievalService(
            embedder=get_embedder(),
            embedding_repo=EmbeddingRepository(primary),
            ayah_repo=AyahRepository(primary),
            hadith_repo=HadithRepository(hadith),
        )
        yield SearchOrchestrationService(retrieval)
    finally:
        primary.rollback()
        hadith.rollback()
        primary.close()
        hadith.close()
