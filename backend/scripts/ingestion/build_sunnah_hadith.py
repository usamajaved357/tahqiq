"""Merge the sunnah.com API download and the sunnah.com snapshot into one
staging table per entity — the complete six books, from sunnah.com only.

Inputs (same staging DB, see load_sunnah_api.py / load_sunnah_dump.py):
  sunnah_api_hadith, sunnah_api_chapter, sunnah_api_book, sunnah_dump_hadith

Rule: the live API is the source; the snapshot (sunnah.com's own HadithTable
export, 2026-06-19) is used only where the API is missing or demonstrably
broken, and every such row says so in `source_ar` / `source_en` / `fix_note`.
Exceptions found by reading every API-vs-snapshot difference (2026-12-02):

  * 7 hadith the API cannot serve (server error on every request): Bukhari 6940,
    7268-7272 (chapters 0.10 / 0.00) and Tirmidhi 1819 -> snapshot. Extra
    collections: Shama'il 368, 369 and Virtues 15 -> snapshot. Thulathiyyat is
    not in the snapshot (API only, 332 = its book list).
  * Arabic cut off by the API at a poem: Bukhari 4393, 7402 -> snapshot.
  * English shifted by one hadith in the API for Bukhari 3683-3775 (the API's
    english URN differs from the snapshot's; content confirms the snapshot's
    pairing) -> the API English carrying the snapshot's english URN; where the
    API no longer has that URN at all -> snapshot English.

Output tables:
  sunnah_hadith   one row per hadith (34,178 for the six books; 45,221 for all 16)
  sunnah_chapter  API chapters (+ titles of chapters only the snapshot has)
  sunnah_book     API books

Usage (from backend/):
  .venv/bin/python -m scripts.ingestion.build_sunnah_hadith postgresql://.../tahqiq_sunnah_staging
"""
from __future__ import annotations

import sys

import psycopg

SIX_BOOKS = ("bukhari", "muslim", "nasai", "abudawud", "tirmidhi", "ibnmajah")
# every sunnah.com collection the API serves for our key (2026-12-02). Not served:
# malik (listed, every route empty/404, not in the snapshot) and the nine listed
# with 0 available (darimi, ibnkhuzayma, ibnhibban, hakim, abdurrazzaq,
# ibnabishayba, daraqutni, bayhaqi, nasaikubra). nawawi40 = forty book 1.
EXTRA = ("ahmad", "adab", "shamail", "thulathiyyat",                      # own isnads
         "riyadussalihin", "mishkat", "bulugh", "forty", "hisn", "virtues")  # compilations
ALL_COLLECTIONS = SIX_BOOKS + EXTRA
# Arabic the API truncates at a poem; read 2026-12-02 (docs/SUNNAH_MIGRATION.md)
AR_FROM_SNAPSHOT = {("bukhari", "4393"), ("bukhari", "7402")}

SQL = """
drop table if exists sunnah_hadith;
create table sunnah_hadith as
with d as (select * from sunnah_dump_hadith where collection = any(%(books)s)),
     api_by_en as (select en_urn, en_body, en_grades_raw from sunnah_api_hadith where en_urn > 0)
select
  coalesce(a.collection, d.collection)                              as collection,
  coalesce(a.book_number, d.book_number)                            as book_number,
  coalesce(a.chapter_id, to_char(d.bab_id, 'FM9990.00'))            as chapter_id,
  coalesce(a.hadith_number, d.hadith_number)                        as hadith_number,
  d.our_hadith_number                                               as sequence,       -- position within its book (sunnah.com ourHadithNumber)
  coalesce(a.ar_urn, d.arabic_urn)                                  as ar_urn,
  coalesce(d.english_urn, a.en_urn)                                 as en_urn,
  -- Arabic
  case when a.ar_urn is null or (a.collection, a.hadith_number) in (select * from unnest(%(ar_snap_c)s::text[], %(ar_snap_n)s::text[]))
       then regexp_replace(d.arabic_text, '\\[/?(prematn|matn|postmatn|narrator|poem|verse)[^\\]]*\\]', '', 'g')
       else a.ar_body end                                           as ar_html,
  case when a.ar_urn is null then 'snapshot'
       when (a.collection, a.hadith_number) in (select * from unnest(%(ar_snap_c)s::text[], %(ar_snap_n)s::text[])) then 'snapshot'
       else 'api' end                                               as source_ar,
  d.arabic_text                                                     as ar_marked,   -- snapshot text with narrator/matn markup
  coalesce(a.ar_chapter_number, d.arabic_bab_number)                as ar_chapter_number,
  coalesce(a.ar_chapter_title, d.arabic_bab_name)                   as ar_chapter_title,
  coalesce(a.ar_grades_raw, d.arabic_grade1)                        as ar_grades_raw,
  -- English
  case when a.ar_urn is not null and (d.arabic_urn is null or a.en_urn = d.english_urn) then a.en_body
       when x.en_urn is not null then x.en_body
       else d.english_text end                                      as en_html,
  case when a.ar_urn is not null and (d.arabic_urn is null or a.en_urn = d.english_urn) then 'api'
       when x.en_urn is not null then 'api_repaired'
       else 'snapshot' end                                          as source_en,
  coalesce(a.en_chapter_number, d.english_bab_number)               as en_chapter_number,
  coalesce(a.en_chapter_title, d.english_bab_name)                  as en_chapter_title,
  case when a.ar_urn is not null and (d.arabic_urn is null or a.en_urn = d.english_urn) then a.en_grades_raw
       when x.en_urn is not null then x.en_grades_raw
       else d.english_grade1 end                                    as en_grades_raw,
  case when a.ar_urn is null then 'API returns a server error for this hadith'
       when (a.collection, a.hadith_number) in (select * from unnest(%(ar_snap_c)s::text[], %(ar_snap_n)s::text[]))
         then 'API Arabic cut off at a poem'
       when a.en_urn <> d.english_urn and x.en_urn is not null then 'API English shifted by one hadith; re-paired by english URN ' || d.english_urn
       when a.en_urn <> d.english_urn then 'API English shifted; english URN ' || d.english_urn || ' missing from API'
  end                                                               as fix_note,
  d.last_updated                                                    as snapshot_last_updated,
  d.xrefs                                                           as snapshot_xrefs
from d
full join sunnah_api_hadith a on a.ar_urn = d.arabic_urn
left join api_by_en x on x.en_urn = d.english_urn and a.en_urn is distinct from d.english_urn;

alter table sunnah_hadith add primary key (ar_urn);
-- sunnah.com repeats some printed numbers (separate narrations, each with its
-- own URN — ~50 in Tirmidhi, 8 Ibn Majah, 4 Nasa'i): the URN is the key;
-- number_occurrence orders the hadith that share a number (by book sequence)
alter table sunnah_hadith add column number_occurrence integer;
update sunnah_hadith h set number_occurrence = o.k from (
  select ar_urn, row_number() over (partition by collection, hadith_number order by book_number, sequence, ar_urn) k
  from sunnah_hadith) o where o.ar_urn = h.ar_urn;
create unique index on sunnah_hadith (collection, hadith_number, number_occurrence);

drop table if exists sunnah_chapter;
create table sunnah_chapter as
select collection, book_number, chapter_id, en_chapter_number, en_title, en_intro, en_ending,
       ar_chapter_number, ar_title, ar_intro, ar_ending, 'api'::text as source
from sunnah_api_chapter where collection = any(%(books)s)
union all
select distinct d.collection, d.book_number, to_char(d.bab_id, 'FM9990.00'), d.english_bab_number, d.english_bab_name, null, null,
       d.arabic_bab_number, d.arabic_bab_name, null, null, 'snapshot (API returns a server error; no intro available)'
from sunnah_dump_hadith d
where d.collection = any(%(books)s)
  and not exists (select 1 from sunnah_api_chapter c where c.collection = d.collection and c.book_number = d.book_number
                  and c.chapter_id = to_char(d.bab_id, 'FM9990.00'));
alter table sunnah_chapter add primary key (collection, book_number, chapter_id);

drop table if exists sunnah_book;
create table sunnah_book as select * from sunnah_api_book where collection = any(%(books)s);
alter table sunnah_book add primary key (collection, book_number);
"""


def main() -> None:
    dsn = sys.argv[1]
    params = {
        "books": list(ALL_COLLECTIONS),
        "ar_snap_c": [c for c, _ in sorted(AR_FROM_SNAPSHOT)],
        "ar_snap_n": [n for _, n in sorted(AR_FROM_SNAPSHOT)],
    }
    with psycopg.connect(dsn) as conn:
        for stmt in [s for s in SQL.split(";\n") if s.strip()]:
            conn.execute(stmt, params if "%(" in stmt else None)
        print(conn.execute("""select collection, count(*),
              count(*) filter (where source_ar='snapshot') ar_snap,
              count(*) filter (where source_en='api_repaired') en_repaired,
              count(*) filter (where source_en='snapshot') en_snap,
              count(*) filter (where coalesce(btrim(ar_html),'')='') no_ar,
              count(*) filter (where coalesce(btrim(en_html),'')='') no_en
            from sunnah_hadith group by 1 order by 1""").fetchall())


if __name__ == "__main__":
    main()
