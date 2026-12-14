"""Rebuild eval/cases.tsv, the fixed set src/evaluate.py scores a profile against.

    python src/make_cases.py            # 100 cases per arm, seeded, reproducible

Three arms, each answering a different question about a profile change:

  in-zotero-but-dropped   papers the reader saved in Zotero but trawl graded low — recall
  previously-selected     papers trawl picked — precision
  rejected-and-not-saved  drawn from the ~413k the screener rejected and the reader did
                          not save — the only arm that catches a loosened rule
                          inflating the daily list; the other two cannot see it

Regenerate after refreshing data/zotero_dois.sha1 (src/zotero.py --refresh) or
after enough new months land to make the sample stale. Regenerating changes what
a score means, so do it in its own commit, never alongside a profile change.
"""
from __future__ import annotations

import argparse
import glob
import json
import random
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from config import ROOT  # noqa: E402

from zotero import archive_sets, doi_of_url, h  # noqa: E402

CASES = ROOT / "eval" / "cases.tsv"
HEADER = "set\turl\tdate\told\ttitle"


def clean(s: str) -> str:
    return (s or "").replace("\t", " ").replace("\n", " ").strip()


def title_key(t: str) -> str:
    return re.sub(r"\W+", "", (t or "").lower())[:60]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--per-arm", type=int, default=100)
    ap.add_argument("--seed", type=int, default=7)
    args = ap.parse_args()
    rng = random.Random(args.seed)

    marks = {l.strip() for l in (ROOT / "data/zotero_dois.sha1").read_text().splitlines() if l.strip()}
    selected, _ = archive_sets()

    saved_but_dropped, rejected = [], []
    seen_titles: set[str] = set()
    for f in sorted(glob.glob(str(ROOT / "data/archive/screened/*.tsv"))):
        for line in Path(f).read_text().splitlines()[1:]:
            p = line.split("\t")
            if len(p) < 6:
                continue
            doi = doi_of_url(p[5])
            if not doi:
                continue
            key = h(doi)
            if key in selected:
                continue
            row = (p[5], p[3], p[0] or "low", p[4])
            if key in marks:
                k = title_key(p[4])
                if k not in seen_titles:          # a work stored as preprint and journal
                    seen_titles.add(k)
                    saved_but_dropped.append(row)
            else:
                rejected.append(row)

    picks = [it for f in sorted(glob.glob(str(ROOT / "data/archive/months/*.json")))
             for it in json.loads(Path(f).read_text())["items"]]

    arms = [
        ("in-zotero-but-dropped", saved_but_dropped),
        ("previously-selected", [(it.get("url", ""), (it.get("date") or "")[:10],
                                  it.get("grade", ""), it["title"]) for it in picks]),
        ("rejected-and-not-saved", rejected),
    ]
    CASES.parent.mkdir(exist_ok=True)
    with CASES.open("w") as fh:
        fh.write(HEADER + "\n")
        for name, rows in arms:
            take = rows if len(rows) <= args.per_arm else rng.sample(rows, args.per_arm)
            for url, date, old, title in take:
                fh.write("\t".join([name, clean(url), clean(date), clean(old), clean(title)]) + "\n")
            print(f"{name:24} {len(take):4} of {len(rows):,} available")
    print(f"wrote {CASES.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
