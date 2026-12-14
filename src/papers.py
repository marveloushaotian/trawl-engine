"""Find papers from whatever a reader pastes, one per line.

A line may hold DOIs, doi.org / bioRxiv / medRxiv / PubMed / PMC links, a publisher's
article link, a PMID or PMCID, or just the paper's title (with or without authors and
year around it). Each paper comes back with its title, journal and abstract, and says
what it was read from when that was not a plain DOI, so a report can show it.

    python <engine>/src/papers.py "https://pubmed.ncbi.nlm.nih.gov/12345678/"
"""
from __future__ import annotations

import argparse
import re
import sys
import time
from difflib import SequenceMatcher
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

EUTILS = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils"
DOI = re.compile(r"10\.\d{4,9}/[^\s\"'<>]+")


def _clean_doi(doi: str) -> str:
    doi = re.sub(r"[.,;)\]]+$", "", doi)
    doi = re.sub(r"(\.full|\.abstract|\.pdf|/full|/abstract|/pdf)(\.\w+)?$", "", doi)
    if doi.startswith(("10.1101/", "10.64898/")):
        doi = re.sub(r"v\d+$", "", doi)
    return doi


def entries(text: str) -> list[str]:
    """What the reader pasted, split into one entry per paper: each link or DOI on a line is
    its own entry; a line with none is one entry (a PMID or a title)."""
    out = []
    for line in (text or "").splitlines():
        line = line.strip().strip("-*•").strip()
        if not line:
            continue
        found = re.findall(r"https?://\S+", line)
        rest = re.sub(r"https?://\S+", " ", line)
        found += DOI.findall(rest)
        if not found and re.fullmatch(r"(?:(?:PMID|PMCID)\s*:?\s*)?(?:PMC)?\d+(?:[\s,;]+(?:PMC)?\d+)*", line, re.I):
            found = re.findall(r"(?:PMC)?\d+", line, re.I)
        out += [f.rstrip(".,;)") for f in found] if found else [line]
    return list(dict.fromkeys(out))


def _json(url: str, params: dict | None = None) -> dict:
    from fetch import _get
    try:
        return _get(url, params, tries=2).json()
    except Exception:
        return {}


def _pmid_doi(pmid: str) -> tuple[str, dict]:
    """(DOI or '', PubMed summary) for a PMID."""
    res = (_json(f"{EUTILS}/esummary.fcgi", {"db": "pubmed", "id": pmid, "retmode": "json"}).get("result") or {})
    time.sleep(0.4)
    doc = res.get(pmid) or {}
    doi = next((a["value"] for a in doc.get("articleids", []) if a.get("idtype") == "doi"), "")
    return doi, doc


def _pmc_ids(pmcid: str) -> tuple[str, str]:
    """(DOI, PMID) for a PMCID, either may be ''."""
    rec = (_json("https://www.ncbi.nlm.nih.gov/pmc/utils/idconv/v1.0/",
                 {"ids": pmcid.upper(), "format": "json", "tool": "trawl"}).get("records") or [{}])[0]
    return rec.get("doi", ""), rec.get("pmid", "")


def _page_doi(url: str) -> str:
    """The DOI a publisher's article page declares in its metadata, or ''."""
    import requests
    try:
        r = requests.get(url, headers={"User-Agent": "Mozilla/5.0 (trawl literature feed)"}, timeout=20)
        html = r.text[:400000] if r.ok else ""
    except Exception:
        return ""
    for pat in (r'name="citation_doi"\s+content="([^"]+)"', r'content="([^"]+)"\s+name="citation_doi"',
                r'name="(?:dc|DC)\.[Ii]dentifier"[^>]*content="(?:doi:)?(10\.[^"]+)"',
                r'"doi"\s*:\s*"(10\.[^"]+)"'):
        m = re.search(pat, html)
        if m:
            return _clean_doi(m.group(1).replace("doi:", "").strip())
    return ""


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


def _title_doi(text: str) -> str:
    """The DOI of the paper whose title the text is (or contains), by Crossref's search; '' if unclear."""
    from evaluate import strip_tags
    items = (_json("https://api.crossref.org/works", {"query.bibliographic": text[:300], "rows": 5,
                                                      "select": "DOI,title"}).get("message") or {}).get("items") or []
    time.sleep(0.3)
    want = _norm(text)
    for it in items:
        t = _norm(strip_tags((it.get("title") or [""])[0]))
        if len(t) >= 20 and (t == want or t in want or SequenceMatcher(None, t, want).ratio() >= 0.9):
            return it["DOI"]
    return ""


def _from_doi(doi: str) -> dict | None:
    from evaluate import abstract_for, strip_tags
    from fetch import _get

    try:
        m = _get(f"https://api.crossref.org/works/{doi}", tries=2).json()["message"]
        title = strip_tags((m.get("title") or [""])[0])
    except Exception:
        title = ""
    if not title and doi.startswith(("10.1101/", "10.64898/")):
        col = _json(f"https://api.biorxiv.org/details/biorxiv/{doi}").get("collection") or []
        title = strip_tags(col[-1].get("title", "")) if col else ""
    if not title:
        return None
    abstract, journal = abstract_for(doi)
    time.sleep(0.4)
    return {"doi": doi, "title": title, "journal": journal, "abstract": abstract[:2500],
            "url": f"https://doi.org/{doi}"}


def _from_pubmed(pmid: str, doc: dict) -> dict | None:
    """A paper PubMed has without a DOI."""
    from evaluate import _text, strip_tags
    if not doc.get("title"):
        return None
    xml = _text(f"{EUTILS}/efetch.fcgi", {"db": "pubmed", "id": pmid, "retmode": "xml"})
    abstract = strip_tags(" ".join(re.findall(r"<AbstractText[^>]*>(.*?)</AbstractText>", xml, re.S)))
    return {"doi": "", "title": strip_tags(doc["title"]).rstrip("."), "journal": doc.get("source", ""),
            "abstract": abstract[:2500], "url": f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/"}


def one(entry: str) -> dict | None:
    """The paper one entry means, with "from" set to the entry when it was not a plain DOI."""
    from evaluate import doi_of

    plain = False
    doi, pmid, pmc = "", "", ""
    if re.match(r"https?://", entry):
        doi = doi_of(entry) or ""
        m = re.search(r"pubmed\.ncbi\.nlm\.nih\.gov/(\d+)|ncbi\.nlm\.nih\.gov/pubmed/(\d+)", entry)
        pmid = next((g for g in (m.groups() if m else ()) if g), "")
        m = re.search(r"(PMC\d+)", entry, re.I)
        pmc = m.group(1) if m else ""
        if not (doi or pmid or pmc):
            m = DOI.search(entry)                       # .../doi/10.1128/mbio.01234-24 and the like
            doi = m.group(0) if m else ""
            m = re.search(r"nature\.com/articles/(s\d{5}-\d{3}-\d{4,5}-[\dxX]+)", entry)
            doi = doi or (f"10.1038/{m.group(1)}" if m else "")
            doi = doi or _page_doi(entry)
        plain = bool(re.search(r"doi\.org/", entry))
    elif DOI.fullmatch(entry):
        doi, plain = entry, True
    elif re.fullmatch(r"PMC\d+", entry, re.I):
        pmc = entry
    elif re.fullmatch(r"\d{5,9}", entry):
        pmid = entry
    else:
        doi = _title_doi(entry)

    doc = {}
    if pmc and not doi:
        doi, pmid = _pmc_ids(pmc)
    if pmid and not doi:
        doi, doc = _pmid_doi(pmid)
    p = _from_doi(_clean_doi(doi)) if doi else None
    if p is None and pmid:
        p = _from_pubmed(pmid, doc or _pmid_doi(pmid)[1])
    if p and not plain:
        p["from"] = entry
    return p


def find_papers(text: str) -> tuple[list[dict], list[str]]:
    """(papers found, entries that matched no paper) for what a reader pasted."""
    found, missing, seen = [], [], set()
    for e in entries(text):
        p = one(e)
        if p is None:
            missing.append(e)
        elif (p["doi"] or p["url"]) not in seen:
            seen.add(p["doi"] or p["url"])
            found.append(p)
    return found, missing


def described(p: dict) -> str:
    """One report line for a found paper: its title, linked, and what it was read from."""
    title = p["title"][:120].replace("|", "\\|").replace("[", "(").replace("]", ")")
    src = p.get("from", "")
    src = f" (from “{src[:80]}{'…' if len(src) > 80 else ''}”)" if src else ""
    return f"[{title}]({p['url']}){src}"


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("text", help="links, DOIs, PMIDs or titles, one per line; - reads stdin")
    a = ap.parse_args()
    f, miss = find_papers(sys.stdin.read() if a.text == "-" else a.text)
    for p in f:
        print("-", described(p), "| abstract" if p["abstract"] else "| no abstract")
    for m in miss:
        print("- not found:", m)
