"""Load the downloaded sunnah.com API pages (fetch_sunnah.py) into staging tables.

Reads every saved page under RAW/<collection>/ — listing pages (<book>_p<n>.json),
one-per-page fallback pages (<book>_one_p<n>.json) and single-hadith files
(<book>_single_<number>.json) — and writes, unchanged apart from flattening
the en/ar pair into one row:

  sunnah_api_book     (collection, book_number, name_en, name_ar, start/end, count)
  sunnah_api_chapter  (collection, book_number, chapter_id, number/title/intro/ending en+ar)
  sunnah_api_hadith   (collection, book_number, chapter_id, hadith_number,
                       en_/ar_ chapter_number, chapter_title, urn, body, grades_raw)

A hadith saved twice (listing + fallback) is kept once, keyed by its Arabic URN;
the two copies must be identical or the load stops.

Usage (from backend/):
  .venv/bin/python -m scripts.ingestion.load_sunnah_api RAW_DIR postgresql://.../tahqiq_sunnah_staging
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import psycopg

SIX_BOOKS = ["bukhari", "muslim", "nasai", "abudawud", "tirmidhi", "ibnmajah"]


def by_lang(entries: list) -> dict:
    out = {}
    for e in entries:
        if e["lang"] in out:
            raise ValueError(f"two '{e['lang']}' entries: {e}")
        out[e["lang"]] = e
    return out


def grades_raw(g) -> str | None:
    # the API returns grades as a JSON list or as a Python-repr string; keep it
    # verbatim (as JSON text) — parsing happens in the normalize step
    if g is None:
        return None
    return g if isinstance(g, str) else json.dumps(g, ensure_ascii=False)


def page_items(p: Path) -> list:
    d = json.loads(p.read_bytes())
    if isinstance(d, dict) and isinstance(d.get("data"), list):
        return d["data"]
    if isinstance(d, dict) and "hadithNumber" in d:  # single-hadith file
        return [d]
    raise ValueError(f"{p}: not a page ({str(d)[:120]})")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("raw", type=Path)
    ap.add_argument("dsn")
    ap.add_argument("--collections", default=",".join(SIX_BOOKS))
    a = ap.parse_args()

    books, chapters, hadiths = [], {}, {}
    for c in a.collections.split(","):
        for b in json.loads((a.raw / c / "books.json").read_bytes())["data"]:
            n = by_lang(b["book"])
            books.append((c, b["bookNumber"], n.get("en", {}).get("name"), n.get("ar", {}).get("name"),
                          b.get("hadithStartNumber"), b.get("hadithEndNumber"), b.get("numberOfHadith")))
        for p in sorted((a.raw / c / "chapters").glob("*.json")):
            for ch in page_items(p):
                L = by_lang(ch["chapter"])
                en, ar = L.get("en", {}), L.get("ar", {})
                key = (c, ch["bookNumber"], ch["chapterId"])
                row = (c, ch["bookNumber"], ch["chapterId"],
                       en.get("chapterNumber"), en.get("chapterTitle"), en.get("intro"), en.get("ending"),
                       ar.get("chapterNumber"), ar.get("chapterTitle"), ar.get("intro"), ar.get("ending"))
                if key in chapters and chapters[key] != row:
                    sys.exit(f"chapter {key} differs between saved pages ({p})")
                chapters[key] = row
        for p in sorted((a.raw / c / "hadiths").glob("*.json")):
            for h in page_items(p):
                L = by_lang(h["hadith"])
                en, ar = L.get("en", {}), L.get("ar", {})
                row = (c, h["bookNumber"], h["chapterId"], h["hadithNumber"],
                       en.get("chapterNumber"), en.get("chapterTitle"), en.get("urn"), en.get("body"), grades_raw(en.get("grades")),
                       ar.get("chapterNumber"), ar.get("chapterTitle"), ar.get("urn"), ar.get("body"), grades_raw(ar.get("grades")))
                key = int(ar["urn"])
                if key in hadiths and hadiths[key] != row:
                    sys.exit(f"hadith urn {key} differs between saved pages ({p})")
                hadiths[key] = row

    with psycopg.connect(a.dsn) as conn:
        for t in ("sunnah_api_book", "sunnah_api_chapter", "sunnah_api_hadith"):
            conn.execute(f"drop table if exists {t}")
        conn.execute("""create table sunnah_api_book (collection text, book_number text, name_en text, name_ar text,
            hadith_start text, hadith_end text, number_of_hadith integer, primary key (collection, book_number))""")
        conn.execute("""create table sunnah_api_chapter (collection text, book_number text, chapter_id text,
            en_chapter_number text, en_title text, en_intro text, en_ending text,
            ar_chapter_number text, ar_title text, ar_intro text, ar_ending text,
            primary key (collection, book_number, chapter_id))""")
        conn.execute("""create table sunnah_api_hadith (collection text not null, book_number text, chapter_id text,
            hadith_number text not null,
            en_chapter_number text, en_chapter_title text, en_urn integer, en_body text, en_grades_raw text,
            ar_chapter_number text, ar_chapter_title text, ar_urn integer primary key, ar_body text, ar_grades_raw text)""")
        cur = conn.cursor()
        with cur.copy("copy sunnah_api_book from stdin") as cp:
            for r in books:
                cp.write_row(r)
        with cur.copy("copy sunnah_api_chapter from stdin") as cp:
            for r in chapters.values():
                cp.write_row(r)
        with cur.copy("copy sunnah_api_hadith from stdin") as cp:
            for r in hadiths.values():
                cp.write_row(r)
        conn.execute("create index on sunnah_api_hadith (collection, hadith_number)")
    print(f"books {len(books)}, chapters {len(chapters)}, hadith {len(hadiths)}")


if __name__ == "__main__":
    main()
