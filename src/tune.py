"""Change a feed's profile from feedback, and check the change before keeping it.

    python <engine>/src/tune.py --unwanted "<DOIs or links>" --missed "<DOIs or links>" --note "..."

The reader names papers that should not have been listed (unwanted), papers that
should have been (missed), and says why in a sentence. Claude proposes the smallest
change to config/profile.md that would grade them as asked. The change is then
checked by grading, with the old and the new profile side by side:

  - the reader's own papers: do they now go where the reader wants?
  - papers the feed recently listed: do they stay listed?
  - papers the feed recently rejected: do they stay rejected? This is the check that
    catches a change that would flood the daily list.

The new profile is written only when the daily list would neither grow by more than
about half nor lose more than a quarter of the recently listed papers the reader did not
object to, or with --apply-anyway. Everything is reported on the run's
summary page. Cost: one Claude Opus call and about 450 gradings, well under a dollar.
"""
from __future__ import annotations

import argparse
import json
import os
import random
import re
import sys
import time
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from config import ROOT, load_cfg, shown_grades  # noqa: E402

MODEL = "claude-opus-5-5"
KEPT_SAMPLE = 25
REJECTED_SAMPLE = 200   # rejected papers are listed at about 1%, so the check needs many

INSTRUCTIONS = """You maintain the research profile of a daily literature feed. A fast model grades
each new paper against this profile (core, high, low), and only the papers graded core or
high are listed for the reader. The reader has sent feedback: papers that were listed but
should not have been, papers that were missed, and a note.

Change the profile so that it would grade these papers as the reader wants, and change as
little else as possible:
- Keep its structure, its language and every part the feedback does not touch, word for word.
- Prefer a precise rule or a named example over a broad one. A rule that admits a missed
  paper should not admit its whole neighbourhood; a rule that excludes an unwanted paper
  should not exclude good papers that resemble it.
- Most papers should still be graded low. A change that lets in many more papers is wrong
  even if it lets in the missed ones.
- Judge by the finding of a paper, not by its organism or sample alone.

Return the whole new profile, and a summary of what you changed and why, in two to four
short sentences in English."""

SCHEMA = {
    "type": "object",
    "properties": {"profile_md": {"type": "string"}, "summary": {"type": "string"}},
    "required": ["profile_md", "summary"],
    "additionalProperties": False,
}


# ---------------------------------------------------------------- papers

def dois_in(text: str) -> list[str]:
    """DOIs from a free list of DOIs and links (doi.org, bioRxiv, medRxiv, journal pages)."""
    from evaluate import doi_of

    out = []
    for tok in re.split(r"[\s,;]+", text or ""):
        tok = tok.strip().rstrip(".)")
        doi = doi_of(tok) if "://" in tok else None
        if not doi:
            m = re.search(r"10\.\d{4,9}/\S+", tok)
            doi = m.group(0) if m else None
        if doi:
            if doi.startswith(("10.1101/", "10.64898/")):
                doi = re.sub(r"v\d+$", "", re.sub(r"\.full.*$", "", doi))
            out.append(doi)
    return list(dict.fromkeys(out))


def history() -> dict[str, tuple[str, str]]:
    """DOI -> (stage1, final) for every paper this feed has graded."""
    from evaluate import doi_of

    out = {}
    for f in sorted((ROOT / "data" / "archive" / "screened").glob("*.tsv")):
        for line in f.read_text().splitlines()[1:]:
            parts = line.split("\t")
            doi = doi_of(parts[5].strip()) if len(parts) >= 6 else None
            if doi:
                out[doi.lower()] = (parts[0], parts[1])
    return out


def doi_url(p: dict) -> str:
    return f"https://doi.org/{p['doi']}" if p.get("doi") else p["url"]


def with_abstract(rows: list[dict]) -> list[dict]:
    """Fetch abstracts for papers known by url, three at a time; drop those that have none."""
    from concurrent.futures import ThreadPoolExecutor

    from evaluate import abstract_for, doi_of

    def one(r: dict) -> dict | None:
        doi = doi_of(r["url"])
        if not doi:
            return None
        abstract, journal = abstract_for(doi)
        time.sleep(0.3)
        return {**r, "doi": doi, "abstract": abstract[:2500], "source": r.get("source") or journal} if abstract else None

    with ThreadPoolExecutor(max_workers=3) as ex:
        return [r for r in ex.map(one, rows) if r]


def recent_kept(shown: list[str]) -> list[dict]:
    items = json.loads((ROOT / "data" / "items.json").read_text()) if (ROOT / "data" / "items.json").exists() else []
    items = [it for it in items if it.get("grade") in shown]
    items.sort(key=lambda it: it.get("run_date", ""), reverse=True)
    rows = [{"title": it["title"], "url": it["url"], "source": it.get("source", "")} for it in items]
    return with_abstract(rows[:KEPT_SAMPLE + 10])[:KEPT_SAMPLE]


def recent_rejected(days: int = 45) -> list[dict]:
    since, today = (date.today() - timedelta(days=days)).isoformat(), date.today().isoformat()
    rows = []
    for f in sorted((ROOT / "data" / "archive" / "screened").glob("*.tsv")):
        if not since[:7] <= f.stem <= today[:7]:      # files are publication months; some dates are wrong
            continue
        for line in f.read_text().splitlines()[1:]:
            p = line.split("\t")
            if len(p) >= 6 and p[0] == "low" and since <= p[3] <= today:
                rows.append({"title": p[4], "url": p[5].strip(), "source": p[2]})
    random.Random(len(rows)).shuffle(rows)
    return with_abstract(rows[:REJECTED_SAMPLE + 60])[:REJECTED_SAMPLE]


# ---------------------------------------------------------------- Claude

def propose(profile: str, unwanted: list[dict], missed: list[dict], note: str, past: dict) -> dict:
    import anthropic

    def block(kind: str, p: dict) -> str:
        was = past.get(p["doi"].lower())
        graded = f"\nGraded by the feed: first screen {was[0]}, final {was[1] or '-'}" if was else ""
        return (f"<{kind} doi=\"{p['doi']}\">\nTitle: {p['title']}\nJournal: {p.get('journal', '')}"
                f"{graded}\nAbstract: {p.get('abstract') or '(none)'}\n</{kind}>")

    content = (f"<profile>\n{profile}\n</profile>\n\n<note>\n{note or '(none)'}\n</note>\n\n"
               + "\n\n".join([block("unwanted_paper", p) for p in unwanted] + [block("missed_paper", p) for p in missed]))
    client = anthropic.Anthropic()
    with client.beta.messages.stream(
        model=MODEL,
        max_tokens=64000,
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
        output_config={"effort": "high", "format": {"type": "json_schema", "schema": SCHEMA}},
        system=INSTRUCTIONS,
        messages=[{"role": "user", "content": content}],
    ) as stream:
        msg = stream.get_final_message()
    if msg.stop_reason == "refusal":
        sys.exit("Claude declined to change the profile; rephrase the note and run Tune again.")
    if msg.stop_reason == "max_tokens":
        sys.exit("The new profile was cut off; nothing was changed.")
    out = json.loads(next(b.text for b in msg.content if b.type == "text"))
    out["_cost"] = (msg.usage.input_tokens * 4 + msg.usage.output_tokens * 20) / 1e6
    return out


def grades(papers: list[dict], profile: str, cfg: dict, medium: bool) -> dict[str, str]:
    """url -> final grade (low when the first screen already rejected it)."""
    from screen import screen

    copies = [dict(p) for p in papers]
    screen(copies, profile, cfg["models"], workers=4, language=cfg["feed"]["language"], medium=medium)
    return {p["url"]: p.get("final") or ("low" if p.get("stage1") == "low" else p.get("stage1", "?"))
            for p in copies}


# ---------------------------------------------------------------- main

def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--unwanted", default="", help="DOIs or links of papers that should not have been listed")
    ap.add_argument("--missed", default="", help="DOIs or links of papers that should have been listed")
    ap.add_argument("--note", default="", help="why, in a sentence or two")
    ap.add_argument("--apply-anyway", action="store_true", help="write the new profile even if a check fails")
    args = ap.parse_args()

    from setup import example_papers

    cfg = load_cfg()
    shown = shown_grades(cfg)
    medium = "medium" in shown
    unwanted, miss_u = example_papers(" ".join(dois_in(args.unwanted)))
    missed, miss_m = example_papers(" ".join(dois_in(args.missed)))
    if not unwanted and not missed and not args.note.strip():
        sys.exit("Give at least one paper (unwanted or missed) or a note.")
    for p in unwanted + missed:
        p["url"] = f"https://doi.org/{p['doi']}"
        p["source"] = p.get("journal", "")

    profile_path = ROOT / "config" / "profile.md"
    old = profile_path.read_text()
    past = history()
    print("Proposing a change with Claude ...", flush=True)
    prop = propose(old, unwanted, missed, args.note.strip(), past)
    new = prop["profile_md"].rstrip() + "\n"

    print("Collecting papers to check against ...", flush=True)
    kept, rejected = recent_kept(shown), recent_rejected()
    print(f"Grading {len(unwanted) + len(missed)} + {len(kept)} + {len(rejected)} papers twice ...", flush=True)
    everyone = unwanted + missed + kept + rejected
    g_old, g_new = grades(everyone, old, cfg, medium), grades(everyone, new, cfg, medium)

    def listed(g: dict, ps: list[dict]) -> int:
        return sum(g.get(p["url"]) in shown for p in ps)

    runs = json.loads((ROOT / "data" / "runs.json").read_text()) if (ROOT / "data" / "runs.json").exists() else []
    per_day = sum(r["screened"] for r in runs) / len(runs) if runs else 0
    listed_day = sum(r["picked"] for r in runs) / len(runs) if runs else 0
    grew = listed(g_new, rejected) - listed(g_old, rejected)
    extra = grew / max(len(rejected), 1) * per_day
    floods = grew >= 3 and extra > max(1.0, listed_day / 2)     # under 3 papers is within grading noise
    named = {p["url"] for p in unwanted}
    others = [p for p in kept if p["url"] not in named and doi_url(p) not in named]
    lost = listed(g_old, others) - listed(g_new, others)
    shrinks = lost >= 3 and lost > listed(g_old, others) / 4
    apply = not (floods or shrinks) or args.apply_anyway

    def row(p: dict, want: str) -> str:
        a, b = g_old.get(p["url"], "?"), g_new.get(p["url"], "?")
        ok = (b in shown) == (want == "listed")
        title = p["title"][:90].replace("|", "\\|")
        return f"| {a} | {b} | {'yes' if ok else '**no**'} | [{title}]({p['url']}) |"

    lines = ["## Tune", "", f"**What changed.** {prop['summary']}", ""]
    if unwanted or missed:
        lines += ["### Your papers", "", "| old grade | new grade | as you wanted | paper |", "|---|---|---|---|"]
        lines += [row(p, "not listed") for p in unwanted] + [row(p, "listed") for p in missed] + [""]
    if miss_u + miss_m:
        lines += [f"Not found, left out: {', '.join(miss_u + miss_m)}", ""]
    lines += [
        "### Checks",
        "",
        f"- Recently listed papers still listed: {listed(g_old, kept)} of {len(kept)} with the old profile, "
        f"{listed(g_new, kept)} of {len(kept)} with the new one.",
        f"- Recently rejected papers now listed: {listed(g_old, rejected)} of {len(rejected)} with the old profile, "
        f"{listed(g_new, rejected)} of {len(rejected)} with the new one. "
        f"About {extra:+.1f} papers a day (the feed lists about {listed_day:.1f} now).",
        "- Grading varies a little from run to run, so a difference of one or two papers is noise.",
        "",
    ]
    if apply:
        profile_path.write_text(new)
        lines.append("**The new profile is saved.** To go back, use *Undo the last tune*."
                     + (" It was saved despite the checks above, because you asked to save it anyway."
                        if floods or shrinks else ""))
    elif floods:
        lines.append("**Not saved: the new profile would let in too many papers.** Send narrower feedback, "
                     "or apply again and tick the option to save it anyway.")
    else:
        lines.append(f"**Not saved: the new profile would drop {lost} of the papers recently listed that you did "
                     "not object to.** Say what you still want in a note, or apply again and tick the option to "
                     "save it anyway.")
    lines += ["", f"This run cost about ${prop['_cost'] + len(everyone) * 2 * 0.0002:.2f}.", ""]
    lines += ["<details><summary>New profile</summary>", "", "```markdown", new, "```", "</details>", ""]
    report = "\n".join(lines)
    print(report)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as f:
            f.write(report + "\n")
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a") as f:
            f.write(f"applied={'true' if apply else 'false'}\n")
            f.write("summary=" + prop["summary"].replace("\n", " ")[:300] + "\n")


if __name__ == "__main__":
    main()
