"""Where a feed lives and what it is called.

The engine holds code only. A feed (config/, data/, archive/, README.md) is a
separate directory: TRAWL_HOME if set, else the current directory. The reusable
workflows set TRAWL_HOME to the calling repository's checkout.
"""
from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(os.environ.get("TRAWL_HOME") or Path.cwd()).resolve()

# The template's profile carries this line until Set up replaces it; runs skip such a feed.
PLACEHOLDER = "<!-- trawl:placeholder -->"

FEED_DEFAULTS = {
    "title": "trawl",
    "description": "New papers screened daily against config/profile.md.",
    "timezone": "UTC",       # the feed's day starts at midnight here
    "language": "en",        # en, or a language name (Finnish, Chinese) for the written lines
}


def load_cfg() -> dict:
    import yaml

    f = ROOT / "config" / "sources.yaml"
    if not f.exists():
        raise SystemExit(f"no {f}: set TRAWL_HOME to the feed's directory, or run from it")
    cfg = yaml.safe_load(f.read_text())
    cfg["feed"] = {**FEED_DEFAULTS, **(cfg.get("feed") or {})}
    return cfg


GRADES = ("core", "high", "medium")


def shown_grades(cfg: dict) -> list[str]:
    """The grades a feed lists, from `show` in sources.yaml; Core and High unless it says otherwise.

    Core and High are always graded and kept; `show` only decides what is listed, so it
    can be changed back and forth. Medium is graded only while `show` includes it.
    """
    show = [g for g in (cfg.get("show") or ["core", "high"]) if g in GRADES]
    return show or ["core", "high"]


def language_text() -> dict:
    """The feed's own wording for its language (config/language.yaml), or {} to use the engine's English."""
    f = ROOT / "config" / "language.yaml"
    if not f.exists():
        return {}
    import yaml
    return yaml.safe_load(f.read_text()) or {}


def is_placeholder() -> bool:
    f = ROOT / "config" / "profile.md"
    return f.exists() and PLACEHOLDER in f.read_text()


def feed() -> dict:
    return load_cfg()["feed"]
