# trawl-engine rules

Scope: this repository. trawl-engine is the code behind every trawl feed: it
fetches new papers, grades them with the Claude API against a feed's
`config/profile.md`, and writes the keepers to that feed's `README.md` and
`archive/`. It holds code and reusable workflows only. Each feed is its own
repository that calls the workflows here; `marveloushaotian/trawl` is
Haotian's feed and the first one.

## Layout

    src/config.py            where the feed lives (TRAWL_HOME, else the current directory); also
                             reads a timezone typed as a city, country or UTC offset
                             and the `feed:` defaults: title, description, timezone, language
    src/fetch.py             bioRxiv/medRxiv, Crossref and PubMed E-utilities
    src/screen.py            two-stage grading: the screen model grades in batches of 20,
                             the write model sets the final grade and writes the two lines
    src/run.py               daily entry point; owns should_run(), the due-or-not rule
    src/backfill.py          screen one past calendar month: --month YYYY-MM
    src/archive.py           the per-month store, coverage, audit, and rendering
    src/render.py            README, its table rows, the optional Zotero mark, and feed.xml (RSS)
    src/webpage.py           docs/: the feed's web page for GitHub Pages (`site: true`), rewritten
                             with archive/ on every rebuild; web/index.html is the page itself
    src/evaluate.py          re-score a feed's eval/cases.tsv against any profile version
    src/months.py            expand "2025-11..2026-08" into a month list
    src/zotero.py            optional: read a local Zotero library for the "in Zotero"
                             mark and a recall measure (runs where the library is)
    src/make_cases.py        optional: rebuild a feed's eval/cases.tsv from its Zotero marks
    src/setup.py             a new feed's profile and sources from a paragraph: Claude drafts,
                             Crossref and the NLM catalog resolve every journal, PubMed
                             checks the queries
    src/journals.py          journal name -> {ta, issn}, through typos and abbreviations (NLM spell
                             check, then the closest title; several close ones are listed, not
                             guessed); adds and removes journals in a feed's sources.yaml
    src/papers.py            papers from what a reader pastes: links, DOIs, PMIDs, PMCIDs or titles
    src/issues.py            acts on a feed's issue forms (set up, feedback, settings, journals,
                             undo, backfill) and answers in the issue; owner and collaborators only
    src/settings.py          change show, language, timezone or title in sources.yaml in place
    src/tune.py              a profile change from the reader's feedback, kept only if grading
                             recent listed and rejected papers shows it does not flood the list
    .github/workflows/       daily, backfill, evaluate, setup, journals, tune, issue — all workflow_call

New feeds start from `marveloushaotian/trawl-feed-template`: placeholder config,
caller workflows, and `GUIDE.md` (also its README until the first run renders the
feed). A feed whose `config/profile.md` still holds `<!-- trawl:placeholder -->`
is skipped by every run.

A feed holds `config/profile.md`, `config/sources.yaml`, `data/`, `archive/`,
`README.md`, and caller workflows of about fifteen lines each.

## The engine carries no one's research

- Selection criteria live only in a feed's `config/profile.md`. Nothing here
  names a field, a journal or a person. The instructions in `screen.py` say what
  to return, not what to select.
- `screen.TEXT` holds those instructions, in English. A feed whose
  `config/language.yaml` gives the same keys in its own language uses those
  instead, along with its two column headers; any other `feed.language` uses the
  English text and asks for the two written lines in that language. Haotian's feed
  keeps its Chinese wording there, so changing that wording is a change to his
  feed, evaluated there.
- Everything in this repository and in `trawl-feed-template` is in English: they
  are shared with international colleagues. A feed's own language lives only in
  that feed.
- Every feed calls `@main`, so a push here reaches every feed at its next run.
  Check a change against a feed (`TRAWL_HOME=<feed> python src/run.py
  --render-only`, and a `dry_run` dispatch) before pushing.

## Writes and commits

- A run writes **only** its own month files under `data/archive/months/` and
  `data/archive/screened/`. Everything else — picks, coverage, the rendered
  `archive/*.md` and its index — is derived from those by `archive.rebuild()`.
- Two runs can therefore never touch the same file, which is what makes the
  commit sequence safe. Every workflow commits in this order: stage only the
  per-month files, commit, `git checkout -- .` to drop rendered files, fetch,
  rebase (cannot conflict), re-run `archive.py --rebuild`, `git add archive/`,
  amend, push; on failure `git rebase --abort` and retry up to three times. Do
  not replace this with `git pull --rebase` — a conflict there leaves unmerged
  files and every later retry fails with "Pulling is not possible".
- The feed's checkout passes `ref: github.ref_name`, the branch tip. The default
  checks out the SHA at dispatch time, so a matrix of months would all start
  from one stale snapshot and every commit after the first would conflict.
- The engine is checked out into `.trawl-engine/` inside the feed's workspace.
  Commits stage explicit paths only, so it never enters a feed's history.

## Never pay to grade a paper twice

- `coverage` is derived from the months' `covered` ranges. `backfill.py
  --month` screens only the days inside the month that no run has covered, so
  re-running a finished month costs nothing and is safe.
- `archive.screened_index()` reads the per-month audit TSVs and gives
  paper-level protection, which the 60-day `data/screened.tsv` cannot. Keep
  both: the ledger catches same-week repeats, the index catches everything else.
- `--replace` fetches a whole month again, ignoring coverage, but still skips
  every paper in `screened_index()`: it pays only for papers no run has graded,
  which makes it the way to recover what a fetch bug dropped. Grading a paper a
  second time on purpose means removing its audit row first.

## Dates

- A paper's `date` decides which month it is filed under, and `backfill.py`
  drops any candidate dated outside the month it is screening. Crossref is
  queried by DOI registration (`created`), so its records are dated the earlier
  of `published-online` and `created`, never the print or issue date: ASM
  journals deposit no online date, and their issue date falls a month or two
  later, outside the window the paper was fetched in. The issue date wins only
  when it is more than 180 days earlier than that: ASM deposited its whole
  back catalogue again on 2020-01-01, and those DOIs are old papers.

## When a run is due

- `run.py::should_run()` is the only place the rule lives. Once per local day
  (`feed.timezone`), at whatever hour a trigger arrives, never within
  `MIN_GAP_HOURS` (6) of the previous run. The gap stops a late-evening run and
  one just after midnight from splitting a day's papers across two near-empty
  lists.
- The rule was once duplicated in a workflow gate step. It drifted, the
  workflow passed and `run.py` refused, and two days of lists were silently
  skipped. Do not reintroduce a gate step.
- GitHub delays scheduled runs by hours and drops most of a high-frequency
  cron, so feeds ask for `17 * * * *` and let whichever trigger arrives first do
  the work; every other trigger exits in seconds.

## Conventions

- Single `main` branch, no feature branches, no pull requests. Commit and push
  straight to `main`, author "Haotian Zheng", never a `Co-Authored-By` trailer.
- The repository is public. It holds code only: no keys, no feed data.
