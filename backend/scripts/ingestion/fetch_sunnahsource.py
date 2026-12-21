"""Download everything Sunnah Source (sunnahsource.org, Hafiz Developers) serves, unchanged.

Sunnah Source is NOT sunnah.com: it re-hosts sunnah.com's hadith, Tanzil's Quran
translations and quran.com's tafsirs / word-by-word, plus its own sections (duas,
kalimas, sahaba, azwaj, seerat). The user decided on 2026-12-17 to take all of it,
in every language, labelled by source (docs/SUNNAH_MIGRATION.md, plan S1).

Every response is saved as-is (one JSON file per request) under OUT_DIR; nothing is
parsed beyond what is needed to know what to ask for next. Re-running skips files
already saved, so the download resumes where it stopped. Requests that fail after
retries are appended to OUT_DIR/failures.jsonl; "not available" answers (HTTP 400)
are recorded in OUT_DIR/unavailable.jsonl and are not asked again. Quota: 2,000
requests per key per day (HTTP 429 "Rate limit exceeded", resets about midnight UTC);
a 429 stops the run at once, and --max-requests (default 1,950) keeps a run under it.

Standard library only. Key and base URL come from the environment or backend/.env
(SUNNAHSOURCE_API_KEY, SUNNAHSOURCE_BASE_URL). The key is never written to disk or logs.

Usage (from backend/):
    .venv/bin/python -m scripts.ingestion.fetch_sunnahsource OUT_DIR \
        [--sections hadith,quran,tafseer,wbw,topics,duas,kalimas,sahaba,azwaj,seerat,
                    anbiya,allah-names,baby-names] \
        [--rate 2] [--max-requests N]
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ALL_SECTIONS = ["hadith", "quran", "tafseer", "wbw", "topics",
                "duas", "kalimas", "sahaba", "azwaj", "seerat",
                "anbiya", "allah-names", "baby-names"]
SURAHS = range(1, 115)
PAGE = 50                          # the API caps every page at 50 items
TWO_LANG = ["en", "ur"]            # hadith, wbw, topics: English and Urdu only
# Languages are not listed by these endpoints; candidates are probed and a 400
# "not available" answer simply means that language does not exist there.
PROBE_LANGS = ["en", "ur", "ar", "bn", "hi", "id", "ms", "tr", "fr", "de", "es", "ru",
               "fa", "zh", "ps", "sw", "ha", "so", "pt", "it", "nl", "sv", "no", "pl",
               "uz", "az", "bs", "sq", "ta", "ml", "ja", "ko", "th", "ku", "sd", "ber",
               "dv", "fi", "cs", "gu", "pa", "te", "mr", "tl", "am", "kk", "ky", "tg"]
UA = "tahqiq-research/1.0"


def load_settings() -> tuple[str, str]:
    key = os.environ.get("SUNNAHSOURCE_API_KEY")
    base = os.environ.get("SUNNAHSOURCE_BASE_URL")
    env = Path(__file__).resolve().parents[2] / ".env"
    if (not key or not base) and env.exists():
        for line in env.read_text().splitlines():
            name, _, value = line.partition("=")
            if name.strip() == "SUNNAHSOURCE_API_KEY" and not key:
                key = value.strip()
            elif name.strip() == "SUNNAHSOURCE_BASE_URL" and not base:
                base = value.strip()
    if not key or not base:
        sys.exit("SUNNAHSOURCE_API_KEY / SUNNAHSOURCE_BASE_URL not set")
    return key, base.rstrip("/")


class Unavailable(Exception):
    """HTTP 400 'not available' — a real answer, not a failure."""


class RateLimited(Exception):
    """HTTP 429 — the daily quota (2,000 requests per key per day) is used up."""


class Client:
    def __init__(self, out: Path, key: str, base: str, rate: float, max_requests: int | None):
        self.out, self.key, self.base = out, key, base
        self.interval = 1.0 / rate
        self.max_requests = max_requests
        self.requests = 0
        self.minute_waits = 0
        self.last = 0.0
        self.saved = self.skipped = self.failed = self.unavailable = 0
        # "not available" answers are remembered so re-runs don't spend quota on them
        self.known_unavailable = set()
        log = out / "unavailable.jsonl"
        if log.exists():
            for line in log.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    self.known_unavailable.add(json.loads(line)["file"])

    def _log(self, name: str, record: dict) -> None:
        with open(self.out / name, "a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")

    def _get(self, endpoint: str, params: dict) -> bytes:
        query = urllib.parse.urlencode({**params, "api_key": self.key})
        url = f"{self.base}/{endpoint}?{query}"
        delays = [3, 10, 30]
        attempt = 0
        while True:
            if self.max_requests is not None and self.requests >= self.max_requests:
                raise SystemExit(f"stopped at --max-requests {self.max_requests}")
            wait = self.last + self.interval - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            self.last = time.monotonic()
            self.requests += 1
            try:
                req = urllib.request.Request(url, headers={"User-Agent": UA})
                with urllib.request.urlopen(req, timeout=120) as r:
                    body = r.read()
                json.loads(body)          # must be JSON; otherwise retry
                return body
            except urllib.error.HTTPError as e:
                body = e.read()
                if e.code in (400, 404):
                    raise Unavailable(body.decode("utf-8", "replace")[:300])
                if e.code == 429:
                    msg = body.decode("utf-8", "replace")[:200]
                    retry = e.headers.get("Retry-After") or ""
                    # Their per-minute limit (60/min) answers 429 too, with a short
                    # Retry-After: wait it out and carry on. Only the daily quota stops the run.
                    if "per minute" in msg and retry.isdigit() and int(retry) <= 120 \
                            and self.minute_waits < 20:
                        self.minute_waits += 1
                        print(f"per-minute limit: waiting {int(retry) + 2} s", flush=True)
                        time.sleep(int(retry) + 2)
                        continue
                    raise RateLimited(f"{msg} (retry-after {retry} s)")
                err = f"HTTP {e.code}"
            except Exception as e:            # network error, timeout, bad JSON
                err = type(e).__name__ + ": " + str(e)[:200]
            if attempt >= len(delays):
                raise RuntimeError(err)
            time.sleep(delays[attempt])
            attempt += 1

    def fetch(self, rel: str, endpoint: str, params: dict) -> dict | None:
        """Save endpoint?params to OUT/rel (skip if present); return parsed JSON or None."""
        path = self.out / rel
        if path.exists():
            self.skipped += 1
            return json.loads(path.read_bytes())
        if rel in self.known_unavailable:
            return None
        public = {k: v for k, v in params.items()}
        try:
            body = self._get(endpoint, params)
        except Unavailable as e:
            self.unavailable += 1
            self._log("unavailable.jsonl", {"file": rel, "endpoint": endpoint, "params": public, "answer": str(e)})
            return None
        except RuntimeError as e:
            self.failed += 1
            self._log("failures.jsonl", {"file": rel, "endpoint": endpoint, "params": public, "error": str(e)})
            print(f"  FAILED {rel}: {e}", flush=True)
            return None
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".part")
        tmp.write_bytes(body)
        tmp.replace(path)
        self.saved += 1
        return json.loads(body)

    def paged(self, folder: str, endpoint: str, params: dict) -> None:
        first = self.fetch(f"{folder}/p0001.json", endpoint, {**params, "page": 1, "limit": PAGE})
        if not first:
            return
        total = int(first.get("data", {}).get("total") or 0)
        for page in range(2, math.ceil(total / PAGE) + 1):
            self.fetch(f"{folder}/p{page:04d}.json", endpoint, {**params, "page": page, "limit": PAGE})


def probe_langs(c: Client, section: str, endpoint: str, candidates=PROBE_LANGS) -> list[str]:
    langs = []
    for lang in candidates:
        if c.fetch(f"{section}/{lang}/index.json", endpoint, {"lang": lang}) is not None:
            langs.append(lang)
    return langs


def do_hadith(c: Client) -> None:
    books = c.fetch("hadith/books.json", "hadith.php", {})["data"]["books"]
    for lang in TWO_LANG:
        for b in books:
            if lang == "ur" and not b.get("urdu_count"):
                continue
            print(f"hadith {lang} {b['book']}", flush=True)
            c.paged(f"hadith/{lang}/{b['book']}", "hadith.php", {"lang": lang, "book": b["book"]})


def do_quran(c: Client) -> None:
    langs = c.fetch("quran/list.json", "quran.php", {"list": 1})["data"]["available_languages"]
    for lang in langs:
        info = c.fetch(f"quran/{lang}/index.json", "quran.php", {"lang": lang})
        if not info:
            continue
        for t in info["data"]["language"]["translators"]:
            print(f"quran {lang} {t['translator']}", flush=True)
            for s in SURAHS:
                c.fetch(f"quran/{lang}/{t['translator']}/s{s:03d}.json", "quran.php",
                        {"lang": lang, "surah": s, "translator": t["translator"]})


def do_tafseer(c: Client) -> None:
    tafsirs = c.fetch("tafseer/list.json", "tafseer.php", {"list": 1})["data"]["tafsirs"]
    for t in tafsirs:
        print(f"tafseer {t['lang']} {t['slug']}", flush=True)
        for s in SURAHS:
            c.fetch(f"tafseer/{t['slug']}/s{s:03d}.json", "tafseer.php",
                    {"lang": t["lang"], "source": t["slug"], "surah": s})


def do_wbw(c: Client) -> None:
    for lang in TWO_LANG:
        print(f"wbw {lang}", flush=True)
        for s in SURAHS:
            c.fetch(f"wbw/{lang}/s{s:03d}.json", "wbw.php", {"lang": lang, "surah": s})


def do_topics(c: Client) -> None:
    for lang in TWO_LANG:
        print(f"topics {lang}", flush=True)
        c.paged(f"topics/{lang}", "topics.php", {"lang": lang})


def do_flat(c: Client, section: str) -> None:          # duas, kalimas: one file per language
    langs = probe_langs(c, section, f"{section}.php")
    print(f"{section}: {' '.join(langs)}", flush=True)


def do_entries(c: Client, section: str, list_key: str, detail_param: str, key: str) -> None:
    """sahaba / azwaj / seerat: a list per language, then one file per entry."""
    for lang in probe_langs(c, section, f"{section}.php"):
        index = json.loads((c.out / f"{section}/{lang}/index.json").read_bytes())
        entries = index["data"][list_key]
        print(f"{section} {lang}: {len(entries)}", flush=True)
        for e in entries:
            ident = e[key]
            c.fetch(f"{section}/{lang}/{ident}.json", f"{section}.php", {"lang": lang, detail_param: ident})


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("out")
    ap.add_argument("--sections", default=",".join(ALL_SECTIONS))
    ap.add_argument("--rate", type=float, default=0.9, help="requests per second (their limit: 60 a minute)")
    ap.add_argument("--max-requests", type=int, default=1950,
                    help="stop after this many requests (their quota is 2,000 per day)")
    a = ap.parse_args()
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    key, base = load_settings()
    c = Client(out, key, base, a.rate, a.max_requests)
    runners = {
        "hadith": do_hadith, "quran": do_quran, "tafseer": do_tafseer, "wbw": do_wbw,
        "topics": do_topics,
        "duas": lambda c: do_flat(c, "duas"), "kalimas": lambda c: do_flat(c, "kalimas"),
        "sahaba": lambda c: do_entries(c, "sahaba", "companions", "slug", "slug"),
        "azwaj": lambda c: do_entries(c, "azwaj", "wives", "slug", "slug"),
        "seerat": lambda c: do_entries(c, "seerat", "chapters", "chapter", "chapter"),
        "anbiya": lambda c: do_entries(c, "anbiya", "prophets", "slug", "slug"),
        "allah-names": lambda c: do_flat(c, "allah-names"),
        "baby-names": lambda c: do_flat(c, "baby-names"),
    }
    try:
        for s in a.sections.split(","):
            runners[s.strip()](c)
    except RateLimited as e:
        print(f"STOPPED — daily quota reached: {e}", flush=True)
    except SystemExit as e:
        print(e, flush=True)
    print(f"done: saved {c.saved}, already had {c.skipped}, not available {c.unavailable}, "
          f"failed {c.failed}, requests {c.requests}", flush=True)


if __name__ == "__main__":
    main()
