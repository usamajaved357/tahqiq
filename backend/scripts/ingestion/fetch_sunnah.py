"""Download the six books from the sunnah.com API, unchanged, to local files.

sunnah.com replaces fawazahmed0 as the hadith source (docs/SUNNAH_MIGRATION.md).
This script only downloads: every page is saved exactly as the API returned
it, so the import step can be re-run and audited without asking the API again.

Layout under OUT:
  collections.json
  <collection>/collection.json
  <collection>/books.json
  <collection>/chapters/<book>_p<page>.json
  <collection>/hadiths/<book>_p<page>.json
  manifest.json          (request count, per-collection totals, finished time)

Resumable: a page already on disk (and valid JSON with a `data` list) is not
fetched again. The API allows 5 requests/s and 5,000/day; this runs at
--rate requests/s (default 3) and stops before --max-requests (default 4,500).
The listing endpoints cap `limit` at 100; collection-wide hadith listing is not
allowed for our key, so hadith are fetched book by book.

Standard library only, so it runs before the backend's own environment exists.

Usage (from backend/):
  python3 -m scripts.ingestion.fetch_sunnah OUT_DIR [--collections bukhari,muslim,...]
The key is read from $SUNNAH_API_KEY or backend/.env (never printed).
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

API = "https://api.sunnah.com/v1"
SIX_BOOKS = ["bukhari", "muslim", "nasai", "abudawud", "tirmidhi", "ibnmajah"]
PAGE_LIMIT = 100


def load_key() -> str:
    key = os.environ.get("SUNNAH_API_KEY")
    if key:
        return key
    env = Path(__file__).resolve().parents[2] / ".env"
    for line in env.read_text().splitlines():
        if line.startswith("SUNNAH_API_KEY="):
            return line.split("=", 1)[1].strip()
    sys.exit("SUNNAH_API_KEY not set (env or backend/.env)")


class FetchFailed(Exception):
    """An endpoint that keeps failing; recorded in the manifest, run continues."""


class Client:
    def __init__(self, key: str, rate: float, max_requests: int, tries: int = 6):
        self.key = key
        self.tries = tries
        self.min_gap = 1.0 / rate
        self.max_requests = max_requests
        self.requests = 0
        self._last = 0.0

    def get_bytes(self, path: str, params: dict | None = None, tries: int | None = None) -> bytes:
        url = f"{API}/{path}"
        if params:
            url += "?" + urllib.parse.urlencode(params)
        for attempt in range(tries or self.tries):
            if self.requests >= self.max_requests:
                raise SystemExit(f"stopping at {self.requests} requests (--max-requests); re-run tomorrow to resume")
            wait = self.min_gap - (time.monotonic() - self._last)
            if wait > 0:
                time.sleep(wait)
            self._last = time.monotonic()
            self.requests += 1
            req = urllib.request.Request(url, headers={"X-API-Key": self.key, "User-Agent": "tahqiq-fetch/1"})
            try:
                with urllib.request.urlopen(req, timeout=180) as resp:
                    body = resp.read()
                d = json.loads(body)  # a cut-off body fails here and is retried
                # the API sometimes reports an error inside a 200 response:
                # {"error": {"code": 500, "details": "...overloaded..."}}
                if isinstance(d, dict) and "error" in d:
                    code = (d["error"] or {}).get("code")
                    if code in (429, 500, 502, 503, 504):
                        print(f"  retry {attempt + 1} {path} {params or ''}: API error {code} in body", flush=True)
                        time.sleep(2 ** attempt * 5)
                        continue
                    raise FetchFailed(f"API error {code} for {path} {params or ''}: {d['error']}")
                return body
            except urllib.error.HTTPError as e:
                if e.code in (429, 500, 502, 503, 504):
                    time.sleep(2 ** attempt * 2)
                    continue
                raise FetchFailed(f"HTTP {e.code} for {path} {params or ''}")
            except (urllib.error.URLError, TimeoutError, ValueError, ConnectionError) as e:
                print(f"  retry {attempt + 1} {path} {params or ''}: {e!r}", flush=True)
                time.sleep(2 ** attempt * 2)
        raise FetchFailed(f"gave up after retries: {path} {params or ''}")


def valid_page(p: Path) -> dict | None:
    try:
        d = json.loads(p.read_bytes())
    except (OSError, ValueError):
        return None
    return d if isinstance(d, dict) and isinstance(d.get("data"), (list, dict)) else None


def save(p: Path, body: bytes) -> dict:
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".part")
    tmp.write_bytes(body)
    tmp.replace(p)
    return json.loads(body)


def fetch_paged(client: Client, path: str, out_stem: Path) -> list:
    """All pages of a listing endpoint; returns the concatenated `data`."""
    items, page = [], 1
    while True:
        p = out_stem.parent / f"{out_stem.name}_p{page}.json"
        d = valid_page(p) or save(p, client.get_bytes(path, {"limit": PAGE_LIMIT, "page": page}))
        items.extend(d["data"])
        if not d.get("next"):
            return items
        page += 1


def fetch_one_by_one(client: Client, path: str, out_stem: Path, tries: int = 2) -> tuple[list, list]:
    """Fallback for a listing that fails: the same listing with limit=1, one
    page per item, saved unchanged as <stem>_one_p<page>.json. A broken record
    then fails only its own page (bukhari book 89: page 1 = chapter 0.10 /
    hadith 6940). Returns (items, failed page numbers)."""
    items, bad, page, total, misses = [], [], 1, None, 0
    while total is None or page <= total:
        p = out_stem.parent / f"{out_stem.name}_one_p{page}.json"
        d = valid_page(p)
        if d is None:
            try:
                d = save(p, client.get_bytes(path, {"limit": 1, "page": page}, tries=tries))
            except FetchFailed as e:
                bad.append({"page": page, "error": str(e)})
                misses += 1
                if total is None and misses >= 10:
                    break
                page += 1
                continue
        total = d.get("total") if d.get("total") is not None else total
        items.extend(d["data"])
        if total is None and not d.get("next"):
            break
        page += 1
    return items, bad


def fetch_collection(client: Client, out: Path, name: str) -> dict:
    cdir = out / name
    p = cdir / "collection.json"
    if not p.exists():
        save(p, client.get_bytes(f"collections/{name}"))
    p = cdir / "books.json"
    books = (valid_page(p) or save(p, client.get_bytes(f"collections/{name}/books", {"limit": PAGE_LIMIT})))
    if books.get("next"):
        raise SystemExit(f"{name}: more than {PAGE_LIMIT} books; paging of books not implemented")
    n_hadith = n_chapters = 0
    failed = []
    for b in books["data"]:
        bn = b["bookNumber"]
        counts = {}
        for kind in ("chapters", "hadiths"):
            try:
                counts[kind] = len(fetch_paged(client, f"collections/{name}/books/{bn}/{kind}", cdir / kind / bn))
            except FetchFailed as e:
                counts[kind] = None
                failed.append({"book": bn, "kind": kind, "error": str(e)})
                print(f"  FAILED {name} book {bn} {kind}: {e}", flush=True)
                # one broken record breaks the whole listing (bukhari book 89:
                # only chapter 0.10 / hadith 6940) -> the same listing one item per page
                items, bad = fetch_one_by_one(client, f"collections/{name}/books/{bn}/{kind}", cdir / kind / bn)
                counts[kind] = len(items)
                failed.extend({"book": bn, "kind": f"{kind}_one", **x} for x in bad)
                print(f"  {name} book {bn}: {len(items)} {kind} one by one, failed pages: {[x['page'] for x in bad]}", flush=True)
        n_chapters += counts["chapters"] or 0
        n_hadith += counts["hadiths"] or 0
        print(f"  {name} book {bn}: {counts['hadiths']} hadith, {counts['chapters']} chapters  [requests {client.requests}]", flush=True)
    return {"books": len(books["data"]), "chapters": n_chapters, "hadith": n_hadith, "failed": failed}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("out", type=Path)
    ap.add_argument("--collections", default=",".join(SIX_BOOKS))
    ap.add_argument("--rate", type=float, default=3.0)
    ap.add_argument("--max-requests", type=int, default=4500)
    ap.add_argument("--tries", type=int, default=6, help="attempts per listing page (a known-broken listing needs only 2)")
    a = ap.parse_args()
    client = Client(load_key(), a.rate, a.max_requests, a.tries)
    a.out.mkdir(parents=True, exist_ok=True)
    p = a.out / "collections.json"
    if not valid_page(p):
        save(p, client.get_bytes("collections", {"limit": PAGE_LIMIT}))
    summary = {}
    for name in a.collections.split(","):
        print(f"{name} ...", flush=True)
        summary[name] = fetch_collection(client, a.out, name)
        print(f"{name}: {summary[name]}", flush=True)
    manifest = {
        "finished": datetime.now(timezone.utc).isoformat(),
        "requests_this_run": client.requests,
        "collections": summary,
    }
    (a.out / "manifest.json").write_text(json.dumps(manifest, indent=1))
    print(json.dumps(manifest, indent=1))


if __name__ == "__main__":
    main()
