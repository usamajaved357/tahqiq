"""H8: apply the reviewed link changes to a LOCAL hadith database built by H6.

Reads scripts/ingestion/data/h8_link_changes_reviewed.json (every entry read by
hand; see audit_links_h8.py for how they were found) and, in one transaction:
  - removes the listed links in both directions,
  - adds the listed links in both directions,
  - inserts the Fath al-Bari number aliases for Bukhari 1162-1171.
Each hadith is found by collection slug + printed number + occurrence and must
start with the recorded words; anything unexpected stops the run before commit.
Re-running is harmless (already-applied entries are reported and skipped).

Usage (from backend/):
  .venv/bin/python -m scripts.ingestion.apply_links_h8 H6_DSN [--apply]
Without --apply it runs everything and rolls back.
"""
from __future__ import annotations

import json
import re
import sys
from collections import Counter
from pathlib import Path

import psycopg

CHANGES = Path(__file__).parent / "data" / "h8_link_changes_reviewed.json"
DIACRITICS = re.compile(r"[ً-ْٰـ]")
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}


class CheckFailed(Exception):
    pass


def norm(text: str) -> str:
    text = DIACRITICS.sub("", text or "")
    text = re.sub("[أإآ]", "ا", text)
    return re.sub(r"[^\w\s]", " ", text).split()


def main() -> None:
    dsn = sys.argv[1]
    apply = "--apply" in sys.argv[2:]
    conn = psycopg.connect(dsn, autocommit=True)
    host = conn.info.host
    if host not in LOCAL_HOSTS and not host.startswith("/"):
        sys.exit(f"refusing to write to non-local host {host!r}")
    changes = json.load(open(CHANGES, encoding="utf-8"))
    stats = Counter()

    def resolve(ref: dict) -> int:
        rows = conn.execute(
            "select h.id, h.text_ar from hadiths h join hadith_collections c on c.id = h.collection_id "
            "where c.slug = %s and h.hadith_number = %s and h.number_occurrence = %s",
            (ref["collection"], ref["number"], ref["occurrence"]),
        ).fetchall()
        if len(rows) != 1:
            raise CheckFailed(f"{ref['collection']} {ref['number']}#{ref['occurrence']}: {len(rows)} rows")
        hid, text = rows[0]
        want = norm(ref["starts"])
        if norm(text)[: len(want)] != want:
            raise CheckFailed(f"{ref['collection']} {ref['number']}: text does not start with {ref['starts']!r}")
        return hid

    def related(hid: int) -> set[int]:
        return set(conn.execute("select related_hadith_ids from hadiths where id = %s", (hid,)).fetchone()[0] or [])

    def set_related(hid: int, ids: set[int]) -> None:
        conn.execute("update hadiths set related_hadith_ids = %s where id = %s", (sorted(ids) or None, hid))

    before = conn.execute("select count(*), coalesce(sum(cardinality(related_hadith_ids)), 0) from hadiths "
                          "where related_hadith_ids is not null").fetchone()
    try:
        with conn.transaction():
            for item in changes["remove"]:
                a, b = resolve(item["a"]), resolve(item["b"])
                ra, rb = related(a), related(b)
                if b not in ra and a not in rb:
                    stats["remove: already absent"] += 1
                    continue
                if (b in ra) != (a in rb):
                    raise CheckFailed(f"asymmetric link {a} <-> {b}")
                set_related(a, ra - {b}), set_related(b, rb - {a})
                stats["remove: done"] += 1
            for item in changes["add"]:
                a, b = resolve(item["a"]), resolve(item["b"])
                ra, rb = related(a), related(b)
                if b in ra and a in rb:
                    stats["add: already present"] += 1
                    continue
                set_related(a, ra | {b}), set_related(b, rb | {a})
                stats["add: done"] += 1
            al = changes["number_aliases"]
            coll_id = conn.execute("select id from hadith_collections where slug = %s", (al["collection"],)).fetchone()[0]
            for number, alias in al["sunnah_to_alias"].items():
                hid = resolve({"collection": al["collection"], "number": number, "occurrence": 1, "starts": ""})
                cur = conn.execute(
                    "insert into hadith_numbers (hadith_id, collection_id, scheme, number, is_primary) "
                    "values (%s, %s, %s, %s, false) on conflict (hadith_id, scheme, number) do nothing",
                    (hid, coll_id, al["scheme"], alias),
                )
                stats["alias: " + ("added" if cur.rowcount else "already present")] += 1

            # ---- checks
            asym = conn.execute(
                "select count(*) from hadiths h, unnest(h.related_hadith_ids) r "
                "where not exists (select 1 from hadiths o where o.id = r and h.id = any(o.related_hadith_ids))"
            ).fetchone()[0]
            dangling = conn.execute(
                "select count(*) from hadiths h, unnest(h.related_hadith_ids) r "
                "where not exists (select 1 from hadiths o where o.id = r)"
            ).fetchone()[0]
            if asym or dangling:
                raise CheckFailed(f"after changes: {asym} asymmetric, {dangling} dangling link entries")
            after = conn.execute("select count(*), coalesce(sum(cardinality(related_hadith_ids)), 0) from hadiths "
                                 "where related_hadith_ids is not null").fetchone()
            expected = before[1] + 2 * stats["add: done"] - 2 * stats["remove: done"]
            if after[1] != expected:
                raise CheckFailed(f"link entries {after[1]} != expected {expected}")
            print(dict(stats))
            print(f"hadith with links: {before[0]} -> {after[0]}; link entries: {before[1]} -> {after[1]}; "
                  "0 asymmetric, 0 dangling")
            if not apply:
                raise CheckFailed("dry run (pass --apply to commit)")
    except CheckFailed as e:
        print(f"rolled back: {e}")
        sys.exit(0 if str(e).startswith("dry run") else 1)
    print("committed")


if __name__ == "__main__":
    main()
