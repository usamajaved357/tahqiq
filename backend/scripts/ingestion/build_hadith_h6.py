"""H6: build the sunnah.com hadith tables into a LOCAL copy of the hadith database.

Input
  TARGET_DSN   a local copy of the hadith DB (restored Neon snapshot) at alembic
               a7c4e2d91b30; refused unless the host is localhost
  STAGING_DSN  tahqiq_sunnah_staging: h3_* (normalized sunnah.com data) and
               h4_crosswalk (old fawazahmed0 row -> sunnah.com hadith)
  REVIEW_DIR   where the review files are written
  data/sunnah_corrections.json  reviewed corrections (number typos, glued words)

What it does (docs/SUNNAH_MIGRATION.md, "H6 design"), in one transaction:
  * six books: each old row matched in H4 keeps its id (links stay valid) and
    takes sunnah.com's number, book, chapter and text; rows H4 merged fold into
    the lowest id; empty unplaced rows are deleted; sunnah.com hadith with no old
    row are inserted. fawazahmed0 gradings and all its translations are removed.
  * new collections: Al-Adab al-Mufrad, al-Shamaʾil (primary) and the six
    compilations (Riyad as-Salihin, Mishkat, Bulugh, Forty, Hisn, Virtues).
  * sunnah.com's partial Musnad Ahmad and al-Thulathiyyat are matched onto the
    Shamela Musnad Ahmad rows (English + Darussalam grades + numbers), not loaded
    as collections.
  * related_hadith_ids rewritten through the old -> new id map.
  * hadith_numbers, graders, gradings (both languages), chapters, narrators,
    Quran references, and compilation -> source links (hadith_sources).
  * checks; any failure rolls everything back.

Usage (from backend/):
  .venv/bin/python -m scripts.ingestion.build_hadith_h6 TARGET_DSN STAGING_DSN REVIEW_DIR
"""
from __future__ import annotations

import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path
from urllib.parse import urlparse

import psycopg

from app.services.grades import grade_category
from scripts.ingestion.crosswalk_sunnah import pairs, toks_ar

SIX = ("bukhari", "muslim", "nasai", "abudawud", "tirmidhi", "ibnmajah")
PARTIAL = ("ahmad", "thulathiyyat")  # matched onto the Shamela Musnad Ahmad
OLD_DATASET = "fawazahmed0-hadith-api"
NEW_DATASET = "sunnah.com"
SCHEMA_REVISION = "a7c4e2d91b30"
CORRECTIONS = Path(__file__).parent / "data" / "sunnah_corrections.json"

# existing collection rows (name is kept: the reference parser uses it)
EXISTING = {
    "Sahih al-Bukhari": "bukhari", "Sahih Muslim": "muslim", "Sunan an-Nasa'i": "nasai",
    "Sunan Abu Dawud": "abudawud", "Jami At-Tirmidhi": "tirmidhi", "Sunan Ibn Majah": "ibnmajah",
    "Musnad Ahmad": "ahmad", "Sunan al-Kubra": "nasai_kubra",
}
SHAMELA = {
    "ahmad": ("مسند أحمد", "Shamela: Musnad Ahmad, ed. Shuʿayb al-Arnaʾut et al. (Muʾassasat al-Risala)"),
    "nasai_kubra": ("السنن الكبرى للنسائي", "Shamela: al-Sunan al-Kubra of al-Nasaʾi (Muʾassasat al-Risala)"),
}
SUNNAH_SOURCE = "sunnah.com (API, 2026-12-02; gaps from its HadithTable.sql export of 2026-06-19)"

GRADERS = [
    ("Ijma (Sahihayn)", "الصحيحان",
     "Sahih al-Bukhari and Sahih Muslim: sunnah.com marks each hadith Sahih without naming a grader "
     "(the ummah's acceptance of the two Sahihs; project-documentation section 3)"),
    ("Al-Albani", "الألباني", None),
    ("Darussalam", "دار السلام", "grades of Darussalam's English edition, as given on sunnah.com"),
    ("Zubair ʿAli Zaʾi", "زبير علي زئي", None),
    ("Shuʿayb al-Arnaʾut", "شعيب الأرنؤوط",
     "read from each hadith's footnote in the Risala edition of Musnad Ahmad"),
    ("Unattributed", "غير منسوب", "the source gives the grade without naming who graded it"),
]
GRADER_ALIAS = {
    "Al-Albani": "Al-Albani", "الألباني": "Al-Albani",
    "Darussalam": "Darussalam",
    "Zubair `Aliza'i": "Zubair ʿAli Zaʾi", "زبیر علی زئی": "Zubair ʿAli Zaʾi",
    "Shu'ayb al-Arna'ut": "Shuʿayb al-Arnaʾut",
}

AR_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")
LINK_AUTO = 0.65     # share of a compilation entry's word pairs found in the source hadith
LINK_REVIEW = 0.5    # (after stock phrases are removed; samples read 2026-12-17: 0.6-0.8 = same report,
                     #  other wording or riwaya; below 0.65 is listed for review instead)
LINK_SPREAD = 0.15   # a further source collection is linked only if close to the best match
MATCH_PARTIAL = 0.8  # sunnah.com Ahmad/Thulathiyyat -> Musnad row by text alone (siblings are close: stricter)
MATCH_SAME_NUMBER = 0.6  # ... when sunnah.com's Musnad number is the Risala number too
LINK_MIN_PAIRS = 6   # shorter entries (a line of du'a) are never linked automatically
RARE_DF = 80
# sunnah.com's book list gives al-Shamaʾil's book "8b" (hadith 368-369) the id "-8";
# its hadith and chapter rows say "8b"
BOOK_LABEL_FIX = {("shamail", "-8"): "8b"}
TOP_CANDIDATES = 25


class CheckFailed(Exception):
    pass


def check(ok: bool, msg: str) -> None:
    if not ok:
        raise CheckFailed(msg)
    print("  ok:", msg)


def copy_rows(conn, table: str, cols: list[str], rows) -> None:
    with conn.cursor().copy(f"copy {table} ({', '.join(cols)}) from stdin") as cp:
        for r in rows:
            cp.write_row(r)


def label_parts(label: str) -> list[str]:
    """'3722, 3723' -> ['3722', '3723']; '9775/ 9776' -> ['9775', '9776']."""
    return [p.strip() for p in re.split(r"[,/]", label) if p.strip()]


# --------------------------------------------------------------------------- text index
# Stock phrases that differ between a compilation's quotation and the source hadith
# without changing the report: salutations (also ﷺ, which normalize_ar expands) and
# the compiler's attribution at the end («رواه أبو داود», «متفق عليه», «أخرجه البخاري»).
SALUTATIONS = [("صلي", "الله", "عليه", "وسلم"), ("رضي", "الله", "عنه"), ("رضي", "الله", "عنها"),
               ("رضي", "الله", "عنهما"), ("رضي", "الله", "عنهم"), ("عليه", "السلام")]
ATTRIBUTION = {"رواه", "اخرجه", "متفق"}


def match_tokens(text_ar: str | None, quoted: bool = False) -> list[str]:
    t = toks_ar(text_ar)
    out, i = [], 0
    while i < len(t):
        for s in SALUTATIONS:
            if tuple(t[i:i + len(s)]) == s:
                i += len(s)
                break
        else:
            out.append(t[i])
            i += 1
    if quoted and out:
        if out[0] == "وعن":
            out[0] = "عن"
        cut = [j for j, w in enumerate(out) if w in ATTRIBUTION and j >= 0.6 * len(out)]
        if cut:
            out = out[:cut[0]]
    return out


class PairIndex:
    """Rare word pairs -> hadith ids, for finding the hadith a text quotes."""

    def __init__(self) -> None:
        self.post: dict[tuple, list[int]] = defaultdict(list)
        self.pairs: dict[int, set] = {}
        self.coll: dict[int, int] = {}

    def add(self, hid: int, coll_id: int, text_ar: str | None) -> None:
        p = pairs(match_tokens(text_ar))
        self.pairs[hid], self.coll[hid] = p, coll_id
        for x in p:
            self.post[x].append(hid)

    def find(self, text_ar: str | None, only_coll: int | None = None,
             quoted: bool = False) -> tuple[int, list[tuple[float, int]]]:
        q = pairs(match_tokens(text_ar, quoted))
        hits = Counter()
        for x in sorted(q):  # fixed order: ties resolve the same way on every run
            ids = self.post.get(x)
            if ids and len(ids) <= RARE_DF:
                for h in ids:
                    if only_coll is None or self.coll[h] == only_coll:
                        hits[h] += 1
        scored = sorted(((len(q & self.pairs[h]) / len(q), h) for h, _ in hits.most_common(TOP_CANDIDATES)),
                        key=lambda t: (-t[0], t[1])) if q else []
        return len(q), scored

    def containment(self, text_ar: str | None, hid: int) -> float:
        q = pairs(match_tokens(text_ar))
        return len(q & self.pairs[hid]) / len(q) if q else 0.0


# --------------------------------------------------------------------------- main
def main() -> None:
    target_dsn, staging_dsn, review_dir = sys.argv[1], sys.argv[2], Path(sys.argv[3])
    review_dir.mkdir(parents=True, exist_ok=True)
    corr = json.loads(CORRECTIONS.read_text())

    # autocommit: the build below is ONE explicit transaction (with tgt.transaction()), not a savepoint
    tgt = psycopg.connect(target_dsn, autocommit=True)
    host = tgt.info.host or ""
    if host not in ("localhost", "127.0.0.1", "::1") and not host.startswith("/"):
        sys.exit(f"refusing: target host {host!r} is not local")
    stg = psycopg.connect(staging_dsn)

    # ------------------------------------------------------------------ preflight
    rev = tgt.execute("select version_num from alembic_version").fetchone()[0]
    if rev != SCHEMA_REVISION:
        sys.exit(f"target is at alembic {rev}, expected {SCHEMA_REVISION}")
    if tgt.execute("select count(*) from hadiths where source_dataset = %s", (NEW_DATASET,)).fetchone()[0]:
        sys.exit("target already built — restore a fresh copy first")
    n_old = tgt.execute("select count(*) from hadiths where source_dataset = %s", (OLD_DATASET,)).fetchone()[0]
    links_before = tgt.execute("select coalesce(sum(cardinality(related_hadith_ids)), 0) from hadiths").fetchone()[0]
    print(f"target: {n_old} fawazahmed0 rows, {links_before} link entries")

    # ------------------------------------------------------------------ staging data
    H = {}  # urn -> dict
    for (urn, coll, book, chap, num, occ, seq, ar, en, matn, src_ar, src_en, note) in stg.execute(
            """select ar_urn, collection, book_number, chapter_id, hadith_number, number_occurrence,
                      book_sequence, text_ar, text_en, matn_ar, source_ar, source_en, fix_note
               from h3_hadith"""):
        H[urn] = dict(coll=coll, book=book, chap=chap, num=num, seq=seq, ar=ar, en=en, matn=matn,
                      src_ar=src_ar, src_en=src_en, note=note, original=None)
    colls = {r[0]: r[1:] for r in stg.execute("select name, title_en, title_ar, kind from h3_collection")}
    books = stg.execute("""select b.collection, b.book_number, b.name_en, b.name_ar,
                                  (select min(h.ar_urn) from h3_hadith h
                                    where h.collection = b.collection and h.book_number = b.book_number)
                           from h3_book b""").fetchall()
    chapters = stg.execute("""select collection, book_number, chapter_id, en_chapter_number, ar_chapter_number,
                                     title_en, title_ar, intro_en, intro_ar, ending_en, ending_ar
                              from h3_chapter""").fetchall()
    grades = stg.execute("""select ar_urn, lang, position, graded_by, grade_raw, grade_text
                            from h3_grading order by ar_urn, lang, position""").fetchall()
    narr = stg.execute("""select ar_urn, position, narrator_id, role, name_in_text, full_name
                          from h3_narrator order by ar_urn, position""").fetchall()
    qrefs = stg.execute("select ar_urn, surah, ayah_start, ayah_end, found_by from h3_quran_ref").fetchall()
    hlinks = stg.execute("select distinct ar_urn, href from h3_hadith_link").fetchall()
    xwalk = stg.execute("select old_id, collection, old_number, ar_urn, kind, n_links from h4_crosswalk").fetchall()
    check(len(xwalk) == n_old, f"crosswalk covers all {n_old} old rows")

    # ------------------------------------------------------------------ corrections
    for c in corr["number_labels"]:
        h = H[c["ar_urn"]]
        if (h["coll"], h["num"]) != (c["collection"], c["sunnah_label"]):
            raise CheckFailed(f"correction does not fit the data: {c}")
        h["original"], h["num"] = h["num"], c["corrected"]
    by_label = defaultdict(list)
    for urn, h in H.items():
        by_label[(h["coll"], h["num"])].append(urn)
    for c in corr["glued_words"]:
        urns = by_label[(c["collection"], c["hadith_number"])]
        hits = [u for u in urns if H[u]["ar"].count(c["sunnah_text"]) == 1]
        if len(hits) != 1:
            raise CheckFailed(f"glued word not found exactly once: {c}")
        h = H[hits[0]]
        h["ar"] = h["ar"].replace(c["sunnah_text"], c["corrected"])
        if h["matn"]:
            h["matn"] = h["matn"].replace(c["sunnah_text"], c["corrected"])
        h["note"] = "; ".join(filter(None, [h["note"], f"glued words split: {c['corrected']} ({c['evidence']})"]))
    # occurrence of each printed label, in sunnah.com order (urn order)
    for key, urns in by_label.items():
        for i, u in enumerate(sorted(urns), 1):
            H[u]["occ"] = i
    print(f"corrections: {len(corr['number_labels'])} numbers, {len(corr['glued_words'])} glued words")

    # ------------------------------------------------------------------ old -> new
    keeper_of_urn: dict[int, int] = {}
    for oid, _, _, urn, _, _ in xwalk:
        if urn is not None:
            keeper_of_urn[urn] = min(oid, keeper_of_urn.get(urn, oid))
    id_map: dict[int, int | None] = {}
    for oid, _, _, urn, kind, nl in xwalk:
        if urn is None:
            if nl:
                raise CheckFailed(f"unplaced old row {oid} carries {nl} links")
            id_map[oid] = None
        else:
            id_map[oid] = keeper_of_urn[urn]

    review = {}
    with tgt.transaction():
        cur = tgt.cursor()
        # -------------------------------------------------------------- graders
        for name_en, name_ar, note in GRADERS:
            cur.execute("insert into graders (name_en, name_ar, note) values (%s, %s, %s)", (name_en, name_ar, note))
        grader_id = dict(tgt.execute("select name_en, id from graders").fetchall())

        # -------------------------------------------------------------- collections
        coll_id = {}
        for cid, name in tgt.execute("select id, name from hadith_collections").fetchall():
            slug = EXISTING.get(name)
            if slug is None:
                raise CheckFailed(f"unexpected collection {name!r}")
            if slug in SHAMELA:
                name_ar, source = SHAMELA[slug]
            else:
                name_ar, source = colls[slug][1], SUNNAH_SOURCE
            cur.execute("update hadith_collections set slug = %s, name_ar = %s, kind = 'primary', source = %s "
                        "where id = %s", (slug, name_ar, source, cid))
            coll_id[slug] = cid
        for slug, (title_en, title_ar, kind) in sorted(colls.items()):
            if slug in coll_id or slug in PARTIAL:
                continue
            coll_id[slug] = cur.execute(
                "insert into hadith_collections (name, name_ar, slug, kind, source) values (%s, %s, %s, %s, %s) "
                "returning id", (title_en, title_ar, slug, "compilation" if kind == "compilation" else "primary",
                                 SUNNAH_SOURCE)).fetchone()[0]
        loaded = [s for s in colls if s not in PARTIAL]

        # -------------------------------------------------------------- remove fawazahmed0 grades/translations
        n_tr = cur.execute("delete from hadith_translations t using hadiths h where h.id = t.hadith_id "
                           "and h.source_dataset = %s", (OLD_DATASET,)).rowcount
        n_gr = cur.execute("delete from hadith_gradings g using hadiths h where h.id = g.hadith_id "
                           "and h.source_dataset = %s", (OLD_DATASET,)).rowcount
        check(tgt.execute("select count(*) from hadith_translations").fetchone()[0] == 0,
              f"all {n_tr} translations were fawazahmed0's and are removed")
        print(f"  removed {n_gr} fawazahmed0 gradings")

        # -------------------------------------------------------------- books
        old_books = [r[0] for r in tgt.execute(
            "select distinct book_id from hadiths where source_dataset = %s", (OLD_DATASET,))]
        cur.execute("update hadith_books set book_number = null, book_label = 'old:' || id where id = any(%s)",
                    (old_books,))
        book_id = {}
        by_coll_books = defaultdict(list)
        for coll, label, name_en, name_ar, first_urn in books:
            if (coll, label) in BOOK_LABEL_FIX:
                label = BOOK_LABEL_FIX[(coll, label)]
                first_urn = min(u for u, h in H.items() if h["coll"] == coll and h["book"] == label)
            if coll in loaded:
                by_coll_books[coll].append((first_urn if first_urn is not None else 10 ** 12, label, name_en, name_ar))
        for coll, bl in by_coll_books.items():
            for pos, (_, label, name_en, name_ar) in enumerate(sorted(bl), 1):
                num = int(label) if re.fullmatch(r"-?\d+", label) else None
                book_id[(coll, label)] = cur.execute(
                    "insert into hadith_books (collection_id, book_number, book_label, position, name_en, name_ar) "
                    "values (%s, %s, %s, %s, %s, %s) returning id",
                    (coll_id[coll], num, label, pos, name_en, name_ar)).fetchone()[0]

        # -------------------------------------------------------------- chapters
        chap_rows = defaultdict(list)
        for (coll, label, cid, n_en, n_ar, t_en, t_ar, i_en, i_ar, e_en, e_ar) in chapters:
            if coll in loaded:
                chap_rows[(coll, label)].append((float(cid), cid, n_en, n_ar, t_en, t_ar, i_en, i_ar, e_en, e_ar))
        rows = []
        for (coll, label), cl in chap_rows.items():
            for pos, (_, cid, *rest) in enumerate(sorted(cl), 1):
                rows.append((book_id[(coll, label)], cid, *rest, pos))
        copy_rows(tgt, "hadith_chapters", ["book_id", "chapter_key", "number_en", "number_ar", "title_en", "title_ar",
                                           "intro_en", "intro_ar", "ending_en", "ending_ar", "position"], rows)
        chapter_id = {}
        for cid, bid, key in tgt.execute("select id, book_id, chapter_key from hadith_chapters"):
            chapter_id[(bid, key)] = cid

        # -------------------------------------------------------------- hadiths
        cur.execute("update hadiths set hadith_number = 'old:' || id where source_dataset = %s", (OLD_DATASET,))
        cur.execute("""create temp table t_h (urn int, keep int, collection_id int, book_id int, chapter_id int,
                       num text, occ int, seq int, ar text, matn text, note text) on commit drop""")
        rows = []
        for urn, h in H.items():
            if h["coll"] in PARTIAL:
                continue
            bid = book_id[(h["coll"], h["book"])]
            rows.append((urn, keeper_of_urn.get(urn), coll_id[h["coll"]], bid, chapter_id.get((bid, h["chap"])),
                         h["num"], h["occ"], h["seq"], h["ar"], h["matn"], h["note"]))
        copy_rows(tgt, "t_h", ["urn", "keep", "collection_id", "book_id", "chapter_id", "num", "occ", "seq",
                               "ar", "matn", "note"], rows)
        check(sum(1 for r in rows if r[4] is None) == 0, "every hadith has its chapter")
        n_upd = cur.execute("""update hadiths h set collection_id = t.collection_id, book_id = t.book_id,
                chapter_id = t.chapter_id, hadith_number = t.num, number_occurrence = t.occ, book_sequence = t.seq,
                text_ar = t.ar, matn_ar = t.matn, source_dataset = %s, source_ref = t.urn::text, source_note = t.note
              from t_h t where t.keep = h.id""", (NEW_DATASET,)).rowcount
        n_ins = cur.execute("""insert into hadiths (collection_id, book_id, chapter_id, hadith_number, number_occurrence,
                book_sequence, text_ar, matn_ar, source_dataset, source_ref, source_note)
              select collection_id, book_id, chapter_id, num, occ, seq, ar, matn, %s, urn::text, note
              from t_h where keep is null""", (NEW_DATASET,)).rowcount
        print(f"  hadiths: {n_upd} old rows updated in place, {n_ins} inserted")
        urn_id = {int(r): i for i, r in tgt.execute(
            "select id, source_ref from hadiths where source_dataset = %s", (NEW_DATASET,))}
        check(len(urn_id) == len(rows), f"all {len(rows)} sunnah.com hadith loaded")

        # -------------------------------------------------------------- links
        stats = Counter()
        new_rel = []
        for hid, rel in tgt.execute("select id, related_hadith_ids from hadiths where related_hadith_ids is not null"):
            src = id_map.get(hid, hid)
            if src is None:
                raise CheckFailed(f"row {hid} carries links but is retired")
            out = []
            for r in rel:
                m = id_map.get(r, r)
                if m is None:
                    raise CheckFailed(f"link {hid}->{r} points at a retired row")
                if m == src:
                    stats["dropped (both ends merged into one hadith)"] += 1
                    continue
                stats["re-pointed" if m != r else "unchanged"] += 1
                out.append(m)
            new_rel.append((src, out))
        merged_rel = defaultdict(set)
        for src, out in new_rel:
            merged_rel[src].update(out)
        cur.execute("update hadiths set related_hadith_ids = null where related_hadith_ids is not null")
        cur.execute("create temp table t_rel (id int, rel int[]) on commit drop")
        copy_rows(tgt, "t_rel", ["id", "rel"], [(k, sorted(v)) for k, v in merged_rel.items() if v])
        cur.execute("update hadiths h set related_hadith_ids = t.rel from t_rel t where t.id = h.id")
        print("  links:", dict(stats))

        # -------------------------------------------------------------- retire folded / empty old rows
        gone = [oid for oid, m in id_map.items() if m != oid]
        cur.execute("delete from embeddings where source_type = 'hadith' and source_id = any(%s)", (gone,))
        n_del = cur.execute("delete from hadiths where id = any(%s)", (gone,)).rowcount
        cur.execute("delete from hadith_books b where b.book_label like 'old:%%' "
                    "and not exists (select 1 from hadiths h where h.book_id = b.id)")
        check(n_del == len(gone), f"{n_del} old rows retired (merged into their twin or empty)")
        check(tgt.execute("select count(*) from hadiths where source_dataset = %s", (OLD_DATASET,)).fetchone()[0] == 0,
              "no fawazahmed0 row left")
        check(tgt.execute("select count(*) from hadith_books where book_label like 'old:%%'").fetchone()[0] == 0,
              "no old book left")

        # -------------------------------------------------------------- numbers
        nums = []
        for urn, hid in urn_id.items():
            h = H[urn]
            cid = coll_id[h["coll"]]
            nums.append((hid, cid, "sunnah", h["num"], True))
            for p in label_parts(h["num"]):
                if p != h["num"]:
                    nums.append((hid, cid, "sunnah", p, False))
            if h["seq"] is not None:
                nums.append((hid, cid, "in_book", f"{h['book']}:{h['seq']}", False))
            if h["original"]:
                nums.append((hid, cid, "sunnah_original", h["original"], False))
        for oid, coll, onum, urn, _, _ in xwalk:
            if urn is not None:
                nums.append((keeper_of_urn[urn], coll_id[coll], "fawazahmed0", onum, False))
        risala = defaultdict(list)  # western-digit number -> musnad ids (for matching sunnah.com's Ahmad)
        for hid, cid, slug, num in tgt.execute("""select h.id, h.collection_id, c.slug, h.hadith_number from hadiths h
                join hadith_collections c on c.id = h.collection_id where c.slug in ('ahmad', 'nasai_kubra')"""):
            w = num.translate(AR_DIGITS)
            nums.append((hid, cid, "risala", w, True))
            for p in label_parts(w):
                if p != w:
                    nums.append((hid, cid, "risala", p, False))
            if slug == "ahmad":
                for p in label_parts(w):
                    risala[p].append(hid)
        seen = set()
        nums = [n for n in nums if (n[0], n[2], n[3]) not in seen and not seen.add((n[0], n[2], n[3]))]
        copy_rows(tgt, "hadith_numbers", ["hadith_id", "collection_id", "scheme", "number", "is_primary"], nums)

        # -------------------------------------------------------------- text index (targets for matching)
        idx = PairIndex()
        for hid, cid, ar in tgt.execute("""select h.id, h.collection_id, h.text_ar from hadiths h
                join hadith_collections c on c.id = h.collection_id where c.kind = 'primary'"""):
            idx.add(hid, cid, ar)

        # -------------------------------------------------------------- sunnah.com Ahmad / Thulathiyyat -> Musnad
        partial_map, unmatched = {}, []
        for urn, h in sorted(H.items()):
            if h["coll"] not in PARTIAL:
                continue
            best = None
            if h["coll"] == "ahmad":
                for mid in risala.get(h["num"], []):
                    c = idx.containment(h["ar"], mid)
                    if c >= MATCH_SAME_NUMBER and (best is None or c > best[0]):
                        best = (c, mid, "same number")
            if best is None:
                n, scored = idx.find(h["ar"], only_coll=coll_id["ahmad"])
                if scored and scored[0][0] >= MATCH_PARTIAL:
                    best = (scored[0][0], scored[0][1], "text")
            if best is None:
                n, scored = idx.find(h["ar"], only_coll=coll_id["ahmad"])
                unmatched.append((h["coll"], h["num"], urn, round(scored[0][0], 3) if scored else 0,
                                  scored[0][1] if scored else None, (h["ar"] or "")[:120]))
                continue
            partial_map[urn] = best
        rows_tr, rows_num = [], []
        have_en = set()
        for urn, (c, mid, how) in sorted(partial_map.items(), key=lambda kv: (H[kv[0]]["coll"] != "ahmad", kv[0])):
            h = H[urn]
            if h["en"] and mid not in have_en:
                rows_tr.append((mid, "en", h["en"], f"sunnah.com {h['coll']} {h['num']}"))
                have_en.add(mid)
            rows_num.append((mid, coll_id["ahmad"], "sunnah" if h["coll"] == "ahmad" else "thulathiyyat", h["num"], False))
            urn_id[urn] = mid
        seen = set()
        rows_num = [n for n in rows_num if (n[0], n[2], n[3]) not in seen and not seen.add((n[0], n[2], n[3]))]
        copy_rows(tgt, "hadith_numbers", ["hadith_id", "collection_id", "scheme", "number", "is_primary"], rows_num)
        review["ahmad_unmatched"] = unmatched
        print(f"  sunnah.com Ahmad/Thulathiyyat: {len(partial_map)} matched onto Musnad rows "
              f"({Counter(v[2] for v in partial_map.values())}), {len(unmatched)} unmatched")

        # -------------------------------------------------------------- translations
        for urn, hid in urn_id.items():
            h = H[urn]
            if h["coll"] not in PARTIAL and h["en"] and h["en"].strip():
                rows_tr.append((hid, "en", h["en"], NEW_DATASET))
        copy_rows(tgt, "hadith_translations", ["hadith_id", "language_code", "text", "source"], rows_tr)

        # -------------------------------------------------------------- gradings
        rows_g, unknown = [], Counter()
        for urn, lang, pos, by, raw, txt in grades:
            h = H[urn]
            hid = urn_id.get(urn)
            if hid is None:
                continue  # an unmatched Ahmad hadith
            if h["coll"] == "thulathiyyat":
                continue  # unattributed; the Musnad row has al-Arnaʾut's grade
            if by:
                canon = GRADER_ALIAS.get(by)
                if canon is None:
                    unknown[by] += 1
                    continue
                name = by
            else:
                canon = "Ijma (Sahihayn)" if h["coll"] in ("bukhari", "muslim") else "Unattributed"
                name = canon if lang == "en" else dict((g[0], g[1]) for g in GRADERS)[canon]
            rows_g.append((hid, grader_id[canon], name, lang, pos, raw, txt, grade_category(txt or raw),
                           NEW_DATASET))
        check(not unknown, f"every grader is known {dict(unknown) or ''}")
        # Ahmad: sunnah.com positions start at 1 per language; the Musnad row already has al-Arnaʾut (en, 1)
        fixed = []
        taken = Counter()
        for hid, gid, name, lang, pos, *rest in rows_g:
            fixed.append([hid, gid, name, lang, pos, *rest])
        musnad_ids = {mid for _, mid, _ in partial_map.values()}
        for r in fixed:
            if r[0] in musnad_ids:
                taken[(r[0], r[3])] += 1
                r[4] = 1 + taken[(r[0], r[3])]  # after al-Arnaʾut
        seen = set()
        fixed = [r for r in fixed if (r[0], r[3], r[4]) not in seen and not seen.add((r[0], r[3], r[4]))]
        copy_rows(tgt, "hadith_gradings", ["hadith_id", "grader_id", "grader_name", "language", "position", "grade",
                                           "grade_text", "category", "source"], fixed)
        # al-Arnaʾut's Musnad gradings: attach grader and category
        cur.execute("""update hadith_gradings set grader_id = %s, language = 'en', grade_text = grade,
                       source = 'Shamela: Musnad Ahmad (Risala), footnote' where grader_name = %s""",
                    (grader_id["Shuʿayb al-Arnaʾut"], "Shu'ayb al-Arna'ut"))
        cats = {g: grade_category(g) for (g,) in tgt.execute(
            "select distinct grade from hadith_gradings where category is null")}
        cur.execute("create temp table t_cat (grade text, category text) on commit drop")
        copy_rows(tgt, "t_cat", ["grade", "category"], list(cats.items()))
        cur.execute("update hadith_gradings g set category = t.category from t_cat t "
                    "where g.category is null and t.grade = g.grade")

        # -------------------------------------------------------------- narrators, Quran references
        nar = {}  # sunnah.com narrator id -> full name (as written in the text where no full name is given)
        for urn, pos, nid, role, name_in, full in narr:
            if full and full.strip():
                nar[nid] = full.strip()
        for urn, pos, nid, role, name_in, full in narr:
            nar.setdefault(nid, (name_in or "").strip() or f"narrator {nid}")
        copy_rows(tgt, "narrators", ["sunnah_id", "name_ar"], sorted(nar.items()))
        nar_id = dict(tgt.execute("select sunnah_id, id from narrators").fetchall())
        copy_rows(tgt, "hadith_narrators", ["hadith_id", "position", "narrator_id", "role", "name_in_text"],
                  [(urn_id[u], p, nar_id[n], r, t) for u, p, n, r, t, _ in narr if u in urn_id])
        seen = set()
        q = []
        for u, s, a, b, f in qrefs:
            if u in urn_id and (urn_id[u], s, a, b) not in seen:
                seen.add((urn_id[u], s, a, b))
                q.append((urn_id[u], s, a, b, f))
        copy_rows(tgt, "hadith_quran_refs", ["hadith_id", "surah", "ayah_start", "ayah_end", "found_by"], q)

        # -------------------------------------------------------------- compilation -> source hadith
        comp = {coll_id[s] for s, v in colls.items() if v[2] == "compilation"}
        num_lookup = defaultdict(list)
        def nkey(n: str) -> str:  # sunnah.com URLs write "394a" for the label "394 a"
            return re.sub(r"\s+", "", n).lower()

        base_lookup = defaultdict(list)  # "muslim:780" names the group "780 a", "780 b", ... -> the first
        for hid, cid, scheme, num in tgt.execute(
                "select hadith_id, collection_id, scheme, number from hadith_numbers order by number, hadith_id"):
            num_lookup[(cid, scheme, nkey(num))].append(hid)
            m = re.fullmatch(r"(\d+)\s*[a-z]", num)
            if scheme == "sunnah" and m:
                base_lookup[(cid, m.group(1))].append(hid)
        link_rows, skipped_links = {}, Counter()
        for urn, href in hlinks:
            h = H[urn]
            src_hid = urn_id.get(urn)
            if src_hid is None or coll_id.get(h["coll"]) not in comp:
                skipped_links["inside a primary collection (cross-reference, not a quotation)"] += 1
                continue
            path = urlparse(href).path.strip("/")
            m1 = re.fullmatch(r"([a-z]+):(.+)", path)
            m2 = re.fullmatch(r"([a-z]+)/([^/]+)/(\d+)", path)
            target = []
            if m1 and m1.group(1) in coll_id:
                cid = coll_id[m1.group(1)]
                target = (num_lookup.get((cid, "sunnah", nkey(m1.group(2))))
                          or num_lookup.get((cid, "risala", nkey(m1.group(2))))
                          or base_lookup.get((cid, m1.group(2))) or [])
            elif m2 and m2.group(1) in coll_id:
                target = num_lookup.get((coll_id[m2.group(1)], "in_book", f"{m2.group(2)}:{m2.group(3)}"), [])
            if not target:
                skipped_links[f"target not in our database ({path.split(':')[0].split('/')[0]})"] += 1
                continue
            link_rows[(src_hid, target[0])] = ("sunnah_link", None, f"sunnah.com link {href}")
        auto, to_review, none_found = 0, [], []
        comp_rows = tgt.execute("""select h.id, c.slug, h.hadith_number, h.text_ar from hadiths h
                join hadith_collections c on c.id = h.collection_id where c.kind = 'compilation' order by h.id""").fetchall()
        for hid, slug, num, ar in comp_rows:
            n, scored = idx.find(ar, quoted=True)
            best_per_coll = {}
            for c, tid in scored:
                tc = idx.coll[tid]
                if tc not in best_per_coll:
                    best_per_coll[tc] = (c, tid)
            top = scored[0][0] if scored else 0.0
            strong = [(c, tid) for c, tid in best_per_coll.values() if c >= max(LINK_AUTO, top - LINK_SPREAD)]
            if strong and n >= LINK_MIN_PAIRS:
                for c, tid in sorted(strong, reverse=True)[:4]:
                    link_rows.setdefault((hid, tid), ("text_match", round(c, 3), None))
                auto += 1
            elif scored and scored[0][0] >= LINK_REVIEW:
                to_review.append((slug, num, hid, round(scored[0][0], 3), scored[0][1], n))
            elif not any(k[0] == hid for k in link_rows):
                none_found.append((slug, num, hid, round(scored[0][0], 3) if scored else 0.0, n))
        copy_rows(tgt, "hadith_sources", ["hadith_id", "source_hadith_id", "method", "score", "note"],
                  [(a, b, m, s, nt) for (a, b), (m, s, nt) in link_rows.items()])
        review["compilation_review"], review["compilation_none"] = to_review, none_found
        print(f"  compilations: {len(comp_rows)} entries, {auto} linked by text, "
              f"{sum(1 for v in link_rows.values() if v[0] == 'sunnah_link')} by sunnah.com link, "
              f"{len(to_review)} to review, {len(none_found)} without a source in our books; "
              f"links skipped: {dict(skipped_links)}")

        # -------------------------------------------------------------- totals, sequences
        cur.execute("""update hadith_collections c set total_hadith =
                       (select count(*) from hadiths h where h.collection_id = c.id)""")
        for t in ("hadiths", "hadith_books", "hadith_gradings", "hadith_translations", "hadith_collections"):
            cur.execute(f"select setval(pg_get_serial_sequence('{t}', 'id'), (select max(id) from {t}))")

        # -------------------------------------------------------------- checks
        print("checks:")
        per = dict(tgt.execute("""select c.slug, count(*) from hadiths h join hadith_collections c
                                  on c.id = h.collection_id group by 1""").fetchall())
        want = Counter(h["coll"] for h in H.values() if h["coll"] not in PARTIAL)
        for slug, n in sorted(want.items()):
            check(per.get(slug) == n, f"{slug}: {per.get(slug)} hadith = sunnah.com {n}")
        check(per.get("ahmad") == 27796 and per.get("nasai_kubra") == 11939, "Musnad Ahmad and al-Kubra untouched")
        check(tgt.execute("select count(*) from hadiths where coalesce(btrim(text_ar), '') = ''").fetchone()[0] == 0,
              "every hadith has Arabic text")
        check(tgt.execute("""select count(*) from hadiths h, unnest(h.related_hadith_ids) r
                             where not exists (select 1 from hadiths x where x.id = r)""").fetchone()[0] == 0,
              "no link points at a missing hadith")
        check(tgt.execute("""select count(*) from hadiths h, unnest(h.related_hadith_ids) r
                             where not exists (select 1 from hadiths x where x.id = r and h.id = any(x.related_hadith_ids))"""
                          ).fetchone()[0] == 0, "every link is two-way")
        links_after = tgt.execute("select coalesce(sum(cardinality(related_hadith_ids)), 0) from hadiths").fetchone()[0]
        check(sum(stats.values()) == links_before, f"every one of the {links_before} link entries was carried over or "
              "dropped for a reason")
        linked_old = {m for m in id_map.values() if m is not None}
        lost = tgt.execute("""select count(*) from unnest(%s::int[]) k where not exists
                              (select 1 from hadiths h where h.id = k)""", (sorted(linked_old),)).fetchone()[0]
        check(lost == 0, "every matched old row's id (or its merge twin's) exists")
        check(tgt.execute("select count(*) from hadith_translations where language_code <> 'en'").fetchone()[0] == 0,
              "translations: English only")
        check(tgt.execute("select count(*) from hadith_gradings where grader_id is null").fetchone()[0] == 0,
              "every grading has its grader")
        check(tgt.execute("select count(*) from hadiths h where h.book_id is null or h.chapter_id is null "
                          "and h.source_dataset = %s", (NEW_DATASET,)).fetchone()[0] == 0, "books and chapters set")
        print("  link entries before/after:", links_before, links_after)
        print("  gradings by category:", tgt.execute(
            "select coalesce(category, 'none'), count(*) from hadith_gradings group by 1 order by 2 desc").fetchall())

    # ------------------------------------------------------------------ review files (after commit)
    with open(review_dir / "1_ahmad_unmatched.tsv", "w") as f:
        f.write("collection\tnumber\tar_urn\tbest_containment\tbest_musnad_id\ttext\n")
        for r in review["ahmad_unmatched"]:
            f.write("\t".join(map(str, r)) + "\n")
    with open(review_dir / "2_compilation_to_review.tsv", "w") as f:
        f.write("collection\tnumber\thadith_id\tbest_containment\tbest_source_id\tword_pairs\n")
        for r in review["compilation_review"]:
            f.write("\t".join(map(str, r)) + "\n")
    with open(review_dir / "3_compilation_no_source.tsv", "w") as f:
        f.write("collection\tnumber\thadith_id\tbest_containment\tword_pairs\n")
        for r in review["compilation_none"]:
            f.write("\t".join(map(str, r)) + "\n")
    print("review files in", review_dir)


if __name__ == "__main__":
    try:
        main()
    except CheckFailed as e:
        sys.exit(f"CHECK FAILED (rolled back): {e}")
