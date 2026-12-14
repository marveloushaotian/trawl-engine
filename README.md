# trawl-engine

A daily literature feed that reads new papers for you. Every day it collects new
preprints (bioRxiv, medRxiv) and journal articles (Crossref, PubMed), has Claude
grade each abstract against a description of your research that you write, and
publishes the few worth reading as a table in your repository's README, with a
one-line finding and a one-line reason for each. Everything it ever selects is
also kept in a month-by-month archive.

This repository is the engine. Your feed is a separate GitHub repository that
holds your research description and your results; it runs the engine through
GitHub Actions, so nothing runs on your computer.

## How a feed uses it

A feed repository contains:

    config/profile.md      your research and what counts as Core / High — in your own words
    config/sources.yaml    where to look: journals, bioRxiv categories, keywords, models
    .github/workflows/     three short files that call this engine
    README.md, archive/    written by the runs
    data/                  written by the runs

and one repository secret, `ANTHROPIC_API_KEY`. `NCBI_API_KEY` is optional
(it raises PubMed's rate limit).

The daily caller looks like this:

```yaml
name: daily
on:
  schedule:
    - cron: "17 * * * *"      # hourly; the engine runs once per local day
  workflow_dispatch:
    inputs:
      dry_run: { description: "Run everything, commit nothing", type: boolean, default: false }
permissions:
  contents: write
concurrency:
  group: trawl-daily
  cancel-in-progress: false
jobs:
  run:
    uses: marveloushaotian/trawl-engine/.github/workflows/daily.yml@main
    with:
      scheduled: ${{ github.event_name == 'schedule' }}
      dry_run: ${{ github.event.inputs.dry_run == 'true' }}
    secrets: inherit
```

`backfill.yml` (screen past months into the archive) and `evaluate.yml`
(score a fixed case set against your profile, to test a rule change) are called
the same way, as are `setup.yml` (draft a new feed's config from a paragraph) and
`journals.yml` (add journals by name) `tune.yml` (change the profile from
feedback, checked by grading recent papers with both profiles) and `issue.yml`
(the same actions from issue forms, answered in the issue; see `trawl-feed-template`); their inputs are listed at the top of each
file. Every run writes `feed.xml`, an RSS feed of the papers listed in README. With
`site: true` in `config/sources.yaml` it also writes `docs/`, a web page with the recent
days and the whole archive, for GitHub Pages (Deploy from a branch, `main`, `/docs`).

## `config/sources.yaml`

```yaml
feed:
  title: My feed
  description: New papers on <your topic>, screened daily
  timezone: Europe/Helsinki   # when your day starts
  language: en                # en, or a language name (Finnish, Chinese) for the two written lines

window_days: 3        # look back this many days
max_age_days: 60      # skip papers published longer ago than this
max_candidates: 900   # cap on abstracts graded per run
keep_days: 14         # days shown in README
show: [core, high]    # grades listed: core, high, medium (medium is graded only while listed)

models:
  screen: claude-haiku-5-5    # grades every abstract
  write: claude-sonnet-5-5    # confirms Core/High and writes the two lines

biorxiv_categories: [...]     # every new preprint in these is graded
journals_all: [...]           # {ta: "mBio", issn: [2150-7511]}: every article graded
journals_filtered: [...]      # broad journals: only articles matching topic_terms
topic_terms: [...]            # prefix match on title/abstract, for journals_filtered
topic_filter: "..."           # the same filter as a PubMed query
keyword_sets: {...}           # searched across all of PubMed and medRxiv
```

## `config/language.yaml` (optional)

The instructions that tell Claude what to return are English. A feed in another
language works without this file: the two written lines come out in that language.
To word the instructions themselves in the feed's language, give the keys of
`screen.TEXT["en"]` here, plus `columns: [<finding header>, <reason header>]`.

## Cost

About $0.0002 per paper graded: a daily run costs a few cents, a backfilled
month about $1. A paper is never graded twice.

## Running locally

From the feed's directory, with `pip install -r <engine>/requirements.txt`:

```bash
python <engine>/src/run.py --render-only        # rebuild README from data/, no API calls
ANTHROPIC_API_KEY=... python <engine>/src/run.py --window-days 3   # a real run; commits nothing
```

Or set `TRAWL_HOME` to the feed's directory and run from anywhere.
