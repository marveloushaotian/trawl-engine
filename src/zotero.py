"""Read the reader's Zotero library: refresh the "in Zotero" marks, or measure what trawl missed.

Optional. Runs on the computer that holds the library; the GitHub runner has no Zotero.
Run it from the feed's directory (or set TRAWL_HOME):

    python <engine>/src/zotero.py --refresh     # rewrite data/zotero_dois.sha1
    python <engine>/src/zotero.py --overlap     # compare the library against the archive

The marks are sha1[:16] of the lowercased DOI, so the public repository never
carries the library itself. One Zotero item can yield several DOIs (the DOI
field, plus any in `extra` or `url`, plus the `v1`-stripped form of each), so
both commands work per *item*, not per DOI: counting DOIs double-counts a
preprint stored alongside its journal version.
"""
from __future__ import annotations

import argparse
import collections
import glob
import hashlib
import json
import re
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from config import ROOT  # noqa: E402

HASHES = ROOT / "data" / "zotero_dois.sha1"
DEFAULT_LIBRARY = Path.home() / "Zotero" / "zotero.sqlite"
DOI_RE = re.compile(r"10\.\d{4,9}/[^\s\"'<>,;]+")

ITEM_QUERY = """
SELECT i.itemID,
  MAX(CASE WHEN f.fieldName='DOI'   THEN v.value END),
  MAX(CASE WHEN f.fieldName='date'  THEN v.value END),
  MAX(CASE WHEN f.fieldName='extra' THEN v.value END),
  MAX(CASE WHEN f.fieldName='url'   THEN v.value END),
  MAX(CASE WHEN f.fieldName='publicationTitle' THEN v.value END),
  MAX(CASE WHEN f.fieldName='title' THEN v.value END)
FROM items i
JOIN itemData id ON id.itemID = i.itemID
JOIN itemDataValues v ON v.valueID = id.valueID
JOIN fields f ON f.fieldID = id.fieldID
WHERE i.itemID NOT IN (SELECT itemID FROM deletedItems)
GROUP BY i.itemID
"""


def h(doi: str) -> str:
    return hashlib.sha1(doi.lower().encode()).hexdigest()[:16]


def title_key(title: str) -> str:
    """The key trawl dedupes on, so a journal version skipped because its preprint
    was already graded under the same title is matched to that grade. Same rule as
    run.norm_title, copied so this script runs without the runner's dependencies."""
    return "t:" + re.sub(r"[^a-z0-9]", "", re.sub(r"<[^>]+>", "", title or "").lower())[:120]


def doi_of_url(url: str) -> str | None:
    """The DOI a trawl record points at. bioRxiv moved to the 10.64898 prefix in 2026
    and its URLs carry no version suffix, so strip `v<N>` only when it is there."""
    url = (url or "").strip()
    m = re.search(r"r?xiv\.org/content/(10\.\S+)", url)
    if m:
        return re.sub(r"v\d+$", "", m.group(1))
    m = re.search(r"doi\.org/(10\.\S+)", url)
    return m.group(1).rstrip(".") if m else None


def read_library(path: Path) -> list[dict]:
    """One record per Zotero item that carries at least one DOI."""
    if not path.exists():
        sys.exit(f"no Zotero library at {path} — pass --library")
    con = sqlite3.connect(f"file:{path}?immutable=1", uri=True)   # Zotero may be open
    items, by_title = [], {}
    for _, doi, date, extra, url, journal, title in con.execute(ITEM_QUERY):
        raw = {doi.strip()} if doi else set()
        for src in (extra or "", url or ""):
            raw |= set(DOI_RE.findall(src))
        dois = set()
        for d in raw:
            d = d.rstrip(".").lower()
            dois |= {d, re.sub(r"v\d+$", "", d)}
        if not dois:
            continue
        key = re.sub(r"\W+", "", (title or "").lower())[:60]
        if key in by_title:                      # same work stored twice
            by_title[key]["dois"] |= dois
            by_title[key]["titles"].add(title_key(title))
            continue
        rec = {"year": (date or "")[:4], "title": title or "",
               "journal": journal or "", "dois": dois, "titles": {title_key(title)}}
        by_title[key] = rec
        items.append(rec)
    return items


def archive_sets() -> tuple[set[str], set[str]]:
    """(selected, screened) as DOI hashes and title keys, from the per-month store and the audit."""
    selected = set()
    for f in sorted(glob.glob(str(ROOT / "data/archive/months/*.json"))):
        for it in json.loads(Path(f).read_text())["items"]:
            for d in (it.get("doi"), it.get("published_doi")):
                if d:
                    selected.add(h(d))
            d = doi_of_url(it.get("url", ""))
            if d:
                selected.add(h(d))
            selected.add(title_key(it.get("title", "")))
    screened = set()
    for f in sorted(glob.glob(str(ROOT / "data/archive/screened/*.tsv"))):
        for line in Path(f).read_text().splitlines()[1:]:
            parts = line.split("\t")
            if len(parts) >= 6:
                d = doi_of_url(parts[5])
                if d:
                    screened.add(h(d))
                screened.add(title_key(parts[4]))
    return selected, screened


def refresh(items: list[dict]) -> None:
    marks = sorted({h(d) for rec in items for d in rec["dois"]})
    HASHES.write_text("\n".join(marks) + "\n")
    print(f"{len(items)} items -> {len(marks)} marks in {HASHES.relative_to(ROOT)}")


def overlap(items: list[dict], since: int) -> None:
    selected, screened = archive_sets()
    buckets: dict[str, list[dict]] = collections.defaultdict(list)
    for rec in items:
        if not (rec["year"].isdigit() and int(rec["year"]) >= since):
            continue
        hs = {h(d) for d in rec["dois"]} | rec["titles"]
        where = "selected" if hs & selected else ("graded low" if hs & screened else "never fetched")
        buckets[where].append(rec)

    total = sum(len(v) for v in buckets.values())
    print(f"{total} works published {since} or later\n")
    for name in ("selected", "graded low", "never fetched"):
        n = len(buckets[name])
        print(f"  {name:14} {n:4}  {n / max(total, 1):5.0%}")
    print(f"\nrecall: {len(buckets['selected']) / max(total, 1):.0%}")

    for name in ("graded low", "never fetched"):
        print(f"\n--- {name} ---")
        for rec in sorted(buckets[name], key=lambda r: r["year"]):
            print(f"  {rec['year']} {(rec['journal'] or 'preprint')[:24]:24} {rec['title'][:80]}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--library", type=Path, default=DEFAULT_LIBRARY)
    ap.add_argument("--refresh", action="store_true", help="rewrite data/zotero_dois.sha1")
    ap.add_argument("--overlap", action="store_true", help="compare the library against the archive")
    ap.add_argument("--since", type=int, default=2020, help="first publication year trawl covers")
    args = ap.parse_args()
    if not (args.refresh or args.overlap):
        ap.error("give --refresh, --overlap, or both")

    items = read_library(args.library)
    if args.refresh:
        refresh(items)
    if args.overlap:
        overlap(items, args.since)


if __name__ == "__main__":
    main()
