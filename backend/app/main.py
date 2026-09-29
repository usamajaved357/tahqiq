from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.api.routes import search
from app.core.embedding_client import get_embedder


@asynccontextmanager
async def lifespan(app: FastAPI):
    # load the embedding model at startup, not on the first search (~10 s)
    get_embedder()
    yield


app = FastAPI(title="Tahqiq API", lifespan=lifespan)


@app.get("/health")
def health():
    return {"status": "ok"}


# Route modules are registered here as they're built:
# from app.api.routes import quran, hadith, user, billing
app.include_router(search.router, prefix="/api")
