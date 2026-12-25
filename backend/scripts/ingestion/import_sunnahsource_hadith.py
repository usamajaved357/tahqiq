"""S3 (hadith): add Sunnah Source's hadith to a LOCAL database. Adds, never replaces.

Rules come from the S2 comparison (sunnahsource_2026-12-17/compare/REPORT.md):
  * Urdu for hadith we already have -> hadith_translations ('ur'), attached to
    the hadith whose Arabic matched in S2 (matches.jsonl), or for Bulugh the same
    book and position with the same Arabic once the edition's footnotes are cut.
  * New hadith: Muwatta Malik (all) and the whole books our sunnah.com copy lacks
    in Bulugh al-Maram, Mishkat and al-Adab al-Mufrad, with English and Urdu.
  * Bukhari 7439: our English stops after the narrator; filled from theirs.
  * Compilation entries -> source hadith (hadith_sources), same method and
    thresholds as H6: the new entries against every primary book, the old
    entries against the newly added primary hadith only.
Not imported: `urdu_status` (not a usable grade), their English for hadith we
already have, and one Bukhari row that has no Arabic and no number. Rows that
are only a chapter title (Malik) become chapters, not hadith.

One transaction; every check must pass. Without --apply it is rolled back.

Usage (from backend/):
  .venv/bin/python -m scripts.ingestion.import_sunnahsource_hadith TARGET_DSN RAW_DIR MATCHES_JSONL REVIEW_DIR [--apply]
"""
from __future__ import annotations

import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

import psycopg

from app.core.arabic import normalize_ar
from app.services.grades import grade_category
from scripts.ingestion.build_hadith_h6 import (
    LINK_AUTO, LINK_MIN_PAIRS, LINK_SPREAD, MATCH_PARTIAL, MATCH_SAME_NUMBER,
    CheckFailed, PairIndex, check, copy_rows, label_parts,
)
from scripts.ingestion.normalize_sunnah import dedupe_salawat, to_text

SCHEMA_REVISION = "c91d5e27fa40"
DATASET = "sunnah.com via Sunnah Source"
UR_SOURCE = "Sunnah Source (Urdu; translator not named)"
MALIK = ("Muwatta Malik", "موطأ مالك", "malik", "primary", "sunnah.com's text via Sunnah Source (2026-12-17)")
PARTLY_NEW = ("bulugh", "mishkat", "adab")
UR_MATCHED = ("bukhari", "muslim", "abudawud", "tirmidhi", "nasai", "ibnmajah", "adab", "mishkat", "shamail")
FOOTNOTE = re.compile(r"\n\s*(\d{1,2})\s*[-–ـ]\s")


# --------------------------------------------------------------------------- pure helpers
def split_footnotes(text: str | None) -> tuple[str | None, str | None]:
    """Bulugh's Arabic carries the edition's footnotes: 'hadith 1 .\\n1 - Sahih. ...'.
    Returns (hadith without the note markers, footnotes). A number inside the hadith
    is removed only when a footnote with that number exists (or it is the edition's
    four-digit '(1726)' form), so '[al-Baqara: 238]' stays."""
    if not text:
        return text, None
    m = FOOTNOTE.search(text)
    if not m:
        return text, None
    body, notes = text[:m.start()], text[m.start():].strip()
    numbers = {n for n in FOOTNOTE.findall("\n" + notes)}
    body = re.sub(r"\s*\(\d{4}\)", "", body)
    body = re.sub(r"(?<![\d(\[:/])\s*(?<!\d)(\d{1,2})(?!\d)(?!\s*[\])/])",
                  lambda k: "" if k.group(1) in numbers else k.group(0), body)
    return re.sub(r"[ \t]+", " ", body).strip(), notes


def printed_numbers(text: str) -> tuple[str, list[str]]:
    """Some Bulugh texts still show the edition's hadith number: at the start
    ('284 ـ ...', dropped) or in the middle, where one row holds two printed hadith
    ('... متفق عليه . 845 - وعن سعد', kept; the number is returned for lookup)."""
    text = re.sub(r"^\d{3,4}(?:\s+\d{3,4})?\s*[-ـ–:]\s*", "", text)
    return text, re.findall(r"(?<!\d)(\d{3,4})\s*[-–]\s*(?=و?عن)", re.sub("[\u064B-\u0652]", "", text))


def in_book_key(ref: str | None) -> tuple[str, int] | None:
    m = re.fullmatch(r"(?:Book (\S+)|(Introduction)), Hadith (\d+)", ref or "")
    return ((m.group(1) or "introduction"), int(m.group(3))) if m else None


def fill_zero_labels(labels: list[str]) -> list[str]:
    """Mishkat rows numbered '0' are combined labels ('6040, 6041') that lost their
    number: each stands for exactly two numbers between its neighbours. Refuses
    anything that does not add up."""
    out, i = list(labels), 0
    while i < len(out):
        if out[i] != "0":
            i += 1
            continue
        j = i
        while j < len(out) and out[j] == "0":
            j += 1
        if i == 0 or j == len(out):
            raise CheckFailed("a 0 label has no neighbour")
        lo, hi = int(label_parts(out[i - 1])[-1]), int(label_parts(out[j])[0])
        if hi - lo - 1 != 2 * (j - i):
            raise CheckFailed(f"0 labels between {lo} and {hi} do not add up")
        for k in range(i, j):
            a = lo + 1 + 2 * (k - i)
            out[k] = f"{a}, {a + 1}"
        i = j
    return out


def english(h: dict) -> str | None:
    """Narrator line + text. In Malik the source cut the text at its first colon and
    put the first part in `narrator`; there the two are one sentence again."""
    n, t = (h.get("narrator") or "").strip(), (h.get("english") or "").strip()
    sep = " " if h["book"] == "malik" else "\n\n"
    return dedupe_salawat(to_text(sep.join(x for x in (n, t) if x), False))


def urdu(h: dict) -> str | None:
    t = " ".join(x.strip() for x in (h.get("urdu_narrator"), h.get("urdu")) if x and x.strip())
    return to_text(t.replace("\\n", "\n"), False)


def heading_only(h: dict) -> bool:
    a = to_text(h["arabic"], True) or ""
    return bool(not h["english"] and "\n" not in a and normalize_ar(a).startswith("باب "))


def words(t: str | None) -> list[str]:
    return re.findall("[\u0621-\u064A]+", normalize_ar(t or ""))


def attributed_grade(raw: str | None) -> tuple[str, str] | None:
    """'صَحِيح (الألباني)' -> ('صَحِيح', 'الألباني')"""
    m = re.fullmatch(r"(.+?)\s*\((الألباني)\)", (raw or "").strip())
    return (m.group(1), m.group(2)) if m else None


# --------------------------------------------------------------------------- main
def main() -> None:
    args = [a for a in sys.argv[1:] if a != "--apply"]
    apply = "--apply" in sys.argv
    dsn, raw, matches, review = args[0], Path(args[1]), Path(args[2]), Path(args[3])
    review.mkdir(parents=True, exist_ok=True)
    db = psycopg.connect(dsn, autocommit=True)
    host = db.info.host or ""
    if host not in ("localhost", "127.0.0.1", "::1") and not host.startswith("/"):
        sys.exit(f"refusing: target host {host!r} is not local")
    rev = db.execute("select version_num from alembic_version").fetchone()[0]
    if rev != SCHEMA_REVISION:
        sys.exit(f"target is at alembic {rev}, expected {SCHEMA_REVISION}")
    if db.execute("select count(*) from hadiths where source_dataset = %s", (DATASET,)).fetchone()[0]:
        sys.exit("already imported")

    def load(lang: str, book: str) -> list[dict]:
        return [h for f in sorted((raw / "hadith" / lang / book).glob("p*.json"))
                for h in json.loads(f.read_text())["data"]["hadiths"]]

    skipped: list[tuple] = []
    def one(sql, *p):
        return db.execute(sql, p).fetchone()[0]

    digest = """select md5(string_agg(md5(h::text), '' order by id)) from
                (select id, hadith_number, number_occurrence, collection_id, book_id, chapter_id, book_sequence,
                        text_ar, matn_ar, related_hadith_ids, source_dataset, source_ref
                 from hadiths where source_dataset <> %s) h"""
    tr_digest = """select md5(string_agg(md5(t.hadith_id || t.language_code || t.text || coalesce(t.source,'')), ''
                   order by t.id)) from hadith_translations t where t.language_code = 'en' and t.hadith_id <> %s
                   and t.source is distinct from %s"""

    class DryRun(Exception):
        pass

    try:
        with db.transaction():
            cur = db.cursor()
            before = {t: one(f"select count(*) from {t}") for t in
                      ("hadiths", "hadith_translations", "hadith_gradings", "hadith_sources", "hadith_numbers")}
            b7439 = one("""select h.id from hadiths h join hadith_collections c on c.id = h.collection_id
                           where c.slug = 'bukhari' and h.hadith_number = '7439'""")
            d0, t0 = one(digest, DATASET), one(tr_digest, b7439, DATASET)

            # ---------------------------------------------------------- collections
            cur.execute("insert into hadith_collections (name, name_ar, slug, kind, source) values (%s,%s,%s,%s,%s)", MALIK)
            coll = dict(db.execute("select slug, id from hadith_collections").fetchall())
            book_id = {(s, l): i for i, s, l in db.execute(
                """select b.id, c.slug, b.book_label from hadith_books b join hadith_collections c
                   on c.id = b.collection_id""")}
            had_books = {k for k in book_id if k[0] in PARTLY_NEW}
            taken = defaultdict(int)  # (collection, label) -> rows already carrying it
            for s, n, k in db.execute("""select c.slug, h.hadith_number, max(h.number_occurrence) from hadiths h
                    join hadith_collections c on c.id = h.collection_id where c.slug = any(%s) group by 1, 2""",
                                      (list(PARTLY_NEW),)):
                taken[(s, n)] = k

            # ---------------------------------------------------------- new hadith
            new_rows, chapters, new_en, grades, numbers_label, also = [], [], {}, [], {}, {}
            for slug in ("malik", *PARTLY_NEW):
                rows = [h for h in load("en", slug) if (slug, h["chapter_number"]) not in had_books]
                labels = [str(h["hadith_number"]).strip() for h in rows]
                fixed = fill_zero_labels(labels) if slug == "mishkat" else labels
                pending = None  # chapter title waiting for its hadith
                for h, given, label in zip(rows, labels, fixed):
                    b = (slug, h["chapter_number"])
                    if b not in book_id:
                        book_id[b] = one("""insert into hadith_books (collection_id, book_number, book_label, name_en, name_ar)
                                            values (%s,%s,%s,%s,%s) returning id""", coll[slug], int(b[1]), b[1],
                                         h["chapter_english"].strip(), to_text(h["chapter_arabic"], True))
                    ar, notes, note = to_text(h["arabic"], True), None, []
                    if slug == "malik" and heading_only(h):
                        pending = one("""insert into hadith_chapters (book_id, chapter_key, number_ar, title_ar, position)
                                         values (%s,%s,%s,%s,%s) returning id""", book_id[b], str(h["hadith_number"]),
                                      str(h["hadith_number"]), ar, int(h["hadith_number"]))
                        chapters.append((b[1], pending, h["hadith_number"]))
                        skipped.append(("en", slug, h["hadith_id"], h["sunnah_ref"], "chapter title only: stored as a chapter"))
                        continue
                    chapter = pending if pending and chapters[-1][0] == b[1] else None
                    if slug == "malik" and b[1] == "49":
                        pending = None  # book 49 gives one title only; it covers the one hadith after it
                    if slug == "malik" and ar and "\n" in ar and normalize_ar(ar).startswith("باب "):
                        title, ar = ar.split("\n", 1)
                        chapter = one("""insert into hadith_chapters (book_id, chapter_key, number_ar, title_ar, position)
                                         values (%s,'1','1',%s,1) returning id""", book_id[b], title.strip())
                        chapters.append((b[1], chapter, "1"))
                        label = "1859"  # the source prints the title's number (1) here; 1858 and 1860 are its neighbours
                        note.append("number 1859 taken from its neighbours 1858 and 1860; the source gives 1")
                    if slug == "bulugh":
                        ar, notes = split_footnotes(ar)
                        ar, inside = printed_numbers(ar)
                        also[f"{slug}:{h['hadith_id']}"] = inside
                    if given == "0":
                        note.append(f"number {label} worked out from the numbers around it; the source gives 0")
                    if not label:
                        label = h["sunnah_ref"]
                    if not ar:
                        note.append("no Arabic text in the source")
                    if notes:
                        note.append("Edition's footnotes: " + notes)
                    taken[(slug, label)] += 1
                    key = in_book_key(h["in_book_ref"])
                    ref = f"{slug}:{h['hadith_id']}"
                    new_rows.append((coll[slug], book_id[b], chapter, label, taken[(slug, label)], key[1] if key else None,
                                     ar, DATASET, ref, "\n".join(note) or None))
                    numbers_label[ref] = (slug, label, f"{key[0]}:{key[1]}" if key else None)
                    if english(h):
                        new_en[ref] = english(h)
                    else:
                        skipped.append(("en", slug, h["hadith_id"], h["sunnah_ref"], "imported without English (none in the source)"))
                    if h["grading"]:
                        g = attributed_grade(h["grading"])
                        if not g:
                            raise CheckFailed(f"grading not understood: {h['grading']!r}")
                        grades.append((ref, *g))
            copy_rows(db, "hadiths", ["collection_id", "book_id", "chapter_id", "hadith_number", "number_occurrence",
                                      "book_sequence", "text_ar", "source_dataset", "source_ref", "source_note"], new_rows)
            new_id = dict(db.execute("select source_ref, id from hadiths where source_dataset = %s", (DATASET,)).fetchall())
            check(len(new_id) == len(new_rows), f"{len(new_rows)} new hadith added")

            nums = []
            for ref, (slug, label, inb) in numbers_label.items():
                nums.append((new_id[ref], coll[slug], "sunnah", label, True))
                nums += [(new_id[ref], coll[slug], "sunnah", p, False) for p in label_parts(label)
                         if p != label and not label.startswith("Book")]
                nums += [(new_id[ref], coll[slug], "sunnah", p, False) for p in also.get(ref, []) if not taken.get((slug, p))]
                if inb:
                    nums.append((new_id[ref], coll[slug], "in_book", inb, False))
            copy_rows(db, "hadith_numbers", ["hadith_id", "collection_id", "scheme", "number", "is_primary"], nums)
            albani = one("select id from graders where name_en = 'Al-Albani'")
            copy_rows(db, "hadith_gradings", ["hadith_id", "grader_id", "grader_name", "language", "position", "grade",
                                              "grade_text", "category", "source"],
                      [(new_id[r], albani, by, "ar", 1, g, g, grade_category(g), DATASET) for r, g, by in grades])
            # books in the order of the printed work (introduction first)
            cur.execute("""update hadith_books b set position = o.pos from (
                             select b.id, row_number() over (partition by b.collection_id
                                    order by coalesce(b.book_number, 0), b.id) pos
                             from hadith_books b join hadith_collections c on c.id = b.collection_id
                             where c.slug = any(%s)) o where o.id = b.id""", (["malik", *PARTLY_NEW],))

            # ---------------------------------------------------------- Bulugh we have: footnotes + position map
            bul = {(l, s): (i, a) for i, l, s, a in db.execute(
                """select h.id, b.book_label, h.book_sequence, h.text_ar from hadiths h join hadith_books b on b.id = h.book_id
                   where h.collection_id = %s and h.source_dataset <> %s""", (coll["bulugh"], DATASET))}
            bul_of, n_notes = {}, 0
            for h in load("en", "bulugh"):
                k = in_book_key(h["in_book_ref"])
                if k in bul:
                    body, notes = split_footnotes(to_text(h["arabic"], True))
                    if words(body) != words(bul[k][1]):
                        raise CheckFailed(f"Bulugh {k}: Arabic differs from ours")
                    bul_of[h["hadith_id"]] = bul[k][0]
                    if notes:
                        n_notes += cur.execute("update hadiths set source_note = %s where id = %s and source_note is null",
                                               ("Edition's footnotes: " + notes, bul[k][0])).rowcount
            check(len(bul_of) == len(bul), f"all {len(bul)} Bulugh hadith we had match by place and Arabic ({n_notes} got the footnotes)")

            # ---------------------------------------------------------- Urdu
            ours_of = {}
            for line in matches.open():
                m = json.loads(line)
                if m["lang"] == "ur" and m["cls"].startswith(("exact", "same")) and isinstance(m.get("our_id"), int):
                    ours_of[(m["book"], m["ss_id"])] = m["our_id"]
            musnad = PairIndex()
            for i, a in db.execute("select id, text_ar from hadiths where collection_id = %s", (coll["ahmad"],)):
                musnad.add(i, coll["ahmad"], a)
            by_num = defaultdict(list)
            for i, n in db.execute("""select hadith_id, number from hadith_numbers where collection_id = %s
                                      and scheme in ('sunnah','risala')""", (coll["ahmad"],)):
                if i not in by_num[n]:
                    by_num[n].append(i)
            ur_rows, how = {}, Counter()
            for slug in (*UR_MATCHED, "bulugh", "malik", "ahmad"):
                for h in load("ur", slug):
                    ref, t = f"{slug}:{h['hadith_id']}", urdu(h)
                    hid = new_id.get(ref)
                    if hid is None and slug == "bulugh":
                        hid = bul_of.get(h["hadith_id"])
                    elif hid is None and slug == "ahmad":
                        same = [(musnad.containment(h["arabic"], i), i) for n in label_parts(str(h["hadith_number"]))
                                for i in by_num.get(n, [])]
                        best = max(same, default=(0, None))
                        if best[0] < MATCH_SAME_NUMBER:
                            _, scored = musnad.find(h["arabic"])
                            best = scored[0] if scored and scored[0][0] >= MATCH_PARTIAL else (0, None)
                        hid = best[1]
                    elif hid is None:
                        hid = ours_of.get((slug, h["hadith_id"]))
                    if hid is None or not t:
                        skipped.append(("ur", slug, h["hadith_id"], h["sunnah_ref"], "no matching hadith" if t else "blank"))
                        continue
                    if hid in ur_rows:
                        skipped.append(("ur", slug, h["hadith_id"], h["sunnah_ref"], f"hadith {hid} already has Urdu from another row"))
                        continue
                    ur_rows[hid] = (hid, "ur", t, UR_SOURCE, to_text(h.get("urdu_heading"), False))
                    how[slug + (" (new hadith)" if ref in new_id else "")] += 1
            cols = ["hadith_id", "language_code", "text", "source", "heading"]
            copy_rows(db, "hadith_translations", cols, ur_rows.values())
            copy_rows(db, "hadith_translations", cols, [(new_id[r], "en", t, DATASET, None) for r, t in new_en.items()])
            print("  Urdu:", dict(how))

            # ---------------------------------------------------------- Bukhari 7439
            theirs = [h for h in load("en", "bukhari") if str(h["hadith_number"]) == "7439"]
            old_en = one("select text from hadith_translations where hadith_id = %s and language_code = 'en'", b7439)
            full = english(theirs[0])
            if len(theirs) != 1 or not full.startswith(old_en.strip()) or len(full) < 3000:
                raise CheckFailed("Bukhari 7439 is not the row expected")
            cur.execute("update hadith_translations set text = %s, source = %s where hadith_id = %s and language_code = 'en'",
                        (full, DATASET, b7439))
            cur.execute("delete from embeddings where source_type = 'hadith' and source_id = %s and metadata->>'lang' = 'en'",
                        (b7439,))  # made from the cut text; embed_corpus makes the new one

            # ---------------------------------------------------------- compilation entry -> source
            idx, new_ids, new_prim = PairIndex(), set(new_id.values()), set()
            for i, c, a, kind in db.execute("""select h.id, h.collection_id, h.text_ar, c.kind from hadiths h
                    join hadith_collections c on c.id = h.collection_id where c.kind = 'primary' and h.text_ar is not null"""):
                idx.add(i, c, a)
                if i in new_ids:
                    new_prim.add(i)
            links, tally, near = [], Counter(), []
            have = set(db.execute("select hadith_id, source_hadith_id from hadith_sources").fetchall())
            for i, slug, num, a in db.execute("""select h.id, c.slug, h.hadith_number, h.text_ar from hadiths h
                    join hadith_collections c on c.id = h.collection_id
                    where c.kind = 'compilation' and h.text_ar is not null order by h.id""").fetchall():
                n, scored = idx.find(a, quoted=True)
                best = {}
                for s, t in scored:
                    best.setdefault(idx.coll[t], (s, t))
                top = scored[0][0] if scored else 0.0
                strong = sorted(((s, t) for s, t in best.values() if s >= max(LINK_AUTO, top - LINK_SPREAD)), reverse=True)[:4]
                if n < LINK_MIN_PAIRS:
                    strong = []
                if i not in new_ids:
                    strong = [(s, t) for s, t in strong if t in new_prim]
                for s, t in strong:
                    if (i, t) not in have:
                        links.append((i, t, "text_match", round(s, 3)))
                if i in new_ids:
                    tally[f"{slug}: " + ("linked" if strong else "no source found")] += 1
                    if not strong and top >= 0.5:
                        near.append((slug, num, i, round(top, 3), scored[0][1], n))
                elif strong:
                    tally["older entries that gained a source"] += 1
            copy_rows(db, "hadith_sources", ["hadith_id", "source_hadith_id", "method", "score"], links)
            print("  compilation sources:", dict(tally), "links", len(links))

            for slug in PARTLY_NEW:
                n = sum(1 for r in new_rows if r[0] == coll[slug])
                labels = sorted({k[1] for k in book_id if k[0] == slug} - {k[1] for k in had_books if k[0] == slug}, key=int)
                cur.execute("update hadith_collections set source = source || %s where id = %s",
                            (f"; book{'s' if len(labels) > 1 else ''} {', '.join(labels)} ({n} hadith) via Sunnah Source (2026-12-17)", coll[slug]))
            cur.execute("update hadith_collections c set total_hadith = (select count(*) from hadiths h where h.collection_id = c.id)")

            # ---------------------------------------------------------- checks
            print("checks:")
            check(one(digest, DATASET) == d0, "every hadith we had is unchanged (text, numbers, links)")
            check(one(tr_digest, b7439, DATASET) == t0, "every English translation we had is unchanged, except Bukhari 7439")
            check(one("select count(*) from hadiths") == before["hadiths"] + len(new_rows), "hadith count adds up")
            check(one("select count(*) from hadith_translations") == before["hadith_translations"] + len(ur_rows) + len(new_en),
                  f"translations add up: {len(ur_rows)} Urdu, {len(new_en)} English added")
            check(one("select count(*) from hadith_gradings") == before["hadith_gradings"] + len(grades), f"{len(grades)} gradings added")
            total = {c: n for c, n in db.execute("""select c.slug, count(*) from hadiths h join hadith_collections c
                                                   on c.id = h.collection_id where c.slug = any(%s) group by 1""",
                                                 (["malik", *PARTLY_NEW],))}
            want = {s: len(load("en", s)) for s in total}
            want["malik"] -= sum(1 for s in skipped if s[1] == "malik" and s[4].startswith("chapter title"))
            check(total == want, f"collections complete: {total}")
            check(one("select count(*) from hadiths where source_dataset = %s and text_ar ~ '[0-9]{4}\\)'", DATASET) == 0,
                  "no footnote numbers of the (1726) kind left in the Arabic")
            blank = one("select count(*) from hadiths where source_dataset = %s and coalesce(btrim(text_ar), '') = ''", DATASET)
            check(blank == 125, f"{blank} Malik rows have no Arabic, as in the source")
            check(one("""select count(*) from hadiths h where h.source_dataset = %s and coalesce(btrim(h.text_ar), '') = ''
                         and not exists (select 1 from hadith_translations t where t.hadith_id = h.id)""", DATASET) == 0,
                  "no hadith is empty in every language")
            check(one("select count(*) from hadiths where source_dataset = %s and not exists "
                      "(select 1 from hadith_numbers n where n.hadith_id = hadiths.id and n.scheme = 'sunnah')", DATASET) == 0,
                  "every new hadith can be looked up by its number")

            with (review / "not_imported_or_incomplete.tsv").open("w") as f:
                f.write("lang\tbook\tsunnahsource_id\treference\twhat\n")
                f.writelines("\t".join(map(str, s)) + "\n" for s in skipped)
            with (review / "compilation_near_misses.tsv").open("w") as f:
                f.write("collection\tnumber\thadith_id\tscore\tbest_source_id\tword_pairs\n")
                f.writelines("\t".join(map(str, s)) + "\n" for s in near)
            print("  listed:", dict(Counter((s[0], s[1], s[4].split(" already")[0][:45] if "already" not in s[4] else "duplicate Urdu row") for s in skipped)))
            if not apply:
                raise DryRun
    except DryRun:
        print("DRY RUN: everything rolled back (add --apply to keep it)")
        return
    print("APPLIED")


if __name__ == "__main__":
    try:
        main()
    except CheckFailed as e:
        sys.exit(f"CHECK FAILED (rolled back): {e}")
