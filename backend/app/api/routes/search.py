from dataclasses import asdict

from fastapi import APIRouter, Depends

from app.api.deps import get_search_service
from app.schemas.search import SearchRequest, SearchResponse
from app.services.search_orchestration_service import SearchOrchestrationService

router = APIRouter()


@router.post("/search", response_model=SearchResponse)
def search(req: SearchRequest, service: SearchOrchestrationService = Depends(get_search_service)) -> SearchResponse:
    answer, result = service.search(req.query, req.language, req.grade_filter)
    return SearchResponse(answer=answer, **asdict(result))
