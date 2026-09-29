"""Quran text fixes for search (Phase 3 finding, 2026-09-30).

1. `ayahs.text_ar_search` (new column): the standard-orthography (imla'i)
   Tanzil "quran-simple-clean" text. `text_ar` is Uthmani script
   (الصلوة / الكتب / ءاتوا), so typed Arabic ("الصلاة", "الكتاب",
   "الوالدين") matched 0 ayahs, and the embedding model reads it poorly.
   Display keeps `text_ar`; search uses `text_ar_search`.
2. --fix-basmala: ayah 1 of 112 surahs has "بسم الله الرحمن الرحيم" glued to
   its start (2:1 stored as "بسم الله الرحمن الرحيم الم"); the basmala is an
   ayah only in al-Fatiha, and at-Tawba has none. Strips it from text_ar
   (and the search text), and a stray BOM from 1:1. Translations are not
   touched (they never carried it).

Source: https://api.alquran.cloud/v1/quran/quran-simple-clean (Tanzil text,
used unmodified apart from the basmala prefix). Keyed by surah:ayah; refuses
unless all 6,236 keys match. Dry run by default — prints what would change;
--apply writes to DATABASE_URL (report before running against Supabase).

Usage (from backend/):
  python -m scripts.ingestion.ingest_quran_search_text <quran_simple_clean.json> [--fix-basmala] [--apply]
"""
import argparse
import json
import sys

from sqlalchemy import text

from app.core.arabic import normalize_ar
from scripts.ingestion.common import db_session

BASMALA_NORM = "بسم الله الرحمن الرحيم"
BOM = "﻿"


def strip_basmala(t: str) -> str:
    """Remove a leading basmala (any script: Uthmani or simple) — the first
    four words when they normalize to it."""
    words = t.replace(BOM, "").strip().split(" ")
    if len(words) > 4 and normalize_ar(" ".join(words[:4])) == BASMALA_NORM:
        return " ".join(words[4:]).strip()
    return t.replace(BOM, "").strip()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("source")
    ap.add_argument("--fix-basmala", action="store_true")
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()
    data = json.load(open(args.source, encoding="utf-8"))["data"]
    simple = {(s["number"], a["numberInSurah"]): a["text"] for s in data["surahs"] for a in s["ayahs"]}
    with db_session() as s:
        rows = s.execute(text("SELECT a.id, sr.number, a.ayah_number, a.text_ar FROM ayahs a JOIN surahs sr ON sr.id = a.surah_id")).all()
        if {(r.number, r.ayah_number) for r in rows} != set(simple) or len(rows) != 6236:
            sys.exit("surah:ayah keys differ from the source — refusing")
        cols = {c for (c,) in s.execute(text("SELECT column_name FROM information_schema.columns WHERE table_name = 'ayahs'"))}
        if "text_ar_search" not in cols:
            sys.exit("ayahs.text_ar_search missing — run the Alembic migration first")
        changes, basmala = [], 0
        for r in rows:
            key = (r.number, r.ayah_number)
            search = simple[key].replace(BOM, "").strip()
            new_ar = r.text_ar
            if args.fix_basmala and r.ayah_number == 1 and r.number not in (1, 9):
                stripped = strip_basmala(r.text_ar)
                if stripped != r.text_ar:
                    basmala += 1
                    new_ar = stripped
                search = strip_basmala(search)
            if args.fix_basmala and new_ar.startswith(BOM):
                new_ar = new_ar.replace(BOM, "")
            changes.append({"id": r.id, "ar": new_ar, "search": search, "changed_ar": new_ar != r.text_ar})
        n_ar = sum(c["changed_ar"] for c in changes)
        print(f"{len(changes)} ayahs: text_ar_search set for all; text_ar changes: {n_ar} (basmala stripped from {basmala})")
        for c in [c for c in changes if c["changed_ar"]][:3]:
            print("  e.g. id", c["id"], "->", c["ar"][:50])
        if not args.apply:
            print("DRY RUN — nothing written")
            s.rollback()
            return
        s.execute(text("UPDATE ayahs SET text_ar = :ar, text_ar_search = :search WHERE id = :id"),
                  [{"id": c["id"], "ar": c["ar"], "search": c["search"]} for c in changes])
        print("written")


if __name__ == "__main__":
    main()
