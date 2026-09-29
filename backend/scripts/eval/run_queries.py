"""Run the retrieval test set and save every result (Phase 3 exit criteria).

Checks each query's expected citations and records timing; writes the full
results as JSON for reading/reporting. No LLM, read-only.

Usage (from backend/, PYTHONPATH=.):
  python -m scripts.eval.run_queries [tests/retrieval/query_set.json] [out.json] [reader-language]

reader-language (e.g. ur) replaces each query's own language as the language
results are translated into; the query text itself is unchanged.
"""
import json
import sys
import time
from dataclasses import asdict

from app.core.db import HadithSessionLocal, SessionLocal
from scripts.search_cli import build_service


def found_rank(res, cite: str) -> int | None:
    """1-based position of the expected citation (Quran: ayah rank; hadith:
    report-group rank, direct hit or related version)."""
    if cite.startswith("Q:"):
        _, s, a = cite.split(":")
        for n, x in enumerate(res.quran, 1):
            if x.surah == int(s) and x.ayah == int(a):
                return n
        return None
    coll, num = cite.rsplit(":", 1)
    for n, g in enumerate(res.hadith, 1):
        if any(v.collection == coll and v.hadith_number == num for v in g.versions):
            return n
    return None


def main() -> None:
    qpath = sys.argv[1] if len(sys.argv) > 1 else "tests/retrieval/query_set.json"
    out = sys.argv[2] if len(sys.argv) > 2 else "retrieval_results.json"
    reader_language = sys.argv[3] if len(sys.argv) > 3 else None
    queries = json.load(open(qpath, encoding="utf-8"))["queries"]
    primary, hadith = SessionLocal(), HadithSessionLocal()
    service = build_service(primary, hadith)
    service.retrieve("warm up", "en")
    rows, hits, total = [], 0, 0
    try:
        for q in queries:
            t0 = time.time()
            res = service.retrieve(q["q"], reader_language or q.get("lang", "en"), q.get("grade_filter"))
            ms = round((time.time() - t0) * 1000)
            checks = {c: found_rank(res, c) for c in q.get("expect", [])}
            total += len(checks)
            hits += sum(1 for r in checks.values() if r)
            status = "" if not checks else ("OK " if all(checks.values()) else "MISS")
            print(f"{status:4} {q['id']:22} {ms:5} ms  quran {len(res.quran):2}  hadith {len(res.hadith):2} reports "
                  f"{sum(len(g.versions) for g in res.hadith):3} versions  {checks or ''}", flush=True)
            rows.append({**q, "ms": ms, "checks": checks, "result": asdict(res)})
    finally:
        primary.close()
        hadith.close()
    json.dump({"queries": rows, "expected_found": hits, "expected_total": total}, open(out, "w"), ensure_ascii=False)
    print(f"\nexpected citations found: {hits}/{total}; wrote {out}")


if __name__ == "__main__":
    main()
