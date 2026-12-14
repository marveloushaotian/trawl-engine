"""Resolve journal names to the entries sources.yaml needs, and add journals to a feed.

    python <engine>/src/journals.py --add "Nucleic Acids Research; mBio" [--filtered]

A name becomes {ta, issn}: the ISSNs from Crossref (or the NLM catalog when Crossref's
search misses it) and the abbreviation PubMed uses. A name that matches no journal
exactly is reported and left out, never guessed. --add appends to journals_all (every
article graded) or, with --filtered, to journals_filtered (only articles matching
topic_terms), skipping journals the feed already has. The rest of sources.yaml,
comments included, is left as it is.
"""
from __future__ import annotations

import argparse
import os
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from config import ROOT  # noqa: E402


def split_names(text: str) -> list[str]:
    """Journal names separated by semicolons or new lines (names may contain commas)."""
    return list(dict.fromkeys(n.strip() for n in re.split(r"[;\n]", text or "") if n.strip()))


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", re.sub(r"^the\s+", "", (s or "").lower()).replace("&", "and"))


EUTILS = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils"


def _nlm(term: str) -> list[dict]:
    """NLM catalog records for a search term, journals only."""
    from fetch import _get

    try:
        ids = _get(f"{EUTILS}/esearch.fcgi", {"db": "nlmcatalog", "term": term, "retmode": "json",
                                              "retmax": 40}).json()["esearchresult"]["idlist"]
        time.sleep(0.4)
        if not ids:
            return []
        res = _get(f"{EUTILS}/esummary.fcgi", {"db": "nlmcatalog", "id": ",".join(ids),
                                               "retmode": "json"}).json()["result"]
        time.sleep(0.4)
        return [res[i] for i in res.get("uids", []) if res[i].get("medlineta")]
    except Exception:
        return []


def _issns(doc: dict) -> list[str]:
    return sorted({x["issn"] for x in doc.get("issnlist", []) if x.get("issn")})


def _current(doc: dict) -> bool:
    return doc.get("endyear", "9999") in ("", "9999")


def resolve_journal(name: str) -> dict | None:
    """{ta, issn: [...]} for a journal name, or None when nothing matches it exactly.

    Crossref first, on an exact title, merging the entries it splits one journal into;
    the NLM catalog then gives the abbreviation PubMed uses. Crossref's search misses
    one-word titles (Nature, Science, Cell), so those fall back to the NLM catalog,
    preferring an exact main title over an alternate one and a journal still published.
    """
    from fetch import _get

    want = _norm(name)
    try:
        items = _get("https://api.crossref.org/journals", {"query": name, "rows": 20}).json()["message"]["items"]
    except Exception:
        items = []

    def rank(d: dict) -> tuple:
        main = {_norm(re.sub(r"\.$", "", t.get("title", ""))) for t in d.get("titlemainlist", [])}
        main |= {_norm(d.get("medlineta", "")), _norm(d.get("isoabbreviation", ""))}
        alt = {_norm(re.sub(r"\.$", "", t.get("titlealternate", ""))) for t in d.get("titleotherlist", [])}
        return (want not in main, want not in main | alt, not _current(d),
                d.get("currentindexingstatus") != "Y")

    issns = sorted({i for it in items if _norm(it.get("title", "")) == want for i in it.get("ISSN") or []})
    if issns:
        docs = [d for i in issns for d in _nlm(f"{i}[issn]")]
        ta = min(docs, key=rank)["medlineta"] if docs else ""
        return {"ta": ta or name, "issn": issns}

    for term in (f'"{name}"[ta]', f'"{name}"[Title] AND ncbijournals[filter]'):
        docs = [d for d in _nlm(term) if _issns(d)]
        docs = [d for d in docs if not rank(d)[1]]          # matches a main or alternate title
        if docs:
            d = min(docs, key=rank)
            return {"ta": d["medlineta"], "issn": _issns(d)}
    return None


def entry(j: dict) -> str:
    return f'  - {{ta: "{j["ta"]}", issn: [{", ".join(j["issn"])}]}}'


def add(names: list[str], key: str) -> tuple[list[dict], list[str], list[str]]:
    """Append resolved journals under `key` in sources.yaml; (added, already there, not found)."""
    import yaml

    path = ROOT / "config" / "sources.yaml"
    text = path.read_text()
    cfg = yaml.safe_load(text) or {}
    have = {i for k in ("journals_all", "journals_filtered") for j in cfg.get(k) or [] for i in j.get("issn", [])}
    added, present, missing = [], [], []
    for name in names:
        j = resolve_journal(name)
        if j is None:
            missing.append(name)
        elif set(j["issn"]) & have:
            present.append(name)
        else:
            have |= set(j["issn"])
            added.append(j)
        time.sleep(0.3)
    if not added:
        return added, present, missing

    lines = text.splitlines()
    at = next((i for i, l in enumerate(lines) if re.match(rf"{key}:", l)), None)
    new = [entry(j) for j in added]
    if at is None:                                   # no such list yet: start one at the end
        lines += ["", f"{key}:"] + new
    else:
        if lines[at].split(":", 1)[1].strip() in ("[]", ""):
            lines[at] = f"{key}:"
        end = at + 1
        while end < len(lines) and (lines[end].startswith((" ", "\t")) or not lines[end].strip()):
            if lines[end].strip() == "[]":
                lines[end] = ""
            end += 1
        while end > at + 1 and not lines[end - 1].strip():   # insert after the last entry, not after blank lines
            end -= 1
        lines[end:end] = new
    out = "\n".join(lines) + "\n"
    yaml.safe_load(out)                              # refuse to write a file that no longer parses
    path.write_text(out)
    return added, present, missing


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--add", required=True, help="journal names, separated by semicolons")
    ap.add_argument("--filtered", action="store_true",
                    help="add to journals_filtered (topic-matched articles only) instead of journals_all")
    args = ap.parse_args()
    key = "journals_filtered" if args.filtered else "journals_all"
    added, present, missing = add(split_names(args.add), key)
    lines = [f"## Journals added to {key}: {len(added)}", ""]
    lines += [f"- {j['ta']} ({', '.join(j['issn'])})" for j in added]
    if present:
        lines.append(f"- already in the feed: {'; '.join(present)}")
    if missing:
        lines.append(f"- **not found, check the spelling or use the full title**: {'; '.join(missing)}")
    report = "\n".join(lines) + "\n"
    print(report)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as f:
            f.write(report)


if __name__ == "__main__":
    main()
