"""H4: crosswalk the old six-book rows (fawazahmed0) to sunnah.com hadith.

For every old row (tahqiq_hadith_current, source_dataset fawazahmed0-hadith-api)
find the sunnah.com hadith (h3_hadith, staging DB) holding the same text:

  * candidates = sunnah.com hadith of the same book sharing rare word pairs with
    the old text (inverted index), plus the hadith carrying the old row's
    printed number (Muslim: the Abd al-Baqi number from fawazahmed0's eng-muslim
    `arabicnumber`; the other five books: the old number itself)
  * score = word-pair overlap on normalized Arabic (`normalize_ar`); rows with no
    Arabic are compared on English instead (sunnah.com's display wording folded)
  * the number never decides — it is recorded as agreeing or not

Output (staging DB, rebuilt each run):
  h4_old        the old rows as compared (id, collection, number, abd al-baqi, texts, link count)
  h4_candidate  every scored (old row, sunnah.com hadith) pair, top 6 per old row
  h4_best       best candidate per old row + each sunnah.com hadith's best old row

Classification happens in SQL on these tables (see docs/SUNNAH_MIGRATION.md, H4).

Usage (from backend/):
  .venv/bin/python -m scripts.ingestion.crosswalk_sunnah OLD_DSN STAGING_DSN EDITIONS_DIR
"""
from __future__ import annotations

import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

import psycopg

from app.core.arabic import normalize_ar

COLLECTION = {
    "Sahih al-Bukhari": "bukhari", "Sahih Muslim": "muslim", "Sunan an-Nasa'i": "nasai",
    "Sunan Abu Dawud": "abudawud", "Jami At-Tirmidhi": "tirmidhi", "Sunan Ibn Majah": "ibnmajah",
}
RARE_DF = 40      # a word pair in more texts than this is not used to find candidates
TOP_K = 6

_EN_FOLD = [
    (re.compile(r"\((?:may peace be upon him|peace be upon him|saws?|pbuh|ﷺ)\)", re.I), " "),
    (re.compile(r"ﷺ|\bsaws?\b|\bpbuh\b", re.I), " "),
    (re.compile(r"\bapostle\b", re.I), "messenger"),
    (re.compile(r"\bholy\b", re.I), " "),
]


def norm_en(s: str | None) -> list[str]:
    t = s or ""
    for rx, rep in _EN_FOLD:
        t = rx.sub(rep, t)
    return re.findall(r"[a-z]+", t.lower())


AR_WORD = re.compile("[\u0621-\u064A]+")


def toks_ar(s: str | None) -> list[str]:
    # letters only: the old copy carries punctuation glued to words and RLM marks
    # ("الخمر\u200f.\u200f" vs "الخمر.") that would otherwise count as different words
    return AR_WORD.findall(normalize_ar(s or ""))


def pairs(tokens: list[str]) -> set:
    if len(tokens) < 2:
        return set(tokens)
    return {(a, b) for a, b in zip(tokens, tokens[1:])}


def number_base(n: str) -> str:
    """'8 a' -> '8', '1132.2' -> '1132', '512' -> '512'."""
    m = re.match(r"\d+", n or "")
    return m.group(0) if m else ""


def main() -> None:
    old_dsn, stg_dsn, editions = sys.argv[1], sys.argv[2], Path(sys.argv[3])
    abd = {}  # muslim fawazahmed0 hadithnumber -> Abd al-Baqi number (2763.04)
    for h in json.loads((editions / "eng-muslim.json").read_bytes())["hadiths"]:
        if h.get("arabicnumber") not in (None, "", 0):
            abd[str(h["hadithnumber"])] = str(h["arabicnumber"])

    with psycopg.connect(old_dsn) as oc:
        old = oc.execute("""
            select h.id, c.name, h.hadith_number, h.text_ar,
                   (select t.text from hadith_translations t where t.hadith_id = h.id and t.language_code = 'en'),
                   coalesce(cardinality(h.related_hadith_ids), 0)
            from hadiths h join hadith_books b on b.id = h.book_id join hadith_collections c on c.id = b.collection_id
            where h.source_dataset = 'fawazahmed0-hadith-api'""").fetchall()
    stg = psycopg.connect(stg_dsn)
    new = stg.execute("""select ar_urn, collection, hadith_number, text_ar, text_en from h3_hadith
                         where collection in ('bukhari','muslim','nasai','abudawud','tirmidhi','ibnmajah')""").fetchall()

    # index sunnah.com texts per collection, Arabic and English separately
    S = {}                                    # urn -> dict
    idx = {"ar": defaultdict(lambda: defaultdict(set)), "en": defaultdict(lambda: defaultdict(set))}
    by_num = defaultdict(list)                # (collection, number base) -> [urn]
    for urn, coll, num, ar, en in new:
        pa, pe = pairs(toks_ar(ar)), pairs(norm_en(en))
        S[urn] = {"coll": coll, "num": num, "ar": pa, "en": pe}
        for p in pa:
            idx["ar"][coll][p].add(urn)
        for p in pe:
            idx["en"][coll][p].add(urn)
        by_num[(coll, number_base(num))].append(urn)

    def score(a: set, b: set) -> tuple[float, float, float]:
        if not a or not b:
            return 0.0, 0.0, 0.0
        inter = len(a & b)
        return inter / len(a | b), inter / len(a), inter / len(b)   # jaccard, cont_old, cont_new

    old_rows, cand_rows = [], []
    for oid, cname, num, ar, en, nlinks in old:
        coll = COLLECTION[cname]
        abd_num = abd.get(num) if coll == "muslim" else None
        expected = number_base(abd_num) if coll == "muslim" else number_base(num)
        pa, pe = pairs(toks_ar(ar)), pairs(norm_en(en))
        lang, mine = ("ar", pa) if len(pa) >= 3 else ("en", pe)
        old_rows.append((oid, coll, num, abd_num, ar, en, nlinks, lang, len(mine)))
        hits = Counter()
        ix = idx[lang][coll]
        for p in mine:
            post = ix.get(p)
            if post and len(post) <= RARE_DF:
                for u in post:
                    hits[u] += 1
        cands = {u for u, _ in hits.most_common(TOP_K * 2)}
        if expected:
            cands.update(by_num.get((coll, expected), []))
        scored = []
        for u in cands:
            j, co, cn = score(mine, S[u][lang])
            scored.append((j, co, cn, u))
        scored.sort(reverse=True)
        for rank, (j, co, cn, u) in enumerate(scored[:TOP_K], 1):
            cand_rows.append((oid, u, rank, lang, round(j, 4), round(co, 4), round(cn, 4),
                              number_base(S[u]["num"]) == expected and expected != "", S[u]["num"]))
        # keep number candidates even if they ranked low (evidence for review)
        for j, co, cn, u in scored[TOP_K:]:
            if number_base(S[u]["num"]) == expected and expected:
                cand_rows.append((oid, u, 99, lang, round(j, 4), round(co, 4), round(cn, 4), True, S[u]["num"]))

    with stg.transaction():
        for t in ("h4_old", "h4_candidate", "h4_best"):
            stg.execute(f"drop table if exists {t}")
        stg.execute("""create table h4_old (old_id integer primary key, collection text, hadith_number text,
            abd_al_baqi text, text_ar text, text_en text, n_links integer, compared_on text, n_pairs integer)""")
        stg.execute("""create table h4_candidate (old_id integer, ar_urn integer, rank integer, compared_on text,
            jaccard real, cont_old real, cont_new real, number_agrees boolean, new_number text,
            primary key (old_id, ar_urn))""")
        cur = stg.cursor()
        with cur.copy("copy h4_old from stdin") as cp:
            for r in old_rows:
                cp.write_row(r)
        with cur.copy("copy h4_candidate from stdin") as cp:
            for r in cand_rows:
                cp.write_row(r)
        stg.execute("create index on h4_candidate (ar_urn)")
        stg.execute("""create table h4_best as
            select o.old_id, o.collection, c.ar_urn, c.jaccard, c.cont_old, c.cont_new, c.number_agrees, c.new_number,
                   c.compared_on
            from h4_old o left join lateral (select * from h4_candidate x where x.old_id = o.old_id
                                             order by x.jaccard desc, x.number_agrees desc limit 1) c on true""")
    stg.commit()
    stg.close()
    print(f"old rows {len(old_rows)}, sunnah.com hadith {len(S)}, candidate pairs {len(cand_rows)}")


if __name__ == "__main__":
    main()
