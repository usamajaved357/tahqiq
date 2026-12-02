"""H4 (second half): classify the crosswalk built by crosswalk_sunnah.py.

Every old six-book row gets exactly one `kind` in h4_crosswalk:

  same             text identical (letters only) and this old row is the only one
                   whose best match is that sunnah.com hadith
  same_revised     same hadith, text revised by sunnah.com: sole claimant, and either
                   overlap >= 0.8 or (number agrees and one text contains the other >= 0.9)
  merged           several old rows have identical text = ONE sunnah.com hadith
                   (fawazahmed0 split one entry under two numbers, e.g. Bukhari 3722/3723)
  merged_revised   several old rows -> one sunnah.com hadith, not all identical  -> review
  number_only      old row has no text (not Muslim); placed in the one free sunnah.com
                   hadith carrying its printed number                          -> review sample
  positional       old row has no text at all; placed in the only free sunnah.com
                   hadith between its matched neighbours (same count on both sides) -> review sample
  review           everything else (weak / partial overlap)                        -> review
  no_text_unplaced old row has no text and no unambiguous place                    -> review

Also: h4_sunnah_only = sunnah.com hadith that no old row maps to (new rows in H6).
`number_agrees` = the old printed number (Muslim: Abd al-Baqi number) is among the
numbers of the sunnah.com entry ("928 a, 927 h, 929 a" -> 928, 927, 929).

Usage (from backend/):
  .venv/bin/python -m scripts.ingestion.crosswalk_classify STAGING_DSN
"""
from __future__ import annotations

import re
import sys
from collections import defaultdict

import psycopg


def nums(s: str | None) -> set[str]:
    return set(re.findall(r"\d+", s or ""))


def old_key(n: str) -> float:
    try:
        return float(n)
    except ValueError:
        return float("inf")


def main() -> None:
    conn = psycopg.connect(sys.argv[1])
    old = {r[0]: r for r in conn.execute(
        "select old_id, collection, hadith_number, abd_al_baqi, n_pairs, n_links from h4_old").fetchall()}
    best = {r[0]: r for r in conn.execute(
        "select old_id, ar_urn, jaccard, cont_old, cont_new, new_number from h4_best").fetchall()}
    claims = defaultdict(list)
    for oid, (_, urn, j, *_rest) in best.items():
        if urn is not None and old[oid][4] > 0:
            claims[urn].append(oid)

    def agrees(oid: int, new_number: str | None) -> bool:
        _, coll, num, abd, *_ = old[oid]
        want = re.match(r"\d+", (abd if coll == "muslim" else num) or "")
        return bool(want) and want.group(0) in nums(new_number)

    out = {}  # old_id -> (ar_urn, kind, jaccard, number_agrees, note)
    for oid, (_, urn, j, co, cn, newnum) in best.items():
        if old[oid][4] == 0 or urn is None:
            continue  # no text: placed below
        ag = agrees(oid, newnum)
        group = claims[urn]
        if len(group) == 1:
            if j == 1:
                kind = "same"
            elif j >= 0.8 or (ag and max(co, cn) >= 0.9):
                kind = "same_revised"
            else:
                kind = "review"
        else:
            all_exact = all(best[g][2] == 1 for g in group)
            kind = "merged" if all_exact else "merged_revised"
        out[oid] = (urn, kind, j, ag, None)

    # rows with no text, step 1 (not Muslim): the old number is the printed number
    # = sunnah.com's number -> the free sunnah.com hadith carrying that number
    free_by_num = defaultdict(list)
    taken = {v[0] for v in out.values()}
    for urn, coll, num in conn.execute("""select ar_urn, collection, hadith_number from h3_hadith
            where collection in ('bukhari','nasai','abudawud','tirmidhi','ibnmajah')""").fetchall():
        if urn not in taken:
            for n in nums(num):
                free_by_num[(coll, n)].append(urn)
    for oid, r in old.items():
        if oid in out or r[1] == "muslim":
            continue
        m = re.match(r"\d+", r[2] or "")
        cands = [u for u in free_by_num.get((r[1], m.group(0) if m else ""), []) if u not in taken]
        if len(cands) == 1:
            out[oid] = (cands[0], "number_only", None, True, "old row has no text; placed by its printed number")
            taken.add(cands[0])

    # rows with no text, step 2: place by position between matched neighbours
    stg_order = {}
    for urn, coll in conn.execute("""select ar_urn, collection from h3_hadith
            where collection in ('bukhari','muslim','nasai','abudawud','tirmidhi','ibnmajah')""").fetchall():
        stg_order.setdefault(coll, []).append(urn)
    for coll in stg_order:
        stg_order[coll].sort()
    claimed = {v[0] for v in out.values()}
    by_coll = defaultdict(list)
    for oid, r in old.items():
        by_coll[r[1]].append(oid)
    for coll, oids in by_coll.items():
        oids.sort(key=lambda o: (old_key(old[o][2]), o))
        i = 0
        while i < len(oids):
            if oids[i] in out:
                i += 1
                continue
            j = i
            while j < len(oids) and oids[j] not in out:
                j += 1
            run = oids[i:j]
            prev_urn = out[oids[i - 1]][0] if i > 0 else -1
            next_urn = out[oids[j]][0] if j < len(oids) else 10 ** 12
            gap = [u for u in stg_order[coll] if prev_urn < u < next_urn and u not in claimed]
            if gap and len(gap) == len(run):
                for oid, u in zip(run, gap):
                    num = conn.execute("select hadith_number from h3_hadith where ar_urn=%s", (u,)).fetchone()[0]
                    out[oid] = (u, "positional", None, agrees(oid, num),
                                f"{len(run)} empty old row(s) <-> {len(gap)} free sunnah.com hadith between neighbours")
                    claimed.add(u)
            else:
                for oid in run:
                    out[oid] = (None, "no_text_unplaced", None, False,
                                f"run of {len(run)} empty old rows, {len(gap)} free sunnah.com hadith between neighbours")
            i = j

    with conn.transaction():
        conn.execute("drop table if exists h4_crosswalk")
        conn.execute("drop table if exists h4_sunnah_only")
        conn.execute("""create table h4_crosswalk (old_id integer primary key, collection text, old_number text,
            abd_al_baqi text, n_links integer, ar_urn integer, kind text not null, jaccard real,
            number_agrees boolean, note text)""")
        with conn.cursor().copy("copy h4_crosswalk from stdin") as cp:
            for oid, (urn, kind, j, ag, note) in out.items():
                _, coll, num, abd, _, nl = old[oid]
                cp.write_row((oid, coll, num, abd, nl, urn, kind, j, ag, note))
        conn.execute("create index on h4_crosswalk (ar_urn)")
        conn.execute("""create table h4_sunnah_only as select h.ar_urn, h.collection, h.hadith_number
            from h3_hadith h where h.collection in ('bukhari','muslim','nasai','abudawud','tirmidhi','ibnmajah')
            and not exists (select 1 from h4_crosswalk c where c.ar_urn = h.ar_urn)""")
    conn.commit()
    for r in conn.execute("""select kind, count(*), count(*) filter (where number_agrees), sum(n_links)
                             from h4_crosswalk group by 1 order by 2 desc"""):
        print(r)
    print("sunnah.com hadith with no old row:", conn.execute("select count(*) from h4_sunnah_only").fetchone()[0])


if __name__ == "__main__":
    main()
