"""H4: write the crosswalk review files (old fawazahmed0 row -> sunnah.com hadith).

Reads h4_* / h3_* tables (staging DB) and writes to OUT_DIR:
  1_review.txt          the cases that need a human decision, both texts in full:
                        merged_revised, review, and split candidates (a sunnah.com
                        hadith with no old row whose text sits inside an old row)
  2_same_revised.txt    same hadith, text revised by sunnah.com: word-level changes
  3_number_differs.txt  identical text, different number (incl. fawazahmed0 numbering errors)
  4_merged.txt          old rows with identical text that are ONE sunnah.com hadith
  5_no_text.txt         old rows with no text: placed (number_only / positional) or retired
  6_sunnah_only.txt     sunnah.com hadith that will be new rows
  crosswalk.csv         every old row: id, collection, number, kind, sunnah.com urn + number

Usage (from backend/):
  .venv/bin/python -m scripts.ingestion.crosswalk_review STAGING_DSN OUT_DIR
"""
from __future__ import annotations

import csv
import difflib
import re
import sys
from pathlib import Path

import psycopg

AR_WORD = re.compile(r"\S+")


def word_changes(old: str, new: str, limit: int = 12) -> list[str]:
    a, b = AR_WORD.findall(old or ""), AR_WORD.findall(new or "")
    out = []
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if tag == "equal":
            continue
        out.append(f"    - {' '.join(a[i1:i2])[:200] or '∅'}\n    + {' '.join(b[j1:j2])[:200] or '∅'}")
        if len(out) >= limit:
            out.append("    ...")
            break
    return out


def main() -> None:
    conn = psycopg.connect(sys.argv[1])
    out = Path(sys.argv[2])
    out.mkdir(parents=True, exist_ok=True)
    new_text = {u: (n, t) for u, n, t in conn.execute("select ar_urn, hadith_number, text_ar from h3_hadith")}
    old_text = {o: (c, n, t) for o, c, n, t in conn.execute("select old_id, collection, hadith_number, text_ar from h4_old")}

    # 1. needs a decision
    lines = ["H4 REVIEW — cases that need a decision (old fawazahmed0 row -> sunnah.com hadith)", ""]
    for kind in ("merged_revised", "review"):
        rows = conn.execute("""select c.old_id, c.collection, c.old_number, c.ar_urn, c.jaccard, c.n_links
                               from h4_crosswalk c where kind = %s order by c.collection, c.ar_urn, c.old_number""",
                            (kind,)).fetchall()
        lines += [f"=== {kind} ({len(rows)} old rows)", ""]
        for oid, coll, num, urn, j, nl in rows:
            nn, nt = new_text.get(urn, ("?", ""))
            lines += [f"[{coll}] old {num} (id {oid}, {nl} links) -> sunnah.com {nn} (urn {urn}), overlap {j:.2f}",
                      f"  OLD: {old_text[oid][2]}", f"  NEW: {nt}", ""]
    splits = conn.execute("""select so.collection, so.hadith_number, so.ar_urn, c.old_id, c.cont_new, x.kind, x.ar_urn
        from h4_sunnah_only so join h4_candidate c on c.ar_urn = so.ar_urn and c.cont_new >= 0.9
        join h4_crosswalk x on x.old_id = c.old_id order by 1, 2""").fetchall()
    lines += [f"=== split candidates: sunnah.com hadith with no old row, text inside an old row ({len(splits)})", ""]
    for coll, nn, urn, oid, cn, okind, ourn in splits:
        lines += [f"[{coll}] sunnah.com {nn} (urn {urn}) is {cn:.0%} inside old {old_text[oid][1]} (id {oid}, "
                  f"mapped {okind} -> sunnah.com {new_text.get(ourn, ('?',))[0]})",
                  f"  NEW: {new_text[urn][1]}", f"  OLD: {old_text[oid][2]}", ""]
    (out / "1_review.txt").write_text("\n".join(lines))

    # 2. same hadith, revised text
    rows = conn.execute("""select old_id, collection, old_number, ar_urn, jaccard, n_links from h4_crosswalk
                           where kind = 'same_revised' order by collection, old_number::numeric""").fetchall()
    lines = [f"H4 — same hadith, text revised by sunnah.com ({len(rows)}). '-' = old fawazahmed0, '+' = sunnah.com", ""]
    for oid, coll, num, urn, j, nl in rows:
        lines.append(f"[{coll}] old {num} -> sunnah.com {new_text[urn][0]}  overlap {j:.2f}, {nl} links")
        lines += word_changes(old_text[oid][2], new_text[urn][1]) + [""]
    (out / "2_same_revised.txt").write_text("\n".join(lines))

    # 3. number differs
    rows = conn.execute("""select collection, old_number, abd_al_baqi, ar_urn, n_links from h4_crosswalk
                           where kind in ('same','same_revised','merged') and number_agrees is false
                           order by collection, old_number::numeric""").fetchall()
    lines = [f"H4 — identical/same hadith whose number differs ({len(rows)}). Muslim: old = fawazahmed0 sequence,"
             " compared via its Abd al-Baqi number.", ""]
    lines += [f"[{c}] old {n}{f' (Abd al-Baqi {a})' if a else ''} -> sunnah.com {new_text[u][0]}  ({nl} links)"
              for c, n, a, u, nl in rows]
    (out / "3_number_differs.txt").write_text("\n".join(lines))

    # 4. merged
    rows = conn.execute("""select collection, ar_urn, string_agg(old_number, ' + ' order by old_number::numeric),
                           sum(n_links) from h4_crosswalk where kind = 'merged' group by 1, 2 order by 1, 2""").fetchall()
    lines = [f"H4 — old rows with identical text that are ONE sunnah.com hadith ({len(rows)} hadith)", ""]
    lines += [f"[{c}] old {olds} -> sunnah.com {new_text[u][0]}  ({nl} links)" for c, u, olds, nl in rows]
    (out / "4_merged.txt").write_text("\n".join(lines))

    # 5. no text
    rows = conn.execute("""select collection, kind, old_number, ar_urn, note from h4_crosswalk
                           where kind in ('number_only', 'positional', 'no_text_unplaced')
                           order by collection, kind, old_number::numeric""").fetchall()
    lines = [f"H4 — old rows with NO Arabic and NO English ({len(rows)}). None carries a link. Placed rows keep "
             "their id; unplaced rows are retired (sunnah.com's hadith become new rows).", ""]
    lines += [f"[{c}] {k:17} old {n} -> {('sunnah.com ' + new_text[u][0]) if u else '(retire)'}  {note or ''}"
              for c, k, n, u, note in rows]
    (out / "5_no_text.txt").write_text("\n".join(lines))

    # 6. sunnah.com only
    rows = conn.execute("select collection, hadith_number, ar_urn from h4_sunnah_only order by collection, ar_urn").fetchall()
    lines = [f"H4 — sunnah.com hadith with no old row ({len(rows)}): new rows in H6", ""]
    lines += [f"[{c}] {n} (urn {u})  {(new_text[u][1] or '')[:110]}" for c, n, u in rows]
    (out / "6_sunnah_only.txt").write_text("\n".join(lines))

    with open(out / "crosswalk.csv", "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["old_id", "collection", "old_number", "abd_al_baqi", "kind", "ar_urn", "sunnah_number",
                    "overlap", "number_agrees", "n_links", "note"])
        for r in conn.execute("""select old_id, collection, old_number, abd_al_baqi, kind, ar_urn, jaccard,
                                 number_agrees, n_links, note from h4_crosswalk order by collection, old_id"""):
            w.writerow([*r[:6], new_text.get(r[5], ("",))[0], *r[6:]])
    print("written to", out)


if __name__ == "__main__":
    main()
