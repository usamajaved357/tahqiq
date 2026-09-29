"""The /api/search flow: retrieval + (Phase 4) generation.

Generation is not built yet (docs roadmap: Phase 4 starts only after
retrieval is verified against the test query set), so `answer` is None and
the caller gets the fully cited retrieval result on its own.
"""
from app.services.retrieval_service import RetrievalResult, RetrievalService


class SearchOrchestrationService:
    def __init__(self, retrieval: RetrievalService, generation=None):
        self.retrieval = retrieval
        self.generation = generation

    def search(self, query: str, language: str = "en", grade_filter: list[str] | None = None) -> tuple[str | None, RetrievalResult]:
        result = self.retrieval.retrieve(query, language, grade_filter)
        answer = self.generation.answer(query, language, result) if self.generation else None
        return answer, result
