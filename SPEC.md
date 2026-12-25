A record of how each step in `PLAN.md` was built: the files, the functions, the order they're called in, the numbers we chose, the database tables, and what we measured. Read the step in `PLAN.md` first; this assumes you have. Steps not built yet only have **Notes for when we get there**: things we already found out that are easy to forget. The full section replaces them when the step is built. Same step numbers as `PLAN.md`; steps built in parts (1a, 1b…) have one section per part. Mostly a reference for the agent, and for when you want the details.

Each built step has:

- **Files:** the files it adds or changes.
- **What gets built:** each function, what it does, and its kind. **Pipeline** means `run()` uses it. **Real command** means a command that changes things (saves to the DB, posts to Discord). **Dev command** means a command you run by hand to try a stage; it never changes anything (except `discord-test`, which posts to the test forum). **Test** means it's in `tests/` and runs with `uv run pytest`.
- **How it runs:** the order things are called in.
- **Settings:** the numbers and lists at the top of each file, and why we chose them.
- **Details:** the fiddly parts, gotchas, and measurements.

Function names starting with `_` (like `_head()`) are helpers used only inside their own file. The full list of functions per file is in the code map (`docs/notes/code-map.md`).

## Step 0: Repo setup

**Files:** the whole layout in `PLAN.md` Step 0, each file starting as a stub (a one-line note saying what it will hold).

- Develop inside WSL, with the repo in the WSL filesystem (not `/mnt/c`, which is much slower).
- `uv` manages Python and the libraries; they're listed in `pyproject.toml`. `uv run jobfinder <command>` and `uv run python -m jobfinder <command>` both start `__main__.py`.
- `.gitignore` lists `data/`, `docs/sessions/`, `docs/notes/`, `.env`, `config.yaml`, the virtual environment and `__pycache__` from the start, so they can never be committed by accident.
- `CLAUDE.md` loads `PLAN.md` into every Claude Code session. `SPEC.md` isn't loaded: `CLAUDE.md` says to read a step's section when it's needed.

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
- `SKIP_CATEGORIES = {"Quant", "Product", "Hardware"}`: not software jobs I'd apply to; dropping them saves a page fetch and an LLM call each. Software and AI/ML/Data are kept (why AI/ML/Data: `docs/decisions.md`).

**Details:**

- The Range header is `Range: bytes=<size-300000>-<size-1>`. A suffix range (`bytes=-300000`) gets `501`. gzip doesn't apply to range requests.
- `parse_chunk()` works on the raw bytes, before decoding to text, so a multi-byte character cut in half at the start is thrown away with the rest. The separator it looks for is `},` then `{`, with any spaces or line breaks between (the real file is pretty-printed).
- `date_posted`: Simplify gives a Unix timestamp, converted to a UTC `datetime`. Sources that only give a day use midnight UTC. It's usually the company's posting date, sometimes later, likely when Simplify added the job (spot-checked against 24 job pages on Dec 24, 2026: 21 within a day). `date_updated` isn't a "date added": it changes with every edit.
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
| `score` | integer | worked out in Step 3, saved when sent | 0–100 |
| `experience_level` | text | worked out in Step 3, saved when sent | `intern`, `new_grad` or `experienced` |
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
- `db.py`: `DB_PATH = data/jobfinder.db`; `DATE_FORMAT = %Y-%m-%d %H:%M`; `LOCK_WAIT_SECONDS = 60`: how long a save waits while another command is using the DB (Step 4 Details, "Two commands at once").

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
| `get_posting_text.py` | `fetch(posting)` | pipeline | **what `process` calls.** Returns a `Fetched`: the text, the method, and why it failed (Step 4). Raises `SiteUnavailable` (try again next run) or `BrowserUnavailable` (stop the run) |
| `get_posting_text.py` | `fetch_url(url)` | pipeline | does the work for one link and returns a `PageResult` with every detail (used by `fetch()` and `fetch-test`) |
| `get_posting_text.py` | `close()` | pipeline | shuts the browser down at the end of a run |
| `get_posting_text.py` | `posting_page_url()` | pipeline | application-form link → the posting's own page (Lever, Ashby, Workable) |
| `get_posting_text.py` | `_ascii_url()` | pipeline | writes letters like `é` in a link as `%C3%A9` for the plain download, which can't send them as they are. Parts already written that way stay the same, and so does the link in the DB |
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
     ├─ _fetch_plain()         plain download (Chrome User-Agent) of _ascii_url(), after _wait_turn()
     ├─ read_description()     JSON-LD, then trafilatura
     ├─ _is_embed_link()       ?gh_jid= link? only JSON-LD counts from the plain download
     ├─ _get_context()         start the browser (outside the per-page try: can't start → BrowserUnavailable)
     ├─ _fetch_rendered()      only if not enough text and not a 404/410
     │                          browser error + browser gone → BrowserUnavailable
     ├─ read_description()     on the rendered page; an embedded job-site window wins if it's enough
     ├─ _says_closed()         Workday's "page doesn't exist" sentence → closed (Step 4)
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
- Outcomes: **blocked or gone** (403, 404, 410, a CAPTCHA, too little text, an unknown domain) → `failed`. **Down for now** (5xx, 429, timeout, dropped connection, on the last thing tried) → `SiteUnavailable`. **Browser can't start or crashed** → `BrowserUnavailable`. Anything else raising is a bug: `process` logs it and leaves that posting for the next run (Step 4).
- More gotchas (Workday's 429, IncompleteRead, DNS errors in WSL) are in `docs/decisions.md`.

**Measured:**

- Dec 2, 2026, 20 real postings: 12 plain, 8 browser, 0 failed; the text came from JSON-LD for 18. Workday takes about 3 s per posting in the browser.
- Before JSON-LD, trafilatura alone couldn't read about 2 in 3 links; with JSON-LD, about 2 in 5 need the browser.
- On 121 saved pages, trafilatura-first gave only part of the description on 6 and mixed "Similar jobs" lists into 36. That's why JSON-LD goes first everywhere except Oracle.

## Step 3: Score each posting

### 3a: Scoring, settings and `score-test`

**Files:** `config.py`, `score.py`, `prompt.md`, `db.py` (`find_by_url()`), `dev_commands.py` (`score-test`), `__main__.py`, `config.example.yaml`, `.env.example`, `pyproject.toml`, `tests/test_score.py`.

Builds `PLAN.md` 3.1 to 3.4, plus the `jobfinder score-test` dev command for the hand checks.

**What gets built:**

| File | Function | Kind | What it does |
|---|---|---|---|
| `config.py` | `load()` | pipeline | reads `config.yaml`, the resume and preferences files it points to, and `.env`; checks them; returns a `Settings`. Raises `ConfigError` saying what to fix |
| `config.py` | `Settings`, `Prices` | pipeline | the settings as named fields (resume and preferences as text, model, effort, thresholds (3b), prices, API key); the four prices. `Settings` hides the API key when printed |
| `config.py` | `ConfigError` | pipeline | something is missing or wrong in the settings |
| `score.py` | `score(posting, text, settings, client)` | pipeline | **what `run()` will call.** Sends one posting, asks once more on a bad answer, returns a `Result`. Raises `BadAnswer`, `ApiUnavailable` or `SetupBroken` |
| `score.py` | `Answer` | pipeline | the pydantic model of the answer: its schema is sent with the request, and it checks the answer that comes back |
| `score.py` | `Result`, `Usage` | pipeline | the answer, the tokens used (all calls, the retry included) and how many tries it took; the four token counts |
| `score.py` | `cost()` | pipeline | tokens × prices in dollars, or `None` if a price isn't set |
| `score.py` | `system_prompt()`, `user_message()` | pipeline | the cached system part (`prompt.md` + resume + preferences); the posting part (title, company, location, description cut to `MAX_DESCRIPTION_CHARS`) |
| `score.py` | `make_client()` | pipeline | one API client per run, with our timeout |
| `score.py` | `BadAnswer`, `ApiUnavailable`, `SetupBroken` | pipeline | the three kinds of failure (`PLAN.md` 3.3), all subclasses of `ScoringFailed`, each carrying the tokens the failed calls used |
| `prompt.md` | | pipeline | the instructions to the LLM: page kinds, levels, flags, the place table and order, the reason, the scoring steps and table (3b) |
| `db.py` | `find_by_url()` | dev command | one posting by its link (`score-test` names a saved text with it) |
| `dev_commands.py` | `score_test()` | dev command | `jobfinder score-test FILE...`, `--from-db N` (N from 1 to 20) or `--url LINK...`. Prints how many it will test and a numbered list of them with their links, then per posting an INPUT block (company, title, location, date, link, description length and first 200 chars) and an OUTPUT block (score and match against the threshold for its place, page kind, level, place, flags, reason, cost and tokens), then a summary table and the total. With `--from-db` and `--url`, saves each fetched description to `data/score-test/last-run/` (`SCORE_TEST_RUN_DIR`, emptied at the start of each live run) in `fetch-test`'s format, so a run can be read in full or scored again. Nothing to the DB, posts nothing |
| `tests/test_score.py` | | test | good answers, the request's shape, the retry, each failed check, each kind of failure, the cut, the cost, `config.load()`'s errors. A fake client stands in for the API |

**How it runs:**

```
score(posting, text, settings, client)
 ├─ system_prompt()           prompt.md + resume + preferences, one block marked for caching
 ├─ user_message()            title, company, location, description (cut at 10,000, logged)
 └─ up to MAX_TRIES (2) times:
     ├─ _call()               client.messages.create() with output_config {effort, format}
     │                         library errors → BadAnswer / ApiUnavailable / SetupBroken (no retry here)
     ├─ _usage()              add this call's tokens
     └─ _read_answer()        refusal or max_tokens → bad; else Answer.model_validate_json()
                               bad → log a warning, ask once more; twice → BadAnswer
```

```
score_test(files, from_db, urls)
 ├─ check N is 1–20, then config.load()
 ├─ db (read only): to_process()[:N], or _find_posting() for each link / each file's first line
 ├─ print how many, score.make_client()
 ├─ per posting: print INPUT
 │   ├─ get_posting_text.fetch()      only --from-db and --url (files have their text)
 │   ├─ score.score()
 │   └─ print OUTPUT
 │   SiteUnavailable / failed fetch / BadAnswer / ApiUnavailable: shown as "Not scored", go on
 │   SetupBroken / BrowserUnavailable: print and stop
 └─ get_posting_text.close(), _print_summary()
```

**Settings:**

- `config.yaml` (template `config.example.yaml`): `resume: data/resume.md`, `preferences: data/preferences.md` (paths; `load()` reads the files), `model: claude-haiku-5-5`, `effort: medium` (Haiku 5.5's default), `thresholds:` (3b), `prices:` four fields in dollars per million tokens, blank in the template. Haiku 5.5's are 0.10 input, 0.50 output, 0.125 cache write, 0.01 cache read (Dec 2026, prompts up to 100K tokens). Four fields, not two plus fixed multipliers, because the cache ratios differ by model. Any blank → "cost: unknown". No `name`: the resume has it, and Step 4 pings by Discord user ID.
- `.env` (template `.env.example`): `ANTHROPIC_API_KEY`.
- `score.py`:
  - `MAX_DESCRIPTION_CHARS = 10_000`: measured Dec 18, 2026 on the 25 saved texts in `data/fetch-test/`: median about 4,900 chars, longest about 10,300 (J&J's Workday page). 10,000 cuts only J&J's last ~300 chars (accommodation note, privacy links). Every cut is logged.
  - `MAX_TOKENS = 16_000`: the answer is a few hundred tokens; the rest is room for thinking, which counts toward it. Only tokens written are billed.
  - `TIMEOUT_SECONDS = 120`: Haiku answers in seconds; the library's default (10 minutes) could hang a run.
  - `MAX_TRIES = 2`: the first try and one more (`PLAN.md` 3.3).
- `dev_commands.py`: `SCORE_TEST_MAX = 20`: `--from-db` never runs on the whole DB.
- Libraries added: `anthropic` (brings `pydantic`), `pyyaml`, `python-dotenv`.

**Details:**

- **The answer.** `Answer`'s fields, in the order the model writes them: `page_kind` (`ok`, `closed`, `too_little`, `not_a_job_page`), `experience_level` (`intern`, `new_grad`, `experienced`), `clearance_or_citizenship`, `no_sponsorship`, `place` (one of the 9 places in `PLAN.md` 3.1, or `null`; `canada other` keeps its space, to match the Discord tag), `reason`, `score` (0–100) last, so the model works through the posting before giving a number. Unknown fields are refused (`extra="forbid"`). `Answer` has no docstring on purpose: it would be copied into the schema the model sees.
- **The schema we send** is `anthropic.transform_schema(Answer)`, worked out once (`ANSWER_SCHEMA`). It adds `additionalProperties: false` and moves rules the API doesn't enforce (score's `minimum`/`maximum`) into the field's description. `Answer` still checks them when the answer comes back, so an out-of-range score is a bad answer.
- `client.messages.create()`, not `messages.parse()`: we own the "bad answer → ask once more" path, and tests fake a plain response.
- **Thinking:** not set, so Haiku 5.5 runs adaptive thinking (its default); `effort` in `output_config` sets how much. Turning it off is the wrong lever: lower effort instead. Thinking blocks come before the answer, so text is read by block type, not position.
- **Caching** (`PLAN.md` 3.1 explains it): the system block (about 8,300 chars of prompt, resume and preferences) is marked `cache_control: ephemeral` (5 minutes, renewed on each use). Haiku 5.5 caches from 512 tokens. Within a run, postings come seconds apart, so all but the first read it at a tenth of the input price. Runs are 15 minutes apart, so each run writes it once (1.25× input price). Measured Dec 19, 2026: the cached part is 3,892 tokens, about twice what the 8,300 chars alone suggest; the answer's schema, which goes with every request, is likely most of the rest. First posting $0.00068 (cache write), later ones $0.00016–0.00071 (cache read), 5 texts $0.0022 in all.
- **The three kinds of failure:**

  | Kind | From |
  |---|---|
  | `BadAnswer` | a bad answer twice (invalid JSON, a failed check, `stop_reason` `max_tokens` or `refusal`); a `400` or other `4xx` not below |
  | `ApiUnavailable` | `429`, `408`, `5xx` (including `529` overloaded), timeout, connection error |
  | `SetupBroken` | `401` bad key, `403` key not allowed, `404` unknown model, `402` out of credit |

  API errors aren't retried by `score()`: the library already retries `429`, `5xx` and connection errors twice (with waits) before raising. A `400` would fail the same way again.
- `score()` never stores anything; the caller passes the answer on (Step 4). Only `score` and `experience_level` will be saved, once the posting is sent.
- `score-test` files use `fetch-test`'s format (first line the link, then the text). For files and `--url`, company, title and location come from the DB if the link (normalized with `simplify.normalize_url()`, then as typed) is there; if not, the link is still scored, with company and title "unknown" (shown as "unknown (not in the DB)"). `--from-db` and `--url` fetch each description live with `get_posting_text.fetch()`; `failed` fetches aren't scored, as in the pipeline. "match" in the output comes from `score.is_match()` (3b). Long values are wrapped at `LINE_WIDTH = 100` without splitting words or links.
- **Hand-check texts** live in `data/score-test/`, not `data/fetch-test/` (`fetch-test` deletes that folder's files every run):
  - `gruve-outer-page.txt`: `extract()` on the saved pre-2c outer page (`06-gruve.ai.html`): 897 chars of menus and marketing → expect `not_a_job_page`.
  - `omnicom-closed-workday.txt`: a Workday posting Simplify marks closed: a cookie notice, then "The page you are looking for doesn't exist." (1,870 chars, enough to pass Step 2) → expect `closed`.
  - `rbc-senior-sre.txt`, `l3harris-associate-swe.txt`, `jj-postdoc-long.txt`: normal postings → expect `ok` (RBC: a good role but senior; L3Harris: likely the clearance flag; J&J: cut at 10,000 chars).
- **Closed Workday pages.** A closed Workday posting shows "The page you are looking for doesn't exist." Usually that page is under 500 chars, so Step 2 ends it as `failed` before scoring. Only with a long cookie notice (Omnicom) does it reach the LLM, which `prompt.md` tells to call it `closed`. Checked Dec 19, 2026: 4 of 5 closed Workday postings showed this page; 3 of those 4 were `failed` in Step 2.

**Measured: the Canada test (Dec 19, 2026).** How we tried 3a on real postings; repeat it the same way.

1. **Pick the postings** with a read-only query (no command for this yet; it was a short Python snippet): `date_posted` in the last 5 days, not sent, and `location` matching Canada: `canada`, a province code after a comma (`, ON`, `, BC`, `, QC`…), or a Canadian city name. 146 waiting, 13 in Canada.
2. **Run it once, live:** `uv run jobfinder score-test --url <13 links> 2> run.log | tee results.txt`. `2>` keeps the log lines out of the results file. It fetches and scores one posting at a time, like `run()` will.
3. **Keep the run:** the fetched texts land in `data/score-test/last-run/`, which the next live run empties, so they were copied to `data/score-test/canada-2026-12-19/` along with `results.txt`. To re-score the same texts later (e.g. after a prompt change): `score-test data/score-test/canada-2026-12-19/*.txt`. That uses the saved text, not the live page, so a score change comes from the prompt.

Results: 12 scored, 1 fetch failed, $0.005 in total, about 4 minutes. The 7 non-engineering postings (AI/ML/Data category) all scored 5–25. Real fits: Amazon 80, Gauntlet 70, InstaLILY 70, Rocscience 55. Problems found (these scores are from before 3b changed the prompt, so don't compare them with 3b's):

- Rocscience (general software, new grad, Toronto) at 55 is too low: preferences call general software a good fit (65–84).
- Gauntlet's reason calls crypto "outside your stated preferences"; the preferences don't mention crypto.
- MDA Space got `canada other`; by the place rule (Vancouver is its only Canadian place) it should be `vancouver`.
- Two postings scored exactly 70, the placeholder threshold.
- No posting had a flag, so the flags weren't tested.
- Roblox (`careers.roblox.com/jobs/…?gh_jid=…`) failed in Step 2: 0 chars plain, `ERR_HTTP2_PROTOCOL_ERROR` in the browser. That's a Step 2 problem, not a scoring one.

**Where the odd postings come from.** Postings that aren't on Simplify's README (Innodata, Synopsys "AI Director", RWS…) are real entries in `listings.json`. The README is a filtered view: Simplify's script (`.github/scripts/util.py`, `filterListings()`) shows a Simplify posting only if its title has a role word ("software eng", "backend", "sre", "data engineer"…) **and** a new-grad word ("new grad", "early career", "junior", "engineer 1"…). On Dec 19 that was about 50 of 251 open postings from the week. That rule also hides good ones (Rocscience – Software Developer), so we keep every posting in the kept categories and let the LLM score them.

### 3b: Tuning the scores, the thresholds and `score-check`

**Files:** `prompt.md`, `data/preferences.md` (not in git), `config.py`, `score.py`, `dev_commands.py` (`score-check`), `__main__.py`, `config.example.yaml`, `tests/test_score.py`, `data/score-check/` (not in git).

Builds `PLAN.md` 3.5.

**What gets built:**

| File | Function | Kind | What it does |
|---|---|---|---|
| `config.py` | `Thresholds` | pipeline | the two match thresholds: `canada` and `other` |
| `score.py` | `is_match(answer, thresholds)` | pipeline | whether a posting is a match: page kind `ok`, and the score is at or above the threshold for its place |
| `score.py` | `threshold_for(place, thresholds)` | pipeline | `canada` for a place in `CANADIAN_PLACES`, else `other` (`us`, `uk`, or no place) |
| `dev_commands.py` | `score_check(runs)` | dev command | `jobfinder score-check [--runs N]`. Scores every posting in `data/score-check/` N times. Prints a table (my guess, the scores, would it ping, place, flags), the first run's reasons, and the cost. Saves nothing |
| `tests/test_score.py` | | test | the threshold for each kind of place, that only `us` and `uk` count as outside Canada, the table, a missing folder, wrong thresholds in `config.yaml` |

**How it runs:**

```
score_check(runs)
 ├─ config.load(), _read_check_items()    expected.yaml and the texts it lists
 ├─ score.score() on the first posting, alone    so the prompt is cached before the rest start
 ├─ score.score() on all the others, 8 at a time
 │   BadAnswer / ApiUnavailable: listed as "Not scored", go on
 │   SetupBroken: print and stop
 └─ print the table (_would_ping() for the ping column), the reasons, the cost
```

**Settings:**

- `config.yaml`: `thresholds: {canada: 80, other: 83}`. 80 is the bottom of the "strong fit" band. 83 leaves room under NVIDIA's 84–86; at 85 it would sometimes miss. The old single `threshold` is gone: a `config.yaml` that still has it stops with "missing: thresholds".
- `dev_commands.py`:
  - `SCORE_CHECK_RUNS = 3`: enough to see how much a score moves, without costing much.
  - `SCORE_CHECK_WORKERS = 8`: 48 answers take about 30 seconds instead of minutes, far below the API's rate limits.

**Details:**

- **`data/score-check/`:** one text file per posting (first line the link, then the text) and `expected.yaml`, a list with `file`, `company`, `title`, `location` and `guess`. To add a posting, add its text file and an entry. Company, title and location are kept there, not looked up in the DB, because several of the 16 aren't in it. `data/` isn't in git, so there's no backup.
- **Where the guesses came from:** the first 8 postings were used to write the rules, so they were always likely to fit. For the other 8, I guessed before seeing any score. The company groups and the degree line below were changed after that.
- **Changes to `prompt.md`:** the scoring steps and table; the experience rules (count only what's required, use the lowest number in a range, internships count unless the posting says full-time, ignore experience that's only an alternative to a degree); the wider clearance-or-citizenship flag; the `uk` place; `experienced` now means 3+ years, 2 years that must be full-time, or senior.
- **Bands and table together:** `prompt.md` has the table, not the names of the bands. The table's numbers were chosen to land in the right band.
- **Reasons can be wrong.** Haiku sometimes credits me with things that aren't on my resume (it mentioned "RAG-style" experience once), or blames a US location although the prompt says to ignore it. The scores were steady anyway.

**Measured (Dec 23, 2026): the 16 postings, 3 runs each, final prompt.** $0.025 in total, about $0.0005 per score. My guesses are left out because the repo is public; `score-check` prints them.

| Posting | Haiku | Pings? |
|---|---|---|
| Amazon Canada | 92, 92, 91 | yes |
| Amplitude, replay infrastructure | 92, 92, 92 | yes |
| Amazon Robotics | 92, 91, 91 | yes |
| TD, metadata platforms | 87, 86, 85 | yes |
| DFX5, AWS developer | 86, 86, 86 | yes |
| Scotiabank, developer | 86, 86, 84 | yes |
| InstaLILY | 82, 82, 82 | yes |
| Intuit, iOS | 65, 65, 65 | no |
| Roblox, rendering | 32, 35, 30 | no |
| Twitch, security (US) | 91, 90, 91 | yes |
| GitLab, backend (UK) | 91, 90, 90 | yes |
| NVIDIA, full stack (US) | 86, 85, 84 | yes |
| Aggreko, data engineer (UK) | 73, 71, 70 | no |
| EY, senior AI engineer (US) | 35, 35, 25 | no |
| SpaceX, CI/CD (US) | 84, 95, 86 | no, citizenship flag |
| Amazon Leo (US) | 91, 91, 91 | no, citizenship flag |

SpaceX moves the most because the job is both full stack (tier 3) and CI/CD (tier 1), and Haiku switches between them.

**Haiku or Sonnet.** Tried Dec 23, 2026 on the first 8 postings, with an earlier draft of the prompt (no table yet). Sonnet 5.6 at `low` effort gave good jobs 79–92 and cost about $0.006 a posting; Haiku gave them 70–84 and cost about $0.0004. The table fixed Haiku's bunching, so we stayed with it. Sonnet hasn't been run on the final prompt. Not tried: Haiku at `low` effort.

## Step 4: Post to Discord

**Files:** `discord.py`, `__main__.py` (`process`, `discord-setup`), `dev_commands.py` (`discord-test`), `config.py`, `db.py`, `get_posting_text.py`, `score.py`, `prompt.md`, `config.example.yaml`, `.env.example`, `tests/test_discord.py`, `tests/test_get_posting_text.py`.

Builds `PLAN.md` Step 4. Tried on the real Discord on Dec 24, 2026 (see Measured).

**What gets built:**

| File | Function | Kind | What it does |
|---|---|---|---|
| `__main__.py` | `process(dry_run, limit)` | real command | `jobfinder process [--limit N] [--dry-run]`. Takes each waiting posting through Steps 2–4 |
| `__main__.py` | `_process_one()` | pipeline | one posting: fetch, score, post, mark |
| `__main__.py` | `UnexpectedError` | pipeline | an error we didn't plan for, raised before anything was sent |
| `__main__.py` | `discord_setup(dry_run)` | real command | `jobfinder discord-setup [--dry-run]`. Creates the tags in the test forum, then the jobs forum |
| `dev_commands.py` | `discord_test(files, dry_run, previews)` | dev command | `jobfinder discord-test [FILE...] [--dry-run] [--previews]`. Scores saved texts once and posts them to the test forum |
| `discord.py` | `scored_post()`, `failed_post()` | pipeline | decide what to post: return a `Post`, or `None` for a closed job. No internet |
| `discord.py` | `tags_for()` | pipeline | an answer → its tag names |
| `discord.py` | `send()` | pipeline | creates one thread, and if `post.ping` is set (a match, or any "needs a look" post), the second message that pings me |
| `discord.py` | `set_up_tags()`, `load_tag_ids()` | real command / pipeline | create missing tags and save the IDs; read them back, checking all 14 are there |
| `discord.py` | `describe()` | pipeline | a post as text, for `--dry-run` |
| `discord.py` | `BadPost`, `DiscordUnavailable`, `DiscordSetupBroken` | pipeline | the three kinds of failure |
| `config.py` | `DiscordSettings`, `load_discord()` | pipeline | the three forum IDs, my user ID and the token |
| `db.py` | `mark_sent()`, `mark_closed()` | pipeline | each commits straight away |
| `score.py` | `should_ping()` | pipeline | a match without the clearance-or-citizenship flag |
| `get_posting_text.py` | `Fetched` | pipeline | what `fetch()` now returns: text, method, and why it failed |

**How it runs:**

```
process(dry_run, limit)
 ├─ config.load(), config.load_discord(), discord.load_tag_ids()    anything missing: stop here
 ├─ db.to_process()[:limit]          ends its read straight away, so other commands can save
 └─ per posting: _process_one()
     ├─ get_posting_text.fetch()     closed → no post; failed → discord.failed_post()
     ├─ score.score()                only if there's a description
     ├─ discord.scored_post()        closed → no post
     ├─ discord.send()
     └─ db.mark_sent() or db.mark_closed()
     SiteUnavailable / BadAnswer / BadPost: log it, go on to the next posting
     UnexpectedError (anything unplanned before send()): log it in full, go on; 3 in a row: stop
     anything unplanned in send(), mark_sent() or mark_closed(): stop
     ApiUnavailable / DiscordUnavailable / SetupBroken / DiscordSetupBroken / BrowserUnavailable: stop
```

**Settings:**

- `config.yaml`: `discord:` with `jobs_forum`, `needs_a_look_forum`, `test_forum`, `user_id`. The three forums must be different, so test posts can't land in a real one. `.env`: `DISCORD_BOT_TOKEN`. Only commands that talk to Discord load these; dry runs of `process` and `discord-test` don't.
- `data/discord_tags.json`: forum ID → tag name → tag ID. The same tag has a different ID in each forum.
- `discord.py`:
  - `ALL_TAGS`: the 14 tags in `PLAN.md` 4.2.
  - `MAX_NAME_CHARS = 100`, `MAX_CONTENT_CHARS = 2000`: Discord's limits. The longest company + title in the DB was 139 characters.
  - `MAX_REASON_CHARS = 700`, `MAX_LOCATION_CHARS = 200`, `EXCERPT_CHARS = 300`: keep the parts that can get long short enough that the link always fits.
  - `SHOW_PREVIEWS = False`: real posts hide the preview box. Change it here after comparing both.
  - `ARCHIVE_AFTER_MINUTES = 10_080`: 7 days, the longest Discord allows. Discord limits how many active threads a server can have, but its docs don't say the number.
  - `TIMEOUT_SECONDS = 30`, `MAX_TRIES = 5`, `MAX_WAIT_SECONDS = 60`: how long to wait for an answer, how many "slow down" replies to accept, and the longest wait before leaving it for the next run.
- `__main__.py`: `MAX_UNEXPECTED_IN_A_ROW = 3`: one or two unexpected errors can be odd postings; three suggests our setup is broken.
- `get_posting_text.py`: `CLOSED_SENTENCES`: Workday's "The page you are looking for doesn't exist."

**Details:**

- **The request:** `POST /channels/{forum_id}/threads` with `name`, `auto_archive_duration`, `applied_tags` (IDs) and `message` (`content`, `allowed_mentions`, `flags`). `allowed_mentions` has `parse: []`, so text from a job page can't ping anyone. `flags: 4` hides the preview box.
- **The ping** is a second request, `POST /channels/{thread_id}/messages`, with only my user ID in `allowed_mentions`. Tried Dec 24, 2026: a tag in the first message doesn't add me to the thread and gave no red number, in any forum. In `job-alerts`, the 8 of 944 active posts I'd been added to were exactly the 8 with a second message. If only the ping fails, `send()` logs it and returns normally, so the posting is still marked sent and isn't posted twice.
- **The kinds of failure:**

  | Kind | From |
  |---|---|
  | `BadPost` | `400` or another `4xx` not below |
  | `DiscordUnavailable` | `5xx`, a timeout or connection error, a wait over 60 s, 5 "slow down" replies in a row, error code `160006` (too many active threads) |
  | `DiscordSetupBroken` | `401` bad token, `403` missing permission, `404` wrong forum ID; a tag ID we don't have; a channel that isn't a forum |

- **Rate limits** aren't hard-coded, as Discord asks. When a reply says 0 requests are left, the next request of that kind waits as long as it says (`X-RateLimit-Reset-After`). A `429` waits its `retry_after`, then tries again.
- **A timed-out post isn't sent again in the same run**, because Discord may have received it. The posting stays unsent, so the next run posts it again: a rare double post.
- **Creating tags:** Discord's docs don't say whether the list we send replaces the old one. `set_up_tags()` sends the existing tags with their IDs plus the missing ones, which is safe either way.
- **Permissions:** the bot's role needs View Channels, Send Messages, Send Messages in Threads (for the ping) and Read Message History (turned on together with it; not tried without). Manage Channels is only needed by `discord-setup`. As an invite link number, all five are `permissions=274877975568`.
- **The date** in each post ("Posted") is `date_posted` from the DB, the day only. `collect` copied it there from Simplify's entry (1a Details). We don't store when we first found a job; the time on the Discord post is close to that once Step 5 runs every 15 minutes.
- **No need to work through every waiting job by hand.** `process --limit N` does a batch, oldest first, and the rest stay waiting. Any not reached within 7 days of being posted drop out of the window and are never posted, which is fine. On Dec 24, 2026, 114 were left waiting on purpose. At about 20 seconds each that's roughly 40 minutes, so clear them or let them expire before turning on Step 5, or its first run will be long and ping a lot.
- **One odd posting doesn't block the rest.** Postings go oldest first, so one that crashed the run would crash every later run too, until it was over 7 days old. So an unplanned error while fetching, scoring or building the post only skips that posting. Only a posting that gets all the way through (posted, marked closed, or printed in a dry run) resets the count of 3. `SiteUnavailable`, `BadAnswer` and `BadPost` neither add to it nor reset it. An unplanned error while posting or saving always stops the run: going on could post every job without marking any as sent. If `mark_sent()` fails, the log names the job that is on Discord but not marked, because the next run will post it again. Until Step 5 counts failures, an odd posting is tried again every run, and three in a row at the front would still stop each run there.
- **Two commands at once.** Any open transaction that has read the DB blocks other commands from saving, and one starts in `open_db()`. If `mark_sent()` can't save, the job is on Discord but not marked, so it gets posted twice. `to_process()` therefore ends its read with a rollback, so a long dry run holds nothing. `collect` still holds the DB while it downloads, so a save waits up to 60 s for it. If `collect` tries to save while `process` is waiting, `collect` fails at once with "database is locked": nothing is saved, and the next run downloads again. Two real `process` runs at once can still post a job twice, until Step 5's lock file.
- **Closed jobs** get `attempts = 3` and `last_error = 'closed'`, so `to_process()` skips them.
- **Saved score:** `NULL` when the text wasn't a real job description, because the LLM's 0 there isn't a judgment of the job.
- **Closed Workday pages** are checked before the length limits, so a long cookie notice (Omnicom) doesn't hide the sentence. A CAPTCHA isn't detected as such: it shows up as too little text.
- **`discord-test` files** from `data/score-check/` keep their company, title and guess. Others are looked up in the DB by link, or shown as "unknown".

**Measured (Dec 24, 2026):**

- `score-check` after the Canadian clearance line in `prompt.md`: the same 10 of 16 postings would ping as on Dec 23. $0.025.
- The Scotiabank text with an added line asking for a Canadian Secret clearance: not flagged. Amazon Leo (US citizens and similar only): still flagged.
- The live Omnicom page: `closed`.
- `process --dry-run --limit 4`: 3 to jobs, 1 to "needs a look" (SharkNinja: its link now shows the company's list of openings, which likely means the job is closed).
- Real runs, `process --limit 5` then `--limit 20`: 20 posts in jobs, 4 in "needs a look", no duplicates, 1 left for the next run (its site timed out). The 20 took about 6.5 minutes, mostly waiting for pages in the browser. 4 were matches, and exactly those 4 got the second message ("needs a look" posts didn't ping yet; that was added afterwards).
- The cases the real runs didn't include, run through `_process_one()` with a temporary DB and the test forum: a match flagged only "no sponsorship" pinged (saved text with that line added); one flagged clearance/citizen (95) didn't; a live iCIMS page and a saved page that isn't a job went to "needs a look"; a live closed Workday page was posted nowhere and marked closed.

## Step 5: Run on its own

**Notes for when we get there:**

- Windows Task Scheduler runs `wsl.exe` with a run script every 15 minutes, which starts WSL if it isn't running. Not cron: cron inside WSL only fires while WSL is up, and WSL shuts down when idle.
- A lock file so two runs never overlap.
- Logs go to `data/logs/`, with rotation (old log files are deleted automatically).
- Never alert on a `304`: that's half of all runs.
- Sites that stay "down" (suggested): a `down_count` column counting consecutive "down" runs per posting; after about 12 (3 hours), give up and send it to "needs a look" with the reason, e.g. "site down for 3 hours (HTTP 503)".

## Step 6: Add more sources

**Notes for when we get there:**

- Download only the repo's raw `README.md`, with the ETag check, never the whole repo.
- Newest postings are at the top, with an Age column: keep only rows aged 7 days or less.
- Quirks to handle: `↳` rows meaning "same company as above", locations spread across `<details>` or `<br>`, closed postings marked 🔒.
- Each repo gets one entry in a `scrapers:` list in `config.yaml`, or a small subclass if its table is unusual.
- 6b: one saved README per repo in `tests/fixtures/`.
