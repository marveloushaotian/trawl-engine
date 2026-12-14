"""Act on a feed's issue forms: the point-and-click way to run and change a feed.

The template's issue forms (.github/ISSUE_TEMPLATE) each start with a field whose label
names the action; this script reads the opened issue, does the action, commits what
changed, answers in the issue and closes it. Paper feedback ("not for me", "more like
this") stays open until it is applied: with MODE=apply (the weekly run, or the
"Apply my feedback" form) all open feedback goes into one Tune.

Run by the engine's issue.yml. Only issues opened by the repository's owner or
collaborators reach it (checked again here), because every action may spend the key.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import time
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from config import ROOT  # noqa: E402

SRC = Path(__file__).resolve().parent
ALLOWED = {"OWNER", "MEMBER", "COLLABORATOR"}

# the label of each form's first field -> what the form asks for
KINDS = {
    "your research": "setup",
    "paper you do not want": "unwanted",
    "paper you want more of": "wanted",
    "anything to add to your feedback": "apply",
    "journal names": "journals",
    "journals to remove": "remove",
    "papers to list": "settings",
    "undo the last tune": "undo",
    "months to backfill": "backfill",
}


# ---------------------------------------------------------------- reading a form

def parse(body: str) -> tuple[str, dict[str, str]]:
    """(kind, {label: value}) from an issue form's body; kind is '' for any other issue."""
    fields: dict[str, str] = {}
    for part in re.split(r"(?m)^### ", body or "")[1:]:
        label, _, value = part.partition("\n")
        value = value.strip()
        fields[label.strip().lower()] = "" if value == "_No response_" else value
    first = next(iter(fields), "")
    return next((v for k, v in KINDS.items() if first.startswith(k)), ""), fields


def ticked(value: str) -> bool:
    return bool(re.search(r"- \[[xX]\]", value or ""))


def field(fields: dict[str, str], start: str) -> str:
    return next((v for k, v in fields.items() if k.startswith(start)), "")


# ---------------------------------------------------------------- GitHub and git

def sh(*cmd: str, check: bool = True, env: dict | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, cwd=ROOT, check=check, text=True, capture_output=True,
                          env={**os.environ, **(env or {})})


def comment(number: str | int, text: str) -> None:
    with tempfile.NamedTemporaryFile("w", suffix=".md", delete=False) as f:
        f.write(text[:60000])
    sh("gh", "issue", "comment", str(number), "--body-file", f.name)


def close(number: str | int, reason: str = "completed") -> None:
    sh("gh", "issue", "close", str(number), "--reason", reason, check=False)


def run_url() -> str:
    return f"{os.environ.get('GITHUB_SERVER_URL', 'https://github.com')}/{os.environ.get('GITHUB_REPOSITORY', '')}" \
           f"/actions/runs/{os.environ.get('GITHUB_RUN_ID', '')}"


def form_url(template: str) -> str:
    return f"https://github.com/{os.environ.get('GITHUB_REPOSITORY', '')}/issues/new?template={template}"


def commit_push(paths: list[str], message: str, body: str = "") -> bool:
    """Commit the given paths if they changed and push, rebasing on a moved branch."""
    sh("git", "add", *[p for p in paths if (ROOT / p).exists()])
    if sh("git", "diff", "--cached", "--quiet", check=False).returncode == 0:
        return False
    sh("git", "commit", "-q", "-m", message, *(["-m", body] if body else []))
    branch = os.environ.get("GITHUB_REF_NAME", "main")
    for i in range(3):
        sh("git", "fetch", "-q", "origin", branch)
        if sh("git", "rebase", "-q", f"origin/{branch}", check=False).returncode == 0 and \
                sh("git", "push", "-q", "origin", f"HEAD:{branch}", check=False).returncode == 0:
            return True
        sh("git", "rebase", "--abort", check=False)
        time.sleep((i + 1) * 15)
    raise RuntimeError("could not push")


def set_output(key: str, value: str) -> None:
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a") as f:
            f.write(f"{key}={value}\n")


def run_script(name: str, *args: str) -> tuple[int, str, dict[str, str]]:
    """Run an engine script; (exit code, its report or error, its step outputs)."""
    with tempfile.TemporaryDirectory() as d:
        summary, outputs = Path(d) / "summary.md", Path(d) / "outputs"
        summary.touch(); outputs.touch()
        p = subprocess.run([sys.executable, str(SRC / name), *args], cwd=ROOT, text=True, capture_output=True,
                           env={**os.environ, "GITHUB_STEP_SUMMARY": str(summary), "GITHUB_OUTPUT": str(outputs)})
        print(p.stdout[-5000:]); print(p.stderr[-5000:], file=sys.stderr)
        report = summary.read_text()
        outs = dict(l.split("=", 1) for l in outputs.read_text().splitlines() if "=" in l)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as f:
            f.write(report + "\n")
    if p.returncode != 0:
        err = (p.stderr.strip().splitlines() or ["(no message)"])[-1]
        return p.returncode, f"**This did not work:** {err}\n\nDetails: {run_url()}", outs
    return 0, report, outs


def render_again() -> None:
    """Rebuild README, feed.xml and the archive after a change to what is listed."""
    if (ROOT / "data" / "items.json").exists():
        subprocess.run([sys.executable, str(SRC / "run.py"), "--render-only"], cwd=ROOT, check=True)
        subprocess.run([sys.executable, str(SRC / "archive.py"), "--rebuild"], cwd=ROOT, check=True)


# ---------------------------------------------------------------- actions

NO_KEY = ("**No API key yet.** Add an `ANTHROPIC_API_KEY` secret to this repository (Settings > Secrets "
          "and variables > Actions > New repository secret), then open this form again.")


def do_setup(n: str, f: dict[str, str]) -> None:
    if not os.environ.get("ANTHROPIC_API_KEY"):
        comment(n, NO_KEY)
        return
    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False) as d:
        d.write(field(f, "your research"))
    rc, report, _ = run_script(
        "setup.py", "--description-file", d.name,
        "--examples", field(f, "papers you would always"),
        "--journals", "; ".join(x.strip() for x in re.split(r"[;\n]", field(f, "journals")) if x.strip()),
        "--language", field(f, "language") or "en",
        "--timezone", field(f, "timezone") or "UTC",
        "--title", field(f, "feed title"),
        *(["--overwrite"] if ticked(field(f, "replace")) else []))
    if rc == 0:
        commit_push(["config"], "Set up the feed from a description")
        set_output("first_run", "true")
        report += ("\nA first screen of the last seven days is running now; the list appears on the "
                   "repository's front page in about ten minutes.\n")
        repo = os.environ.get("GITHUB_REPOSITORY", "")
        if repo:
            from webpage import site_url
            report += (f"\n**To read it as a web page**, turn on GitHub Pages once: "
                       f"[Settings > Pages](https://github.com/{repo}/settings/pages), *Deploy from a branch*, "
                       f"branch `main`, folder `/docs`, Save. The page is then at {site_url(repo)} "
                       "(after the first screen is done). Anyone with that address can read it.\n")
    comment(n, report)
    if rc == 0:
        close(n)


def feedback(n: str, kind: str) -> None:
    waiting = len(open_feedback())
    comment(n, f"Noted. {waiting} paper(s) of feedback are waiting. They are applied together every Monday, "
               f"or now with [Apply my feedback]({form_url('4-apply-feedback.yml')}). "
               "This issue closes when they are.")


def open_feedback() -> list[tuple[str, str, dict[str, str]]]:
    """(number, kind, fields) for open feedback issues by the owner or by whoever started this run."""
    out = sh("gh", "issue", "list", "--state", "open", "--limit", "300",
             "--json", "number,body,author").stdout
    who = {os.environ.get("GITHUB_REPOSITORY_OWNER", ""), os.environ.get("GITHUB_ACTOR", "")}
    found = []
    for it in json.loads(out or "[]"):
        kind, fields = parse(it.get("body", ""))
        if kind in ("unwanted", "wanted") and (it.get("author") or {}).get("login") in who:
            found.append((str(it["number"]), kind, fields))
    return found


def do_apply(n: str | None, f: dict[str, str]) -> None:
    if not os.environ.get("ANTHROPIC_API_KEY"):
        if n:
            comment(n, NO_KEY)
        return
    fb = open_feedback()
    extra = field(f, "anything to add")
    if not fb and not extra:
        if n:
            comment(n, "There is no open feedback to apply.")
            close(n, "not planned")
        return
    unwanted = "\n".join(field(x, "paper you do not") for _, k, x in fb if k == "unwanted")
    missed = "\n".join(field(x, "paper you want more") for _, k, x in fb if k == "wanted")
    notes = [f"- {'Not for me' if k == 'unwanted' else 'More like this'}: "
             f"{field(x, 'paper')} {('— ' + field(x, 'why')) if field(x, 'why') else ''}" for _, k, x in fb]
    note = "\n".join(([extra] if extra else []) + notes)
    rc, report, outs = run_script("tune.py", "--unwanted", unwanted, "--missed", missed, "--note", note,
                                  *(["--apply-anyway"] if ticked(field(f, "options")) else []))
    applied = rc == 0 and outs.get("applied") == "true"
    if applied:
        commit_push(["config/profile.md"], "Tune the profile from feedback", outs.get("summary", ""))
    if n:
        comment(n, report)
        close(n)
        where = f"#{n}"
    else:
        with tempfile.NamedTemporaryFile("w", suffix=".md", delete=False) as d:
            d.write(report[:60000])
        url = sh("gh", "issue", "create", "--title", f"Weekly tune, {date.today().isoformat()}",
                 "--body-file", d.name).stdout.strip()
        close(url.rsplit("/", 1)[-1])
        where = url
    for m, _, _ in fb:
        if rc != 0:
            continue                                   # a failed run leaves the feedback waiting
        if applied:
            comment(m, f"Applied in {where}.")
            close(m)
        else:
            comment(m, f"Not applied yet: the change failed a check ({where}). This stays open and is tried again "
                       "with the next feedback; close it to drop it.")


def do_journals(n: str, f: dict[str, str]) -> None:
    names = "; ".join(x.strip() for x in re.split(r"[;\n]", field(f, "journal names")) if x.strip())
    rc, report, _ = run_script("journals.py", "--add", names,
                               *(["--filtered"] if ticked(field(f, "broad")) else []))
    added = re.findall(r"(?m)^- (.+?) \(\d{4}-", report) if rc == 0 else []
    if added:
        commit_push(["config/sources.yaml"], "Add journals", "; ".join(added))
        report += "\nThey are searched from the next daily run on.\n"
    comment(n, report)
    close(n)


def do_remove(n: str, f: dict[str, str]) -> None:
    names = "; ".join(x.strip() for x in re.split(r"[;\n]", field(f, "journals to remove")) if x.strip())
    rc, report, _ = run_script("journals.py", "--remove", names)
    removed = re.findall(r"(?m)^- (?!\*\*)(.+?)(?: \(read “|$)", report) if rc == 0 else []
    if removed:
        commit_push(["config/sources.yaml"], "Remove journals", "; ".join(removed))
        report += "\nThey are no longer searched from the next daily run on.\n"
    comment(n, report)
    close(n)


def do_settings(n: str, f: dict[str, str]) -> None:
    choice = field(f, "papers to list").lower()
    show = {"core only": "core", "core and high": "core,high", "core, high and medium": "core,high,medium"}
    show_arg = next((v for k, v in show.items() if choice.startswith(k)), "")
    rc, report, _ = run_script("settings.py", "--show", show_arg, "--language", field(f, "language"),
                               "--timezone", field(f, "timezone"), "--title", field(f, "feed title"))
    if rc == 0:
        render_again()
        commit_push(["config/sources.yaml", "README.md", "feed.xml", "archive", "docs"], "Change the feed's settings")
    comment(n, report)
    close(n)


def do_undo(n: str, f: dict[str, str]) -> None:
    c = sh("git", "log", "-1", "--format=%H", "--grep=^Tune the profile", "--", "config/profile.md").stdout.strip()
    if not c:
        comment(n, "There is no Tune to undo.")
        close(n, "not planned")
        return
    sh("git", "checkout", f"{c}^", "--", "config/profile.md")
    what = sh("git", "log", "-1", "--format=%s (%cs)", c).stdout.strip()
    done = commit_push(["config/profile.md"], "Undo the last Tune of the profile")
    comment(n, f"Put back the profile from before: {what}." if done else "The profile was already as it was before the last Tune.")
    close(n)


def do_backfill(n: str, f: dict[str, str]) -> None:
    months = field(f, "months to backfill").strip()
    p = subprocess.run([sys.executable, str(SRC / "months.py"), months], text=True, capture_output=True)
    if p.returncode != 0:
        comment(n, f"Could not read the months {months!r}: write them like 2026-09, 2026-08,2026-09 or 2025-11..2026-08.")
        close(n, "not planned")
        return
    count = len(json.loads(p.stdout))
    set_output("backfill_months", months)
    set_output("backfill_replace", "true" if ticked(field(f, "options")) else "false")
    comment(n, f"Backfilling {count} month(s), one after another, at about $1 a month. Each lands in the "
               f"archive as it finishes. Progress: {run_url()}")
    close(n)


def main() -> None:
    sh("git", "config", "user.name", os.environ.get("GIT_NAME") or "github-actions[bot]")
    sh("git", "config", "user.email", os.environ.get("GIT_EMAIL") or "41898282+github-actions[bot]@users.noreply.github.com")
    mode = os.environ.get("MODE", "issue")
    if mode == "apply":
        do_apply(None, {})
        return
    if os.environ.get("AUTHOR_ASSOCIATION") not in ALLOWED:
        print("Issue not opened by the owner or a collaborator: nothing done.")
        return
    n = os.environ["ISSUE_NUMBER"]
    kind, fields = parse(os.environ.get("ISSUE_BODY", ""))
    if not kind:
        print("Not a trawl form: nothing done.")
        return
    {"setup": do_setup, "apply": do_apply, "journals": do_journals, "remove": do_remove, "settings": do_settings,
     "undo": do_undo, "backfill": do_backfill}.get(kind, lambda n, f: feedback(n, kind))(n, fields)


if __name__ == "__main__":
    main()
