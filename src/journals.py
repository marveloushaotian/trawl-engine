"""Resolve journal names to the entries sources.yaml needs, and add journals to a feed.

    python <engine>/src/journals.py --add "Nucleic Acids Research; mBio" [--filtered]

    python <engine>/src/journals.py --remove "Nucleic Acids Research; mBio"

A name becomes {ta, issn}: the ISSNs from Crossref (or the NLM catalog when Crossref's
search misses it) and the abbreviation PubMed uses. A name may be an abbreviation, have
a typo or lack a word: it is spell-checked by the NLM catalog and matched to the closest
journal title, and the report says what each name was read as. A name close to several
journals is not guessed: the report lists them. --add appends to journals_all (every
article graded) or, with --filtered, to journals_filtered (only articles matching
topic_terms), skipping journals the feed already has; --remove deletes journals from
either list. The rest of sources.yaml, comments included, is left as it is.
"""
from __future__ import annotations

import argparse
import os
import re
import sys
import time
from difflib import SequenceMatcher
from functools import lru_cache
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


def _exact(name: str) -> dict | None:
    """{ta, issn: [...], title} for a journal name, or None when nothing matches it exactly.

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

    same = [it for it in items if _norm(it.get("title", "")) == want]
    issns = sorted({i for it in same for i in it.get("ISSN") or []})
    if issns:
        docs = [d for i in issns for d in _nlm(f"{i}[issn]")]
        ta = min(docs, key=rank)["medlineta"] if docs else ""
        return {"ta": ta or name, "issn": issns, "title": same[0]["title"]}

    for term in (f'"{name}"[ta]', f'"{name}"[Title] AND ncbijournals[filter]'):
        docs = [d for d in _nlm(term) if _issns(d)]
        docs = [d for d in docs if not rank(d)[1]]          # matches a main or alternate title
        if docs:
            d = min(docs, key=rank)
            title = re.sub(r"\.$", "", (d.get("titlemainlist") or [{}])[0].get("title", "")) or d["medlineta"]
            return {"ta": d["medlineta"], "issn": _issns(d), "title": title}
    return None


def _espell(name: str) -> str:
    """The NLM catalog's spelling correction of a name, or ''."""
    from fetch import _get

    try:
        xml = _get(f"{EUTILS}/espell.fcgi", {"db": "nlmcatalog", "term": name}).text
        time.sleep(0.4)
    except Exception:
        return ""
    m = re.search(r"<CorrectedQuery>([^<]+)</CorrectedQuery>", xml)
    return m.group(1).strip() if m else ""


def _sim(a: str, b: str) -> float:
    """How alike two journal names are, 0 to 1; a long enough prefix of a title counts as close."""
    na, nb = _norm(a), _norm(b)
    if not na or not nb:
        return 0.0
    r = SequenceMatcher(None, na, nb).ratio()
    if nb.startswith(na):
        r = max(r, 0.9 if len(na) >= 8 else 0.6)
    return r


def _candidates(query: str) -> dict[str, tuple[str, list[str]]]:
    """Journals Crossref finds for a query, {normalized title: (title, issns)}; drops one word at a
    time when a misspelt word makes the search return nothing."""
    from fetch import _get

    def search(q: str) -> list[dict]:
        try:
            out = _get("https://api.crossref.org/journals", {"query": q, "rows": 20}).json()["message"]["items"]
        except Exception:
            out = []
        time.sleep(0.3)
        return out

    items = search(query)
    words = query.split()
    if not items and 1 < len(words) <= 6:
        for i in range(len(words)):
            items += search(" ".join(words[:i] + words[i + 1:]))
    return {_norm(it["title"]): (it["title"], it.get("ISSN") or []) for it in items
            if it.get("title") and it.get("ISSN")}


NOISE = re.compile(r"\b(the|journal)\b", re.I)


@lru_cache(maxsize=None)
def lookup(name: str) -> dict:
    """Find the journal a name means.

    {"journal": {ta, issn, title} or None, "as": the title it was read as when that is not
    simply the name, "suggest": titles close to the name when none is clearly meant}.
    """
    def found(j: dict) -> dict:
        return {"journal": j, "as": "" if _norm(j["title"]) == _norm(name) else j["title"], "suggest": []}

    j = _exact(name)
    if j:
        return found(j)
    tries = []
    for t in (_espell(name), NOISE.sub(" ", name)):
        t = re.sub(r"\s+", " ", t).strip()
        if t and _norm(t) != _norm(name) and t not in tries:
            tries.append(t)
    for t in tries:
        j = _exact(t)
        if j:
            return found(j)

    cands: dict[str, tuple[str, list[str]]] = {}
    for q in [name] + tries:
        cands.update(_candidates(q))
    scored = sorted(((max(_sim(q, title) for q in [name] + tries), title, issns)
                     for title, issns in cands.values()), key=lambda x: (x[0], -len(x[1])), reverse=True)
    if scored and scored[0][0] >= 0.88 and (len(scored) == 1 or scored[0][0] - scored[1][0] >= 0.06):
        best = scored[0][1]
        return found(_exact(best) or {"ta": best, "issn": sorted(set(scored[0][2])), "title": best})
    return {"journal": None, "as": "", "suggest": [t for sc, t, _ in scored if sc >= 0.5][:3]}


def resolve_journal(name: str) -> dict | None:
    """{ta, issn: [...]} for a journal name, or None when no journal is clearly meant."""
    j = lookup(name)["journal"]
    return {"ta": j["ta"], "issn": j["issn"]} if j else None


def entry(j: dict) -> str:
    return f'  - {{ta: "{j["ta"]}", issn: [{", ".join(j["issn"])}]}}'


def _write(path: Path, lines: list[str]) -> None:
    import yaml

    out = "\n".join(lines) + "\n"
    yaml.safe_load(out)                              # refuse to write a file that no longer parses
    path.write_text(out)


def add(names: list[str], key: str) -> dict:
    """Append the journals the names mean under `key` in sources.yaml.

    {"added": [(name, journal, read_as)], "present": [names], "missing": [(name, suggestions)]}
    """
    import yaml

    path = ROOT / "config" / "sources.yaml"
    text = path.read_text()
    cfg = yaml.safe_load(text) or {}
    have = {i for k in ("journals_all", "journals_filtered") for j in cfg.get(k) or [] for i in j.get("issn", [])}
    res = {"added": [], "present": [], "missing": []}
    for name in names:
        r = lookup(name)
        j = r["journal"]
        if j is None:
            res["missing"].append((name, r["suggest"]))
        elif set(j["issn"]) & have:
            res["present"].append(name)
        else:
            have |= set(j["issn"])
            res["added"].append((name, j, r["as"]))
        time.sleep(0.3)
    if not res["added"]:
        return res

    lines = text.splitlines()
    at = next((i for i, l in enumerate(lines) if re.match(rf"{key}:", l)), None)
    new = [entry(j) for _, j, _ in res["added"]]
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
    _write(path, lines)
    return res


def remove(names: list[str]) -> dict:
    """Delete the journals the names mean from journals_all and journals_filtered.

    A name matches a listed journal by its ISSNs, or by being close to its abbreviation.
    {"removed": [(name, ta)], "missing": [(name, closest listed abbreviations)]}
    """
    import yaml

    path = ROOT / "config" / "sources.yaml"
    lines = path.read_text().splitlines()
    listed, key = [], None                           # (line index, entry) of every journal entry
    for i, line in enumerate(lines):
        m = re.match(r"(\w+):", line)
        if m:
            key = m.group(1)
        elif key in ("journals_all", "journals_filtered") and re.match(r"\s+-\s*\{", line):
            try:
                e = yaml.safe_load(line.strip()[1:].strip())
            except yaml.YAMLError:
                continue
            if isinstance(e, dict) and e.get("ta"):
                listed.append((i, e))

    res, drop = {"removed": [], "missing": []}, set()
    for name in names:
        hits = [(i, e) for i, e in listed if _norm(e["ta"]) == _norm(name)]
        if not hits:
            j = lookup(name)["journal"]
            if j:
                hits = [(i, e) for i, e in listed if set(map(str, e.get("issn") or [])) & set(j["issn"])]
        if not hits:
            best = sorted(((_sim(name, e["ta"]), e["ta"]) for _, e in listed),
                          key=lambda x: (x[0], -len(x[1])), reverse=True)
            if best and best[0][0] >= 0.9 and (len(best) == 1 or best[0][0] - best[1][0] >= 0.06):
                hits = [(i, e) for i, e in listed if e["ta"] == best[0][1]]
            else:
                res["missing"].append((name, [t for sc, t in best if sc >= 0.5][:3]))
                continue
        for i, e in hits:
            if i not in drop:
                drop.add(i)
                res["removed"].append((name, e["ta"]))
    if drop:
        _write(path, [l for i, l in enumerate(lines) if i not in drop])
    return res


def _read_as(name: str, read_as: str) -> str:
    return f" (read “{name}” as {read_as})" if read_as else ""


def _maybe(suggest: list[str]) -> str:
    return f": did you mean {' / '.join(suggest)}?" if suggest else ": check the spelling"


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    act = ap.add_mutually_exclusive_group(required=True)
    act.add_argument("--add", help="journal names to add, separated by semicolons or new lines")
    act.add_argument("--remove", help="journal names to remove, separated by semicolons or new lines")
    ap.add_argument("--filtered", action="store_true",
                    help="add to journals_filtered (topic-matched articles only) instead of journals_all")
    args = ap.parse_args()
    if args.add:
        key = "journals_filtered" if args.filtered else "journals_all"
        res = add(split_names(args.add), key)
        lines = [f"## Journals added to {key}: {len(res['added'])}", ""]
        lines += [f"- {j['ta']} ({', '.join(j['issn'])}){_read_as(n, a)}" for n, j, a in res["added"]]
        if res["present"]:
            lines.append(f"- already in the feed, or the same journal as a name above: {'; '.join(res['present'])}")
        lines += [f"- **not added, “{n}”**{_maybe(sg)}" for n, sg in res["missing"]]
    else:
        res = remove(split_names(args.remove))
        lines = [f"## Journals removed: {len(res['removed'])}", ""]
        lines += [f"- {ta}{_read_as(n, ta if _norm(n) != _norm(ta) else '')}" for n, ta in res["removed"]]
        lines += [f"- **not in the feed, “{n}”**" + (f": did you mean {' / '.join(sg)}?" if sg else "")
                  for n, sg in res["missing"]]
    report = "\n".join(lines) + "\n"
    print(report)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as f:
            f.write(report)


if __name__ == "__main__":
    main()
