"""Re-screen a fixed set of papers with the current profile and report what changed.

Non-destructive: touches nothing under data/ or archive/. Use it after editing
config/profile.md to see whether a rule change moves the cases you meant it to move,
and whether it drags in cases you wanted left alone.

    python src/evaluate.py --cases eval/cases.tsv --out eval/report.md

eval/cases.tsv columns: set, url, date, old, title
  set "in-zotero-but-dropped" -> a paper the reader saved but trawl graded low (want: flips)
  set "previously-selected"   -> a paper trawl already picked (want: stays picked)
"""
from __future__ import annotations

import argparse
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from config import ROOT, load_cfg  # noqa: E402

from fetch import _get  # noqa: E402
from screen import screen  # noqa: E402


def doi_of(url: str) -> str | None:
    m = re.search(r"r?xiv\.org/content/(10\.\S+)", url or "")
    if m:
        return re.sub(r"v\d+$", "", m.group(1))
    m = re.search(r"doi\.org/(10\.\S+)", url or "")
    return m.group(1).rstrip(".") if m else None


def strip_tags(s: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", s or "")).strip()


def _json(url: str, params: dict | None = None) -> dict:
    try:
        r = _get(url, params, tries=2)
        return r.json() if r is not None else {}
    except Exception:
        return {}


def _text(url: str, params: dict | None = None) -> str:
    try:
        r = _get(url, params, tries=2)
        return r.text if r is not None else ""
    except Exception:
        return ""


def abstract_for(doi: str) -> tuple[str, str]:
    """(abstract, journal). bioRxiv API for preprints, then Crossref, then PubMed."""
    if doi.startswith(("10.1101/", "10.64898/")):
        col = (_json(f"https://api.biorxiv.org/details/biorxiv/{doi}").get("collection") or [])
        if col and col[-1].get("abstract"):
            return strip_tags(col[-1]["abstract"]), "bioRxiv"
    m = _json(f"https://api.crossref.org/works/{doi}").get("message") or {}
    jr = (m.get("short-container-title") or m.get("container-title") or [""])[0] if m else ""
    if m.get("abstract"):
        return strip_tags(m["abstract"]), jr
    ids = ((_json("https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi",
                  {"db": "pubmed", "term": f"{doi}[doi]", "retmode": "json"})
            .get("esearchresult") or {}).get("idlist") or [])
    if ids:
        xml = _text("https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi",
                    {"db": "pubmed", "id": ids[0], "retmode": "xml"})
        texts = re.findall(r"<AbstractText[^>]*>(.*?)</AbstractText>", xml, re.S)
        if texts:
            return strip_tags(" ".join(texts)), jr
    return "", jr


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cases", default="eval/cases.tsv")
    ap.add_argument("--out", default="eval/report.md")
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--profile", default="config/profile.md",
                    help="profile to score against; point at an older copy for a baseline arm")
    args = ap.parse_args()

    cfg = load_cfg()
    profile = Path(args.profile).read_text()
    language = cfg["feed"]["language"]
    rows = [l.split("\t") for l in Path(args.cases).read_text().splitlines()[1:] if l.strip()]

    papers, meta = [], []
    for grp, url, date, old, title in rows:
        doi = doi_of(url)
        abst, jr = abstract_for(doi) if doi else ("", "")
        papers.append({"title": title, "abstract": abst, "doi": doi or "", "url": url,
                       "source": jr or "?", "date": date})
        meta.append((grp, old, title, url, bool(abst)))
        time.sleep(0.1)
    got = sum(1 for m in meta if m[4])
    print(f"{len(papers)} cases, abstract recovered for {got}", flush=True)

    picked = screen(papers, profile, cfg["models"], workers=args.workers, language=language)
    new = {p["url"]: p.get("final", "?") for p in picked}

    lines = ["# Profile evaluation", "",
             f"{len(papers)} cases re-screened with `{args.profile}`; "
             f"abstract recovered for {got}. Nothing in `data/` or `archive/` was touched.", ""]
    for grp, want in (("in-zotero-but-dropped", "should now be selected"),
                      ("previously-selected", "should stay selected"),
                      ("rejected-and-not-saved", "should stay rejected: this arm measures how much "
                                                 "a looser rule inflates the daily list")):
        sub = [m for m in meta if m[0] == grp]
        hit = [m for m in sub if new.get(m[3]) in ("core", "high")]
        lines += [f"## {grp} — {want}", "",
                  f"**{len(hit)} of {len(sub)} selected** ({len(hit)/max(len(sub),1):.0%})", "",
                  "| new | old | abstract | paper |", "|---|---|---|---|"]
        for grp2, old, title, url, has in sorted(sub, key=lambda m: new.get(m[3], "") != "core"):
            g = new.get(url, "low")
            lines.append(f"| {g} | {old} | {'yes' if has else 'NO'} | [{title[:95]}]({url}) |")
        lines.append("")
    Path(args.out).write_text("\n".join(lines))
    print(f"wrote {args.out}")


if __name__ == "__main__":
    main()
