The steps to build jobfinder, in order, with GitHub repos as the only sources for now. How we work, the design and the code conventions are in `CLAUDE.md`. Parked ideas (ATS collectors, the Discord bot, K3s and more) are in `LATER.md`.

## Step 0: Repo setup

**Task:** Create the Python project with its full layout now, so the structure is decided once. Each file starts as a stub: a one-line note saying what it will hold. The step that fills a file in explains it in detail.

```
jobfinder/
├── src/jobfinder/
│   ├── __main__.py      # commands (run, fetch-test…); run() calls the stages in order
│   ├── models.py        # the Posting dataclass every collector returns
│   ├── simplify.py      # collector for Simplify's listings.json
│   ├── readme_repo.py   # collector for README-table repos (Phase 2)
│   ├── db.py            # SQLite tables, save_new(), lookups for later stages
│   ├── config.py        # loads config.yaml + .env
│   ├── describe.py      # gets each posting's description text
│   ├── score.py         # LLM scoring
│   ├── prompt.md        # the scoring prompt
│   └── discord.py       # forum posts, tags, pings
├── tests/               # tests for normalize_url and the README parser
├── data/                # gitignored: jobfinder.db, logs/, resume
├── docs/sessions/       # gitignored: session notes
├── config.yaml          # settings: users, threshold, model name
├── .env.example         # secret names with no values (.env itself is gitignored)
├── .gitignore           # data/, docs/sessions/, .env, venv, __pycache__
├── pyproject.toml       # project definition and dependencies
├── CLAUDE.md
└── PLAN.md              # loaded through CLAUDE.md
```

- Develop inside WSL, with the repo in the WSL filesystem (not `/mnt/c`, which is much slower). Use `uv` with dependencies in `pyproject.toml`.
- `.gitignore` lists `data/`, `docs/sessions/` and `.env` from the start, so they can never be committed by accident.
- Copy `CLAUDE.md` and `PLAN.md` in from the docs, without their title and date lines.

**Done when:**

- [ ] `python -m jobfinder --help` runs.
- [ ] Every file in the layout exists with its one-line note.
- [ ] The first commit is in, and `git status` stays clean after creating a test file in `data/`.
- [ ] Session notes for this step exist in `docs/sessions/`.

## Phase 1: Simplify to Discord

By the end of Phase 1, new postings from Simplify's New-Grad-Positions repo get scored against your resume and posted to a Discord forum, on a schedule on the laptop.

### Step 1: Simplify collector

Files: `models.py`, `simplify.py`.

**Task:** Write the collector for one source: Simplify's `listings.json` at `https://raw.githubusercontent.com/SimplifyJobs/New-Grad-Positions/dev/.github/scripts/listings.json`, the file their README table is built from. Other sources get their own collectors later, all returning the same `Posting`.

- **Download only the bottom.** New postings are always added at the end of the file. Get the file size with a HEAD request, then download the last ~300 KB (about 400 postings, roughly a week of additions) with `Range: bytes=<size-300000>-<size-1>`. Keep the size as a named constant. A suffix range (`bytes=-N`) returns 501, and gzip doesn't apply to range requests. Never download the whole file.
- **Clean the chunk into valid JSON.** The file is one big list: `[ {...}, {...} ]`. In the chunk, the last posting is complete and followed by the closing `]`, but the first posting is cut off. Drop everything up to the first separator between postings (a `},` followed by the next `{`), put `[` in front, and parse. Do this on the raw bytes, before decoding, so a multi-byte character cut in half at the start is thrown away with the rest. If parsing fails, retry with a bigger chunk.
- **Turn each posting into a `Posting`** (the dataclass in `models.py`), the same shape every collector returns. Required: `source`, `company`, `title`, `normalized_url` (the URL, already normalized; it's the dedupe key). Optional: `location` (Simplify's list joined with `; `), `date_posted` (a UTC date and time, converted from Simplify's Unix time; sources that only give a day store a date), `category`. Skip postings Simplify marks closed (`active: false`) or hidden (`is_visible: false`), and categories listed in a `SKIP_CATEGORIES` constant in `simplify.py` (empty for now).
- **Write `normalize_url()`**, which lowercases the host (not the path), drops known tracking params (`utm_*`, `ref`, `gh_src`, `source`), keeps every other param, and strips the trailing slash.

Print a summary: postings in the chunk, how many are open, counts by category, how many were added out of `date_posted` order, and the newest few postings.

**Done when:**

- [ ] Running it prints the summary, and the top few postings in the README's software section are in the chunk.
- [ ] Cutting the chunk at a few different sizes always parses cleanly.
- [ ] There are unit tests for `normalize_url` on a few real URLs from the file.

### Step 2: Database and dedupe

Files: `db.py`.

**Task:** Add a SQLite database at `data/jobfinder.db` using Python's built-in `sqlite3`. Every run, `db.py` creates its tables only if they don't exist yet (`CREATE TABLE IF NOT EXISTS`): the first run sets them up, and later runs leave them alone.

- **`postings` table:** one row per posting, with the `Posting` fields as columns, `normalized_url` UNIQUE, and `first_seen`. Step 3 adds description columns.
- **`scores` table:** one row per (posting, user), filled in step 4.
- **`save_new(postings)`** inserts postings that aren't in the DB yet and returns only those. New means "`normalized_url` not in the DB". Never use `date_posted` to decide what's new: it's the company's posting date, and Simplify sometimes finds postings months late. Anything about new or old (the 7-day rules, any future cleanup) uses `first_seen`, which the DB sets.

**Only fetch when something changed:**

- **ETag check.** Save the ETag (a fingerprint of the file) in the DB after each download and send it back as `If-None-Match`. A `304 Not Modified` means nothing changed: stop the run there. The file updates about every 30 minutes, so about half of 15-minute runs stop here.
- **Overlap check.** At least one posting in the chunk must already be in the DB. If none is, more was added than the chunk holds (a bulk import, or the laptop was off a long time). Retry once with a bigger chunk (about 1 MB, ~1,300 postings). If there's still no overlap, log a warning and carry on like a first run: save everything, but mark only postings from the last 7 days as needing a score.
- **First run** (empty DB): save every posting in the chunk, but mark only those with `date_posted` in the last 7 days as needing a score. The rest count as already seen.

Checked Nov 30, 2026 against older versions of the file: every new posting over 6 days (240 of 240) landed at the end. Old entries only get edited, deleted (508 in 6 days), or occasionally moved to the end (6 in 6 days), which dedupe already handles.

**Done when:**

- [ ] A second run right after the first reports 0 new.
- [ ] Deleting one row and re-running reports exactly 1 new.
- [ ] A run with the file unchanged gets a 304 and downloads 0 bytes.
- [ ] A run after an update downloads only the bottom chunk, and the overlap check passes.
- [ ] Forcing the overlap check to fail (for example, with a 5 KB chunk) retries with a bigger chunk.

### Step 3: Fetch descriptions

Files: `describe.py`.

**Task:** Get the description text for each new posting, using `trafilatura` (a Python library that downloads a page and pulls out the main text, without running JavaScript). Store it in new columns on `postings`: `description`, `fetch_method` (plain, playwright or failed) and `low_confidence`. Do it in three parts.

**3a. Fetch test, no DB.** Add `jobfinder fetch-test urls.txt`. For each URL, print the text length, the first ~300 characters and whether it would be low confidence. Save the raw HTML and extracted text to `data/fetch-test/`, and print a summary table (URL, site type, length, ok/low). Use 10–15 URLs covering Workday (RBC), Greenhouse, Lever, Ashby, iCIMS and a company-built page like jobs.rbc.com.

**3b. Wire it in.** Run the same fetch on new postings. Use a timeout, a polite delay between requests, and a real User-Agent. If the text is empty or under about 300 characters (usually a page built with JavaScript), set `low_confidence = true` and keep going. 3c retries those pages with Playwright.

**3c. Playwright fallback.** When trafilatura returns empty text or under about 300 characters, load the URL in headless Chromium with Playwright, wait for the main content to appear, then run trafilatura on the rendered HTML. Only the fallback uses the browser. If Playwright also fails, keep `low_confidence = true`.

**Done when:**

- [ ] The fetch test runs on the URL list and writes nothing to the DB.
- [ ] You know roughly what share of URLs trafilatura alone can't read.
- [ ] Rerunning the fetch test with the Playwright fallback shows the Workday URLs now return full text.
- [ ] 3b runs on 20 new postings without crashing, and the log shows a count per method.

### Step 4: LLM scoring

Files: `score.py`, `prompt.md`, `config.py`, `config.yaml`, `.env`.

Fill in `config.yaml` and `config.py`. `config.yaml` has a `users:` list with one user for now: name, resume path (in `data/`), preferences text, webhook env-var name, Discord user ID, ping threshold, and a no-sponsorship score penalty (0 for now), plus the model name. Create `.env` for secrets only: the LLM API key now, the Discord webhook URL in step 6. `.env.example` lists the same keys with no values.

**Task:** For each (posting, user) pair without a score yet, call an LLM API with the user's resume, their preferences, and the posting's title, company, location and description. There's no rule-based filter, so the model judges everything: fit, seniority, field and location. Require structured JSON back:

- `score` (0–100)
- `role_type`
- `level` (intern, new grad, or experienced)
- `location_ok`
- `eligibility_flags` (clearance required, US citizenship required, no sponsorship, TN mentioned), kept separate from the score
- `missing_skills`
- `reason` (one line)

Put the resume and preferences in the cached part of the prompt. Save results to `scores`. Apply the user's no-sponsorship penalty after the model returns, so the penalty can change without re-scoring.

**Done when:**

- [ ] Invalid JSON is retried once, then logged and skipped.
- [ ] The run prints the token count and estimated cost.
- [ ] The API key loads from `.env`, and `.env` isn't in git.

### Step 5: Check the scores

**Task:** Add a command that scores a hand-picked list of posting URLs and prints a table of the results. Pick about 15 that have full descriptions: 5 you'd definitely apply to, 5 you'd definitely skip (including a senior role and a wrong-country role), and 5 borderline. Run it with two models (for example Haiku and Sonnet). Adjust the prompt until the obvious ones come out right, then set the ping threshold and decide the no-sponsorship penalty.

**Done when:**

- [ ] You're happy with the model choice and the threshold, and both are written into `config.yaml`.

### Step 6: Post to Discord

Files: `discord.py`.

**Task:** Post every scored posting, not only matches, to the user's forum-channel webhook with `thread_name` = "Company – Title (score)". The message body has the score, reason, location, eligibility flags and the link. Add forum tags with `applied_tags` (create the tags in the channel first): `match` or `below threshold`, the source, `no sponsorship` and `clearance`. Filtering the forum by the `match` tag then shows only matches. Ping (`<@USER_ID>` with `allowed_mentions`) only on `match`, and never for postings flagged clearance or citizenship required. Respect Discord rate limits: stay under 5 posts per 2 seconds and honor `429 retry_after`. Record a `posted_at` time in `scores` so nothing gets posted twice.

**Done when:**

- [ ] Test posts show up as forum threads with the right tags.
- [ ] Filtering the forum by `match` shows only matches.
- [ ] Matches ping you and everything else doesn't.
- [ ] A high-scoring posting flagged clearance posts but doesn't ping.
- [ ] Re-running doesn't post duplicates.

### Step 7: Run on a schedule on the laptop

Files: `__main__.py`.

**Task:** Add `jobfinder run`, which runs every collector in a `COLLECTORS` list (just `simplify.fetch` for now), saves what they return with `db.save_new`, then runs describe, score and Discord once on all new postings. Use a lock file so two runs never overlap. Log to `data/logs/` with rotation. Schedule it every 15 minutes with Windows Task Scheduler running `wsl.exe` with the run script, which starts WSL if it isn't running. Cron inside WSL only fires while WSL is up, and WSL shuts down when idle. Runs missed while the laptop is asleep are fine, since the next run catches up.

Add a basic health check. If a collector errors or parses 0 postings from its download, post to a separate alerts webhook. At the end of each run, ping a free check-in service such as healthchecks.io, which emails you if the pings stop, because a run that never started can't report itself.

**Done when:**

- [ ] It runs on its own for 2–3 days and new posts show up without you doing anything.
- [ ] Breaking the Simplify URL on purpose posts an alert, and disabling the scheduled task triggers a healthchecks.io email.

## Phase 2: README-table repos

Add other GitHub job repos, mainly Canada-focused ones, that only publish a markdown table. Only collecting is new: saving, describing, scoring and posting run unchanged.

### Step 8: README collector

Files: `readme_repo.py`.

**Task:** Write a generic README-table collector. It downloads the repo's `README.md` (one raw file, with the ETag check, never the whole repo), finds the table rows, splits on `|`, and pulls the link out of the apply-button markdown. Newest postings are at the top and there's an Age column: keep only rows aged 7 days or less. Handle the common repo quirks: `↳` rows that mean "same company as above", locations spread across `<details>` or `<br>`, and closed postings marked with 🔒. Each repo gets one entry in a `collectors:` list in `config.yaml`, or a small subclass if its table is unusual, and gets added to `COLLECTORS`.

**Done when:**

- [ ] One Canada repo is added, and its postings show up in the DB with the right source.
- [ ] Postings already seen from Simplify are recognized as duplicates and aren't scored again.

### Step 9: Add more repos

**Task:** Add 2–3 more repos (Canada ones, plus a US one with an international section).

**Done when:**

- [ ] Each repo has a test that uses a saved copy of its README.
- [ ] A changed README format causes a logged error, not a crash.
