# jobfinder

A personal pipeline that finds new-grad software jobs, uses an LLM to score how well each one fits my resume, and posts them to a Discord forum. Only good matches ping me.

It runs every 15 minutes on my laptop. Each run is one pass: get the newest job postings, save the new ones, then handle each new posting from start to finish.

## How it works

```
 GitHub job lists ──► 1. Get new postings ──► SQLite (which postings exist, which were sent)
                                                   │
                          for each new posting from the last 7 days, one at a time:
                                                   ▼
                      2. Get the description ──► 3. Score it with an LLM ──► 4. Post to Discord
                         (plain download,           (fit 0–100, seniority,       (forum thread with tags;
                          then a real browser)       eligibility flags)           ping only on a match)
```

1. **Get new postings.** Simplify keeps its job list as one large JSON file on GitHub, and new postings are added at the end. Instead of downloading the whole file, jobfinder:
   - asks GitHub whether the file has changed since last time, using its ETag (a fingerprint of the file). About half of runs stop here and download nothing.
   - downloads only the last ~300 KB (about a week of postings) with an HTTP `Range` request, then trims the half-posting at the start so the piece reads as valid JSON.
   - checks that the piece reaches back to postings it already has, so a big batch of new postings can't slip through unnoticed. If it doesn't, it downloads a bigger piece once.
2. **Get the description.** It opens each posting's page and reads the description from the page's structured job data (JSON-LD, the block job sites include for Google Jobs), falling back to [trafilatura](https://trafilatura.readthedocs.io/) to find the main text. If that gives too little text (common on pages built with JavaScript, like Workday), it loads the page in a headless browser with [Playwright](https://playwright.dev/python/).
3. **Score it** *(in progress)*. An LLM compares the description with my resume and returns a 0–100 fit score, the experience level, a one-line reason, and eligibility flags (no sponsorship, US citizenship or clearance required). It also says whether the page was really the job, or a cookie banner, a login page or a closed posting.
4. **Post to Discord** *(planned)*. Each scored posting becomes a forum thread, tagged `match` if it scores high enough. Postings it couldn't read go to separate channels, so problems are easy to spot.

### Design choices

- **Polite by design.** Requests are spaced at least 3 seconds apart, with timeouts. It never tries to get around bot checks or CAPTCHAs: those postings are reported as "couldn't fetch" instead.
- **Failures are sorted, not just logged.** A site that's down for now (`5xx`, `429`, timeouts) is retried next run. A posting that's blocked or gone is reported once. A broken local browser stops the run, instead of wrongly marking every posting as failed.
- **Small database.** SQLite only remembers which postings exist and whether they've been sent. Descriptions and LLM answers live in memory while one posting is handled; Discord is the record.
- **One shape for every source.** Each scraper turns its source's format into the same `Posting` object, so adding a source means writing only a new scraper.

## Status

| Step | What | Status |
|---|---|---|
| 0 | Project setup | done |
| 1 | Get new postings (Simplify), with the ETag and overlap checks | done |
| 2 | Get each posting's description, with the browser fallback | done |
| 3 | Score each posting with an LLM | next |
| 4 | Post to Discord | planned |
| 5 | Run every 15 minutes on its own, with alerts and health checks | planned |
| 6 | More sources (other GitHub job lists, Canada-focused) | planned |

The full plan is in [PLAN.md](PLAN.md) and how each step is built is in [SPEC.md](SPEC.md).

## Running it

Needs Python 3.12 and [uv](https://docs.astral.sh/uv/). Developed inside WSL on Windows.

```bash
uv sync                                   # install dependencies
uv run playwright install chromium        # the headless browser for step 2

uv run jobfinder simplify-test            # download the newest postings and print a summary (saves nothing)
uv run jobfinder collect --dry-run        # get new postings, save nothing
uv run jobfinder collect                  # get new postings and save them to data/jobfinder.db
uv run jobfinder fetch-test --from-db 5   # get descriptions for 5 saved postings and show what came back

uv run pytest                             # tests, using saved copies of real pages (no network)
```

## Project layout

```
src/jobfinder/
  __main__.py          the commands (jobfinder collect, later jobfinder run)
  dev_commands.py      commands for trying one stage by hand on live sites
  models.py            Posting: one job, the same shape from every source
  simplify.py          the scraper for Simplify's job list
  db.py                everything that reads or writes SQLite
  get_posting_text.py  gets each posting's description
  config.py, score.py, prompt.md, discord.py    steps 3 and 4 (not written yet)
tests/                 unit tests; fixtures/ holds saved real pages and data
docs/decisions.md      gotchas and rejected alternatives, by step
```

## Docs

- [PLAN.md](PLAN.md): what each step does and why, in plain English.
- [SPEC.md](SPEC.md): files, functions, settings and measurements for each step.
- [docs/decisions.md](docs/decisions.md): gotchas found along the way, and alternatives we rejected.
- [LATER.md](LATER.md): ideas parked for later.
- [CLAUDE.md](CLAUDE.md): how I work with Claude Code on this project: plan each step, review, then build and verify.
