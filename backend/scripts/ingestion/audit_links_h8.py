"""H8: audit the footnote-citation links against sunnah.com's numbering (read-only).

The cross-reference links (hadiths.related_hadith_ids) were built from the
takhrij footnotes of the Arnaʾut/Risala editions — Musnad Ahmad, Abu Dawud,
Tirmidhi, al-Nasaʾi, Ibn Majah (docs/HADITH_CROSS_REFERENCING.md 4c–4d, Item 5).
Each footnote cites a PRINTED number: Fath al-Bari for Bukhari, Abd al-Baqi for
Muslim, the standard numbering for Abu Dawud / Ibn Majah / al-Nasaʾi, and for
Tirmidhi either the standard numbering (Musnad, al-Nasaʾi footnotes) or the
Risala Tirmidhi's own (Abu Dawud and Ibn Majah footnotes). Those links were
resolved against fawazahmed0's numbering; after H6 the six books carry
sunnah.com's printed numbers, so every live citation link can now be checked:

  target side  the linked hadith must carry the cited number (Muslim: the Abd
               al-Baqi base, "1812" for "1812 b"). Risala Tirmidhi numbers are
               translated by mapping every Risala entry to its sunnah.com
               hadith by text (independent of the old content map).
  source side  an edition's own hadith (Abu Dawud, Ibn Majah, al-Nasaʾi,
               Tirmidhi via the Risala map) must be the row the link starts at.

Nothing is written to the database. Output: REVIEW_DIR/summary.txt and one TSV
per kind of disagreement, with both texts for reading.

Usage (from backend/):
  .venv/bin/python -m scripts.ingestion.audit_links_h8 H6_DSN STAGING_DSN DATA_DIR REVIEW_DIR
"""
from __future__ import annotations

import glob
import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

import psycopg

from scripts.ingestion.build_hadith_h6 import PairIndex
from scripts.ingestion.extract_citations import _extract_note_citations
from scripts.ingestion.apply_links_h8 import CHANGES, norm
from scripts.ingestion.parse_takhrij_book import load_pages, parse_book

AR_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")
EDITION_COLLECTION = {
    "musnad_ahmad_risala": "Musnad Ahmad", "v3": "Musnad Ahmad",
    "sunan_abi_dawud_arnaut": "Sunan Abu Dawud", "jami_tirmidhi_risala": "Jami At-Tirmidhi",
    "sunan_annasai_risala": "Sunan an-Nasa'i", "sunan_ibn_majah_arnaut": "Sunan Ibn Majah",
}
RISALA_TIRMIDHI_CITERS = {"sunan_abi_dawud_arnaut", "sunan_ibn_majah_arnaut"}
SHAMELA = {"Musnad Ahmad", "Sunan al-Kubra"}
SLUG = {"Sahih al-Bukhari": "bukhari", "Sahih Muslim": "muslim", "Sunan Abu Dawud": "abudawud",
        "Jami At-Tirmidhi": "tirmidhi", "Sunan an-Nasa'i": "nasai", "Sunan Ibn Majah": "ibnmajah"}  # untouched by H6, Risala numbering on both sides
RISALA_MAP_MIN = 0.6       # share of the Risala entry's word pairs found in the sunnah.com hadith
RISALA_MAP_MARGIN = 0.1    # over the runner-up (Tirmidhi repeats a report under several chains)
NEIGHBOUR_SIM = 0.6        # target and expected hadith are the same report (mutual containment)
MOVE_MIN = 0.5             # a link fits the edition's hadith at least this well ...
MOVE_MARGIN = 0.2          # ... and clearly better than the row it hangs on -> move it
RECOVER_MIN = 0.35         # same floor the 2026-09 recovery used (sibling similarity, all samples read)


def base(n: str) -> str | None:
    m = re.match(r"\d+", n)
    return m.group(0) if m else None


def edition_of(path: str) -> str:
    name = Path(path).name
    return "v3" if name.startswith("v3.") else name.split(".")[0]


def main() -> None:
    h6_dsn, stg_dsn, data_dir, review_dir = sys.argv[1], sys.argv[2], Path(sys.argv[3]), Path(sys.argv[4])
    review_dir.mkdir(parents=True, exist_ok=True)
    db, stg = psycopg.connect(h6_dsn), psycopg.connect(stg_dsn)

    # ---------------------------------------------------------------- citation records
    neon = data_dir / "offline_work_2026-09-26" / "apply_pending" / "neon"
    files = [str(neon / "v3.pairs.refined.json")]
    files += [str(neon / f"{e}.pairs.refined.json") for e in
              ("musnad_ahmad_risala", "sunan_abi_dawud_arnaut", "jami_tirmidhi_risala",
               "sunan_annasai_risala", "sunan_ibn_majah_arnaut")]
    files += sorted(glob.glob(str(data_dir / "offline_work_2026-09-26" / "recover" / "*.recovered.pairs.refined.json")))
    records = []
    for f in files:
        for x in json.load(open(f, encoding="utf-8")):
            records.append(dict(edition=edition_of(f), file=Path(f).name, src_old=x["musnad_hadith_id"],
                                serial=x["musnad_serial"], coll=x["cited_collection"], dst_old=x["cited_hadith_id"],
                                printed=x["cited_number"][0].translate(AR_DIGITS), span=x.get("span_text", "")))
    print(f"{len(records)} citation records from {len(files)} files")

    # ---------------------------------------------------------------- old id -> H6 id
    urn2id = {int(r): i for i, r in db.execute("select id, source_ref from hadiths where source_dataset = 'sunnah.com'")}
    idmap = {oid: (urn2id.get(urn) if urn else None)
             for oid, urn in stg.execute("select old_id, ar_urn from h4_crosswalk")}

    nums = defaultdict(set)
    # sunnah.com's printed numbers, plus the Fath al-Bari aliases H8 added for
    # Bukhari 1162-1171 (the numbering Arna'ut's footnotes use there)
    for hid, n in db.execute("select hadith_id, number from hadith_numbers where scheme in ('sunnah', 'fath_al_bari')"):
        nums[hid].add(n)
    coll_of = dict(db.execute("select h.id, c.name from hadiths h join hadith_collections c on c.id = h.collection_id"))
    label = dict(db.execute("select id, hadith_number from hadiths"))
    rel = {i: set(r) for i, r in db.execute("select id, related_hadith_ids from hadiths where related_hadith_ids is not null")}
    text = {}

    def text_of(hid: int) -> str:
        if hid not in text:
            text[hid] = db.execute("select text_ar from hadiths where id = %s", (hid,)).fetchone()[0] or ""
        return text[hid]

    # ---------------------------------------------------------------- Risala Tirmidhi -> sunnah.com
    tir_coll = db.execute("select id from hadith_collections where slug = 'tirmidhi'").fetchone()[0]
    idx = PairIndex()
    for hid, ar in db.execute("select id, text_ar from hadiths where collection_id = %s", (tir_coll,)):
        idx.add(hid, tir_coll, ar)
        text[hid] = ar
    pages = load_pages(str(data_dir / "jami_tirmidhi_risala_pages.jsonl"))
    pages.sort(key=lambda p: int(p["id"].split("-")[1]))
    entries, _ = parse_book(pages)
    risala = {}       # western Risala number -> sunnah.com hadith id
    risala_stats = Counter()
    for e in entries:
        m = re.match(r"\s*([٠-٩]+)", e.serial)
        if not m:
            continue
        n = m.group(1).translate(AR_DIGITS)
        if n in risala:
            continue
        _, scored = idx.find(e.text)
        if not scored or scored[0][0] < RISALA_MAP_MIN:
            risala_stats["no confident match"] += 1
            continue
        if len(scored) > 1 and scored[0][0] - scored[1][0] < RISALA_MAP_MARGIN:
            risala_stats["ambiguous (close runner-up)"] += 1
            continue
        risala[n] = scored[0][1]
        risala_stats["mapped"] += 1
    print(f"Risala Tirmidhi entries: {len(entries)} → {dict(risala_stats)}")

    def same_report(a: int, b: int) -> float:
        return max(idx_any.containment(text_of(a), b), idx_any.containment(text_of(b), a))

    idx_any = PairIndex()  # small on-demand index for mutual-containment checks

    def ensure(hid: int) -> None:
        if hid not in idx_any.pairs:
            idx_any.add(hid, coll_of[hid], text_of(hid))

    # ---------------------------------------------------------------- audit
    stats = Counter()
    target_rows, source_rows, recover_rows = [], [], []
    seen_t, seen_s, seen_st, seen_r = set(), set(), set(), set()
    bad_source = {}
    old_ids = {oid for oid in idmap}
    kept_ids = {v for v in idmap.values() if v}
    by_num = defaultdict(list)
    for hid, n in db.execute("select n.hadith_id, n.number from hadith_numbers n where n.scheme = 'sunnah'"):
        by_num[(coll_of[hid], n)].append(hid)
        b = base(n)
        if b and b != n:
            by_num[(coll_of[hid], b)].append(hid)

    def by_number(hid: int, n: str) -> int | None:
        found = sorted(set(by_num.get((coll_of[hid], n), [])))
        return found[0] if len(found) == 1 else None
    for r in records:
        s, t = idmap.get(r["src_old"], r["src_old"]), idmap.get(r["dst_old"], r["dst_old"])
        if s is None or t is None or t not in rel.get(s, ()):
            stats["not a live link (never applied, or removed on review)"] += 1
            c = r["coll"]
            if s is not None and c not in SHAMELA and not (c == "Jami At-Tirmidhi" and r["edition"] in RISALA_TIRMIDHI_CITERS):
                cands = sorted(set(by_num.get((c, r["printed"]), [])))
                new = [h for h in cands if h not in kept_ids]
                if len(cands) == 1 and new and (s, new[0]) not in seen_r and new[0] not in rel.get(s, ()):
                    seen_r.add((s, new[0]))
                    ensure(s), ensure(new[0])
                    sim = same_report(s, new[0])
                    stats[("recover: cited hadith now exists", "candidate" if sim >= RECOVER_MIN else "too different")] += 1
                    recover_rows.append(("ADD" if sim >= RECOVER_MIN else "skip", r["file"], coll_of[s], label[s], c,
                                         r["printed"], label[new[0]], round(sim, 3), s, new[0], r["span"][:200]))
            continue
        c = r["coll"]
        # -------- target side
        if c not in SHAMELA and (s, t, r["printed"]) not in seen_t:
            seen_t.add((s, t, r["printed"]))
            p = r["printed"]
            if c == "Jami At-Tirmidhi" and r["edition"] in RISALA_TIRMIDHI_CITERS:
                exp = risala.get(p)
                if exp is None:
                    verdict = "risala number not mapped"
                elif exp == t:
                    verdict = "ok (Risala number → this hadith)"
                else:
                    ensure(exp), ensure(t)
                    sim = same_report(exp, t)
                    verdict = (f"ok (neighbouring chain of the same report, {sim:.2f})" if sim >= NEIGHBOUR_SIM
                               else "DISAGREES")
                    if verdict == "DISAGREES":
                        ensure(s)
                        fit_t, fit_e = same_report(s, t), same_report(s, exp)
                        target_rows.append(("READ", r["file"], coll_of[s], label[s], c, f"Risala {p}", label[t],
                                            label[exp], round(fit_t, 3), round(fit_e, 3), s, t, exp, r["span"][:200]))
                stats[("target", "Tirmidhi via Risala", verdict.split(" (")[0])] += 1
            else:
                ok = p in nums[t] or p in {base(n) for n in nums[t]}
                stats[("target", c, "ok" if ok else "DISAGREES")] += 1
                if not ok:
                    target_rows.append(("READ", r["file"], coll_of[s], label[s], c, p, label[t], "", "", "", s, t, "",
                                        r["span"][:200]))
        # -------- source side (an edition's own hadith = the row the link starts at)
        ed_coll = EDITION_COLLECTION[r["edition"]]
        if ed_coll not in SHAMELA and (s, r["serial"]) not in seen_s:
            seen_s.add((s, r["serial"]))
            serial = re.match(r"\s*([٠-٩0-9]+)", r["serial"]).group(1).translate(AR_DIGITS)
            if ed_coll == "Jami At-Tirmidhi":
                exp = risala.get(serial)
                if exp is None:
                    v = "risala number not mapped"
                elif exp == s:
                    v = "ok"
                else:
                    ensure(exp), ensure(s)
                    sim = same_report(exp, s)
                    v = "ok (neighbouring chain)" if sim >= NEIGHBOUR_SIM else "DISAGREES"
            else:
                v = "ok" if serial in nums[s] or serial in {base(n) for n in nums[s]} else "DISAGREES"
            stats[("source", ed_coll, v.split(" (")[0])] += 1
            if v == "DISAGREES":
                bad_source[(s, r["serial"])] = (ed_coll, exp if ed_coll == "Jami At-Tirmidhi" else by_number(s, serial))
        if (s, r["serial"]) in bad_source and (s, t) not in seen_st:
            seen_st.add((s, t))
            ed_coll, exp = bad_source[(s, r["serial"])]
            for h in (s, t, exp):
                if h:
                    ensure(h)
            fit_s = same_report(t, s)
            fit_e = same_report(t, exp) if exp else 0.0
            if exp and fit_e >= MOVE_MIN and fit_e >= fit_s + MOVE_MARGIN:
                action = "MOVE"
            elif fit_s >= fit_e:
                action = "keep"
            else:
                action = "READ"
            stats[("source link", action)] += 1
            source_rows.append((action, r["file"], ed_coll, r["serial"], label[s], label.get(exp, ""), coll_of[t], label[t],
                                round(fit_s, 3), round(fit_e, 3), s, exp or "", t, r["span"][:200]))

    # ---------------------------------------------------------------- recovered links (Item 5/6)
    # Applied by the runbook from (collection, number) pairs in fawazahmed0
    # numbering; the printed number is read back out of the footnote span.
    by_old = defaultdict(list)
    for oid, slug, n in stg.execute("select old_id, collection, old_number from h4_crosswalk"):
        by_old[(slug, n)].append(oid)
    musnad_by_num = defaultdict(list)
    for hid, c, n in db.execute("select h.id, c.name, h.hadith_number from hadiths h join hadith_collections c "
                                "on c.id = h.collection_id where c.name in ('Musnad Ahmad', 'Sunan al-Kubra')"):
        musnad_by_num[(c, n)].append(hid)

    def h6_id(coll: str, num: str) -> int | None:
        if coll in SHAMELA:
            found = musnad_by_num.get((coll, num), [])
            return found[0] if len(found) == 1 else None
        found = by_old.get((SLUG[coll], num), [])
        return idmap.get(found[0]) if len(found) == 1 else None

    recovered = json.load(open(data_dir / "offline_work_2026-09-29" / "recovered_additions_v2.json", encoding="utf-8"))
    for x in recovered:
        s, t = h6_id(*x["a"]), h6_id(*x["b"])
        c = x["b"][0]
        if s is None or t is None:
            stats[("recovered", "pair does not resolve to one row each")] += 1
            continue
        if t not in rel.get(s, ()):
            stats[("recovered", "not live")] += 1
            continue
        if c in SHAMELA:
            stats[("recovered", "target in Musnad/Kubra (numbering unchanged)")] += 1
            continue
        # the stored spans are cut at 300 characters, often before the closing
        # "بهذا الإسناد" the extractor anchors on -> supply it when missing
        cits = _extract_note_citations("-", x["span_text"]) or _extract_note_citations("-", x["span_text"] + " بهذا الإسناد")
        printed = [cit["numbers"][0].translate(AR_DIGITS) for cit in cits if cit["collection"] == c]
        if not printed:
            stats[("recovered", "cited number not readable from the footnote")] += 1
            continue
        if c == "Jami At-Tirmidhi" and x["edition"] in RISALA_TIRMIDHI_CITERS:
            expected = [risala.get(p) for p in printed]
            ok = t in expected
            exp = next((e for e in expected if e), None)
        else:
            ok = any(p in nums[t] or p in {base(n) for n in nums[t]} for p in printed)
            exp = next((by_number(t, p) for p in printed if by_number(t, p)), None)
        if ok:
            stats[("recovered", "target", c, "ok")] += 1
            continue
        for h in (s, t, exp):
            if h:
                ensure(h)
        fit_t, fit_e = same_report(s, t), (same_report(s, exp) if exp else 0.0)
        action = ("MOVE" if exp and fit_e >= MOVE_MIN and fit_e >= fit_t + MOVE_MARGIN
                  else "keep" if exp and fit_t >= fit_e and fit_t >= NEIGHBOUR_SIM else "READ")
        stats[("recovered", "target", c, f"DISAGREES -> {action}")] += 1
        target_rows.append((action, x["edition"], coll_of[s], label[s], c, "/".join(printed), label[t],
                            label.get(exp, ""), round(fit_t, 3), round(fit_e, 3), s, t, exp or "", x["span_text"][:200]))

    # ---------------------------------------------------------------- reviewed (data/h8_link_changes_reviewed.json)
    reviewed = set()
    changes = json.load(open(CHANGES, encoding="utf-8"))
    for key in ("remove", "add", "kept_after_reading"):
        for item in changes.get(key, []):
            ids = []
            for ref in (item["a"], item["b"]):
                if ref is None:
                    continue
                row = db.execute("select h.id from hadiths h join hadith_collections c on c.id = h.collection_id "
                                 "where c.slug = %s and h.hadith_number = %s and h.number_occurrence = %s",
                                 (ref["collection"], ref["number"], ref["occurrence"])).fetchone()
                ids.append(row[0])
            reviewed.update(ids if len(ids) == 1 else [frozenset(ids)])
    unreviewed = Counter()
    for rows, s_col, t_cols in ((target_rows, 10, (11, 12)), (source_rows, 10, (11, 12))):
        for i, row in enumerate(rows):
            ids = {row[s_col]} | {row[c] for c in t_cols if row[c]}
            done = any(frozenset((row[s_col], t)) in reviewed for t in ids - {row[s_col]})
            rows[i] = (("reviewed: " if done else "") + row[0],) + row[1:]
            if not done and row[0] != "keep":
                unreviewed[row[0]] += 1
    stats[("NOT YET REVIEWED (MOVE/READ)",)] = sum(unreviewed.values())

    # ---------------------------------------------------------------- report
    lines = [f"citation records: {len(records)}", f"Risala Tirmidhi map: {dict(risala_stats)}", ""]
    for k, v in sorted(stats.items(), key=lambda kv: str(kv[0])):
        lines.append(f"{v:7d}  {k}")
    (review_dir / "summary.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
    with open(review_dir / "1_target_disagreements.tsv", "w", encoding="utf-8") as f:
        f.write("action\tfile\tsource_collection\tsource_number\tcited_collection\tcited_number\tlinked_number\t"
                "expected_number\tfit_linked\tfit_expected\tsource_id\tlinked_id\texpected_id\tfootnote\n")
        for row in sorted(target_rows, key=lambda x: (x[0] != "MOVE", x[0] != "READ", x[4], str(x[3]))):
            f.write("\t".join(map(str, row)) + "\n")
    with open(review_dir / "2_source_disagreements.tsv", "w", encoding="utf-8") as f:
        f.write("action\tfile\tedition\tedition_number\tlinked_from_number\tedition_hadith_number\t"
                "target_collection\ttarget_number\tfit_row\tfit_edition_hadith\tsource_id\texpected_id\ttarget_id\tfootnote\n")
        for row in sorted(source_rows, key=lambda x: (x[0] != "MOVE", x[0] != "READ", str(x[2]), str(x[4]))):
            f.write("\t".join(map(str, row)) + "\n")
    with open(review_dir / "3_recover_candidates.tsv", "w", encoding="utf-8") as f:
        f.write("action\tfile\tsource_collection\tsource_number\tcited_collection\tcited_number\tnew_number\t"
                "similarity\tsource_id\tnew_id\tfootnote\n")
        for row in sorted(recover_rows, key=lambda x: -x[7]):
            f.write("\t".join(map(str, row)) + "\n")
    print("review files in", review_dir)


if __name__ == "__main__":
    main()
