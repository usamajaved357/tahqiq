"""Try a search from the terminal (no API server, no LLM).

Usage (from backend/, PYTHONPATH=.):
  python -m scripts.search_cli "query" [--lang en] [--grade sahih,hasan] [--json]
"""
import argparse
import json
from dataclasses import asdict

from app.core.arabic import clean_display_artifacts
from app.core.db import HadithSessionLocal, SessionLocal
from app.core.embedding_client import get_embedder
from app.repositories.ayah_repository import AyahRepository
from app.repositories.embedding_repository import EmbeddingRepository
from app.repositories.hadith_repository import HadithRepository
from app.services.retrieval_service import RetrievalService


def build_service(primary, hadith) -> RetrievalService:
    return RetrievalService(get_embedder(), EmbeddingRepository(primary), AyahRepository(primary), HadithRepository(hadith))


def short(s: str | None, n: int) -> str:
    s = clean_display_artifacts(s or "")
    return s if len(s) <= n else s[:n] + "…"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("query")
    ap.add_argument("--lang", default="en")
    ap.add_argument("--grade", default="")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()
    primary, hadith = SessionLocal(), HadithSessionLocal()
    try:
        res = build_service(primary, hadith).retrieve(args.query, args.lang, [g for g in args.grade.split(",") if g] or None)
    finally:
        primary.close()
        hadith.close()
    if args.json:
        print(json.dumps(asdict(res), ensure_ascii=False, indent=1))
        return
    print(f"\nQURAN ({len(res.quran)})")
    for a in res.quran:
        print(f"  {a.surah}:{a.ayah} [{'+'.join(a.matched_by)}] {short(a.translation or a.text_ar, 140)}")
    print(f"\nHADITH ({len(res.hadith)} reports)")
    for n, g in enumerate(res.hadith, 1):
        for v in g.versions:
            mark = "*" if v.direct_hit else " "
            grades = "; ".join(f"{x['grader']}: {x['grade']}" for x in v.gradings[:2])
            print(f"  {n:2}{mark} {v.collection} {v.hadith_number} [{'+'.join(v.matched_by) or 'related'}] ({grades})")
        print(f"      {short(g.versions[0].translation or g.versions[0].text_ar, 160)}")


if __name__ == "__main__":
    main()
