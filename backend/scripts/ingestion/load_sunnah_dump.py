"""Load sunnah.com's HadithTable SQL snapshot into a local staging table.

The snapshot (https://sunnah.com/HadithTable.sql.gz, offered with the API key)
is a MariaDB/MySQL dump. It is NOT executed: each `(...)` row is parsed as data
(MySQL string escapes, NULL, numbers) and copied into Postgres unchanged, so the
staging table holds exactly what sunnah.com exported.

  staging table: sunnah_dump_hadith (same columns, snake_case), PK arabic_urn

Usage (from backend/):
  .venv/bin/python -m scripts.ingestion.load_sunnah_dump HadithTable.sql postgresql://.../tahqiq_sunnah_staging
"""
from __future__ import annotations

import argparse
import sys
from datetime import datetime, timezone
from decimal import Decimal

import psycopg

COLUMNS = [
    # (dump column, staging column, postgres type)
    ("collection", "collection", "text not null"),
    ("bookNumber", "book_number", "text not null"),
    ("babID", "bab_id", "numeric(6,2) not null"),
    ("englishBabNumber", "english_bab_number", "text"),
    ("arabicBabNumber", "arabic_bab_number", "text"),
    ("hadithNumber", "hadith_number", "text not null"),
    ("ourHadithNumber", "our_hadith_number", "integer not null"),
    ("arabicURN", "arabic_urn", "integer primary key"),
    ("arabicBabName", "arabic_bab_name", "text"),
    ("arabicText", "arabic_text", "text"),
    ("arabicgrade1", "arabic_grade1", "text not null"),
    ("englishURN", "english_urn", "integer not null unique"),
    ("englishBabName", "english_bab_name", "text"),
    ("englishText", "english_text", "text"),
    ("englishgrade1", "english_grade1", "text not null"),
    ("last_updated", "last_updated", "timestamptz"),
    ("xrefs", "xrefs", "text not null"),
]
ESCAPES = {"0": "\0", "b": "\b", "n": "\n", "r": "\r", "t": "\t", "Z": "\x1a",
           "\\": "\\", "'": "'", '"': '"', "%": "\\%", "_": "\\_"}


def parse_row(line: str) -> list:
    """One `(v1,v2,...)` row from a mysqldump extended INSERT."""
    s = line.rstrip()
    if s.endswith(",") or s.endswith(";"):
        s = s[:-1]
    if not (s.startswith("(") and s.endswith(")")):
        raise ValueError(f"not a row: {s[:80]!r}")
    s = s[1:-1]
    out, i, n = [], 0, len(s)
    while i < n:
        if s[i] == "'":
            i += 1
            buf = []
            while True:
                c = s[i]
                if c == "\\":
                    buf.append(ESCAPES.get(s[i + 1], s[i + 1]))
                    i += 2
                elif c == "'":
                    if i + 1 < n and s[i + 1] == "'":  # '' inside a string
                        buf.append("'")
                        i += 2
                    else:
                        i += 1
                        break
                else:
                    buf.append(c)
                    i += 1
            out.append("".join(buf))
        else:
            j = s.find(",", i)
            j = n if j == -1 else j
            tok = s[i:j].strip()
            out.append(None if tok == "NULL" else tok)
            i = j
        if i < n:
            if s[i] != ",":
                raise ValueError(f"expected ',' at {i}: {s[i:i + 40]!r}")
            i += 1
    if len(out) != len(COLUMNS):
        raise ValueError(f"{len(out)} values, expected {len(COLUMNS)}: {s[:80]!r}")
    return out


def convert(vals: list) -> list:
    v = list(vals)
    v[2] = Decimal(v[2])
    v[6] = int(v[6])
    v[7] = int(v[7])
    v[11] = int(v[11])
    if v[15] is not None:
        v[15] = datetime.strptime(v[15], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
    return v


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("dump")
    ap.add_argument("dsn")
    a = ap.parse_args()
    rows = []
    with open(a.dump, encoding="utf-8") as f:
        for ln, line in enumerate(f, 1):
            if line.startswith("("):
                try:
                    rows.append(convert(parse_row(line)))
                except (ValueError, IndexError) as e:
                    sys.exit(f"line {ln}: {e}")
    cols = ", ".join(c for _, c, _ in COLUMNS)
    with psycopg.connect(a.dsn) as conn:
        conn.execute("drop table if exists sunnah_dump_hadith")
        conn.execute("create table sunnah_dump_hadith (" + ", ".join(f"{c} {t}" for _, c, t in COLUMNS) + ")")
        with conn.cursor().copy(f"copy sunnah_dump_hadith ({cols}) from stdin") as cp:
            for r in rows:
                cp.write_row(r)
        conn.execute("create index on sunnah_dump_hadith (collection, hadith_number)")
        n = conn.execute("select count(*) from sunnah_dump_hadith").fetchone()[0]
    print(f"parsed {len(rows)} rows, table has {n}")


if __name__ == "__main__":
    main()
