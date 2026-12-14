"""Change a feed's settings in config/sources.yaml without touching the rest of the file.

    python <engine>/src/settings.py [--show core,high] [--language Finnish] [--timezone Europe/Helsinki] [--title "..."]

Each option left out keeps its value. Comments and everything else in the file stay as
they are, and the result must still parse before it is written.
"""
from __future__ import annotations

import argparse
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from config import GRADES, ROOT  # noqa: E402


def _set_feed_key(lines: list[str], key: str, value: str) -> None:
    """Set `  key: value` inside the top-level feed: block, adding the block or the key if missing."""
    import yaml

    text = f"  {key}: {yaml.safe_dump(value, default_flow_style=True, allow_unicode=True).strip().removesuffix('...').strip()}"
    start = next((i for i, l in enumerate(lines) if re.match(r"feed:\s*$", l)), None)
    if start is None:
        lines[0:0] = ["feed:", text, ""]
        return
    end = start + 1
    while end < len(lines) and (lines[end].startswith((" ", "\t")) or not lines[end].strip()):
        if re.match(rf"\s+{key}:", lines[end]):
            comment = re.search(r"\s+#.*$", lines[end])
            lines[end] = text + (comment.group(0) if comment else "")
            return
        end += 1
    while end > start + 1 and not lines[end - 1].strip():
        end -= 1
    lines.insert(end, text)


def change(show: list[str] | None = None, **feed: str) -> list[str]:
    """Apply the given settings; returns a line per change made."""
    import yaml

    path = ROOT / "config" / "sources.yaml"
    lines = path.read_text().splitlines()
    done = []
    for key, value in feed.items():
        if value:
            _set_feed_key(lines, key, value)
            done.append(f"{key}: {value}")
    if show:
        bad = [g for g in show if g not in GRADES]
        if bad or "core" not in show:
            raise SystemExit(f"show must list core, then high and medium if wanted; got {show}")
        new = f"show: [{', '.join(show)}]"
        at = next((i for i, l in enumerate(lines) if re.match(r"show:", l)), None)
        if at is not None:
            comment = re.search(r"\s+#.*$", lines[at])
            lines[at] = new + (comment.group(0) if comment else "")
        else:
            after = next((i for i, l in enumerate(lines) if re.match(r"keep_days:", l)), len(lines) - 1)
            lines.insert(after + 1, new)
        done.append(new)
    if done:
        out = "\n".join(lines) + "\n"
        yaml.safe_load(out)                  # refuse to write a file that no longer parses
        path.write_text(out)
    return done


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--show", default="", help="grades to list, e.g. core,high or core,high,medium")
    ap.add_argument("--language", default="")
    ap.add_argument("--timezone", default="")
    ap.add_argument("--title", default="")
    args = ap.parse_args()
    tz_note = ""
    if args.timezone.strip():
        from config import resolve_timezone, timezone_error
        tz, tz_note, tz_suggest = resolve_timezone(args.timezone)
        if not tz:
            sys.exit(timezone_error(args.timezone.strip(), tz_note, tz_suggest))
        args.timezone = tz
    show = [g.strip().lower() for g in re.split(r"[,\s]+", args.show) if g.strip()] or None
    done = change(show, language=args.language.strip(), timezone=args.timezone.strip(), title=args.title.strip())
    done = [f"{d} ({tz_note})" if tz_note and d.startswith("timezone:") else d for d in done]
    report = "## Settings\n\n" + ("\n".join(f"- {d}" for d in done) if done else "Nothing to change.") + "\n"
    print(report)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as f:
            f.write(report)


if __name__ == "__main__":
    main()
