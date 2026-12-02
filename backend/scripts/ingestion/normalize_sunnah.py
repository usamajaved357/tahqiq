"""H3: normalize the merged sunnah.com data into clean, structured staging tables.

Input  (staging DB, from build_sunnah_hadith.py): sunnah_hadith, sunnah_chapter,
       sunnah_book; collection titles from RAW/collections.json.
Output (same DB, all rebuilt each run):
  h3_collection  name, titles, kind (primary | partial | compilation)
  h3_book        books with en/ar names
  h3_chapter     chapter titles / intro / ending as plain text
  h3_hadith      one row per hadith: plain text_ar / text_en, matn_ar, ids, sources
  h3_grading     every grading as given (graded_by + grade_raw verbatim),
                 grade_text (stray brackets removed) and filter category
  h3_narrator    isnad from sunnah.com's narrator markup (snapshot): position,
                 sunnah.com narrator id, role (first/chain/sahabi/...), name as
                 written, full name
  h3_quran_ref   Quran passages quoted in a hadith ([quran sura aya_start aya_end]
                 tags and quran.com links)
  h3_hadith_link sunnah.com links inside texts (compilations pointing at the
                 source hadith), unresolved — resolved in H4

Text rules (display text only; stored raw data in the sunnah_* tables is untouched):
  HTML tags removed (text kept), <br> -> newline, paragraphs -> blank line,
  <sup>n</sup> footnote markers removed (no footnote text is served with them),
  entities decoded, bidi marks (LRM/RLM, U+202A-E) and NBSP removed/replaced,
  sunnah.com markup tags ([quran], [narrator], [matn], ...) removed (content kept).
  English square brackets are translators' text ("[SAW]", "[Al-Bukhari]") and stay.

Usage (from backend/):
  .venv/bin/python -m scripts.ingestion.normalize_sunnah RAW_DIR postgresql://.../tahqiq_sunnah_staging
"""
from __future__ import annotations

import argparse
import ast
import html
import json
import re
import sys
from pathlib import Path

import psycopg

from app.services.grades import grade_category

KIND = {
    "bukhari": "primary", "muslim": "primary", "nasai": "primary", "abudawud": "primary",
    "tirmidhi": "primary", "ibnmajah": "primary", "adab": "primary", "shamail": "primary",
    # sunnah.com's partial Musnad Ahmad / Thulathiyyat: part of our full Shamela Musnad
    "ahmad": "partial", "thulathiyyat": "partial",
    "riyadussalihin": "compilation", "mishkat": "compilation", "bulugh": "compilation",
    "forty": "compilation", "hisn": "compilation", "virtues": "compilation",
}

MARKUP = re.compile(r"\[/?(?:prematn|matn|postmatn|narrator|poem|verse|place|name|commentary|quran)\b[^\]]*\]")
BIDI = re.compile("[‎‏‪-‮]")
QURAN_TAG = re.compile(r'\[quran sura="(\d+)" aya_start="(\d+)" aya_end="(\d+)"\]')
QURAN_LINK = re.compile(r'href="https?://quran\.com/(\d+)/(\d+)(?:-(\d+))?"')
SUNNAH_LINK = re.compile(r'href="(https?://sunnah\.com/[^"]+)"')
NARRATOR = re.compile(r'\[narrator ([^\]]*)\](.*?)\[/narrator\]', re.S)
ATTR = re.compile(r'(\w+)="([^"]*)"')
MATN = re.compile(r"\[matn\](.*?)\[/matn\]", re.S)


def to_text(s: str | None, arabic: bool) -> str | None:
    if s is None:
        return None
    t = s
    if arabic:
        t = MARKUP.sub("", t)
    t = re.sub(r"<sup[^>]*>.*?</sup>", "", t, flags=re.S | re.I)
    t = re.sub(r"<br\s*/?>", "\n", t, flags=re.I)
    t = re.sub(r"</?(p|div|center)\b[^>]*>", "\n\n", t, flags=re.I)
    t = re.sub(r"<[^>]+>", "", t)
    t = html.unescape(t)
    t = BIDI.sub("", t).replace(" ", " ")
    t = re.sub(r"[ \t\r\f\v]+", " ", t)
    t = "\n".join(line.strip() for line in t.split("\n"))
    t = re.sub(r"\n{3,}", "\n\n", t).strip()
    return t or None


def parse_grades(raw: str | None) -> list[dict]:
    """[{graded_by, grade, problem}] from the three source forms. Only the
    verdict is kept: some entries carry a `grade_detail` essay (Thulathiyyat) —
    modern commentary, not a grading; it stays in the raw tables only."""
    if raw is None or not raw.strip():
        return []
    r = raw.strip()
    if not r.startswith("["):
        return [{"graded_by": None, "grade": r}]  # snapshot plain-text form
    try:
        g = json.loads(r)
    except ValueError:
        g = ast.literal_eval(r)  # Python-repr form; literal_eval evaluates no code
    out = []
    for x in (x for x in g if isinstance(x, dict)):
        grade = (x.get("grade") or "").strip()
        if grade.startswith("[{"):  # a grade list encoded again inside the grade field
            try:
                inner = json.loads(grade)
            except ValueError:
                # cut off at the source; the verdict at its start may still be readable
                m = re.match(r'\[\{"graded_by": "([^"]*)", "grade": "([^"]+)"', grade)
                if m:
                    out.append({"graded_by": m.group(1) or x.get("graded_by"), "grade": m.group(2),
                                "note": "nested grade field cut off at the source; verdict read from its start"})
                else:
                    out.append({"graded_by": x.get("graded_by"), "grade": grade,
                                "problem": "grade field cut off at the source"})
                continue
            out.extend({"graded_by": y.get("graded_by") or x.get("graded_by"), "grade": y.get("grade")}
                       for y in inner if isinstance(y, dict))
        else:
            out.append({"graded_by": x.get("graded_by"), "grade": grade})
    return out


def grade_text(g: str) -> str:
    t = g.strip()
    t = re.sub(r"\s*\[\]\s*$", "", t)                    # trailing "[]"
    if t.endswith("]") and t.count("[") < t.count("]"):   # unbalanced trailing "]"
        t = t[:-1].rstrip()
    return t


# sunnah.com's display rule adds "(ﷺ)" after names where the translator had
# already written ﷺ -> "(ﷺ) ﷺ" (448 texts, mostly ahmad/thulathiyyat): keep one
DOUBLE_SALAWAT = re.compile(r"\(ﷺ\)\s*ﷺ|ﷺ\s*\(ﷺ\)|\(ﷺ\)\s*\(ﷺ\)")


def dedupe_salawat(t: str | None) -> str | None:
    return DOUBLE_SALAWAT.sub("(ﷺ)", t) if t else t


def norm_cmp(s: str | None) -> str:
    return re.sub(r"\s+", " ", BIDI.sub("", to_text(s, True) or "")).strip()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("raw", type=Path)
    ap.add_argument("dsn")
    a = ap.parse_args()
    titles = {}
    for c in json.loads((a.raw / "collections.json").read_bytes())["data"]:
        t = {e["lang"]: e["title"].strip() for e in c["collection"]}
        titles[c["name"]] = (t.get("en"), t.get("ar"))

    conn = psycopg.connect(a.dsn)
    hadith_rows = conn.execute("""select ar_urn, en_urn, collection, book_number, chapter_id, hadith_number,
        number_occurrence, sequence, ar_html, en_html, ar_marked, ar_grades_raw, en_grades_raw,
        source_ar, source_en, fix_note from sunnah_hadith""").fetchall()

    hadith, gradings, narrators, qrefs, links = [], [], [], [], []
    matn_skipped = 0
    for (urn, en_urn, coll, book, chap, num, occ, seq, ar_html, en_html, marked,
         ar_g, en_g, src_ar, src_en, note) in hadith_rows:
        text_ar = to_text(ar_html, True)
        text_en = dedupe_salawat(to_text(en_html, False))
        # matn + isnad come from the snapshot markup: use them only when the
        # marked text is the same text as the one we store
        matn = None
        same = marked is not None and norm_cmp(marked) == norm_cmp(ar_html)
        if marked and same:
            parts = [to_text(m, True) for m in MATN.findall(marked)]
            matn = "\n".join(p for p in parts if p) or None
            for pos, m in enumerate(NARRATOR.finditer(marked), 1):
                at = dict(ATTR.findall(m.group(1)))
                narrators.append((urn, pos, int(at["id"]) if at.get("id", "").isdigit() else None,
                                  at.get("role"), to_text(m.group(2), True), at.get("tooltip")))
        elif marked:
            matn_skipped += 1
        hadith.append((urn, en_urn, coll, book, chap, num, occ, seq, text_ar, text_en, matn,
                       src_ar, src_en, note))
        for lang, raw in (("en", en_g), ("ar", ar_g)):
            for pos, g in enumerate(parse_grades(raw), 1):
                gr = (g.get("grade") or "").strip()
                if not gr:
                    continue
                gt = grade_text(gr)
                problem = g.get("problem") or ("not a grade (number in grade field)" if gt.isdigit() else None)
                gradings.append((urn, lang, pos, (g.get("graded_by") or None), gr, gt,
                                 None if problem else grade_category(gt), problem or g.get("note")))
        seen_q = set()
        for src in (ar_html or "", marked or ""):
            for m in QURAN_TAG.finditer(src):
                seen_q.add((int(m.group(1)), int(m.group(2)), int(m.group(3)), "quran_tag"))
            for m in QURAN_LINK.finditer(src):
                s, b = int(m.group(1)), int(m.group(2))
                seen_q.add((s, b, int(m.group(3) or b), "quran_link"))
        qrefs.extend((urn, *q) for q in sorted(seen_q))
        for lang, src in (("ar", ar_html or ""), ("en", en_html or "")):
            for href in dict.fromkeys(SUNNAH_LINK.findall(src)):
                links.append((urn, lang, href))

    with conn.transaction():
        for t in ("h3_collection", "h3_book", "h3_chapter", "h3_hadith", "h3_grading", "h3_narrator",
                  "h3_quran_ref", "h3_hadith_link"):
            conn.execute(f"drop table if exists {t}")
        conn.execute("create table h3_collection (name text primary key, title_en text, title_ar text, kind text not null)")
        conn.execute("""create table h3_book as select collection, book_number, btrim(name_en) name_en, btrim(name_ar) name_ar,
                        hadith_start, hadith_end, number_of_hadith from sunnah_book""")
        conn.execute("alter table h3_book add primary key (collection, book_number)")
        conn.execute("""create table h3_chapter (collection text, book_number text, chapter_id text,
            en_chapter_number text, ar_chapter_number text, title_en text, title_ar text,
            intro_en text, intro_ar text, ending_en text, ending_ar text, source text,
            primary key (collection, book_number, chapter_id))""")
        conn.execute("""create table h3_hadith (ar_urn integer primary key, en_urn integer, collection text not null,
            book_number text not null, chapter_id text, hadith_number text not null, number_occurrence integer not null,
            book_sequence integer, text_ar text, text_en text, matn_ar text,
            source_ar text not null, source_en text not null, fix_note text)""")
        conn.execute("""create table h3_grading (ar_urn integer not null, lang text not null, position integer not null,
            graded_by text, grade_raw text not null, grade_text text not null, category text, problem text,
            primary key (ar_urn, lang, position))""")
        conn.execute("""create table h3_narrator (ar_urn integer not null, position integer not null, narrator_id integer,
            role text, name_in_text text, full_name text, primary key (ar_urn, position))""")
        conn.execute("""create table h3_quran_ref (ar_urn integer not null, surah integer not null, ayah_start integer not null,
            ayah_end integer not null, found_by text not null, primary key (ar_urn, surah, ayah_start, ayah_end, found_by))""")
        conn.execute("create table h3_hadith_link (ar_urn integer not null, lang text not null, href text not null)")
        cur = conn.cursor()
        with cur.copy("copy h3_collection from stdin") as cp:
            for name in sorted({h[2] for h in hadith}):
                cp.write_row((name, *titles.get(name, (None, None)), KIND[name]))
        chap = conn.execute("""select collection, book_number, chapter_id, en_chapter_number, ar_chapter_number,
            en_title, ar_title, en_intro, ar_intro, en_ending, ar_ending, source from sunnah_chapter""").fetchall()
        with cur.copy("copy h3_chapter from stdin") as cp:
            for r in chap:
                cp.write_row((*r[:5], to_text(r[5], False), to_text(r[6], True), to_text(r[7], False),
                              to_text(r[8], True), to_text(None if r[9] == "None" else r[9], False),
                              to_text(None if r[10] == "None" else r[10], True), r[11]))
        for table, rows in (("h3_hadith", hadith), ("h3_grading", gradings), ("h3_narrator", narrators),
                            ("h3_quran_ref", qrefs), ("h3_hadith_link", links)):
            with cur.copy(f"copy {table} from stdin") as cp:
                for r in rows:
                    cp.write_row(r)
        conn.execute("create unique index on h3_hadith (collection, hadith_number, number_occurrence)")
        conn.execute("create index on h3_narrator (narrator_id)")
    conn.commit()  # the reads above opened an outer transaction; transaction() was only a savepoint
    conn.close()
    print(f"hadith {len(hadith)}, gradings {len(gradings)}, narrators {len(narrators)}, quran refs {len(qrefs)}, "
          f"links {len(links)}, chapters {len(chap)}; marked text differs from stored text (no matn/isnad): {matn_skipped}")


if __name__ == "__main__":
    sys.exit(main())
