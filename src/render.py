"""Write README.md: the literature list for the last N days."""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
from datetime import datetime, timedelta
from email.utils import format_datetime
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlencode
from xml.sax.saxutils import escape
from zoneinfo import ZoneInfo

from config import ROOT, shown_grades

GRADE = {"core": "**Core**", "high": "High", "medium": "Medium"}
ORDER = {"core": 0, "high": 1, "medium": 2}


def _zotero() -> set[str]:
    f = ROOT / "data" / "zotero_dois.sha1"
    return set(f.read_text().split()) if f.exists() else set()


ZOTERO = _zotero()


def in_zotero(it: dict) -> bool:
    dois = [d for d in (it.get("doi"), it.get("published_doi")) if d]
    return any(hashlib.sha1(d.lower().encode()).hexdigest()[:16] in ZOTERO for d in dois)


def cell(s: str) -> str:
    return (s or "").replace("|", "\\|").replace("\n", " ").strip()


def first_author(authors: str) -> str:
    if not authors:
        return ""
    sep = ";" if ";" in authors else ","
    names = [a.strip() for a in authors.split(sep) if a.strip()]
    if not names:
        return ""
    return names[0] + (" et al." if len(names) > 1 else "")


def _form(kind: str) -> str:
    """The feed's issue form for one-click feedback (e.g. 2-not-for-me.yml), or '' if it has none."""
    found = sorted((ROOT / ".github" / "ISSUE_TEMPLATE").glob(f"*{kind}.yml"))
    return found[0].name if found else ""


FORMS = {"not-for-me": _form("not-for-me"), "more-like-this": _form("more-like-this")}


def feedback_links(it: dict) -> list[tuple[str, str]]:
    """[(label, url)] that open a feedback form already filled in for this paper."""
    if not all(FORMS.values()):
        return []
    repo = github_repo()
    if not repo:
        return []
    out = []
    for label, kind, prefix in (("👎 not for me", "not-for-me", "Not for me"),
                                ("👍 more like this", "more-like-this", "More like this")):
        q = urlencode({"template": FORMS[kind], "title": f"{prefix}: {it['title'][:80]}", "paper": it["url"]})
        out.append((label, f"https://github.com/{repo}/issues/new?{q}"))
    return out


def paper_cell(it: dict) -> str:
    s = f"[{cell(it['title'])}]({it['url']})"
    fa = first_author(it.get("authors", ""))
    if fa:
        s += f" — {cell(fa)}"
    if in_zotero(it):
        s += " · *in Zotero*"
    links = feedback_links(it)
    if links:
        s += " · " + " ".join(f"[{label.split()[0]}]({url})" for label, url in links)
    return s


def source_cell(it: dict) -> str:
    s = cell(it["source"])
    if it.get("preprint_url"):
        s += f" · [preprint]({it['preprint_url']})"
    if it.get("published_url"):
        s += f" · [now in {cell(it.get('published_in', 'journal'))}]({it['published_url']})"
    return s


def render(items: list[dict], runs: list[dict], cfg: dict, now: datetime) -> None:
    keep = cfg["keep_days"]
    today = now.date()
    run_by_day = {r["date"]: r for r in runs}

    fd = cfg["feed"]
    head = table_head(fd["language"])
    shown = shown_grades(cfg)
    items = [it for it in items if it.get("grade") in shown]
    out = [
        f"# {fd['title']}",
        "",
        f"{fd['description'].rstrip('. ')}. "
        f"Last {keep} days, newest first. Updated {now:%Y-%m-%d %H:%M}. "
        "Everything selected so far, month by month, is in the [archive](archive/).",
        "",
    ]
    for i in range(keep):
        d = today - timedelta(days=i)
        iso = d.isoformat()
        day_items = [it for it in items if it.get("run_date") == iso]
        run = run_by_day.get(iso)
        if not run and not day_items:
            continue
        out += [f"## {iso} ({d:%a})", ""]
        if run:
            out += [f"Screened {run['screened']} · selected {len(day_items)}", ""]
        if not day_items:
            out += ["No matching papers.", ""]
            continue
        out += head + table_rows(day_items) + [""]

    repo = github_repo()
    if repo:
        branch = os.environ.get("GITHUB_REF_NAME") or "main"
        if cfg.get("site"):
            from webpage import site_url
            out += [f"Read it as a web page, with search and the whole archive: {site_url(repo)}", ""]
        out += [f"Read it in a feed reader: `https://raw.githubusercontent.com/{repo}/{branch}/feed.xml`", ""]
    if (ROOT / "GUIDE.md").exists():
        out += ["How this feed works and how to change what it selects: [GUIDE.md](GUIDE.md).", ""]
    (ROOT / "README.md").write_text("\n".join(out))
    write_rss([it for it in items if it.get("run_date", "") >= (today - timedelta(days=keep - 1)).isoformat()],
              cfg, repo)


@lru_cache(maxsize=1)
def github_repo() -> str:
    """owner/name of the feed's GitHub repository: the runner's, or the clone's origin."""
    if os.environ.get("GITHUB_REPOSITORY"):
        return os.environ["GITHUB_REPOSITORY"]
    try:
        url = subprocess.run(["git", "-C", str(ROOT), "remote", "get-url", "origin"],
                             capture_output=True, text=True, timeout=10).stdout.strip()
    except Exception:
        return ""
    m = re.search(r"github\.com[:/]([^/]+/[^/]+?)(?:\.git)?$", url)
    return m.group(1) if m else ""


def write_rss(items: list[dict], cfg: dict, repo: str) -> None:
    """feed.xml: the papers listed in README, newest first, for feed readers (RSS 2.0)."""
    from config import language_text

    fd = cfg["feed"]
    finding, why = language_text().get("columns") or ("Key finding", "Why it matters")
    tz = ZoneInfo(fd["timezone"])
    link = f"https://github.com/{repo}" if repo else ""
    entries = []
    for it in sorted(items, key=lambda it: (it.get("run_date", ""), -ORDER.get(it.get("grade"), 3)), reverse=True):
        when = datetime.fromisoformat(it["run_date"]).replace(tzinfo=tz)
        body = (f"<p><b>{escape(finding)}:</b> {escape(it.get('takeaway', ''))}</p>"
                f"<p><b>{escape(why)}:</b> {escape(it.get('reason', ''))}</p>"
                f"<p>{escape(it.get('source', ''))} · {escape((it.get('date') or '')[:10])}"
                f"{' · ' + escape(it['authors'][:200]) if it.get('authors') else ''}</p>"
                + "".join(f'<p><a href="{escape(url)}">{escape(label)}</a></p>' for label, url in feedback_links(it)))
        grade = GRADE.get(it.get("grade"), "").strip("*")
        entries.append(
            "    <item>\n"
            f"      <title>{escape(f'[{grade}] ' + it['title'])}</title>\n"
            f"      <link>{escape(it['url'])}</link>\n"
            f"      <guid isPermaLink=\"false\">{escape(it['url'])}</guid>\n"
            f"      <pubDate>{format_datetime(when)}</pubDate>\n"
            f"      <description>{escape(body)}</description>\n"
            "    </item>")
    xml = ("<?xml version=\"1.0\" encoding=\"UTF-8\"?>\n<rss version=\"2.0\">\n  <channel>\n"
           f"    <title>{escape(fd['title'])}</title>\n"
           f"    <link>{escape(link)}</link>\n"
           f"    <description>{escape(fd['description'])}</description>\n"
           + "".join(e + "\n" for e in entries) + "  </channel>\n</rss>\n")
    (ROOT / "feed.xml").write_text(xml)


def table_head(language: str) -> list[str]:
    from config import language_text
    finding, why = language_text().get("columns") or ("Key finding", "Why it matters")
    return [f"| Grade | Paper | Source | Published | {finding} | {why} |",
            "|---|---|---|---|---|---|"]


def table_rows(items: list[dict]) -> list[str]:
    items = sorted(items, key=lambda it: (ORDER.get(it.get("grade"), 3), it.get("source", "")))
    return [f"| {GRADE.get(it.get('grade'), '')} | {paper_cell(it)} | {source_cell(it)} "
            f"| {cell((it.get('date') or '')[:10])} "
            f"| {cell(it.get('takeaway', ''))} | {cell(it.get('reason', ''))} |" for it in items]
