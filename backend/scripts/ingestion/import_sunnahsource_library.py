"""S3 (rest): add Sunnah Source's Sirah, prophets, Companions, wives of the Prophet,
duas, kalimas, 99 names and baby names to a LOCAL database, in their own tables.

These texts are kept as the source has them, but they are not evidence: apart from
the prophets and the duas they cite nothing, and no section names an author. So
  * articles.note says what a section lacks;
  * every ayah or hadith a text cites is linked to OUR text and compared with it
    (article_citations.status);
  * every dua is looked up in our Quran and hadith, and the reference it came with
    is marked confirmed, similar, corrected, found_elsewhere, not_found or not_tested.

One transaction; every check must pass. Without --apply it is rolled back.

Usage (from backend/):
  .venv/bin/python -m scripts.ingestion.import_sunnahsource_library TARGET_DSN RAW_DIR REVIEW_DIR [--apply]
"""
from __future__ import annotations

import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Iterator, NamedTuple

import psycopg

from app.core.arabic import normalize_ar
from scripts.ingestion.build_hadith_h6 import CheckFailed, check, copy_rows

SCHEMA_REVISION = "f3a8c61e7b25"
SOURCE = "Sunnah Source"
NO_SOURCES = "The source names no author and gives no references."
SECTIONS = {  # folder: (section, list key in index.json, note)
    "seerat": ("sirah", "chapters", NO_SOURCES + " Its chapters 4 and 5 (between the years before prophethood and the "
                                    "first year in Madinah) do not exist on the source's server."),
    "anbiya": ("prophets", "prophets", "The source names no author. Its quotations of the Quran and hadith are rough "
                                       "translations: show our own text through article_citations instead."),
    "sahaba": ("companions", "companions", NO_SOURCES + " The English is a machine translation of the Urdu."),
    "azwaj": ("wives", "wives", NO_SOURCES),
}
# Cited hadith whose wording is too far from our English for the comparison below, read
# by hand (2026-12-26): each does tell what the article cites it for. Bukhari 3416 and
# 3418 were read too and do not.
CONFIRMED_BY_READING = {
    "bukhari": {"3207", "3340", "3364", "3417", "3427", "3448", "4563", "6309"},
    "muslim": {"155", "164", "193", "1720", "2278", "2747"},
    "tirmidhi": {"3505"},
}
# the books a reference can name: how it is written -> hadith_collections.slug
BOOKS = [("bukhari", r"Bukh?aa?ri"), ("muslim", r"\bMuslim"), ("abudawud", r"Dawud"), ("tirmidhi", r"Tirmidhi"),
         ("ibnmajah", r"Majah"), ("ahmad", r"Musnad Ahmad"), ("mishkat", r"Mishka")]
BOOK_NAME = {"bukhari": "Sahih al-Bukhari", "muslim": "Sahih Muslim", "abudawud": "Sunan Abu Dawud", "tirmidhi": "Jami At-Tirmidhi",
             "ibnmajah": "Sunan Ibn Majah", "nasai": "Sunan an-Nasa'i", "ahmad": "Musnad Ahmad", "malik": "Muwatta Malik",
             "nasai_kubra": "as-Sunan al-Kubra", "mishkat": "Mishkat al-Masabih", "adab": "Al-Adab Al-Mufrad"}
SEARCH_ORDER = ["bukhari", "muslim", "abudawud", "tirmidhi", "nasai", "ibnmajah", "malik", "ahmad", "nasai_kubra", "adab", "mishkat"]

SAME, SIMILAR = 0.9, 0.7  # share of a dua's letters (6 at a time) that a hadith must hold
LATIN = str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")

Ref = tuple[int, int]


class Block(NamedTuple):
    kind: str
    level: int
    text: str
    label: str | None = None
    path: tuple = ()  # where a citation sits, the same in every language


# --------------------------------------------------------------------------- pure helpers
def clean(text: str | None) -> str:
    """Markdown bold and zero-width characters go; the words stay."""
    text = re.sub(r"\*\*|[\u200b\ufeff]", "", str(text or ""))
    return re.sub(r"[ \t]+", " ", text).strip()


def sirah_blocks(chapter: dict) -> tuple[str, list[Block]]:
    """An unnumbered first section carries the chapter's real title ('Chapter Six' is only a number)."""
    sections = chapter["sections"]
    title = sections[0]["section_title"] if sections and not sections[0].get("section_number") else chapter.get("chapter_title") or chapter["chapter_id"]

    def body(part: dict, level: int) -> Iterator[Block]:
        for key, value in part.items():
            if key in ("paragraphs", "post_points_paragraphs"):
                yield from (Block("paragraph", 0, clean(x)) for x in value or [])
            elif key == "points":
                yield from (Block("point", 0, clean(x)) for x in value or [])
            elif key == "sub_sections":
                for sub in value or []:
                    yield Block("heading", level + 1, clean(sub["sub_section_title"]))
                    yield from body(sub, level + 1)
            elif key not in ("section_number", "section_title", "sub_section_title"):
                raise CheckFailed(f"sirah: unknown field {key}")

    out = []
    for i, s in enumerate(sections):
        if i or s.get("section_number"):
            out.append(Block("heading", 1, clean(s["section_title"])))
        out += body(s, 1)
    return clean(title), out


def companion_blocks(d: dict) -> tuple[str, list[Block]]:
    def body(items: list, level: int) -> Iterator[Block]:
        for item in items:
            unknown = set(item) - {"paragraph", "subheading", "content", "list"}
            if unknown:
                raise CheckFailed(f"companions: unknown fields {unknown}")
            if item.get("subheading"):
                yield Block("heading", level, clean(item["subheading"]))
            if item.get("paragraph"):
                yield Block("paragraph", 0, clean(item["paragraph"]))
            yield from (Block("point", 0, clean(x)) for x in item.get("list") or [])
            yield from body(item.get("content") or [], level + 1)

    out = []
    for s in d["sections"]:
        out.append(Block("heading", 1, clean(s["heading"])))
        out += body(s["content"], 2)
    return clean(d["title"]), out


def wife_blocks(d: dict) -> tuple[str, list[Block]]:
    out = [Block("paragraph", 0, clean(d.get("introduction")))]
    for s in d["sections"]:
        out.append(Block("heading", 1, clean(s["heading"])))
        out.append(Block("paragraph", 0, clean(s.get("content"))))
        out.append(Block("heading", 2, clean(s.get("sub_heading"))))
        out += [Block("point", 0, clean(p["detail"]), clean(p.get("title")) or None) for p in s.get("points") or []]
    return clean(d["title"]), out


def prophet_blocks(d: dict) -> tuple[str, list[Block]]:
    def cited(part: dict, path: tuple) -> Iterator[Block]:
        for i, r in enumerate(part.get("references") or []):
            for j, item in enumerate(r["items"]):
                # full_text is the passage with its reference; 'translation' then only words it a second time
                yield Block("citation", 0, clean(item.get("full_text") or item.get("translation")), clean(r["reference_type"]), (*path, i, j))

    out = [Block("paragraph", 0, clean(d.get("introduction")))]
    for a, s in enumerate(d["sections"]):
        out += [Block("heading", 1, clean(s["heading"])), Block("paragraph", 0, clean(s.get("subtitle")))]
        for b, h in enumerate(s.get("sub_headings") or []):
            out += [Block("heading", 2, clean(h["sub_heading"])), Block("paragraph", 0, clean(h.get("detail")))]
            out += cited(h, (a, b))
        out += cited(s, (a, -1))
    return clean(d["title"]), out


BUILD = {"seerat": sirah_blocks, "sahaba": companion_blocks, "azwaj": wife_blocks, "anbiya": prophet_blocks}

SURAH_ALIASES = {
    "taha": 20, "yasin": 36, "yaseen": 36, "isra": 17, "israa": 17, "imran": 3, "aliimran": 3, "alimran": 3, "mumin": 40, "ghafir": 40,
    "sad": 38, "saad": 38, "tawbah": 9, "tawba": 9, "nuh": 71, "tin": 95, "teen": 95, "zariyat": 51, "dhariyat": 51, "shura": 42,
    "fussilat": 41, "insan": 76, "masad": 111, "lahab": 111, "bara": 9, "muminoon": 23, "muminun": 23,
    "anbiya": 21, "shuara": 26, "nisa": 4, "maidah": 5, "haqqah": 69, "ala": 87, "nas": 114,
}
ARTICLE = re.compile(r"^(?:al|an|as|at|ar|ash|az|adh|ad|ath)[- ]", re.I)


def surah_key(name: str) -> str:
    return re.sub(r"[^a-z]", "", ARTICLE.sub("", name.strip().lower().replace("’", "").replace("'", "")))


def skeleton(name: str) -> str:
    """Consonants only, so 'Al-Shu'ara', 'Ash-Shu'araa' and 'al-Shuara' are one name."""
    x = surah_key(name).replace("dh", "z").replace("q", "k").replace("h", "")
    return re.sub(r"(.)\1+", r"\1", re.sub(r"[aeiouyw]", "", x))


class Surahs:
    def __init__(self, names: dict[int, str]):
        self.exact = {surah_key(v): k for k, v in names.items()} | SURAH_ALIASES
        self.loose = defaultdict(set)
        for k, v in names.items():
            self.loose[skeleton(v)].add(k)

    def number(self, name: str) -> int | None:
        hit = self.exact.get(surah_key(name))
        loose = self.loose.get(skeleton(name), set())
        return hit or (next(iter(loose)) if len(loose) == 1 else None)


AYAH_REF = re.compile(r"Sura[ht] ([A-Za-z'’\- ]+?),? ?(?:Verses?|Ayah?s?) (\d+)(?:\s*[-–]\s*(\d+))?")
HADITH_REF = re.compile(r"(Sahih (?:al-)?Bukhari|Sahih Muslim|[SJ][a-z]+[^,;()]{0,8}Tirmidhi|Sunan[^,;()]{0,6}Majah|Sunan Ab[iu] Dawud|Musnad Ahmad)"
                        r"[^0-9();]{0,14}(\d+)")
FRAME_WORDS = set("""narrated hazrat hadith messenger allah peace blessings pleased said says states mentioned narration sahih bukhari
    muslim sunan tirmidhi reported prophet narrator surah verse quran""".split())
QURAN_REF = re.compile(r"(?:^|Quran |Anbiyah )(\d+):(\d+)(?:-(\d+))?")


def book_of(text: str) -> str | None:
    return next((slug for slug, pattern in BOOKS if re.search(pattern, text)), None)


def dua_letters(text: str) -> str:
    """Letters only, without the vowel letters that spellings differ in (الشهدين / الشاهدين)."""
    text = (text or "").translate(str.maketrans("یکہھے", "يكههي"))
    return re.sub(r"[^\u0621-\u064a]|[اويىءأإآٱؤئ]", "", normalize_ar(text))


def dua_parts(text: str) -> list[str]:
    """A dua quoted with gaps ('... '): each piece must be found."""
    parts = [dua_letters(p) for p in re.split(r"\.{2,}|…|\*|\n", text)]
    return [p for p in parts if len(p) >= 4] or [dua_letters(text)]


def grams(letters: str, n: int = 6) -> set[str]:
    return {letters[i:i + n] for i in range(len(letters) - n + 1)}


def judge(hits: list[tuple], named: set[str], numbers: set[tuple]) -> tuple[str, list[tuple]]:
    """hits: (hadith id, collection, number, share of the dua's letters found there)."""
    at_number = [h for h in hits if (h[1], re.sub(r"\D.*", "", h[2])) in numbers]
    in_book = [h for h in hits if h[1] in named]
    same = lambda hs: [h for h in hs if h[3] >= SAME]  # noqa: E731
    tested = {b for b, _ in numbers}  # books whose number could be looked up
    if same(at_number):
        return "confirmed", same(at_number)
    if same([h for h in in_book if h[1] not in tested]):
        return "confirmed", same([h for h in in_book if h[1] not in tested])
    if at_number:
        return "similar", at_number
    if same(in_book):
        return "corrected", same(in_book)
    if in_book:
        return "similar", in_book
    return ("found_elsewhere", same(hits)) if same(hits) else ("not_found", [])


def find_in_quran(parts: list[str], quran: dict[Ref, str], cited: tuple[int, int, int] | None) -> tuple[str, list[Ref]] | None:
    """-> ('confirmed'|'corrected', ayahs). Elsewhere: the shortest run of ayahs holding the whole text."""
    def holds(refs: list[Ref]) -> bool:
        joined = "".join(quran[r] for r in refs)
        return all(p in joined for p in parts)

    if cited:
        s, a, b = cited
        refs = [(s, n) for n in range(a, b + 1) if (s, n) in quran]
        if refs and holds(refs):
            return "confirmed", refs
    for size in (1, 2, 3, 4):
        for (s, n) in quran:
            refs = [(s, n + k) for k in range(size)]
            if refs[-1] in quran and holds(refs):
                return "corrected", refs
    return None


# --------------------------------------------------------------------------- the import
class DryRun(Exception):
    pass


def main() -> None:
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    if len(args) != 3:
        sys.exit(__doc__)
    from sklearn.feature_extraction.text import TfidfVectorizer

    dsn, raw, review = args[0], Path(args[1]), Path(args[2])
    review.mkdir(parents=True, exist_ok=True)
    load = lambda p: json.loads((raw / p).read_bytes())["data"]  # noqa: E731
    doubtful: list[tuple] = []

    try:
        with psycopg.connect(dsn) as conn:
            if conn.info.host not in ("localhost", "127.0.0.1", "::1"):
                sys.exit("local databases only")
            one = lambda q, *a: conn.execute(q, a).fetchone()[0]  # noqa: E731
            check(one("select version_num from alembic_version") == SCHEMA_REVISION, f"schema is at {SCHEMA_REVISION}")
            check(one("select count(*) from articles") + one("select count(*) from duas") == 0, "not imported before")
            others = ["ayahs", "translations", "tafsirs", "tafsir_ayahs", "quran_words", "hadiths", "hadith_translations", "hadith_numbers", "embeddings"]
            size = lambda: {t: one(f"select count(*) from {t}") for t in others}  # noqa: E731
            before = size()

            ayah_id, letters, english = {}, {}, defaultdict(str)
            for s, n, i, t in conn.execute("select s.number, a.ayah_number, a.id, a.text_ar_search from ayahs a "
                                           "join surahs s on s.id = a.surah_id order by a.id"):
                ayah_id[(s, n)], letters[(s, n)] = i, dua_letters(t)
            for s, n, t in conn.execute("select s.number, a.ayah_number, t.text from translations t join ayahs a on a.id = t.ayah_id "
                                        "join surahs s on s.id = a.surah_id where t.language_code = 'en' order by t.id"):
                english[(s, n)] += " " + t
            surahs = Surahs(dict(conn.execute("select number, name_en from surahs").fetchall()))

            # --- comparing a quotation with what it cites
            refs = list(ayah_id)
            words = TfidfVectorizer(sublinear_tf=True, ngram_range=(1, 2))
            quran_en = words.fit_transform([english[r] for r in refs])

            def ayah_status(quote: str, cited: list[Ref]) -> str:
                """matches: no ayah fits the quotation clearly better than the cited one(s)."""
                q = re.sub(r"\(?Sura[ht] .*", "", quote).strip()
                if len(q.split()) < 5:
                    return "unconfirmed"
                v = words.transform([q])
                every = (v @ quran_en.T).toarray()[0]
                own = max(float((v @ words.transform([" ".join(english[r] for r in cited)]).T).toarray()[0, 0]),
                          max(every[refs.index(r)] for r in cited))
                return "matches" if own > 0.1 and own >= 0.75 * every.max() else "unconfirmed"

            hadith_words = TfidfVectorizer(stop_words="english")
            hadith_words.fit(t for (t,) in conn.execute("select text from hadith_translations where language_code = 'en'"))
            weight = dict(zip(hadith_words.get_feature_names_out(), hadith_words.idf_))
            terms = hadith_words.build_analyzer()

            def hadith_match(slug: str, number: str, quote: str) -> tuple[int, str] | None:
                """The cited number (for Muslim the best of 193 a, 193 b ...) and whether most of what
                the quotation says is in it. A quotation is often one line of a long hadith, so the
                question is what it shares, not how alike the two texts are."""
                said = {w for w in terms(HADITH_REF.sub(" ", quote)) if w not in FRAME_WORDS}
                total = sum(weight.get(w, 0) for w in said)
                best = max(((sum(weight.get(w, 0) for w in said & set(terms(t or ""))) / total if total else 0, -h) for h, t in conn.execute(
                    "select h.id, t.text from hadith_numbers n join hadith_collections c on c.id = n.collection_id join hadiths h on h.id = n.hadith_id "
                    "left join hadith_translations t on t.hadith_id = h.id and t.language_code = 'en' "
                    "where c.slug = %s and n.scheme = 'sunnah' and n.number ~ %s", (slug, rf"^{number}( ?[a-z])?$"))), default=None)
                return best and (-best[1], "matches" if best[0] >= 0.5 or number in CONFIRMED_BY_READING.get(slug, ()) else "unconfirmed")

            # --- articles
            letters_in = letters_out = 0
            count = lambda x: sum(c.isalpha() for c in x)  # noqa: E731
            for folder, (section, key, note) in SECTIONS.items():
                languages = sorted(p.name for p in (raw / folder).iterdir() if p.is_dir())
                entries = load(f"{folder}/en/index.json")[key]
                stats = Counter()
                for entry in entries:
                    name = str(entry["chapter"]) if folder == "seerat" else entry["slug"]
                    position = int(entry["chapter"] if folder == "seerat" else entry["id"])
                    article = one("insert into articles (section, slug, position, source, source_key, note) values (%s,%s,%s,%s,%s,%s) returning id",
                                  section, entry["slug"], position, SOURCE, f"{folder}/{name}", note)
                    found: dict[tuple, list[tuple]] = {}  # citation path -> what the English says it cites
                    shape = None
                    for lang in ["en"] + [x for x in languages if x != "en"]:
                        d = load(f"{folder}/{lang}/{name}.json")
                        title, blocks = BUILD[folder](d)
                        blocks = [Block("title", 0, title)] + [b for b in blocks if b.text]
                        shape = shape or [b.kind for b in blocks]
                        stats["same structure as English"] += [b.kind for b in blocks] == shape
                        rows = [(article, lang, i, b.kind, b.level, b.label, b.text) for i, b in enumerate(blocks)]
                        copy_rows(conn, "article_blocks", ["article_id", "language_code", "position", "kind", "level", "label", "text"], rows)
                        stats["blocks"] += len(rows)
                        letters_out += sum(count(b.text) + count(b.label or "") for b in blocks)
                        if folder != "anbiya":
                            continue
                        block_id = dict(conn.execute("select position, id from article_blocks where article_id = %s and language_code = %s", (article, lang)).fetchall())
                        for i, b in enumerate(blocks):
                            if b.kind != "citation":
                                continue
                            if lang == "en":
                                found[b.path] = cites = []
                                for m in AYAH_REF.finditer(b.text):
                                    s = surahs.number(m[1])
                                    cited = [(s, n) for n in range(int(m[2]), int(m[3] or m[2]) + 1)]
                                    if s is None or not all(r in ayah_id for r in cited):
                                        doubtful.append((f"{section}/{entry['slug']}", m[0], "no such surah or ayah", b.text[:160]))
                                        continue
                                    status = ayah_status(b.text, cited)
                                    cites += [(ayah_id[r], None, m[0], status) for r in cited]
                                    if status != "matches":
                                        doubtful.append((f"{section}/{entry['slug']}", m[0], "quotation not confirmed", b.text[:160]))
                                for m in HADITH_REF.finditer(b.text):
                                    hit = hadith_match(book_of(m[1]), m[2], b.text)
                                    if hit:
                                        cites.append((None, hit[0], m[0], hit[1]))
                                    if not hit or hit[1] != "matches":
                                        doubtful.append((f"{section}/{entry['slug']}", m[0], "hadith not confirmed" if hit else "no such hadith number", b.text[:160]))
                            for a, h, given, status in dict.fromkeys(found.get(b.path, [])):
                                conn.execute("insert into article_citations (block_id, ayah_id, hadith_id, reference, status) values (%s,%s,%s,%s,%s)",
                                             (block_id[i], a, h, given, status))
                                stats[f"citations {status}"] += 1
                print(f"{section}: {len(entries)} articles in {len(languages)} languages, {dict(stats)}")

            # --- duas
            print("duas")
            lists = {p.parent.name: load(f"duas/{p.parent.name}/index.json")["sections"] for p in raw.glob("duas/*/index.json")}
            flat = {lang: [x for s in sections for x in s["duas"]] for lang, sections in lists.items()}
            duas = flat["en"]
            check(len(duas) == 230 and all([x["arabic"] for x in v] == [x["arabic"] for x in duas] for v in flat.values()),
                  f"230 duas, the same Arabic in all {len(flat)} languages")
            parts = [dua_parts(x["arabic"]) for x in duas]
            wanted = [set().union(*(grams(p) for p in ps)) for ps in parts]
            every = set().union(*wanted)
            hits: list[list[tuple]] = [[] for _ in duas]
            for h, slug, number, text in conn.execute(
                    "select h.id, c.slug, h.hadith_number, h.text_ar from hadiths h join hadith_books b on b.id = h.book_id "
                    "join hadith_collections c on c.id = b.collection_id where c.slug = any(%s) and h.text_ar is not null order by h.id", (SEARCH_ORDER,)):
                got = grams(dua_letters(text)) & every
                if len(got) < 3:
                    continue
                for i, w in enumerate(wanted):
                    if len(w) >= 6 and len(w & got) >= SIMILAR * len(w):
                        hits[i].append((h, slug, number.translate(LATIN), len(w & got) / len(w)))
            status_count, n = Counter(), 0
            for si, section in enumerate(lists["en"]):
                sid = one("insert into dua_sections (position, title, source, source_file) values (%s,%s,%s,%s) returning id",
                          si + 1, section["title"], SOURCE, section["source"])
                for pos, x in enumerate(section["duas"], 1):
                    given, i = x["reference"], n
                    n += 1
                    m = QURAN_REF.search(given)
                    cited = (int(m[1]), int(m[2]), int(m[3] or m[2])) if m else None
                    in_quran = find_in_quran(parts[i], letters, cited) if len("".join(parts[i])) >= 8 else None
                    links: list[tuple] = []
                    checked = None
                    named = {book_of(p) for p in re.split(r"\||Dua \d:", given)} - {None}
                    if in_quran and (cited or "Quran" in given or not any(h[3] >= SAME for h in hits[i])):
                        status, where = in_quran
                        links = [(ayah_id[r], None) for r in where]
                        if status == "corrected":
                            checked = f"{where[0][0]}:{where[0][1]}" + (f"-{where[-1][1]}" if len(where) > 1 else "")
                            status = "corrected" if cited or "Quran" in given else "found_elsewhere"
                    elif cited or "Quran" in given:
                        status = "not_found"
                    elif len(wanted[i]) < 6:
                        status = "not_tested"
                    else:
                        numbers = {(book_of(p[1]), p[2]) for p in re.finditer(r"([A-Za-z' -]*?(?:Bukhari|Muslim|Tirmidhi|Majah|Dawud)) (\d+)(?![/\d])", given)}
                        status, best = judge(hits[i], named, numbers)
                        best = sorted(best, key=lambda h: (-round(h[3], 1), SEARCH_ORDER.index(h[1]), h[0]))
                        links = [(None, h[0]) for h in best[:10]]
                        if best and status != "confirmed":
                            checked = f"{BOOK_NAME[best[0][1]]} {best[0][2]}"
                    if status not in ("confirmed", "not_tested"):
                        doubtful.append((f"dua {x['global_id']}", given, status + (f": {checked}" if checked else ""), x["arabic"][:160]))
                    status_count[status] += 1
                    dua = one("insert into duas (section_id, position, title, text_ar, transliteration, recommended_use, also_recommended_for, "
                              "reference_given, reference_status, reference_checked) values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) returning id",
                              sid, pos, x.get("title"), x["arabic"].strip(), x.get("transliteration"), x.get("recommended_use"),
                              x.get("also_recommended_for"), given, status, checked)
                    copy_rows(conn, "dua_translations", ["dua_id", "language_code", "text", "source"],
                              [(dua, lang, clean(v[i]["translation"]), v[i].get("translation_source")) for lang, v in sorted(flat.items())])
                    copy_rows(conn, "dua_sources", ["dua_id", "ayah_id", "hadith_id"], [(dua, a, h) for a, h in links])
            print("  references:", dict(status_count))

            # --- kalimas, names
            by_lang = lambda folder: {p.parent.name: load(f"{folder}/{p.parent.name}/index.json") for p in sorted(raw.glob(f"{folder}/*/index.json"))}  # noqa: E731
            pack = lambda d, get: json.dumps({lang: clean(get(v)) for lang, v in d.items()}, ensure_ascii=False)  # noqa: E731
            k = by_lang("kalimas")
            for i, x in enumerate(k["en"]["kalimas"]):
                check(all(v["kalimas"][i]["arabic"] == x["arabic"] for v in k.values()), f"kalima {i + 1}: same Arabic in every language")
                conn.execute("insert into kalimas (position, slug, text_ar, transliteration, names, translations, source) values (%s,%s,%s,%s,%s,%s,%s)",
                             (i + 1, x["slug"], x["arabic"], x["transliteration"], pack(k, lambda v: v["kalimas"][i]["name"]),
                              pack(k, lambda v: v["kalimas"][i]["translation"]), SOURCE))
            a = by_lang("allah-names")
            for i, x in enumerate(a["en"]["names"]):
                conn.execute("insert into allah_names (number, name_ar, transliteration, meanings, source) values (%s,%s,%s,%s,%s)",
                             (x["number"], x["arabic"], x["transliteration"], pack(a, lambda v: v["names"][i]["meaning"]), SOURCE))
            b = by_lang("baby-names")
            for gender, group in (("boy", "boys"), ("girl", "girls")):
                for i, x in enumerate(b["en"][group]["names"]):
                    if any(v[group]["names"][i]["name_ar"] != x["name_ar"] for v in b.values()):
                        raise CheckFailed(f"baby names: {x['name_ar']} is not in the same place in every language")
                    conn.execute("insert into baby_names (gender, position, name_ar, transliteration, meanings, source) values (%s,%s,%s,%s,%s,%s)",
                                 (gender, i + 1, x["name_ar"], x["transliteration"], pack(b, lambda v: v[group]["names"][i]["meaning"]), SOURCE))

            # --- checks
            print("checks")
            check(size() == before, "Quran, hadith and embeddings: row counts unchanged")
            check(dict(conn.execute("select section, count(*) from articles group by 1").fetchall())
                  == {"sirah": 18, "prophets": 23, "companions": 26, "wives": 11}, "18 Sirah chapters, 23 prophets, 26 Companions, 11 wives")
            check(one("select count(*) from article_blocks where btrim(text) = '' or text ~ '\\*\\*|<[a-z]+>'") == 0, "no empty text, no markup")
            check(one("select count(distinct (article_id, language_code)) from article_blocks where kind = 'title'") == 18 * 6 + (23 + 26 + 11) * 2,
                  "every article has its title in every language")
            check(one("select count(*) from dua_translations") == 230 * 14, "230 duas in 14 languages")
            check(one("select count(*) from allah_names") == 99 and one("select count(*) from baby_names") == 500 and one("select count(*) from kalimas") == 6,
                  "99 names of Allah, 500 baby names, 6 kalimas")
            check(one("select count(*) from duas d where reference_status in ('confirmed', 'similar', 'corrected', 'found_elsewhere') and not exists "
                      "(select 1 from dua_sources s where s.dua_id = d.id)") == 0, "every reference said to hold points to our own text")
            print(f"  {letters_out:,} letters of articles stored")
            with (review / "library_references_to_check.tsv").open("w") as f:
                f.write("where\treference given\tresult\ttext\n")
                f.writelines("\t".join(str(c).replace("\n", " ").replace("\t", " ") for c in r) + "\n" for r in doubtful)
            print("  references to check:", len(doubtful))
            if "--apply" not in sys.argv:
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
