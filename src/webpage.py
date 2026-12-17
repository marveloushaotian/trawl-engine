"""The feed as a web page, for GitHub Pages: docs/, written when sources.yaml has `site: true`.

docs/index.html is the engine's web/index.html as is; it reads docs/data/feed.json (the
feed, its recent days and the list of months) and docs/data/months/YYYY-MM.json (one
archive month, loaded when opened). Like archive/, everything here is derived from data/
and rewritten by `archive.py --rebuild`, so it never needs merging.
"""
from __future__ import annotations

import json
import os
import shutil
from datetime import date, timedelta
from pathlib import Path

from config import ROOT, language_text, load_cfg, shown_grades

PAGE = Path(__file__).resolve().parent.parent / "web" / "index.html"
OUT = ROOT / "docs"
ORDER = {"core": 0, "high": 1, "medium": 2}


def enabled(cfg: dict) -> bool:
    return bool(cfg.get("site"))


def site_url(repo: str) -> str:
    """Where GitHub Pages serves owner/name."""
    owner, name = repo.split("/", 1)
    if name.lower() == f"{owner.lower()}.github.io":
        return f"https://{name.lower()}/"
    return f"https://{owner.lower()}.github.io/{name}/"


def _slim(it: dict) -> dict:
    from render import first_author, in_zotero

    d = {"title": it.get("title", ""), "url": it.get("url", ""), "first": first_author(it.get("authors", "")),
         "authors": (it.get("authors") or "")[:300], "source": it.get("source", ""),
         "date": (it.get("date") or "")[:10], "grade": it.get("grade", ""),
         "takeaway": it.get("takeaway", ""), "reason": it.get("reason", "")}
    if in_zotero(it):
        d["zotero"] = True
    return d


def _order(items: list[dict]) -> list[dict]:
    return sorted(items, key=lambda d: (ORDER.get(d["grade"], 3), d["source"], d["title"]))


def _dump(path: Path, obj) -> None:
    path.write_text(json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "\n")


def write(today: date | None = None) -> bool:
    """Rewrite docs/ from data/. Returns False (and writes nothing) when the feed has no site."""
    import archive as arch
    from render import FORMS, github_repo

    cfg = load_cfg()
    if not enabled(cfg):
        return False
    shown = shown_grades(cfg)
    fd = cfg["feed"]
    data = ROOT / "data"
    items = json.loads((data / "items.json").read_text()) if (data / "items.json").exists() else []
    runs = json.loads((data / "runs.json").read_text()) if (data / "runs.json").exists() else []
    run_by_day = {r["date"]: r for r in runs}
    last_run = date.fromisoformat(runs[-1]["date"]) if runs else None
    today = max([d for d in (today, last_run) if d], default=date.today())

    days = []
    for i in range(cfg["keep_days"]):
        iso = (today - timedelta(days=i)).isoformat()
        day = _order([_slim(it) for it in items if it.get("run_date") == iso and it.get("grade") in shown])
        run = run_by_day.get(iso)
        if run or day:
            days.append({"date": iso, "screened": run["screened"] if run else None, "items": day})

    mdir = OUT / "data" / "months"
    mdir.mkdir(parents=True, exist_ok=True)
    months, keep = [], set()
    for m in sorted(arch.months_on_disk(), reverse=True):
        its = [_slim(it) for it in arch.load_month(m)["items"] if it.get("grade") in shown]
        its = sorted(_order(its), key=lambda d: d["date"], reverse=True)
        if m == "unknown":
            status = ""
        else:
            start, end = arch.month_bounds(m)
            status = "complete" if arch.covered(start, min(end, today)) else "partial"
        _dump(mdir / f"{m}.json", its)
        keep.add(f"{m}.json")
        months.append({"month": m, "screened": arch.screened_count(m), "selected": len(its),
                       "core": sum(d["grade"] == "core" for d in its), "status": status})
    for f in mdir.glob("*.json"):
        if f.name not in keep:
            f.unlink()

    repo = github_repo()
    branch = os.environ.get("GITHUB_REF_NAME") or "main"
    finding, why = language_text().get("columns") or ("Key finding", "Why it matters")
    feed = {
        "title": fd["title"],
        "description": fd["description"],
        "updated": runs[-1]["at"] if runs else "",
        "timezone": fd["timezone"],
        "repo": repo,
        "rss": f"https://raw.githubusercontent.com/{repo}/{branch}/feed.xml" if repo else "",
        "guide": f"https://github.com/{repo}/blob/{branch}/GUIDE.md" if repo and (ROOT / "GUIDE.md").exists() else "",
        "forms": ({"not_for_me": FORMS["not-for-me"], "more_like_this": FORMS["more-like-this"]}
                  if repo and all(FORMS.values()) else None),
        "columns": [finding, why],
        "grades": shown,
        "keep_days": cfg["keep_days"],
        "days": days,
        "months": months,
    }
    _dump(OUT / "data" / "feed.json", feed)
    shutil.copyfile(PAGE, OUT / "index.html")
    (OUT / ".nojekyll").write_text("")
    return True


if __name__ == "__main__":
    import argparse

    argparse.ArgumentParser(description="Rewrite docs/ (the feed's web page) from data/.").parse_args()
    print("site written to docs/" if write() else "this feed has no site (add `site: true` to config/sources.yaml)")
