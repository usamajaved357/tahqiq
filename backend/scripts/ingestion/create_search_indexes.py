"""Search index on the hadith DB (not under Alembic: the Neon hadith schema was
created by script). Arabic keyword search filters on the normalized-text
expression AR_NORM(text_ar); a trigram GIN index on exactly that expression
turns a ~2 s scan of 74k texts into ~25 ms (measured 2026-09-30; index ~32 MB).
English full-text search gets a GIN index on its to_tsvector expression.
The expression comes from app.repositories.sql_text.AR_NORM so the index and
the query can never drift apart. Idempotent.

Usage (from backend/): python -m scripts.ingestion.create_search_indexes [--apply]
"""
import sys

from sqlalchemy import text

from app.repositories.sql_text import AR_NORM
from scripts.ingestion.common import hadith_db_session

DDL = [
    "CREATE EXTENSION IF NOT EXISTS pg_trgm",
    f"CREATE INDEX IF NOT EXISTS hadiths_text_ar_norm_trgm ON hadiths USING gin (({AR_NORM('text_ar')}) gin_trgm_ops)",
    # English full-text search (HadithRepository._english): same expression and
    # predicate as the query; ~340 ms scan of the 34k English rows otherwise
    "CREATE INDEX IF NOT EXISTS hadith_translations_en_fts ON hadith_translations "
    "USING gin (to_tsvector('english', text)) WHERE language_code = 'en'",
]


def main() -> None:
    for d in DDL:
        print(d)
    if "--apply" not in sys.argv[1:]:
        print("DRY RUN — nothing executed")
        return
    with hadith_db_session() as s:
        for d in DDL:
            s.execute(text(d))
    print("done")


if __name__ == "__main__":
    main()
