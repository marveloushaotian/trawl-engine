"""Write a new feed's config/profile.md and config/sources.yaml from a paragraph.

Run from the feed's directory (or with TRAWL_HOME set). The "Set up" workflow runs it.

    python <engine>/src/setup.py --description "I study ..." [--language en] [--timezone Europe/Helsinki]

Claude drafts the research profile and proposes where to look. Nothing it proposes
is written unchecked: every journal is resolved to its ISSNs in Crossref and its
abbreviation in the NLM catalog (unresolved ones are dropped and reported), and the
PubMed queries are run once to make sure they parse and to estimate daily volume.
The report goes to stdout and, on the runner, to the job summary.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from config import PLACEHOLDER, ROOT  # noqa: E402
from journals import lookup, resolve_journal, split_names  # noqa: E402

MODEL = "claude-opus-5-5"

BIORXIV_CATEGORIES = [
    "animal behavior and cognition", "biochemistry", "bioengineering", "bioinformatics",
    "biophysics", "cancer biology", "cell biology", "clinical trials", "developmental biology",
    "ecology", "epidemiology", "evolutionary biology", "genetics", "genomics", "immunology",
    "microbiology", "molecular biology", "neuroscience", "paleontology", "pathology",
    "pharmacology and toxicology", "physiology", "plant biology",
    "scientific communication and education", "synthetic biology", "systems biology", "zoology",
]

SCHEMA = {
    "type": "object",
    "properties": {
        "title": {"type": "string"},
        "description": {"type": "string"},
        "profile_md": {"type": "string"},
        "biorxiv_categories": {"type": "array", "items": {"type": "string", "enum": BIORXIV_CATEGORIES}},
        "journals_all": {"type": "array", "items": {"type": "string"}},
        "journals_filtered": {"type": "array", "items": {"type": "string"}},
        "topic_terms": {"type": "array", "items": {"type": "string"}},
        "topic_filter": {"type": "string"},
        "keyword_sets": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "terms": {"type": "array", "items": {"type": "string"}},
                    "and_terms": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["name", "terms", "and_terms"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["title", "description", "profile_md", "biorxiv_categories", "journals_all",
                 "journals_filtered", "topic_terms", "topic_filter", "keyword_sets"],
    "additionalProperties": False,
}

INSTRUCTIONS = """You are setting up a daily literature feed for one researcher. Every day it collects
new bioRxiv/medRxiv preprints and journal articles (Crossref, PubMed); a fast model grades
each abstract against a research profile, and the few graded Core or High are listed for
the researcher to read one by one. You write that profile and say where the feed should look.

The researcher's own description is below. Produce:

title: a short name for the feed (a few words).
description: one line for the top of the list, "New papers on <topic>, screened daily".

profile_md: the research profile in Markdown, in the language the description is written
in. It is the only thing the grader sees besides each paper, so make it complete and
concrete. Use these sections:
  1. Who the reader is: field, methods, what kind of data they work with, what they do not do.
  2. Current research lines, ranked by weight, each specific enough to recognise a paper
     that hits it (organisms, data types, methods, questions).
  3. Grade definitions with concrete examples of papers for each:
     Core: directly hits one of the top lines, or a major advance on the others.
     High: not a direct hit, but the method transfers or the finding is worth knowing.
     Low: everything else, including the near misses this reader would find irrelevant;
     list the typical false positives by name.
  4. Rules: the list is read paper by paper, so fewer and better; most papers are low;
     judge a paper by its finding, not by its sample or organism alone; preprints and
     journal articles are judged alike.
Do not invent facts about the person beyond the description; where it is silent, stay general.
Journals the researcher names in journals_wanted are added to journals_all anyway; do not
repeat them, and use them as a hint to the field when choosing the rest.
When the researcher lists example papers they would always want to read, they are the
best evidence of what Core means: shape the research lines and the Core definition so
that every one of them would be graded Core, and name them (title and a few words on
why) as Core examples in the profile. Do not widen the profile beyond what the
description and the examples together support.

biorxiv_categories: the bioRxiv categories where most new preprints are worth grading
(every new preprint in them is graded, so pick only the core ones; usually 2-6).

journals_all: specialist journals whose every new article is worth grading (full journal
names as printed, e.g. "Nucleic Acids Research"; usually 15-40).
journals_filtered: broad journals (Nature, Science, Cell, PNAS, Nature Communications,
Scientific Reports, PLOS ONE and the like, plus broad journals of the field) where only
articles matching topic_terms are graded (full names; usually 10-30).

topic_terms: lower-case word stems that mark an article in a broad journal as in scope;
matched as prefixes of words in the title and abstract (e.g. "bacteri" matches bacteria
and bacterial). 10-25 stems, broad enough not to miss the field, narrow enough to skip
the rest of a broad journal.
topic_filter: the same filter as a PubMed query using [tiab] and * truncation, e.g.
microbio*[tiab] OR bacteri*[tiab] OR "horizontal gene transfer"[tiab].

keyword_sets: searches run across all of PubMed and medRxiv, catching papers outside the
listed journals. Each set has a name, terms (any one matches) and and_terms: when and_terms
is non-empty, a paper must match one of terms AND one of and_terms. Use and_terms for
generic words that are only meaningful together (e.g. terms [infant, neonatal], and_terms
[microbiome, metagenome]). Terms are matched as whole words or exact phrases, not stems,
so list plural forms separately. Usually 3-8 sets. Every set adds daily volume: a single
common word (e.g. "cell", "gene", "model") on its own would flood the feed.
"""


def _summary(text: str) -> None:
    print(text)
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a") as f:
            f.write(text + "\n")


def example_papers(text: str) -> tuple[list[dict], list[str]]:
    """Title and abstract for each paper in text (links, DOIs, PMIDs or titles, one per line);
    entries that match no paper are returned apart."""
    from papers import find_papers
    return find_papers(text)


def draft(description: str, examples: list[dict] | None = None, journals: list[str] | None = None) -> dict:
    import anthropic

    client = anthropic.Anthropic()
    with client.beta.messages.stream(
        model=MODEL,
        max_tokens=64000,
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
        output_config={"effort": "high",
                       "format": {"type": "json_schema", "schema": SCHEMA}},
        system=INSTRUCTIONS,
        messages=[{"role": "user", "content": f"<description>\n{description}\n</description>"
                   + "".join(f"\n\n<example_paper doi=\"{e['doi']}\">\nTitle: {e['title']}\n"
                             f"Journal: {e['journal']}\nAbstract: {e['abstract'] or '(none)'}\n</example_paper>"
                             for e in examples or [])
                   + (f"\n\n<journals_wanted>\n{'; '.join(journals)}\n</journals_wanted>" if journals else "")}],
    ) as stream:
        msg = stream.get_final_message()
    if msg.stop_reason == "refusal":
        sys.exit("Claude declined to draft this profile; rephrase the description and run Set up again.")
    if msg.stop_reason == "max_tokens":
        sys.exit("The draft was cut off; shorten the description and run Set up again.")
    text = next(b.text for b in msg.content if b.type == "text")
    u = msg.usage
    d = json.loads(text)
    d["_cost"] = (u.input_tokens * 4 + u.output_tokens * 20) / 1e6   # Opus 5.5, $ per token
    return d


# ---------------------------------------------------------------- checking the draft

def pubmed_count(term: str, days: int = 7) -> int | None:
    from fetch import _esearch

    end = date.today()
    try:
        return len(_esearch(term, end - timedelta(days=days), end))
    except Exception:
        return None


def keyword_sets(sets: list[dict]) -> dict:
    out = {}
    for s in sets:
        name = re.sub(r"[^a-z0-9]+", "_", s["name"].lower()).strip("_") or f"set{len(out) + 1}"
        terms = [t.strip() for t in s["terms"] if t.strip()]
        ands = [t.strip() for t in s["and_terms"] if t.strip()]
        if not terms:
            continue
        out[name] = {"pairs": [terms, ands]} if ands else {"any": terms}
    return out


# ---------------------------------------------------------------- writing

def sources_yaml(d: dict, feed: dict, all_j: list[dict], filt_j: list[dict], ksets: dict) -> str:
    import yaml

    def dump(obj) -> str:
        return yaml.safe_dump(obj, sort_keys=False, allow_unicode=True, width=100)

    def journals(js: list[dict]) -> str:
        return "".join(f'  - {{ta: "{j["ta"]}", issn: [{", ".join(j["issn"])}]}}\n' for j in js) or "  []\n"

    return (
        "# trawl sources: where the feed looks. Edit freely; the next run reads this file.\n"
        "# Written by Set up from your description; every journal was checked against Crossref.\n\n"
        + dump({"feed": feed}) + "\n"
        "window_days: 3            # look back this many days (two days of buffer)\n"
        "max_age_days: 60          # skip papers published longer ago than this\n"
        "max_candidates: 900       # cap on abstracts graded per run (cost guard)\n"
        "keep_days: 14             # days of results shown in README\n"
        "show: [core, high]        # grades listed; add medium for papers just below high\n"
        "site: true                # write docs/, the web page GitHub Pages serves\n\n"
        + dump({"models": {"screen": "claude-haiku-5-5", "write": "claude-sonnet-5-5"}}) + "\n"
        "# bioRxiv: every new preprint in these categories is graded; preprints in any other\n"
        "# category only when they hit keyword_sets. medRxiv: keyword_sets only.\n"
        + dump({"biorxiv_categories": d["biorxiv_categories"]}) + "\n"
        "# Specialist journals: every new article is graded (Crossref by ISSN, then PubMed).\n"
        "journals_all:\n" + journals(all_j) + "\n"
        "# Broad journals: only articles whose title or abstract matches topic_terms.\n"
        "journals_filtered:\n" + journals(filt_j) + "\n"
        "# Prefix match on title/abstract, for journals_filtered in Crossref\n"
        + dump({"topic_terms": d["topic_terms"]})
        + "# The same filter as a PubMed query\n"
        + dump({"topic_filter": d["topic_filter"]}) + "\n"
        "# Searched across all of PubMed and medRxiv. Within a set, `any` terms are ORed;\n"
        "# `pairs` needs one term from each list. Sets are ORed together.\n"
        + dump({"keyword_sets": ksets})
    )


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--description", help="a paragraph about your research; - reads stdin")
    ap.add_argument("--description-file", type=Path)
    ap.add_argument("--examples", default="", help="papers you would always want to read: links, DOIs, PMIDs or titles, one per line")
    ap.add_argument("--examples-file", type=Path)
    ap.add_argument("--journals", default="", help="journals whose every article you want, separated by semicolons")
    ap.add_argument("--title", default="", help="feed title; blank = Claude's suggestion")
    ap.add_argument("--language", default="en", help="en, or a language name (Finnish, Chinese) for the written lines")
    ap.add_argument("--timezone", default="UTC", help="IANA name, e.g. Europe/Helsinki")
    ap.add_argument("--overwrite", action="store_true", help="replace a profile that is not the placeholder")
    args = ap.parse_args()

    text = (args.description_file.read_text() if args.description_file
            else sys.stdin.read() if args.description == "-" else args.description or "")
    if len(text.strip()) < 40:
        sys.exit("Describe your research in a few sentences (at least 40 characters).")
    from config import resolve_timezone, timezone_error
    tz, tz_note, tz_suggest = resolve_timezone(args.timezone or "UTC")
    if not tz:
        sys.exit(timezone_error(args.timezone, tz_note, tz_suggest))

    profile_path = ROOT / "config" / "profile.md"
    if profile_path.exists() and PLACEHOLDER not in profile_path.read_text() and not args.overwrite:
        sys.exit("config/profile.md is already set up. Run Set up with overwrite to replace it.")

    ex_text = args.examples_file.read_text() if args.examples_file else args.examples
    examples, ex_missing = example_papers(ex_text) if ex_text.strip() else ([], [])
    if examples:
        print(f"Example papers: {len(examples)} found", flush=True)

    wanted = split_names(args.journals)
    print("Drafting the profile with Claude ...", flush=True)
    d = draft(text.strip(), examples, wanted)

    # the reader's own journals first, then Claude's; a journal is listed once, in the first group it reaches
    resolved, missing, seen = {"all": [], "filtered": []}, [], set()
    read_as, not_found = [], []          # the reader's own journal names: what each was read as, or not found
    for name in wanted:
        r = lookup(name)
        if r["journal"] is None:
            not_found.append((name, r["suggest"]))
        elif r["as"]:
            read_as.append((name, r["as"]))
        time.sleep(0.3)
    for group, names in (("all", wanted + d["journals_all"]), ("filtered", d["journals_filtered"])):
        for name in names:
            j = resolve_journal(name)
            if j is None:
                if name not in wanted:
                    missing.append(name)
            elif not set(j["issn"]) & seen:
                seen |= set(j["issn"])
                resolved[group].append(j)
            time.sleep(0.3)
    ksets = keyword_sets(d["keyword_sets"])

    from fetch import pubmed_keyword_query
    kw_week = pubmed_count(pubmed_keyword_query(ksets)) if ksets else 0
    filt_ok = pubmed_count(d["topic_filter"], days=1)
    all_issn = " OR ".join(f'"{i}"[is]' for j in resolved["all"] for i in j["issn"])
    j_week = pubmed_count(f"({all_issn})") if all_issn else 0
    filt_issn = " OR ".join(f'"{i}"[is]' for j in resolved["filtered"] for i in j["issn"])
    if filt_issn and filt_ok is not None:
        j_week = (j_week or 0) + (pubmed_count(f"({filt_issn}) AND ({d['topic_filter']})") or 0)

    feed = {"title": args.title.strip() or d["title"], "description": d["description"],
            "timezone": tz, "language": args.language}
    (ROOT / "config").mkdir(exist_ok=True)
    profile_path.write_text(d["profile_md"].rstrip() + "\n")
    (ROOT / "config" / "sources.yaml").write_text(
        sources_yaml(d, feed, resolved["all"], resolved["filtered"], ksets))

    per_day = ((kw_week or 0) + (j_week or 0)) / 7
    lines = [
        f"## Set up: {feed['title']}", "",
        "Wrote `config/profile.md` and `config/sources.yaml`. Read both; edit anything that is off.", "",
        f"- bioRxiv categories: {', '.join(d['biorxiv_categories']) or 'none'}",
        f"- journals, every article: {len(resolved['all'])}",
        f"- journals, topic-filtered: {len(resolved['filtered'])}",
        f"- keyword sets: {len(ksets)}",
    ]
    if examples:
        lines.append(f"- example papers used as Core examples: {len(examples)}")
    lines.append(f"- timezone: {tz}" + (f" ({tz_note})" if tz_note else ""))
    for name, suggest in not_found:
        lines.append(f"- **your journal “{name}” was not found**"
                     + (f": did you mean {' / '.join(suggest)}? Add it with the Add journals form." if suggest
                        else "; check the spelling and add it with the Add journals form."))
    for name, title in read_as:
        lines.append(f"- your journal “{name}” was read as {title}")
    if ex_missing:
        lines.append("- **example papers not found, left out** (paste their DOI or link instead): "
                     + "; ".join(f"“{m[:80]}”" for m in ex_missing))
    if missing:
        lines.append(f"- journals Claude suggested that do not exist, left out: {len(missing)}")
    if filt_ok is None:
        lines.append("- **topic_filter did not run as a PubMed query; fix it in sources.yaml**")
    if kw_week is None:
        lines.append("- **the keyword sets did not run as a PubMed query; check them in sources.yaml**")
    lines.append(f"- PubMed volume, last 7 days: about {per_day:.0f} papers a day before bioRxiv and "
                 f"de-duplication (a run grades at most 900; about $0.0002 each)")
    lines.append(f"- this draft cost about ${d['_cost']:.2f}")
    if per_day > 900:
        lines.append("- **that is more than one run grades: narrow the keyword sets or journals_all**")

    def details(summary: str, rows: list[str]) -> list[str]:
        return ["", f"<details><summary>{summary}</summary>", ""] + rows + ["", "</details>"] if rows else []

    from papers import described
    lines += details(f"Example papers ({len(examples)})", [f"- {described(p)}" for p in examples])
    lines += details(f"Journals, every article ({len(resolved['all'])})",
                     [f"- {j['ta']}" for j in resolved["all"]])
    lines += details(f"Journals, only articles on your topic ({len(resolved['filtered'])})",
                     [f"- {j['ta']}" for j in resolved["filtered"]])
    lines += ["", "Wrong or missing journals: use the Add journals and Remove journals forms."]
    _summary("\n".join(lines) + "\n")


if __name__ == "__main__":
    main()
