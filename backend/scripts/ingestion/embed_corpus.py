"""Embed the corpus into `embeddings` (Phase 2): one row per (source, language),
stored as sign bits (app/core/embedding_client.py).

  ayah   : Arabic (text_ar_search — standard orthography; Uthmani text_ar
           only if that is empty) + English (Saheeh International)
  hadith : Arabic text + English and Urdu translations where they exist
           (Musnad Ahmad / Sunan al-Kubra have Arabic only)

Back-reference stubs ("بهذا الإسناد مثله", "As above") are not embedded —
see app/core/hadith_text.py.

metadata = {"lang": "ar"|"en"|"ur", ...} — retrieval matches a question
against Arabic + English, and one in Urdu script against each hadith's Urdu text
where it has one (app/services/retrieval_service.py).

Reads ayahs from DATABASE_URL and hadith from HADITH_DATABASE_URL; WRITES to
DATABASE_URL's embeddings table. Refuses a non-local DATABASE_URL unless
--allow-remote is given (report before writing to Supabase). Resumable: rows
already present (source_type, source_id, lang) are skipped. Rows whose source
is no longer embeddable (a text that became a stub under a newer rule, an
emptied text) are reported; --prune deletes them.

Usage (from backend/):
  python -m scripts.ingestion.embed_corpus ayahs|hadiths|all [--limit N] [--prune] [--allow-remote]
"""
import argparse
import sys
import time
from urllib.parse import urlparse

from sqlalchemy import func, insert, select, text

from app.core.config import settings
from app.core.embedding_client import get_embedder, to_bits
from app.core.hadith_text import clean_translation, is_reference_stub
from app.core.urdu import without_chain
from app.models.embedding import Embedding
from app.models.hadith import Hadith, HadithBook, HadithCollection, HadithTranslation
from app.models.quran import Ayah, Surah, Translation
from scripts.ingestion.common import db_session, hadith_db_session

AYAH_TRANSLATOR_EN = "Saheeh International"
BATCH = 256


def is_local(url: str) -> bool:
    return urlparse(url.replace("+psycopg2", "")).hostname in ("localhost", "127.0.0.1")


def existing_keys(session) -> set[tuple[str, int, str]]:
    rows = session.execute(text("select source_type, source_id, metadata->>'lang' from embeddings"))
    return {(t, i, lang) for t, i, lang in rows}


def ayah_items() -> list[tuple[str, int, str, dict]]:
    with db_session() as s:
        rows = s.execute(select(Ayah.id, func.coalesce(Ayah.text_ar_search, Ayah.text_ar), Ayah.ayah_number, Surah.number)
                         .join(Surah, Ayah.surah_id == Surah.id)).all()
        en = dict(s.execute(select(Translation.ayah_id, Translation.text).where(Translation.translator == AYAH_TRANSLATOR_EN)).all())
    items = []
    for ayah_id, text_ar, n, surah in rows:
        meta = {"surah": surah, "ayah": n}
        items.append(("ayah", ayah_id, text_ar, {**meta, "lang": "ar"}))
        if en.get(ayah_id):
            items.append(("ayah", ayah_id, en[ayah_id], {**meta, "lang": "en"}))
    return items


def hadith_items() -> list[tuple[str, int, str, dict]]:
    with hadith_db_session() as s:
        rows = s.execute(
            select(Hadith.id, Hadith.text_ar, HadithCollection.name)
            .join(HadithBook, Hadith.book_id == HadithBook.id)
            .join(HadithCollection, HadithBook.collection_id == HadithCollection.id)
        ).all()
        en, ur = (dict(s.execute(select(HadithTranslation.hadith_id, HadithTranslation.text)
                                 .where(HadithTranslation.language_code == lang)).all()) for lang in ("en", "ur"))
    items = []
    for hid, text_ar, coll in rows:
        if is_reference_stub(text_ar, en.get(hid)):
            continue
        if text_ar and text_ar.strip():
            items.append(("hadith", hid, text_ar, {"lang": "ar", "collection": coll}))
        if en.get(hid, "").strip():
            items.append(("hadith", hid, en[hid], {"lang": "en", "collection": coll}))
        # Urdu without the "۱؎" signs of footnotes we do not have, nor the narrator chain
        if text_ur := without_chain(clean_translation("ur", ur.get(hid))):
            items.append(("hadith", hid, text_ur, {"lang": "ur", "collection": coll}))
    return items


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("what", choices=["ayahs", "hadiths", "all"])
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--prune", action="store_true", help="delete embeddings whose source is no longer embeddable")
    ap.add_argument("--allow-remote", action="store_true")
    args = ap.parse_args()
    if not is_local(settings.DATABASE_URL) and not args.allow_remote:
        sys.exit("DATABASE_URL is not local — refusing to write embeddings (pass --allow-remote after review)")

    items = []
    if args.what in ("ayahs", "all"):
        items += ayah_items()
    if args.what in ("hadiths", "all"):
        items += hadith_items()
    with db_session() as s:
        done = existing_keys(s)
    todo = [it for it in items if (it[0], it[1], it[3]["lang"]) not in done]
    types = {"ayahs": {"ayah"}, "hadiths": {"hadith"}, "all": {"ayah", "hadith"}}[args.what]
    wanted = {(it[0], it[1], it[3]["lang"]) for it in items}
    stale = sorted(k for k in done if k[0] in types and k not in wanted)
    if stale:
        print(f"{len(stale)} embeddings no longer match an embeddable source, e.g. {stale[:5]}"
              + ("" if args.prune else " — pass --prune to delete them"), flush=True)
    if stale and args.prune:
        with db_session() as s:
            s.execute(text("DELETE FROM embeddings WHERE source_type = :t AND source_id = :i AND metadata->>'lang' = :l"),
                      [{"t": t, "i": i, "l": lang} for t, i, lang in stale])
        print(f"  deleted {len(stale)}", flush=True)
    print(f"{len(items)} items, {len(items) - len(todo)} already embedded, {len(todo)} to embed"
          + (f" (this run: first {args.limit})" if args.limit else ""), flush=True)
    if args.limit:
        todo = todo[: args.limit]

    embedder = get_embedder()
    t0 = time.time()
    for start in range(0, len(todo), BATCH):
        chunk = todo[start : start + BATCH]
        vecs = embedder.embed_passages([t for _, _, t, _ in chunk], languages=[m["lang"] for *_, m in chunk])
        with db_session() as s:
            s.execute(insert(Embedding), [
                {"source_type": st, "source_id": sid, "embedding": to_bits(v), "metadata_": meta}
                for (st, sid, _, meta), v in zip(chunk, vecs)
            ])
        n = start + len(chunk)
        if n % (BATCH * 20) == 0 or n == len(todo):
            rate = n / (time.time() - t0)
            print(f"  {n}/{len(todo)}  {rate:.0f}/s  eta {(len(todo) - n) / rate / 60:.1f} min", flush=True)


if __name__ == "__main__":
    main()
