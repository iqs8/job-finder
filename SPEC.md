A record of how each step in `PLAN.md` was built: the files, the functions, the order they're called in, the numbers we chose, the database tables, and what we measured. Read the step in `PLAN.md` first; this assumes you have. For steps not built yet, it's the planned build, and it's updated to match the code once the step is done. Same step numbers as `PLAN.md`; steps built in parts (1a, 1b…) have one section per part. Mostly a reference for the agent, and for when you want the details.

Each step has:

- **Files:** the files it adds or changes.
- **What gets built:** each function, what it does, and its kind. **Pipeline** means `run()` uses it. **Real command** means a command that changes things (saves to the DB, posts to Discord). **Dev command** means a command you run by hand to try a stage; it never changes anything. **Test** means it's in `tests/` and runs with `uv run pytest`.
- **How it runs:** the order things are called in.
- **Settings:** the numbers and lists at the top of each file, and why we chose them.
- **Details:** the fiddly parts, gotchas, and measurements.

Function names starting with `_` (like `_head()`) are helpers used only inside their own file. The full list of functions per file is in the code map (`docs/notes/code-map.md`).

## Step 0: Repo setup

**Files:** the whole layout in `PLAN.md` Step 0, each file starting as a stub (a one-line note saying what it will hold).

- Develop inside WSL, with the repo in the WSL filesystem (not `/mnt/c`, which is much slower).
- `uv` manages Python and the libraries; they're listed in `pyproject.toml`. `uv run jobfinder <command>` and `uv run python -m jobfinder <command>` both start `__main__.py`.
- `.gitignore` lists `data/`, `docs/sessions/`, `docs/notes/`, `.env`, `config.yaml`, the virtual environment and `__pycache__` from the start, so they can never be committed by accident.
- `CLAUDE.md` loads `PLAN.md` and `SPEC.md` into every Claude Code session.

## Step 1: Get new postings

### 1a: Download and read

**Files:** `models.py`, `simplify.py`, `dev_commands.py`, `tests/test_simplify.py`.

Builds `PLAN.md` 1.2 and 1.4 (without saving), plus asking for the file size in 1.1.

**What gets built:**

| File | Function | Kind | What it does |
|---|---|---|---|
| `models.py` | `Posting` | pipeline | the data model: `source`, `company`, `title`, `normalized_url`, `location`, `date_posted`, `category` (a Python dataclass: a class that's just named fields) |
| `simplify.py` | `fetch()` | pipeline | **the one function the rest of the program calls.** Download → valid JSON → `Posting`s. (1b adds the ETag and overlap checks.) |
| `simplify.py` | `fetch_raw()` | pipeline | asks the size, downloads the end, makes it valid JSON, retries once with a bigger piece if it doesn't parse. Returns a `Download`: Simplify's own entries, the ETag and the bytes downloaded |
| `simplify.py` | `parse_chunk()` | pipeline | the cut from `PLAN.md` 1.2: drops the half posting, adds `[`, parses |
| `simplify.py` | `to_postings()`, `to_posting()` | pipeline | Simplify entries → `Posting`s. `to_posting()` returns nothing for closed, hidden or skipped-category entries |
| `simplify.py` | `is_open()` | pipeline | `active` and `is_visible` both true |
| `simplify.py` | `normalize_url()` | pipeline | cleans up a link (`PLAN.md` 1.4) |
| `dev_commands.py` | `simplify_test()` | dev command | `jobfinder simplify-test [--chunk-bytes N]`: downloads the piece and prints a summary. No DB |
| `tests/test_simplify.py` | | test | `normalize_url` on real links; `parse_chunk` cut at many sizes; `to_posting` |

**How it runs:**

```
fetch()
 ├─ fetch_raw()
 │   └─ _download()
 │       ├─ _head()            HEAD request: file size (and, from 1b, the ETag)
 │       ├─ _download_tail()   Range request for the last CHUNK_BYTES
 │       └─ parse_chunk()      the cut, then json.loads
 └─ to_postings()
     └─ to_posting()           for each entry; skips closed, hidden, SKIP_CATEGORIES
         ├─ is_open()
         └─ normalize_url()
```

**Settings (`simplify.py`):**

- `URL`: `https://raw.githubusercontent.com/SimplifyJobs/New-Grad-Positions/dev/.github/scripts/listings.json`.
- `CHUNK_BYTES = 300_000`: about 400 postings, roughly a week of additions.
- `TIMEOUT_SECONDS`, and an honest `USER_AGENT` that says it's a jobfinder script (GitHub is fine with bots; job sites in Step 2 aren't).
- `TRACKING_PARAMS` (`ref`, `gh_src`, `source`), plus anything starting with `utm_`.
- `SKIP_CATEGORIES`: empty for now.

**Details:**

- The Range header is `Range: bytes=<size-300000>-<size-1>`. A suffix range (`bytes=-300000`) gets `501`. gzip doesn't apply to range requests.
- `parse_chunk()` works on the raw bytes, before decoding to text, so a multi-byte character cut in half at the start is thrown away with the rest. The separator it looks for is `},` then `{`, with any spaces or line breaks between (the real file is pretty-printed).
- `date_posted`: Simplify gives a Unix timestamp, converted to a UTC `datetime`. Sources that only give a day use midnight UTC.
- `location`: Simplify's `locations` list joined with `; `.
- Why a `Posting` (`PLAN.md` 1.4): the same job in its three forms.

  | Where the job is | Company | Date posted |
  |---|---|---|
  | Simplify's entry (a dict) | `entry["company_name"]` | `1796083200` (seconds since 1970) |
  | a full DB row (a tuple, in column order) | `row[3]` | `"2026-12-10 14:00"` (text) |
  | a `Posting` | `posting.company` | a UTC `datetime` |

  `save_new()` writes a `Posting`'s values with `INSERT OR IGNORE … VALUES (?, ?, …)`; `to_process()` builds `Posting`s back from `SELECT` rows.
- `normalize_url()`: lowercases the host only (not the path), drops `utm_*`, `ref`, `gh_src` and `source`, keeps every other parameter, strips a trailing `/`.
- `simplify-test` prints: entries in the piece, how many are open, counts by category, how many were added out of `date_posted` order, and the newest few.

### 1b: The database, the ETag and overlap checks

**Files:** `db.py`, `simplify.py`, `__main__.py`, `tests/test_db.py`.

Builds `PLAN.md` 1.1, 1.3 and the saving in 1.4, plus the `jobfinder collect` command.

**The tables.** `db.py` creates them with `CREATE TABLE IF NOT EXISTS` in `open_db()`: the first run makes them, later runs leave them alone. Every column for Steps 2–5 is created now, so the table never has to be rebuilt. Step 1 only fills the scraper's columns; the rest stay empty (`NULL`) until a posting has been handled and sent. If a column still has to change later, delete the DB once: free before Step 4; after it, the last week of postings gets re-sent to Discord.

`postings`: one row per job.

| Column | Type | Filled by | What it holds |
|---|---|---|---|
| `id` | integer | DB | row number, counts up in the order rows were saved |
| `normalized_url` | text, UNIQUE | Step 1 | the link, cleaned up: how we tell postings apart |
| `source` | text | Step 1 | which scraper found it, e.g. `simplify` |
| `company` | text | Step 1 | |
| `title` | text | Step 1 | |
| `location` | text | Step 1 | free text, whatever the source gives; several joined with `; ` |
| `date_posted` | text | Step 1 | UTC, always `YYYY-MM-DD HH:MM` (`00:00` if the source only gives a day) |
| `fetch_method` | text | worked out in Step 2, saved when sent | `plain`, `playwright` or `failed`: shows how often the browser is needed |
| `score` | integer | worked out in Step 3, saved when sent | 0–100, after the no-sponsorship penalty |
| `experience_level` | text | worked out in Step 3, saved when sent | `intern`, `new grad` or `experienced` |
| `sent_to_discord_at` | text | saved when sent (Step 4) | when it was posted to Discord, UTC. Empty = not sent yet |
| `attempts` | integer, default 0 | Step 5, on a failure | how many runs failed on this posting because of the posting itself. At 3 it's skipped |
| `last_error` | text | Step 5, on a failure | the stage and what went wrong, e.g. `get_posting_text: page crashed`, `score: bad JSON twice`, `discord: 400 thread name too long` |

Only the Step 1 columns are `Posting` fields. The rest are filled in by the pipeline, not the scraper, so they're DB columns only.

`etags`: one row per file a scraper downloads. For now that's one row, Simplify's `listings.json`; each README repo (Step 6) adds one.

| Column | Type | What it holds |
|---|---|---|
| `url` | text, primary key | the file's address |
| `etag` | text | the ETag GitHub sent with our last download of it |

**What gets built:**

| File | Function | Kind | What it does |
|---|---|---|---|
| `db.py` | `open_db()`, `close()` | pipeline | opens `data/jobfinder.db`, creating it and its tables if missing (1.1); closes it, throwing away anything not committed |
| `db.py` | `get_etag()`, `set_etag()` | pipeline | reads the saved ETag; stages the new one, to be committed with the postings (1.1 and 1.4) |
| `db.py` | `has_source()` | pipeline | has this scraper ever saved anything? If not, it's a first run and the overlap check is skipped |
| `db.py` | `count_known()` | pipeline | how many of these links are already in the DB (1.3) |
| `db.py` | `save_new()` | pipeline | inserts postings whose `normalized_url` isn't in the DB, commits them together with the staged ETag, returns only the new ones (1.4) |
| `simplify.py` | `fetch()` | pipeline | gains the ETag check (1.1) and the overlap check with its retry (1.3) |
| `simplify.py` | `_overlaps()` | pipeline | the overlap rule, using `has_source()` and `count_known()` |
| `__main__.py` | `collect()` | real command | `jobfinder collect` (below) |
| `tests/test_db.py` | | test | saving and dedupe, dates, dry runs, the ETag, and `simplify.fetch()`'s ETag and overlap checks on a saved slice of the real file, with the download faked |

**How `jobfinder collect` runs:**

```
collect()
 ├─ db.open_db()                 create file and tables if missing
 ├─ simplify.fetch()
 │   ├─ db.get_etag()            the saved ETag, sent with the HEAD request
 │   ├─ fetch_raw()              raises NotModified on a 304 → fetch() returns []
 │   ├─ _overlaps()              on the oldest quarter of the piece
 │   ├─ fetch_raw()              again with RETRY_CHUNK_BYTES, only if the check failed
 │   ├─ db.set_etag()            stage the new ETag (not committed yet)
 │   └─ to_postings()
 ├─ db.save_new()                insert new postings + commit them with the ETag
 └─ db.close()
```

Then it prints how many open postings were collected, how many are new, and the newest 10 new ones. `--dry-run` saves nothing and doesn't create the DB file. `--ignore-etag` and `--chunk-bytes N` are for testing.

**Settings:**

- `simplify.py`: `RETRY_CHUNK_BYTES = 1_000_000` (~1,300 postings, 3–4 weeks of the file); `MIN_OVERLAP = 3` (why 3: `PLAN.md` 1.3).
- `db.py`: `DB_PATH = data/jobfinder.db`; `DATE_FORMAT = %Y-%m-%d %H:%M`.

**Details:**

- The ETag is sent in the HEAD request's `If-None-Match` header. GitHub sends an ETag with every reply, even one that only sends a piece of the file.
- The overlap check looks at `entries[: len(entries) // 4]`. If fewer than 3 entries are checked, all of them must be known.
- On the 1 MB retry, it checks every entry older than the first piece's (not the oldest quarter): the bigger piece's oldest quarter would be 3–4 weeks old, older than anything a young DB holds. Still no overlap: log a warning and save everything.
- The first run of a source (`has_source()` is false) skips the overlap check and saves every posting in the piece, with no special marking. The 7-day rule keeps old ones from being handled.
- New means the link isn't in the DB, never a date. There's one date, `date_posted`; no `first_seen`.
- Saving a date with no timezone raises an error, instead of quietly treating it as the laptop's local time.
- `category` isn't stored. A scraper can still skip categories before saving.

## Step 2: Get each posting's description

**Files:** `get_posting_text.py`, `db.py` (`to_process()`), `dev_commands.py` (`fetch-test`), `tests/test_get_posting_text.py`.

Builds `PLAN.md` Step 2, including picking the waiting postings.

**What gets built:**

| File | Function | Kind | What it does |
|---|---|---|---|
| `get_posting_text.py` | `fetch(posting)` | pipeline | **what `run()` calls.** Returns `(text, fetch_method)`. Raises `SiteUnavailable` (try again next run) or `BrowserUnavailable` (stop the run) |
| `get_posting_text.py` | `fetch_url(url)` | pipeline | does the work for one link and returns a `PageResult` with every detail (used by `fetch()` and `fetch-test`) |
| `get_posting_text.py` | `close()` | pipeline | shuts the browser down at the end of a run |
| `get_posting_text.py` | `posting_page_url()` | pipeline | application-form link → the posting's own page (Lever, Ashby, Workable) |
| `get_posting_text.py` | `read_description()` | pipeline | one page's HTML → a `Reading`: JSON-LD first, then trafilatura (swapped on `PAGE_TEXT_FIRST_HOSTS`) |
| `get_posting_text.py` | `jsonld_description()` | pipeline | the description from the page's `JobPosting` JSON-LD block, as plain text |
| `get_posting_text.py` | `extract()` | pipeline | trafilatura's guess at the page's main text |
| `get_posting_text.py` | `Reading`, `PageResult` | pipeline | what one reading found (text, where from, enough?); everything one fetch found out |
| `get_posting_text.py` | `SiteUnavailable`, `BrowserUnavailable` | pipeline | the two "don't use up this posting" signals (`PLAN.md` 2.4) |
| `db.py` | `to_process()` | pipeline | postings with `date_posted` in the last 7 days, not sent, `attempts` under 3, oldest first |
| `dev_commands.py` | `fetch_test()` | dev command | `jobfinder fetch-test urls.txt` or `--from-db N`, `--no-browser`. Prints, per link: length, where the text came from, the first ~300 characters, time taken; then a summary table. Saves the raw HTML and text to `data/fetch-test/`. Never writes to the DB |
| `tests/test_get_posting_text.py` | | test | `posting_page_url` on real links; JSON-LD on real Garmin, Ashby and Workable pages (`fixtures/jsonld_*.html`); the two limits; Oracle; embedded windows; failures sorted into "retry later" or `failed`; a broken browser stopping the run. Downloads and browser faked |

Built in three parts: **2a** `fetch-test` on a file of links, no DB. **2b** `db.to_process()` and `fetch-test --from-db N` on real postings, nothing saved. **2c** the Playwright fallback inside `fetch_url()`.

**How it runs:**

```
fetch(posting)
 └─ fetch_url(url)
     ├─ posting_page_url()     apply-form link → posting page
     ├─ _skips_plain()         host in NO_PLAIN_HOSTS? straight to the browser
     ├─ _fetch_plain()         plain download (Chrome User-Agent), after _wait_turn()
     ├─ read_description()     JSON-LD, then trafilatura
     ├─ _is_embed_link()       ?gh_jid= link? only JSON-LD counts from the plain download
     ├─ _get_context()         start the browser (outside the per-page try: can't start → BrowserUnavailable)
     ├─ _fetch_rendered()      only if not enough text and not a 404/410
     │                          browser error + browser gone → BrowserUnavailable
     ├─ read_description()     on the rendered page; an embedded job-site window wins if it's enough
     └─ not enough text:       5xx, 429, timeout, dropped connection or DNS blip on the last thing tried
                               → retry_later (fetch() raises SiteUnavailable); else → failed
```

**Settings (`get_posting_text.py`):**

- `MIN_CHARS_JSONLD = 500`: real JSON-LD descriptions were all 2,000+; shorter is likely a summary. The full text is always kept.
- `MIN_CHARS_EXTRACTED = 1000`: trafilatura's wrong guesses (banners, a CAPTCHA page, part of a page) were all under ~800 in testing; real descriptions 2,000+. Text that's a JSON blob (starts with `{` or `[`) counts as none.
- `MIN_GAP_SECONDS = 3`: at least 3 s between page requests, to be polite.
- `SETTLE_MS`: the browser waits at most 15 s for a page to go quiet.
- `USER_AGENT`: Chrome's. Job sites often block anything else.
- `APPLY_SUFFIXES`: what `posting_page_url()` strips: Lever `/apply`, Ashby `/application?embed=true`, Workable `/apply`. It only changes what's downloaded; `normalized_url` in the DB stays as it was.
- `NO_PLAIN_HOSTS`: Workday. Its plain download always gets a Cloudflare bot check or an empty page.
- `DESCRIPTION_SELECTORS`: per host, the element that holds the description; the browser stops waiting as soon as it appears (Workday).
- `PAGE_TEXT_FIRST_HOSTS`: Oracle. Its JSON-LD can stop before the qualifications, so trafilatura goes first there.
- `JSONLD_SECTIONS`: the `JobPosting` fields added after `description` under headings, unless already inside it: `responsibilities`, `qualifications`, `skills`, `educationRequirements`, `experienceRequirements`, `jobBenefits`.
- `EMBEDDED_JOB_HOSTS`: job sites whose embedded windows (iframes) the browser reads. Never videos, cookie popups or chat widgets.
- `EMBED_PARAMS`: link parameters like `gh_jid` that mean the job is in an embedded window.
- `BROWSER_TEMPORARY_ERRORS`: browser errors that mean "down for now" (`ERR_CONNECTION_RESET`, `ERR_TIMED_OUT`…).

**Details:**

- One browser and one session for the whole run, started only when first needed. Keeping the session keeps cookies, so a passed bot check carries over to the next page from that site.
- Bot checks are never disguised around. iCIMS on `*.icims.com` shows a CAPTCHA to automated browsers (about 5% of postings); those end as `failed`.
- Outcomes: **blocked or gone** (403, 404, 410, a CAPTCHA, too little text, an unknown domain) → `failed`. **Down for now** (5xx, 429, timeout, dropped connection, on the last thing tried) → `SiteUnavailable`. **Browser can't start or crashed** → `BrowserUnavailable`. Anything else raising is a bug.
- More gotchas (Workday's 429, IncompleteRead, DNS errors in WSL) are in `docs/decisions.md`.

**Measured:**

- Dec 2, 2026, 20 real postings: 12 plain, 8 browser, 0 failed; the text came from JSON-LD for 18. Workday takes about 3 s per posting in the browser.
- Before JSON-LD, trafilatura alone couldn't read about 2 in 3 links; with JSON-LD, about 2 in 5 need the browser.
- On 121 saved pages, trafilatura-first gave only part of the description on 6 and mixed "Similar jobs" lists into 36. That's why JSON-LD goes first everywhere except Oracle.

## Step 3: Score each posting

### 3a: Scoring

**Files:** `score.py`, `prompt.md`, `config.py`, `config.example.yaml`, `config.yaml`, `.env`, `.env.example`.

Builds `PLAN.md` 3.1 and 3.2.

**Settings files:**

- `config.yaml` (gitignored; `config.example.yaml` is the committed template with the same keys and placeholder values). One `user:` section, one user per DB: name, resume path (in `data/`), preferences text, webhook env-var name, Discord user ID, ping threshold, and a no-sponsorship score penalty (0 for now). Plus the model name.
- `config.py` loads it. If `config.yaml` is missing, it stops with a clear message: copy `config.example.yaml` to `config.yaml` and fill it in.
- `.env`: secrets only. The LLM API key now, the Discord webhook URLs in Step 4. `.env.example` lists the same keys with no values.

**What gets built:**

| File | Function | Kind | What it does |
|---|---|---|---|
| `config.py` | (to decide) | pipeline | loads `config.yaml` and `.env` |
| `score.py` | `score(posting, text)` | pipeline | **what `run()` calls.** Builds the prompt, calls the LLM API, checks the JSON, applies the penalty, returns the answer |
| `prompt.md` | | pipeline | the prompt's wording, loaded by `score.py` |

**Details:**

- The answer is JSON with: `score` (0–100), `experience_level` (`intern`, `new grad`, `experienced`), `eligibility_flags` (`clearance_required`, `citizenship_required`, `no_sponsorship`, `tn_mentioned`), `reason` (one line), `description_status` (`ok`, `closed`, `too_little`, `not_a_job_page`).
- The resume and preferences go in the cached part of the prompt (the part the API can reuse between calls, which makes them cheaper).
- The no-sponsorship penalty is applied after the model answers.
- Invalid JSON is retried once, then logged and skipped.
- The prompt says: if the page says the job is closed, answer `closed` even if it's short.
- `score()` isn't called when `fetch_method` is `failed`.
- Only `score` and `experience_level` are saved, once the posting is sent.
- The run prints the token count and estimated cost.

### 3b: Check the scores

Builds `PLAN.md` 3.3.

**Files:** `dev_commands.py`, `prompt.md`, `config.yaml`.

| File | Function | Kind | What it does |
|---|---|---|---|
| `dev_commands.py` | (to decide) | dev command | scores a hand-picked list of posting links and prints a table of the results, for one model at a time |

## Step 4: Post to Discord

**Files:** `discord.py`, `db.py` (`mark_sent()`), `get_posting_text.py`, `.env`.

Builds `PLAN.md` Step 4.

**What gets built:**

| File | Function | Kind | What it does |
|---|---|---|---|
| `discord.py` | `post(posting, result)` | pipeline | **what `run()` calls.** Sends the posting to the right channel (`PLAN.md` 4.1) |
| `db.py` | `mark_sent()` | pipeline | saves `fetch_method`, `score`, `experience_level` and `sent_to_discord_at` |
| `get_posting_text.py` | `fetch()` | pipeline | also returns why a fetch failed, for the "couldn't fetch posting" message |

**Details:**

- Each channel has its own webhook URL in `.env`: the main forum, "couldn't read posting", "couldn't fetch posting", and alerts.
- Forum posts use `thread_name` = "Company – Title (score)" and `applied_tags` for the tags (create the tags in the channel first).
- Pings use `<@USER_ID>` with `allowed_mentions`, so only that user can be pinged.
- Rate limits: stay under 5 posts per 2 seconds, and wait the `retry_after` Discord sends with a `429`.
- `closed` postings are marked done with `attempts = 3`, `last_error = closed`.
- Postings sent to either "couldn't" channel are marked sent like any other, with `score` empty when not scored.
- `fetch()` today returns only `(text, fetch_method)`; the reason (e.g. "plain download: HTTP 405; browser: 171 chars") is only logged. This step makes it return the reason too, and updates the `run()` sketch in `CLAUDE.md`. A CAPTCHA isn't detected as such: it shows up as too little text.

## Step 5: Run on its own

**Files:** `__main__.py`, `db.py` (recording failures), a run script, `docs/runbook.md`.

Builds `PLAN.md` Step 5.

**What gets built:**

| File | Function | Kind | What it does |
|---|---|---|---|
| `__main__.py` | `SCRAPERS` | pipeline | the list of scraper functions; just `simplify.fetch` for now |
| `__main__.py` | `run()` | real command | `jobfinder run`: one full pass (sketch in `CLAUDE.md`) |
| `db.py` | (to decide) | pipeline | records a failure: `attempts` + 1 and `last_error` |

**How `run()` runs:**

```
run()
 ├─ for each scraper in SCRAPERS: db.save_new(scraper())
 ├─ for each posting in db.to_process():
 │   ├─ get_posting_text.fetch(posting)
 │   ├─ score.score(posting, text)        skipped if fetch_method is failed
 │   ├─ discord.post(posting, result)
 │   └─ db.mark_sent(posting, method, result)
 └─ get_posting_text.close()
```

**Details:**

- A lock file so two runs never overlap.
- Logs go to `data/logs/`, with rotation (old log files are deleted automatically).
- Windows Task Scheduler runs `wsl.exe` with the run script every 15 minutes, which starts WSL if it isn't running. (Cron inside WSL only fires while WSL is up, and WSL shuts down when idle.)
- Alerts go to the alerts webhook: a scraper erroring, a real download parsing to 0 postings (never on a `304`), a posting reaching 3 attempts, our setup being broken (once, not every run).
- At the end of each run, ping healthchecks.io (a free service that emails you if the pings stop).
- Retrying a skipped posting = setting its `attempts` back to 0; the command goes in `docs/runbook.md`.
- Sites that stay "down" (to decide in this step): suggested, a `down_count` column counting consecutive "down" runs per posting; after about 12 (3 hours), give up: `fetch_method = failed`, sent to "couldn't fetch posting" with the reason, e.g. "site down for 3 hours (HTTP 503)".

## Step 6: Add more sources

### 6a: README scraper

**Files:** a new scraper file (its name is decided in this step), `config.yaml`, `__main__.py` (`SCRAPERS`).

**Details:**

- Downloads the repo's `README.md` (one raw file, with the ETag check, never the whole repo).
- Finds the table rows, splits on `|`, and pulls the link out of the apply-button markdown.
- Newest postings are at the top, with an Age column: keep only rows aged 7 days or less.
- Quirks to handle: `↳` rows meaning "same company as above", locations spread across `<details>` or `<br>`, closed postings marked 🔒.
- Each repo gets one entry in a `scrapers:` list in `config.yaml`, or a small subclass if its table is unusual, and is added to `SCRAPERS`.

### 6b: More repos

**Files:** `config.yaml`, `tests/` (one saved README per repo in `tests/fixtures/`).
