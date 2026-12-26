"""Shared SQL fragments for search.

AR_NORM(col): the SQL twin of app.core.arabic.normalize_ar (tashkeel,
tatweel and Quranic marks removed, alef/ya/ta-marbuta unified) so keyword
search compares a typed query and vocalized text in the same form. Inline
expression — no DB function/migration needed; the hadith DB has a trigram
index on exactly this expression (scripts/ingestion/create_search_indexes.py).

english_keyword_search: English full-text search that weights each query word
by how rare it is in the table (BM25-style IDF), so the word that carries the
meaning ("backbiting", "gambling") outranks words found in thousands of texts
("prophet", "said", "night").

arabic_keyword_search: every query word first (exact phrase, then shorter
texts); when that finds almost nothing, it is filled by any-word matches
weighted the same way — "صلاة الاستخارة" must still find the
istikhara hadith, which never says "صلاة".
"""
import math
import re

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.arabic import normalize_ar

_MARKS = "[\u0610-\u061A\u064B-\u065F\u0670\u06D6-\u06ED\u0640]"  # same characters as the index expression


def AR_NORM(col: str) -> str:
    return f"translate(regexp_replace({col}, '{_MARKS}', '', 'g'), 'أإآٱىةؤئ', 'اااايهوي')"


# particles too common to narrow anything. Not "علي": after normalization
# "على" and the name 'Ali are the same string.
_AR_STOP = {"في", "من", "عن", "الي", "ان", "و", "ما", "لا", "او", "ثم", "قد", "يا", "هل", "هو", "هي", "به", "له", "كان"}


def arabic_terms(query: str) -> list[str]:
    """Query words to require in the text (LIKE patterns, wildcards escaped out)."""
    words = [w for w in normalize_ar(query).split() if len(w) >= 2 and w not in _AR_STOP]
    return [re.sub(r"[%_\\]", "", w) for w in words][:8]


COMMON_SHARE = 0.10  # a word in more than 10% of texts only re-ranks, never selects
RERANK_POOL = 200  # candidates re-scored with the common words
_EN_ROWS: dict[tuple[str, str], int] = {}  # English rows per table and filter — only shapes the weights, loaded once per process


def english_keyword_search(session: Session, table: str, id_col: str, query: str, limit: int, only: str = "") -> list[int]:
    """Ids of English texts (table has language_code, text) matching the query,
    best first: sum of the matched words' IDF, then shorter texts.
    only: a fixed SQL condition on t (never user input) to search some of the texts.

    Two round trips, both on the GIN index over to_tsvector('english', text):
    per-word document counts, then candidates from the words that are not
    common, re-scored with the common words over the best RERANK_POOL only."""
    vec = "to_tsvector('english', t.text)"  # the expression the GIN index is on
    where = "t.language_code = 'en'" + (f" AND {only}" if only else "")
    if (table, only) not in _EN_ROWS:
        _EN_ROWS[table, only] = session.execute(text(f"SELECT count(*) FROM {table} t WHERE {where}")).scalar() or 1
    n = _EN_ROWS[table, only]
    rows = session.execute(text(
        f"SELECT l, (SELECT count(*) FROM {table} t WHERE {where} AND {vec} @@ plainto_tsquery('simple', l)) AS df "
        "FROM unnest(tsvector_to_array(to_tsvector('english', :q))) AS l"), {"q": query}).all()
    idf = {r.l: math.log((n - r.df + 0.5) / (r.df + 0.5) + 1) for r in rows if r.df}
    if not idf:
        return []
    df = {r.l: r.df for r in rows}
    selecting = [lx for lx in idf if df[lx] / n <= COMMON_SHARE] or list(idf)
    common = [lx for lx in idf if lx not in selecting]
    words = selecting + common
    params = {f"l{i}": lx for i, lx in enumerate(words)} | {"k": limit, "pool": max(RERANK_POOL, limit)}
    # one hit per (id, word): an ayah has several English translations, and a word
    # they share must not count once per translation
    hits = " UNION ALL ".join(
        f"SELECT t.{id_col} AS id, min(length(t.text)) AS len, {idf[lx]:.4f} AS w FROM {table} t "
        f"WHERE {where} AND {vec} @@ plainto_tsquery('simple', :l{i}) GROUP BY t.{id_col}" for i, lx in enumerate(selecting))
    rerank = " + ".join(f"{idf[lx]:.4f} * ({vec} @@ plainto_tsquery('simple', :l{len(selecting) + j}))::int"
                        for j, lx in enumerate(common)) or "0"
    sql = (f"WITH hits AS ({hits}), top AS (SELECT id, min(len) AS len, sum(w) AS s FROM hits GROUP BY id "
           f"ORDER BY sum(w) DESC, min(len) LIMIT :pool) "
           f"SELECT top.id FROM top JOIN {table} t ON t.{id_col} = top.id AND {where} "
           f"GROUP BY top.id, top.s, top.len ORDER BY top.s + max({rerank}) DESC, top.len LIMIT :k")
    return [r.id for r in session.execute(text(sql), params)]


AR_SELECT_SHARE = 0.01  # only a word in <= 1% of texts may select one; the rest only re-rank
AR_SELECT_MIN_LETTERS = 4  # substring match: shorter words hide inside others ("صلاه" in "يصلاها")
AR_FILL_BELOW = 5  # fill only when all-words finds almost nothing: counting common words costs ~1 s
_AR_ROWS: dict[str, int] = {}  # rows per table — loaded once per process


def arabic_keyword_search(session: Session, table: str, id_expr: str, text_expr: str, query: str, limit: int) -> list[int]:
    """table: "hadiths h"; id_expr: "h.id"; text_expr: the Arabic column (AR_NORM is applied here)."""
    terms = arabic_terms(query)
    if not terms:
        return []
    norm = AR_NORM(text_expr)
    params = {f"t{i}": f"%{t}%" for i, t in enumerate(terms)} | {"phrase": f"%{' '.join(terms)}%", "k": limit}
    all_words = " AND ".join(f"{norm} LIKE :t{i}" for i in range(len(terms)))
    ids = [r[0] for r in session.execute(text(
        f"SELECT {id_expr} FROM {table} WHERE {all_words} ORDER BY ({norm} LIKE :phrase) DESC, length({text_expr}) LIMIT :k"),
        params)]
    candidates = [i for i, t in enumerate(terms) if len(t) >= AR_SELECT_MIN_LETTERS]
    if len(ids) >= min(limit, AR_FILL_BELOW) or len(terms) < 2 or not candidates:
        return ids
    # fill with texts that contain a rare query word, weighted by rarity (IDF)
    if table not in _AR_ROWS:
        _AR_ROWS[table] = session.execute(text(f"SELECT count(*) FROM {table}")).scalar() or 1
    n = _AR_ROWS[table]
    cap = max(int(n * AR_SELECT_SHARE), 1) + 1  # counting stops here: above it the word is common anyway
    counts = session.execute(text("SELECT " + ", ".join(
        f"(SELECT count(*) FROM (SELECT 1 FROM {table} WHERE {norm} LIKE :t{i} LIMIT {cap}) x) AS d{i}"
        for i in candidates)), params).one()
    df = {i: counts[j] for j, i in enumerate(candidates)}
    selecting = [i for i in candidates if 0 < df[i] < cap]
    if not selecting:
        return ids
    idf = {i: math.log((n - df.get(i, cap) + 0.5) / (df.get(i, cap) + 0.5) + 1) for i in range(len(terms))}
    hits = " UNION ALL ".join(
        f"SELECT {id_expr} AS id, length({text_expr}) AS len, {idf[i]:.4f} AS w FROM {table} WHERE {norm} LIKE :t{i}"
        for i in selecting)
    rerank = " + ".join(f"{idf[i]:.4f} * ({norm} LIKE :t{i})::int" for i in range(len(terms)) if i not in selecting) or "0"
    sql = (f"WITH hits AS ({hits}), top AS (SELECT id, min(len) AS len, sum(w) AS s FROM hits GROUP BY id "
           f"ORDER BY sum(w) DESC, min(len) LIMIT :pool) "
           f"SELECT top.id FROM top JOIN {table} ON {id_expr} = top.id "
           f"ORDER BY top.s + ({rerank}) DESC, top.len LIMIT :k2")
    more = [r.id for r in session.execute(text(sql), params | {"pool": max(RERANK_POOL, limit * 2), "k2": limit * 2})]
    return list(dict.fromkeys(ids + more))[:limit]


def arabic_phrase_search(session: Session, table: str, id_expr: str, text_expr: str, phrase: str, limit: int) -> list[int]:
    """Texts containing the phrase exactly (normalized, words in this order), shortest
    first. No fill: a wording like «أخذ شماله بيمينه» must find only the texts that
    say it — the same words scattered through a text are often about something else."""
    p = re.sub(r"[%_\\]", "", normalize_ar(phrase)).strip()
    if len(p) < 3:
        return []
    norm = AR_NORM(text_expr)
    return [r[0] for r in session.execute(text(
        f"SELECT {id_expr} FROM {table} WHERE {norm} LIKE :p ORDER BY length({text_expr}) LIMIT :k"),
        {"p": f"%{p}%", "k": limit})]
