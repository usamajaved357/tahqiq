"""S3 (Quran): add Sunnah Source's translations, tafsirs, word-by-word and topics
to a LOCAL database. Adds, never replaces; our ayahs and texts stay as they are.

  * Translations: every edition we do not hold yet. Two are the ones we already
    have, letter for letter (Urdu Jalandhry, Indonesian), and are not stored twice.
    The phonetic text is stored as a transliteration (language 'ar-Latn').
  * Some rows sit under the wrong ayah in the source. The corrections file
    (data/sunnahsource_quran_corrections.json) moves them to the ayah they belong
    to, or leaves the ayah without a text when the right one is not in the source.
    Moved texts keep the source's own reference in source_ref.
  * Tafsirs: markup removed, wording untouched. tafsir_ayahs lists the ayahs a
    comment covers, from evidence only: the source's covers_verses, the range the
    comment states (Bengali), the passages of our own copy of the same book
    (English and Urdu Ibn Kathir), or an ayah without its own comment that a neighbouring
    comment quotes (Arabic). Otherwise a comment covers just its own ayah.
  * Topics: English labels only. The Urdu labels are machine-translated and wrong
    (the House at Bakkah comes out as "mandir"), so they are not stored.

One transaction; every check must pass. Without --apply it is rolled back.

Usage (from backend/):
  .venv/bin/python -m scripts.ingestion.import_sunnahsource_quran TARGET_DSN RAW_DIR REVIEW_DIR [--apply]
"""
from __future__ import annotations

import html
import json
import re
import sys
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path

import psycopg

from app.core.arabic import normalize_ar
from scripts.ingestion.build_hadith_h6 import CheckFailed, check, copy_rows

SCHEMA_REVISION = "e27b4d90c6f3"
SOURCE = "Sunnah Source"
CORRECTIONS = Path(__file__).parent / "data" / "sunnahsource_quran_corrections.json"
ALREADY_HELD = {"ur/jalandhry": "Fateh Muhammad Jalandhry", "id/default": "Unknown"}  # ours, letter for letter

# name, author: as the source gives them, spelled out where it only gives a stub
TAFSIR_NAMES = {
    "jalalayn": ("Tafsir al-Jalalayn", "Jalal al-Din al-Mahalli and Jalal al-Din al-Suyuti"),
    "muyassar": ("Tafsir al-Muyassar", "King Fahd Complex for the Printing of the Holy Quran"),
    "ar-tafseer-al-qurtubi": ("Tafsir al-Qurtubi", "al-Qurtubi"),
    # our Arabic and Urdu Ibn Kathir (other editions) already use the plain name
    "ar-tafsir-ibn-kathir": ("Tafsir Ibn Kathir (Sunnah Source edition)", "Ibn Kathir"),
    "ar-tafsir-al-tabari": ("Tafsir al-Tabari", "Ibn Jarir al-Tabari"),
    "ar-tafseer-al-saddi": ("Tafsir al-Sa'di", "Abd al-Rahman al-Sa'di"),
    "bn-tafseer-ibn-e-kaseer": ("Tafsir Ibn Kathir", "Ibn Kathir (Tawheed Publication)"),
    "tafisr-fathul-majid-bn": ("Tafsir Fathul Majid", "AbdulRahman Bin Hasan Al-Alshaikh"),
    "en-tafisr-ibn-kathir": ("Tafsir Ibn Kathir (abridged)", "Ibn Kathir"),
    "en-tafsir-maarif-ul-quran": ("Ma'arif al-Qur'an", "Mufti Muhammad Shafi"),
    "tazkirul-quran-en": ("Tazkirul Quran", "Maulana Wahiduddin Khan"),
    "kurd-tafsir-rebar": ("Rebar Kurdish Tafsir", "Rebar"),
    "ru-tafseer-al-saddi": ("Tafsir al-Sa'di", "Abd al-Rahman al-Sa'di"),
    "tafsir-bayan-ul-quran": ("Bayan ul Quran", "Dr. Israr Ahmad"),
    "tafsir-fe-zalul-quran-syed-qatab": ("Fi Zilal al-Quran", "Sayyid Qutb"),
    "tafseer-ibn-e-kaseer-urdu": ("Tafsir Ibn Kathir (Sunnah Source edition)", "Ibn Kathir"),
    "tazkiru-quran-ur": ("Tazkir ul Quran", "Maulana Wahiduddin Khan"),
}
STATES_COVERAGE = ("bn-tafseer-ibn-e-kaseer", "tafseer-ibn-e-kaseer-urdu", "tazkirul-quran-en", "tazkiru-quran-ur")
CUT_PASSAGES = ("tazkirul-quran-en", "tazkiru-quran-ur")
SAME_BOOK_AS_OURS = {"en-tafisr-ibn-kathir": "en", "tafseer-ibn-e-kaseer-urdu": "ur"}
STATES_RANGE = ("tafisr-fathul-majid-bn", "bn-tafseer-ibn-e-kaseer")
QUOTES_AYAHS = ("ar-tafsir-al-tabari", "ar-tafseer-al-saddi", "ar-tafsir-ibn-kathir", "ar-tafseer-al-qurtubi")

Ref = tuple[int, int]


# --------------------------------------------------------------------------- pure helpers
def ref(s: str) -> Ref:
    a, b = s.split(":")
    return int(a), int(b)


def show(r: Ref) -> str:
    return f"{r[0]}:{r[1]}"


def corrected(texts: dict[Ref, str], spec: dict, sep: str = " ") -> dict[Ref, tuple[str, str | None]]:
    """Apply one edition's corrections. -> ayah: (text, the source's own reference if it differs).
    Rows that end up on the same ayah are joined in the source's order."""
    origin: dict[Ref, list[Ref]] = defaultdict(list)
    used = {ref(x) for x in spec.get("drop", ())}
    for first, last, off in spec.get("moves", ()):
        (s, a), (s2, b) = ref(first), ref(last)
        check_ref = s == s2 and a <= b
        if not check_ref:
            raise CheckFailed(f"bad move {first}-{last}")
        for n in range(a, b + 1):
            if (s, n) in used:
                raise CheckFailed(f"{s}:{n} corrected twice")
            used.add((s, n))
            origin[(s, n + off)].append((s, n))
    for target, parts in spec.get("joins", {}).items():
        for p in map(ref, parts):
            if p in used:
                raise CheckFailed(f"{show(p)} corrected twice")
            used.add(p)
            origin[ref(target)].append(p)
    for r in texts:
        if r not in used:
            origin[r].append(r)
    out = {}
    for target, parts in origin.items():
        parts = sorted(p for p in parts if texts.get(p, "").strip())
        if parts:
            out[target] = (sep.join(texts[p] for p in parts), None if parts == [target] else ", ".join(map(show, parts)))
    return out


BLOCK = re.compile(r"</?(?:p|div|h[1-6]|br|li|ul|ol|table|tr)\b[^>]*>", re.I)
PAGE_MARK = re.compile(r'<div class="ur page-number">[^<]*</div>')

PAGE_REF = re.compile(r"[ \t]*[&<];?[ \t]*\d+[ \t]*-[ \t]*\d+[ \t]*[&>];?[ \t]*")


def plain(text: str) -> str:
    """Tafsir markup -> plain text: blocks become paragraphs, inline tags go, words stay.
    The printed page marks of the Urdu Ibn Kathir ('page no. 73') and of al-Tabari
    ('&; 18-322 &;', in the middle of sentences) are dropped."""
    text = PAGE_MARK.sub("\n", text)
    text = BLOCK.sub("\n", text)
    text = html.unescape(re.sub(r"</?[a-zA-Z][^>]*>", "", text)).replace("\xa0", " ")
    text = PAGE_REF.sub(" ", text).replace("&;", "")  # after the tags: a mark can be cut in two by one
    lines = [re.sub(r"[ \t]+", " ", x).strip() for x in text.split("\n")]
    return "\n\n".join(x for x in lines if x)


def transliteration(text: str) -> str:
    """Keep <u> (emphatic or long letter) and <b> (letter not pronounced), which carry meaning."""
    text = re.sub(r"</?(?:i|strong)>", "", text, flags=re.I)
    return re.sub(r"<(/?)([UB])>", lambda m: f"<{m[1]}{m[2].lower()}>", text).strip()


BN_RANGE = re.compile(r"(\d+)(?:\s*(?:-|–|—|ও|হতে|থেকে|এবং)\s*(\d+))?\s*(?:নং|নম্বর)?\s*আয়া?ত")


def stated_range(text: str) -> tuple[int, int] | None:
    """Fathul Majid opens a comment with its range: '৩৫ হতে ৩৯ নং আয়াতের তাফসীর' -> (35, 39)."""
    t = unicodedata.normalize("NFC", text[:400]).translate(str.maketrans("০১২৩৪৫৬৭৮৯", "0123456789"))
    m = BN_RANGE.search(t.replace("\u09df", "\u09af\u09bc"))
    return (int(m[1]), int(m[2] or m[1])) if m else None


def whole_passages(entries: list[tuple[str, set[Ref]]]) -> list[tuple[str, Ref, set[Ref], Ref]]:
    """Tazkirul Quran: the source lists at most 10 ayahs of a passage and repeats the
    comment on its last ayah, so the ayahs between are the passage too. Where such a
    passage runs over a surah's end, the comment is about the later surah only (all
    22 read by hand). -> (text, ayah it stands under, ayahs covered, where the source has it)"""
    groups: dict[object, set[Ref]] = defaultdict(set)
    for text, refs in entries:
        # short stock notes ("See note to 2:191.") repeat without being one passage
        groups[text if len(text) > 60 else (text, min(refs))] |= refs
    out = []
    for key, refs in groups.items():
        text = key if isinstance(key, str) else key[0]
        last = max(refs)
        first = min(refs) if min(refs)[0] == last[0] else (last[0], 1)
        out.append((text, first, {(last[0], n) for n in range(first[1], last[1] + 1)}, min(refs)))
    return out


def word_pairs(words: list[str]) -> set:
    return set(zip(words, words[1:]))


def quoted_share(ayah: str, comment_pairs: set) -> float:
    p = word_pairs(normalize_ar(ayah).split())
    return len(p & comment_pairs) / len(p) if p else 0.0


# --------------------------------------------------------------------------- reading the files
def load(p: Path) -> dict:
    return json.loads(p.read_bytes())["data"]


def surah_rows(folder: Path) -> list[tuple[Ref, dict]]:
    return [((s, int(a["ayah_number"])), a) for s in range(1, 115) for a in load(folder / f"s{s:03d}.json")["ayahs"]]


class DryRun(Exception):
    pass


def main() -> None:
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    apply = "--apply" in sys.argv
    if len(args) != 3:
        sys.exit(__doc__)
    dsn, raw, review = args[0], Path(args[1]), Path(args[2])
    review.mkdir(parents=True, exist_ok=True)
    fixes = json.loads(CORRECTIONS.read_text())
    missing: list[tuple] = []  # edition, ayah, why

    try:
        with psycopg.connect(dsn) as conn:
            if conn.info.host not in ("localhost", "127.0.0.1", "::1"):
                sys.exit("local databases only")
            one = lambda q, *a: conn.execute(q, a).fetchone()[0]  # noqa: E731
            digest = lambda t, cols: one(f"select md5(string_agg(md5(({cols})::text), '' order by id)) from {t}")  # noqa: E731
            check(one("select version_num from alembic_version") == SCHEMA_REVISION, f"schema is at {SCHEMA_REVISION}")
            check(one("select count(*) from quran_editions where source = %s", SOURCE) == 0, "not imported before")
            before = {"translations": digest("translations", "id, ayah_id, translator, language_code, text"),
                      "tafsirs": digest("tafsirs", "id, ayah_id, source_name, language_code, text"),
                      "ayahs": digest("ayahs", "id, surah_id, ayah_number, text_ar, text_ar_search")}
            last_tr, last_tf = one("select max(id) from translations"), one("select max(id) from tafsirs")
            ayah_id, arabic = {}, {}
            for s, n, i, t in conn.execute("select s.number, a.ayah_number, a.id, coalesce(a.text_ar_search, a.text_ar) "
                                           "from ayahs a join surahs s on s.id = a.surah_id"):
                ayah_id[(s, n)], arabic[(s, n)] = i, t
            check(len(ayah_id) == 6236, "6,236 ayahs")

            def edition(kind, lang, name, author, key, note=None, source=SOURCE) -> int:
                return one("insert into quran_editions (kind, language_code, name, author, source, source_key, note) "
                           "values (%s,%s,%s,%s,%s,%s,%s) returning id", kind, lang, name, author, source, key, note)

            # --- what we already have gets its edition too
            print("our own editions")
            for lang, name in conn.execute("select distinct language_code, translator from translations order by 1").fetchall():
                e = edition("translation", lang, name, name if name != "Unknown" else None, f"{lang}:{name}", source="Al Quran Cloud")
                conn.execute("update translations set edition_id = %s where language_code = %s and translator = %s", (e, lang, name))
            for lang, name in conn.execute("select distinct language_code, source_name from tafsirs order by 1").fetchall():
                e = edition("tafsir", lang, name, "Ibn Kathir", f"{lang}:{name}", source="spa5k/tafsir_api",
                            note="a comment on a passage is repeated on each of its ayahs")
                conn.execute("update tafsirs set edition_id = %s where language_code = %s and source_name = %s", (e, lang, name))
            conn.execute("insert into tafsir_ayahs (tafsir_id, ayah_id) select id, ayah_id from tafsirs")

            # --- translations
            print("translations")
            rows, seen_fix = [], set()
            for index in sorted(raw.glob("quran/*/index.json")):
                language = load(index)["language"]
                for t in language["translators"]:
                    lang, slug, name = language["lang"], t["translator"], t["translator_label"]
                    key = f"{lang}/{slug}"
                    texts = {r: a["translation"] or "" for r, a in surah_rows(index.parent / slug)}
                    if set(texts) != set(ayah_id):
                        raise CheckFailed(f"{key}: not the 6,236 ayahs")
                    if key in ALREADY_HELD:
                        ours = {(s, n): x for s, n, x in conn.execute(
                            "select s.number, a.ayah_number, t.text from translations t join ayahs a on a.id = t.ayah_id "
                            "join surahs s on s.id = a.surah_id where t.language_code = %s and t.translator = %s",
                            (lang, ALREADY_HELD[key]))}
                        check({r: x.strip() for r, x in ours.items()} == {r: x.strip() for r, x in texts.items()},
                              f"{key} is the text we already hold: not stored twice")
                        continue
                    kind, clean = "translation", lambda x: re.sub(r"\s*<br\s*/?>\s*", " ", x).strip()
                    if lang == "phonetic":
                        lang, kind, clean = "ar-Latn", "transliteration", transliteration
                    spec = fixes["translations"].get(key, {})
                    seen_fix.add(key)
                    final = corrected({r: clean(x) for r, x in texts.items()}, spec)
                    gone = sorted(set(ayah_id) - set(final))
                    missing += [(key, show(r), "no usable text in the source") for r in gone]
                    moved = sum(1 for _, src in final.values() if src)
                    note = None
                    if spec:
                        note = f"{moved} ayahs corrected from the source's filing (see source_ref), {len(gone)} left without a text"
                        print(f"  {key}: {note}")
                    if kind == "transliteration":
                        note = "<u> marks an emphatic or long letter, <b> a letter that is not pronounced"
                    e = edition(kind, lang, name, None if slug == "default" or kind == "transliteration" else name, f"quran/{key}", note)
                    rows += [(ayah_id[r], name, lang, x, e, src) for r, (x, src) in sorted(final.items())]
            check(set(fixes["translations"]) <= seen_fix, "every translation in the corrections file exists")
            check(not any("<" in r[3] and r[2] != "ar-Latn" for r in rows), "no markup left in the translations")
            copy_rows(conn, "translations", ["ayah_id", "translator", "language_code", "text", "edition_id", "source_ref"], rows)
            n_tr = len(rows)

            # --- tafsirs
            print("tafsirs")
            cover: list[tuple[int, str, Ref, set[Ref]]] = []
            rows = []
            pairs_of = lambda x: word_pairs(normalize_ar(x).split())  # noqa: E731
            ours = {(lang, s, n): x for lang, s, n, x in conn.execute(
                "select t.language_code, s.number, a.ayah_number, md5(t.text) from tafsirs t join ayahs a on a.id = t.ayah_id "
                "join surahs s on s.id = a.surah_id where t.id <= %s", (last_tf,))}
            listed = load(raw / "tafseer/list.json")["tafsirs"]
            check({t["slug"] for t in listed} == set(TAFSIR_NAMES), "all 17 tafsirs are known")
            for t in listed:
                slug, lang = t["slug"], t["lang"]
                texts: dict[Ref, str] = {}
                covers: dict[Ref, set[Ref]] = defaultdict(set)
                filed_at: dict[Ref, str] = {}
                entries = [(plain(a.get("text") or a.get("translation") or ""),
                            set(map(ref, a["covers_verses"])) if slug in STATES_COVERAGE else {r})
                           for r, a in surah_rows(raw / "tafseer" / slug)]
                entries = [e for e in entries if e[0]]  # a blank row covers nothing
                if slug in CUT_PASSAGES:
                    passages = whole_passages(entries)
                    for x, r, refs, src in passages:
                        if src != r:
                            filed_at[r] = show(src)
                    print(f"  {slug}: {len(entries)} rows are {len(passages)} passages, {len(filed_at)} moved to the surah they are about")
                    entries = [(x, refs) for x, _, refs, _ in passages]
                for x, refs in entries:
                    r = min(refs)
                    if r in texts or not refs <= set(ayah_id):
                        raise CheckFailed(f"{slug} {show(r)}: commented twice, or no such ayah")
                    texts[r] = x
                    covers[r] |= refs
                twice = sum(n > 1 for n in Counter(c for v in covers.values() for c in v).values())
                if twice:
                    raise CheckFailed(f"{slug}: {twice} ayahs fall in two passages")
                spec = fixes["tafsirs"].get(slug, {})
                final = {r: (x, src or filed_at.get(r)) for r, (x, src) in corrected(texts, spec, "\n\n").items()}
                if spec:
                    covers.clear()  # one ayah each in the source, and some of them wrong
                if spec:  # proof: a moved comment opens with the ayah it now stands under
                    good = bad = 0
                    for first, last, off in spec["moves"]:
                        s, a = ref(first)
                        for n in range(a, ref(last)[1] + 1):
                            head = pairs_of(" ".join(texts[(s, n)].split()[:140]))
                            new, old = quoted_share(arabic[(s, n + off)], head), quoted_share(arabic[(s, n)], head)
                            good, bad = good + (new > old), bad + (new < old)
                    check(good >= 0.9 * (good + bad) and good > 5 * bad, f"{slug}: moved comments quote their new ayah ({good} yes, {bad} no)")
                for r in final:
                    covers[r].add(r)
                bare = set(ayah_id) - set(final) - {c for v in covers.values() for c in v}
                if slug in STATES_RANGE:
                    for (s, n), (x, _) in final.items():
                        a, b = stated_range(x) or (n, n)
                        if a <= n <= b and all((s, k) in bare for k in range(a, b + 1) if (s, k) not in covers[(s, n)]):
                            covers[(s, n)] |= {(s, k) for k in range(a, b + 1)}
                if slug in SAME_BOOK_AS_OURS:
                    lang_ = SAME_BOOK_AS_OURS[slug]
                    for s, n in final:
                        k = max(c[1] for c in covers[(s, n)]) + 1
                        while (s, k) in bare and ours[(lang_, s, k)] == ours[(lang_, s, n)]:
                            covers[(s, n)].add((s, k))
                            k += 1
                if slug in QUOTES_AYAHS:
                    for s, n in sorted(bare):
                        near = [(s, k) for k in (n - 1, n + 1, n - 2, n + 2, n - 3, n + 3) if (s, k) in final]
                        best = max(near, key=lambda r: quoted_share(arabic[(s, n)], pairs_of(final[r][0])), default=None)
                        if best and quoted_share(arabic[(s, n)], pairs_of(final[best][0])) >= 0.8:
                            covers[best].add((s, n))
                covered = {c for r in final for c in covers[r]}
                missing += [(slug, show(r), "no comment, and none is stated to cover it") for r in sorted(set(ayah_id) - covered)]
                note = f"comments on {len(final)} ayahs, covering {len(covered)} of 6,236"
                print(f"  {slug}: {note}" + (f", {sum(1 for _, s in final.values() if s)} corrected" if spec else ""))
                name, author = TAFSIR_NAMES[slug]
                e = edition("tafsir", lang, name, author, f"tafseer/{slug}", note)
                rows += [(ayah_id[r], name, lang, x, e, src) for r, (x, src) in sorted(final.items())]
                cover += [(e, ayah_id[r], ayah_id[c]) for r in final for c in covers[r]]
            check(not any(re.search(r"</?[a-zA-Z][^>]*>|&(?:amp|lt|gt|nbsp);|&;", r[3]) for r in rows),
                  "no markup or page marks left in the tafsirs")
            copy_rows(conn, "tafsirs", ["ayah_id", "source_name", "language_code", "text", "edition_id", "source_ref"], rows)
            n_tf = len(rows)
            tid = {(e, a): i for i, e, a in conn.execute("select id, edition_id, ayah_id from tafsirs where id > %s", (last_tf,))}
            copy_rows(conn, "tafsir_ayahs", ["tafsir_id", "ayah_id"], [(tid[(e, a)], c) for e, a, c in cover])

            # --- word by word
            print("word by word")
            n_w = 0
            for lang, label in (("en", "Word by word (English)"), ("ur", "Word by word (Urdu)")):
                e = edition("words", lang, label, None, f"wbw/{lang}", None if lang == "en" else "31:1, 32:1 and 36:1 are empty in the source")
                rows = []
                for r, a in surah_rows(raw / "wbw" / lang):
                    if not a["words"]:
                        missing.append((f"wbw/{lang}", show(r), "no words in the source"))
                    rows += [(e, ayah_id[r], w["position"], w["arabic"].strip(), w["translation"].strip() or None,
                              (w.get("transliteration") or "").strip() or None) for w in a["words"]]
                copy_rows(conn, "quran_words", ["edition_id", "ayah_id", "position", "text_ar", "translation", "transliteration"], rows)
                n_w += len(rows)

            # --- topics
            print("topics")
            skeleton = lambda x: re.sub(r"[^\u0621-\u064a]|[اأإآٱءيىوه]", "", normalize_ar(x))  # noqa: E731
            by_text = defaultdict(list)
            for r, x in arabic.items():
                by_text[skeleton(x)].append(r)
            e = edition("topics", "en", "Quran topics", None, "topics", "subject labels as the source gives them")
            topics: dict[tuple[str, str], set[int]] = defaultdict(set)
            total = 0
            for p in sorted(raw.glob("topics/en/p*.json")):
                for x in load(p)["topics"]:
                    total += 1
                    r = ref(x["verse_id"])
                    if r not in ayah_id:  # a mistyped reference: the quoted Arabic says which ayah it is
                        hits = by_text[skeleton(x["arabic"])]
                        if len(hits) != 1:
                            missing.append(("topics", x["verse_id"], f"no such ayah; topic {x['topic']} / {x['sub_topic']} skipped"))
                            continue
                        print(f"  {x['verse_id']} does not exist; its Arabic is {show(hits[0])}")
                        r = hits[0]
                    topics[(x["topic"].strip(), x["sub_topic"].strip())].add(ayah_id[r])
            for (topic, sub), ids in topics.items():
                i = one("insert into quran_topics (edition_id, topic, sub_topic) values (%s,%s,%s) returning id", e, topic, sub)
                copy_rows(conn, "quran_topic_ayahs", ["topic_id", "ayah_id"], [(i, a) for a in sorted(ids)])

            # --- checks
            print("checks")
            check(digest("translations where id <= %d" % last_tr, "id, ayah_id, translator, language_code, text") == before["translations"],
                  "every translation we had is unchanged")
            check(digest("tafsirs where id <= %d" % last_tf, "id, ayah_id, source_name, language_code, text") == before["tafsirs"],
                  "every tafsir text we had is unchanged")
            check(digest("ayahs", "id, surah_id, ayah_number, text_ar, text_ar_search") == before["ayahs"], "the Quran text is unchanged")
            for table, last, n in (("translations", last_tr, n_tr), ("tafsirs", last_tf, n_tf)):
                check(one(f"select count(*) from {table} where id > %s", last) == n, f"{n:,} new {table}")
                check(one(f"select count(*) from {table} where edition_id is null or btrim(text) = ''") == (0), f"every {table} row has an edition and a text")
            check(one("select count(*) from tafsirs t where not exists (select 1 from tafsir_ayahs c where c.tafsir_id = t.id "
                      "and c.ayah_id = t.ayah_id)") == 0, "every comment covers its own ayah")
            check(one("select count(*) from quran_words") == n_w == 77429 + 65358, f"{n_w:,} words, all the source has")
            linked = one("select count(*) from quran_topic_ayahs")
            check(total == 2086, f"{total:,} topic references read, {linked:,} ayah links in {len(topics)} topics")
            with (review / "quran_ayahs_without_text.tsv").open("w") as f:
                f.write("edition\tayah\twhy\n")
                f.writelines("\t".join(m) + "\n" for m in missing)
            print("  ayahs without a text or comment:", dict(Counter(m[0] for m in missing)))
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
