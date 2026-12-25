"""S2: compare Sunnah Source's hadith (raw download) with our database. Read-only.

Every Sunnah Source row is matched to one of our hadith of the same collection:
  1. rows carrying the same printed number, best Arabic text among them
  2. if that text disagrees (or the number is unknown), the best text match in the
     whole collection, found through rare word pairs
The number alone never decides: each match carries its Arabic score.

Writes to OUT_DIR: matches.jsonl (one line per Sunnah Source row) and summary.json.
Nothing is written to any database.

Usage (from backend/):
  .venv/bin/python -I scripts/ingestion/compare_sunnahsource.py RAW_DIR OUT_DIR APP_DSN STAGING_DSN
"""
from __future__ import annotations

import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import psycopg  # noqa: E402

from app.core.arabic import normalize_ar  # noqa: E402

FORTY = {"nawawi40": "1", "qudsi40": "2", "shahwaliullah40": "3"}
AR_WORD = re.compile("[\u0621-\u064A]+")
SAME = 0.9        # same text, small wording/typing differences
RELATED = 0.5     # clearly the same report, but a real difference in the text
RARE_DF = 40


def words_ar(s: str | None) -> list[str]:
    return AR_WORD.findall(normalize_ar(s or ""))


def words_en(s: str | None) -> list[str]:
    return re.findall(r"[a-z]+", (s or "").lower())


def pairs(w: list[str]) -> Counter:
    return Counter(zip(w, w[1:])) if len(w) > 1 else Counter((x, "") for x in w)


def dice(a: Counter, b: Counter) -> float:
    n = sum(a.values()) + sum(b.values())
    return 2 * sum((a & b).values()) / n if n else 0.0


def num_key(s: str) -> str:
    return re.sub(r"\s+", "", str(s or "")).lower()


def load_ours(app_dsn: str, staging_dsn: str) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = defaultdict(list)
    with psycopg.connect(app_dsn) as c:
        c.read_only = True
        for slug, label, hid, num, ar, en, occ in c.execute(
            """select k.slug, b.book_label, h.id, h.hadith_number, h.text_ar, t.text, h.number_occurrence
               from hadiths h join hadith_collections k on k.id=h.collection_id
               left join hadith_books b on b.id=h.book_id
               left join hadith_translations t on t.hadith_id=h.id and t.language_code='en'
               where h.source_dataset='sunnah.com' order by h.id"""):
            key = f"forty{label}" if slug == "forty" else slug
            out[key].append(dict(id=hid, num=num, ar=ar, en=en, occ=occ))
    # sunnah.com's Ahmad lives in our DB only as English on the Risala rows, so
    # compare against the sunnah.com copy itself (ids below are its urns)
    with psycopg.connect(staging_dsn) as c:
        c.read_only = True
        for coll, urn, num, ar, en, occ in c.execute(
            """select collection, ar_urn, hadith_number, text_ar, text_en, number_occurrence
               from h3_hadith where collection in ('ahmad','thulathiyyat')"""):
            out["ahmad"].append(dict(id=f"{coll}:{urn}", num=num if coll == "ahmad" else f"t{num}",
                                     ar=ar, en=en, occ=occ))
    return out


def load_theirs(raw: Path) -> dict[tuple[str, str], list[dict]]:
    out = {}
    for lang in ("en", "ur"):
        for d in sorted((raw / "hadith" / lang).iterdir()):
            out[lang, d.name] = [h for f in sorted(d.glob("*.json"))
                                 for h in json.loads(f.read_text())["data"]["hadiths"]]
    return out


def main() -> None:
    raw, outdir, app_dsn, staging_dsn = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3], sys.argv[4]
    outdir.mkdir(parents=True, exist_ok=True)
    ours, theirs = load_ours(app_dsn, staging_dsn), load_theirs(raw)
    summary = []
    with (outdir / "matches.jsonl").open("w") as fh:
        for (lang, book), rows in theirs.items():
            mine = ours.get(f"forty{FORTY[book]}" if book in FORTY else book, [])
            by_num, df, index = defaultdict(list), Counter(), defaultdict(list)
            for i, m in enumerate(mine):
                m["p"] = pairs(words_ar(m["ar"]))
                m["w"] = " ".join(words_ar(m["ar"]))
                by_num[num_key(m["num"])].append(i)
                df.update(m["p"].keys())
            for i, m in enumerate(mine):
                for p in m["p"]:
                    if df[p] <= RARE_DF:
                        index[p].append(i)
            stats, used, en_scores = Counter(), Counter(), Counter()
            for r in rows:
                w = words_ar(r.get("arabic"))
                p, joined = pairs(w), " ".join(w)
                best, score, how = None, 0.0, "none"
                for i in by_num.get(num_key(r["hadith_number"]).replace("introduction", ""), []):
                    s = 1.0 if joined and joined == mine[i]["w"] else dice(p, mine[i]["p"])
                    if best is None or s > score:
                        best, score, how = i, s, "number"
                same_num = (best, score)
                if score < SAME and p:
                    hits = Counter(i for x in p for i in index.get(x, ()))
                    for i, _ in hits.most_common(30):
                        s = 1.0 if joined == mine[i]["w"] else dice(p, mine[i]["p"])
                        if s > score + 0.05:
                            best, score, how = i, s, "text"
                if not p:
                    cls = "blank_ar"
                elif best is None or score < 0.3:
                    cls = "no_match"
                else:
                    cls = ("exact" if score == 1 else "same" if score >= SAME
                           else "differs" if score >= RELATED else "weak") + ("" if how == "number" else "_other_number")
                stats[cls] += 1
                rec = dict(lang=lang, book=book, ss_id=r["hadith_id"], ss_num=str(r["hadith_number"]),
                           ss_ref=r.get("sunnah_ref"), in_book=r.get("in_book_ref"), cls=cls, score=round(score, 3))
                if best is not None and cls != "no_match":
                    m = mine[best]
                    used[best] += 1
                    rec.update(our_id=m["id"], our_num=m["num"], our_occ=m["occ"])
                    if how == "text" and same_num[0] is not None:
                        rec.update(same_num_id=mine[same_num[0]]["id"], same_num_score=round(same_num[1], 3))
                    if lang == "en":
                        a = pairs(words_en((r.get("narrator") or "") + " " + (r.get("english") or "")))
                        e = dice(a, pairs(words_en(m["en"])))
                        rec["en_score"] = round(e, 3)
                        en_scores["blank" if not a or not m["en"] else "same" if e >= SAME else
                                  "differs" if e >= RELATED else "different"] += 1
                fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
            missing = [mine[i]["num"] for i in range(len(mine)) if not used[i]]
            s = dict(lang=lang, book=book, theirs=len(rows), ours=len(mine), **{"classes": dict(stats)},
                     ours_without_theirs=len(missing), missing_sample=missing[:8],
                     ours_matched_twice=sum(1 for v in used.values() if v > 1), english=dict(en_scores))
            summary.append(s)
            print(lang, book, "theirs", len(rows), "ours", len(mine), dict(stats), "| ours unmatched", len(missing),
                  missing[:4], "| twice", s["ours_matched_twice"], "| EN", dict(en_scores), flush=True)
    (outdir / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
