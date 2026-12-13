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
│   ├── get_posting_text.py  # gets each posting's description text
│   ├── score.py         # LLM scoring
│   ├── prompt.md        # the scoring prompt
│   └── discord.py       # forum posts, tags, pings
├── tests/               # tests for normalize_url and the README parser
├── data/                # gitignored: jobfinder.db, logs/, resume
├── docs/sessions/       # gitignored: session notes
├── docs/notes/          # gitignored: my code map (which functions are in which file)
├── config.example.yaml  # settings template: user, threshold, model name (copy to config.yaml)
├── config.yaml          # gitignored: your own settings (name, resume path, Discord ID)
├── .env.example         # secret names with no values (.env itself is gitignored)
├── .gitignore           # data/, docs/sessions/, docs/notes/, .env, config.yaml, venv, __pycache__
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
- **Turn each posting into a `Posting`** (the dataclass in `models.py`), the same shape every collector returns. Required: `source`, `company`, `title`, `normalized_url` (the URL, already normalized; it's the dedupe key). Optional: `location` (Simplify's list joined with `; `), `date_posted` (always a UTC date and time, converted from Simplify's Unix time; sources that only give a day use midnight UTC), `category`. Skip postings Simplify marks closed (`active: false`) or hidden (`is_visible: false`), and categories listed in a `SKIP_CATEGORIES` constant in `simplify.py` (empty for now).
- **Write `normalize_url()`**, which lowercases the host (not the path), drops known tracking params (`utm_*`, `ref`, `gh_src`, `source`), keeps every other param, and strips the trailing slash.

Print a summary: postings in the chunk, how many are open, counts by category, how many were added out of `date_posted` order, and the newest few postings.

**Done when:**

- [ ] Running it prints the summary, and the top few postings in the README's software section are in the chunk.
- [ ] Cutting the chunk at a few different sizes always parses cleanly.
- [ ] There are unit tests for `normalize_url` on a few real URLs from the file.

### Step 2: Database and dedupe

Files: `db.py`, `simplify.py`, `__main__.py`.

**Task:** Save postings to a SQLite database at `data/jobfinder.db` (Python's built-in `sqlite3`), so each run knows which postings are new, and only download when Simplify's file has actually changed.

**The tables.** `db.py` creates them with `CREATE TABLE IF NOT EXISTS`: the first run makes them, later runs leave them alone. Every column for Steps 3–6 is created now, so the table doesn't have to be rebuilt later. Step 2 only fills the collector's columns; the rest stay empty (NULL) until a posting has been processed and sent. The DB doesn't store descriptions or LLM answers: Steps 3–6 handle one posting at a time in memory (see `CLAUDE.md`), and Discord is the record. If a column still changes later, delete the DB once: free before Step 6; after it, the last week of postings gets re-sent to Discord.

`postings`: one row per job.

| Column | Type | Filled by | What it holds |
|---|---|---|---|
| `id` | integer | DB | row number, counts up in the order rows were saved |
| `normalized_url` | text, UNIQUE | Step 2 | the link, normalized: the dedupe key |
| `source` | text | Step 2 | which collector found it, e.g. `simplify` |
| `company` | text | Step 2 | |
| `title` | text | Step 2 | |
| `location` | text | Step 2 | free text, whatever the source gives (city, country…); several joined with `; ` |
| `date_posted` | text | Step 2 | when the company posted it, UTC, always `YYYY-MM-DD HH:MM` (`00:00` if the source only gives a day) |
| `fetch_method` | text | worked out in Step 3, saved when sent | `plain`, `playwright` or `failed`: shows how often the browser is needed |
| `score` | integer | worked out in Step 4, saved when sent | 0–100, after the no-sponsorship penalty |
| `experience_level` | text | worked out in Step 4, saved when sent | `intern`, `new grad` or `experienced` |
| `sent_to_discord_at` | text | saved when sent (Step 6) | when it was posted to Discord, UTC. Empty = not sent yet |
| `attempts` | integer, default 0 | Step 7, on a failure | how many runs failed on this posting because of the posting itself. At 3 it's skipped (see Step 7) |
| `last_error` | text | Step 7, on a failure | the stage and what went wrong, e.g. `get_posting_text: page crashed`, `score: bad JSON twice`, `discord: 400 thread name too long` |

Only the Step 2 columns are `Posting` fields. The rest are filled in by the pipeline, not the collector, so they're DB columns only.

`etags`: its own table, separate from `postings`. One row per file a collector downloads; for now that's a single row, Simplify's `listings.json`. Each Phase 2 README repo adds a row.

| Column | Type | What it holds |
|---|---|---|
| `url` | text, primary key | the file's address |
| `etag` | text | the ETag GitHub sent with our last download of it |

**Example flow of `jobfinder collect`:**

1. **Open the DB.** Open `data/jobfinder.db`, creating the file and both tables if they don't exist yet.
2. **Is there anything new? (ETag check.)** An ETag is a fingerprint of the whole file that GitHub sends with every reply, even one that only sends a piece. `simplify.py` reads the last one from the `etags` table (its row for `listings.json`; none on the first run) and sends it with the "how big is the file?" request (`If-None-Match`).
   - File unchanged: GitHub replies `304 Not Modified` and sends nothing. Collecting stops here, 0 bytes downloaded. The file updates about every 30 minutes, so about half of 15-minute runs stop here.
   - File changed (or no saved ETag): GitHub replies `200` with the file size and the new ETag. Go on.
3. **Download the end of the file.** Simplify adds new postings at the end of `listings.json`, so download only its last 300 KB (`206 Partial Content`), then clean and parse it as in Step 1.
4. **Overlap check.** At least **3** postings in the **oldest quarter** of the chunk (its start, about 110 entries in a 300 KB chunk) must already be in the DB, or all of them if fewer than 3 are checked. Skipped on a source's first run, when the DB has nothing to overlap with. Why it works this way:
   - *The gap it catches.* Normally the start of the chunk is full of postings we already have (about 90 of the ~110), which proves the chunk reaches back to where the last run left off. If the laptop was off and Simplify added more than the chunk holds, the start of the chunk is all new, and the postings above it would be missed:
     ```
     A           ← last posting we saw
     163 new     ← missed: above our chunk
     437 new     ← our chunk: nothing known at its start → retry bigger
     ```
   - *Why only the oldest quarter, not the whole chunk.* Simplify sometimes moves an old posting to the end of the file (about 1 a day). That posting is already in the DB, so if it lands near the end of the chunk, checking the whole chunk would find it and think there's no gap.
   - *Why 3, not 1.* If the move happens in the middle of a gap, later additions can push the moved posting up into the oldest quarter:
     ```
     A           ← last posting we saw
     163 new     ← missed
     X           ← old posting we already have, moved here   ┐
     436 new                                                 ┘ our chunk
     ```
     One known posting would make the check pass and the 163 would be skipped with no warning. A real overlap has about 90 known postings at the start; moved ones are 1, maybe 2. So 3 tells them apart. It's rare (it needs a bulk import and a move at the same time) but silent, which is why it's worth guarding. If 3 ever causes a needless retry, the only cost is a 1 MB download.
   - Closed entries are never saved, so some of the oldest quarter won't match, but about 85% of entries are open, which leaves plenty.
   - Overlap found: go on. This is the normal case.
   - None found: more was added than the chunk holds (a bulk import, or the laptop was off a long time). Retry once with about 1 MB (~1,300 postings, 3–4 weeks of the file). This time check every entry older than the first chunk's (its oldest quarter would be 3–4 weeks old, older than anything a young DB holds), with the same "at least 3" rule. If there's still no overlap, log a warning and save everything. A retry saves every posting in the bigger chunk, so it also saves a few hundred older ones we never had; the 7-day rule keeps them from being scored.
5. **Stage the new ETag** in `etags`, not saved yet.
6. **Save.** `save_new(postings)` inserts the postings whose `normalized_url` isn't in the DB yet, then commits them and the new ETag together, so a crash saves neither and the next run just downloads again. It returns only the new postings, and the command prints how many.

A 304 only skips collecting: in `run()` (Step 7) the processing loop still runs, to finish postings an earlier run didn't get to.

**HTTP codes** (every reply starts with one):

| Code | Meaning |
|---|---|
| 200 OK | here's what you asked for |
| 206 Partial Content | here's the piece of the file you asked for |
| 304 Not Modified | unchanged since the ETag you sent, so nothing sent |
| 400 Bad Request | the request itself is invalid (e.g. a Discord thread name too long, an LLM prompt too long) |
| 401 / 403 | not allowed: bad API key or webhook |
| 404 Not Found | no file at that address |
| 429 Too Many Requests | slow down |
| 501 Not Implemented | the server can't do that kind of request (e.g. a suffix range) |
| 5xx (500, 502, 503) | the server's side is broken |

**Rules:**

- **New means the link isn't in the DB**, never a date.
- **One date: `date_posted`.** There's no `first_seen`. Steps 3–6 only process postings with `date_posted` in the last 7 days, because I only apply to jobs about a week old or newer. A posting Simplify adds more than a week late is skipped on purpose.
- **First run** (empty DB): save every posting in the chunk. No special marking: the 7-day rule keeps old ones from being processed.
- **Category** isn't stored. A collector can still skip categories (`SKIP_CATEGORIES`) before saving.
- **Dates must have a timezone.** Saving a date with no timezone raises an error, instead of quietly treating it as the laptop's local time.

**Command:** `jobfinder collect` runs the collector and `save_new`, then prints how many postings were collected and how many are new. `--dry-run` saves nothing (and doesn't create the DB file); `--ignore-etag` and `--chunk-bytes N` are for testing.

Checked Nov 30, 2026 against older versions of the file: every new posting over 6 days (240 of 240) landed at the end. Old entries only get edited, deleted (508 in 6 days), or occasionally moved to the end (6 in 6 days), which dedupe already handles.

**Done when:**

- [x] A second run right after the first reports 0 new.
- [x] Deleting one row and re-running reports exactly 1 new.
- [x] A run with the file unchanged gets a 304 and downloads 0 bytes.
- [ ] A run after an update downloads only the bottom chunk, and the overlap check passes.
- [x] Forcing the overlap check to fail (delete the newest ~20 rows, then use a 5 KB chunk) retries with a bigger chunk. Expect a few hundred new, not 20: the 1 MB retry also saves older postings the 300 KB chunk never held. Delete the DB and run `collect` again afterwards to get back to normal.
- [x] A test using the real saved Simplify slice shows an old posting moved to the end doesn't fool the overlap check.
- [x] A test shows two moved postings sitting in the oldest quarter still trigger the retry.

### Step 3: Fetch descriptions

Files: `get_posting_text.py`, `db.py` (`to_process()`).

**Task:** Write `get_posting_text.fetch(posting)`, which gets one posting's description text and returns it with the `fetch_method` (`plain`, `playwright` or `failed`). The text isn't stored: it's passed straight to scoring (Step 4), one posting at a time. Only `fetch_method` is saved, once the posting is sent (Step 7 wires it up). Do it in three parts.

**Which page.** Simplify sometimes links to the application form instead of the posting. `posting_page_url()` fetches the posting page instead, for sites where it's the same link minus the last part: Lever (`/apply`), Ashby (`/application?embed=true`), Workable (`/apply`). It only changes what's downloaded; `normalized_url` in the DB stays as it was.

**Reading a page, best first** (`read_description()`, the same for a plain download and a rendered page):

1. **JSON-LD.** Many job pages include a hidden `JobPosting` block of structured data for Google Jobs. Its `description` field is the company's own description (HTML, turned into plain text), followed by the standard's other text fields (`responsibilities`, `qualifications`, `skills`, `educationRequirements`, `experienceRequirements`, `jobBenefits`) under headings, unless they're already inside the description. Accepted if at least **500** characters (real ones were all 2,000+; shorter is likely a summary). The full text is always kept.
2. **trafilatura** (a Python library that pulls the main text out of a page). Enough at **1,000** characters: its wrong guesses (banners, a CAPTCHA page, part of the page) were all under ~800 in testing, real descriptions 2,000+. Text that's a JSON blob counts as none.

On hosts in `PAGE_TEXT_FIRST_HOSTS` the order is swapped (Oracle: its JSON-LD can stop before the qualifications). Elsewhere JSON-LD stays first: on 121 saved pages, trafilatura-first gave part of the description on 6 and mixed "Similar jobs" lists into 36.

**3a. Fetch test, no DB.** Add `jobfinder fetch-test urls.txt` (and `--no-browser`). For each URL, print the length, where the text came from (JSON-LD or trafilatura), the first ~300 characters and the time taken. Save the raw HTML and text to `data/fetch-test/`, and print a summary table. Use URLs covering Workday (RBC), Greenhouse, Lever, Ashby, iCIMS, Oracle, Workable and company-built pages like jobs.rbc.com.

**3b. Run it on real postings.** Add `db.to_process()`, which returns the postings with `date_posted` in the last 7 days, not sent yet, and `attempts` under 3, oldest first. `fetch-test --from-db N` runs the same fetch on them (nothing saved). Use a timeout, at least 3 s between page requests, and a Chrome User-Agent for job pages (job sites often block anything else; GitHub keeps the honest bot one).

**3c. Playwright fallback.** When neither way gives enough text from the plain download (usually a page built with JavaScript), load the page in headless Chromium with Playwright and read the rendered page the same two ways. Skipped for a 404/410.

- One browser and one session for the whole run, started only when first needed, closed with `get_posting_text.close()` at the end. Keeping the session keeps cookies, so a passed bot check carries over to the next page from that site.
- Hosts in `NO_PLAIN_HOSTS` skip the plain download and go straight to the browser (Workday: its plain download always gets a Cloudflare bot check or an empty page).
- Some careers pages show the job inside an embedded job-site window (an iframe, e.g. `?gh_jid=` Greenhouse links). The browser also reads embedded windows from hosts in `EMBEDDED_JOB_HOSTS` (never videos, cookie popups or chat widgets) and prefers them to the outer page. For links with a parameter in `EMBED_PARAMS`, only JSON-LD counts from the plain download, since the outer page's text is usually menus or a cookie banner.
- Hosts in `DESCRIPTION_SELECTORS` name the element that holds the description; the browser stops waiting as soon as it appears (Workday). Other sites wait until the page goes quiet, at most 15 s.
- Bot checks are never disguised around. iCIMS on `*.icims.com` shows a CAPTCHA to automated browsers (about 5% of postings); those end as `failed`.
- If neither way is enough even with the browser, the outcome depends on why:
  - **Blocked or gone** (403, 404, 410, a CAPTCHA, too little text, an unknown domain): `fetch_method` is `failed` and the posting isn't scored; it goes to the "couldn't fetch posting" channel (Steps 4 and 6).
  - **The site is down for now** (5xx, 429, a timeout, a dropped connection, on the last thing tried): `fetch()` raises `SiteUnavailable`. The posting is left alone and the next run tries again (Step 7, "a service is down"). If the site stays down, the 7-day window ends it.
  - **The browser can't start or has crashed**: `fetch()` raises `BrowserUnavailable` and the run stops (Step 7, "our setup is broken"). Otherwise a broken browser would turn every Workday posting into `failed` and use them up.
  - Anything else raising is a bug.

Measured Dec 2, 2026 on 20 real postings: 12 plain, 8 browser, 0 failed; the text came from JSON-LD for 18. Workday takes about 3 s per posting in the browser.

**Done when:**

- [x] The fetch test runs on the URL list and writes nothing to the DB.
- [x] You know roughly what share of URLs trafilatura alone can't read (about 2 in 3 before JSON-LD; about 2 in 5 need the browser with it).
- [x] Rerunning the fetch test with the Playwright fallback shows the Workday URLs now return full text.
- [x] 3b runs on 20 new postings without crashing, and the log shows a count per method.

### Step 4: LLM scoring

Files: `score.py`, `prompt.md`, `config.py`, `config.example.yaml`, `config.yaml`, `.env`.

Fill in `config.yaml` and `config.py`. `config.yaml` is gitignored, since it holds personal details; `config.example.yaml` is the committed template, with the same keys and placeholder values. If `config.yaml` is missing, `config.py` stops with a clear message: copy `config.example.yaml` to `config.yaml` and fill it in. `config.yaml` has one `user:` section (one user per DB; anyone else runs their own copy): name, resume path (in `data/`), preferences text, webhook env-var name, Discord user ID, ping threshold, and a no-sponsorship score penalty (0 for now), plus the model name. Create `.env` for secrets only: the LLM API key now, the Discord webhook URL in step 6. `.env.example` lists the same keys with no values.

**Task:** Write `score.score(posting, text)`, which calls an LLM API with the user's resume, their preferences, and the posting's title, company, location and description (the text from Step 3). There's no rule-based filter, so the model judges everything: fit, seniority, field and location. Require structured JSON back:

- `score` (0–100)
- `experience_level` (intern, new grad, or experienced)
- `eligibility_flags` (clearance required, US citizenship required, no sponsorship, TN mentioned), kept separate from the score. TN mentioned is only shown on the Discord post; it doesn't affect the score or pings
- `reason` (one line)
- `description_status` (`ok`, `closed`, `too_little` or `not_a_job_page`; see below)

Put the resume and preferences in the cached part of the prompt. Apply the user's no-sponsorship penalty to the score after the model returns. The answer is returned in memory and passed to Discord (Step 6); only `score` and `experience_level` are saved, once the posting is sent. This DB holds one user's scores; anyone else runs their own copy.

**Is the text really the job?** A page can be fetched fine and still not be the posting (Gruve's page read as its cookie banner). So the JSON also has `description_status`, one of:

| Value | Meaning | Where it goes (Step 6) |
|---|---|---|
| `ok` | a real job description | the main forum, as usual |
| `closed` | the page says the job is closed or no longer accepting applications | nowhere: logged and skipped |
| `too_little` | only a line or two about the job | the "couldn't read posting" channel |
| `not_a_job_page` | a cookie, login, error or CAPTCHA page, or some other page | the "couldn't read posting" channel |

The prompt says: if the page says the job is closed, answer `closed` even if it's short (a closed page usually is), so closed jobs don't land in the "couldn't read" channel. Anything but `ok` doesn't go to the main forum: `too_little` and `not_a_job_page` mean the scraper or the site is off and you want to look; `closed` is expected now and then (Simplify can add a posting days late, and a fresh DB fetches a week of backlog), so it's quiet.

**No description at all** (`fetch_method = failed`: a bot check like iCIMS's CAPTCHA or Tesla's "Access Denied", or a dead page): `score()` isn't called. Scoring on title, company and location alone isn't worth it. The posting goes to the "couldn't fetch posting" channel instead (Step 6).

**Done when:**

- [ ] Invalid JSON is retried once, then logged and skipped.
- [ ] A cookie page (Gruve's saved text) comes back `not_a_job_page`, a closed Workday page `closed`, and a normal posting `ok`.
- [ ] The run prints the token count and estimated cost.
- [ ] The API key loads from `.env`, and `.env` isn't in git.

### Step 5: Check the scores

**Task:** Add a command that scores a hand-picked list of posting URLs and prints a table of the results. Pick about 15 that have full descriptions: 5 you'd definitely apply to, 5 you'd definitely skip (including a senior role and a wrong-country role), and 5 borderline. Run it with two models (for example Haiku and Sonnet). Adjust the prompt until the obvious ones come out right, then set the ping threshold and decide the no-sponsorship penalty.

**Done when:**

- [ ] You're happy with the model choice and the threshold, and both are written into `config.yaml`.

### Step 6: Post to Discord

Files: `discord.py`, `db.py` (`mark_sent()`).

**Task:** Write `discord.post(posting, result)`. Post every scored posting, not only matches, to the user's forum-channel webhook with `thread_name` = "Company – Title (score)". The message body has the score, reason, location, eligibility flags and the link. Add forum tags with `applied_tags` (create the tags in the channel first): `match` or `below threshold`, the source, `no sponsorship` and `clearance`. Filtering the forum by the `match` tag then shows only matches. Ping (`<@USER_ID>` with `allowed_mentions`) only on `match`, and never for postings flagged clearance or citizenship required. Respect Discord rate limits: stay under 5 posts per 2 seconds and honor `429 retry_after`. After a successful post, `db.mark_sent()` saves `fetch_method`, `score`, `experience_level` and the `sent_to_discord_at` time on `postings` (empty means not sent yet), so nothing gets posted twice.

**Where each posting goes.** Only real descriptions reach the main forum. Each channel has its own webhook, all in `.env`:

| Case | Channel | Message | Ping |
|---|---|---|---|
| Scored, `description_status = ok` | main forum (as above) | score, reason, flags, link | on `match` |
| Scored, `too_little` or `not_a_job_page` | "couldn't read posting": the scraper or the site is off | company, title, link, `fetch_method`, the model's reason, the first ~300 characters we got | no |
| `closed` | none: logged, and marked done (`attempts = 3`, `last_error = closed`) so it isn't redone | – | – |
| `fetch_method = failed` (not scored) | "couldn't fetch posting": blocked or dead page | company, title, location, link, why it failed (e.g. `HTTP 403`, CAPTCHA) | no |
| Pipeline problems (Step 7) | alerts | collector errors, a posting failing 3 times, a bad API key | no |

Postings sent to either "couldn't" channel are marked sent like any other (with `score` empty when not scored), so they aren't posted twice. Channel names are up to you; only the webhook URLs matter to the code.

The "couldn't fetch posting" message needs to say why it failed, but `get_posting_text.fetch()` only returns `(text, fetch_method)` today; the reason (e.g. "plain download: HTTP 405; browser: 171 chars") is only logged. In this step, make `fetch()` also return it, and update the `run()` sketch in `CLAUDE.md`. A CAPTCHA isn't detected as such: it shows up as too little text.

**Done when:**

- [ ] Test posts show up as forum threads with the right tags.
- [ ] Filtering the forum by `match` shows only matches.
- [ ] Matches ping you and everything else doesn't.
- [ ] A high-scoring posting flagged clearance posts but doesn't ping.
- [ ] Re-running doesn't post duplicates.
- [ ] A `not_a_job_page` posting goes to the "couldn't read posting" channel, an iCIMS posting to "couldn't fetch posting", a `closed` one nowhere, and none of them to the main forum.

### Step 7: Run on a schedule on the laptop

Files: `__main__.py`, `db.py` (recording failures).

**Task:** Add `jobfinder run`, which runs every collector in a `COLLECTORS` list (just `simplify.fetch` for now), saves what they return with `db.save_new`, then loops over `db.to_process()` (`date_posted` in the last 7 days, not sent yet, `attempts` under 3), one posting at a time: get its description, score, post to Discord, mark sent (the `run()` in `CLAUDE.md`).

**When a posting fails**, log it, sort the failure into one of these types, and move on to the next posting. It isn't marked sent, so the next run redoes it from the start.

| Type | Examples | What happens |
|---|---|---|
| The posting is broken | `get_posting_text` crashes on the page; bad JSON twice; a Discord or LLM `400` (invalid post, prompt too long) | `attempts` +1 and `last_error` set. When `attempts` goes from 2 to 3, send one notice to the alerts webhook; after that `to_process()` skips it and nothing more is sent |
| A service is down | Discord or the LLM API unreachable, `5xx`, `429`; the posting's own site down for now (`get_posting_text` raises `SiteUnavailable`) | Not counted; it waits for the next run. Each run re-scores waiting postings until it's back, a few cents per outage |
| Our setup is broken | `401` / `403`: bad API key or webhook; the browser can't start or crashed (`get_posting_text` raises `BrowserUnavailable`) | Not counted (it would use up every posting's attempts within an hour). One alert, not one per run; for the browser, stop the run |
| No description at all | `fetch_method = failed`: bot check, dead page, text too short even after Playwright | Not a failure: not scored, sent to the "couldn't fetch posting" channel and marked sent (Step 6) |
| Not really the job | the model says `too_little` or `not_a_job_page` | Not a failure: sent to the "couldn't read posting" channel and marked sent (Step 6) |
| Job closed | the model says `closed` | Not a failure: nothing sent; `attempts = 3` and `last_error = closed` straight away, with no alert, so it isn't redone |

**A posting's site that stays "down" (to decide in this step).** `SiteUnavailable` means "try again next run", but some sites always answer bots with a 503 or 429, or always time out. Left alone, such a posting is fetched every 15 minutes for 7 days (about 670 requests to that site, which isn't polite) and then ages out without ever appearing in Discord. Suggested: count consecutive "down" runs per posting (a new column, e.g. `down_count`), and after about 12 (3 hours) give up: `fetch_method = failed`, sent to the "couldn't fetch posting" channel with the reason, e.g. "site down for 3 hours (HTTP 503)". At the least, log each one.

To retry a skipped posting after reviewing it, set its `attempts` back to 0. Put the command in `docs/runbook.md`. A skipped posting also stops mattering once it's more than 7 days old.

Use a lock file so two runs never overlap. Log to `data/logs/` with rotation. Schedule it every 15 minutes with Windows Task Scheduler running `wsl.exe` with the run script, which starts WSL if it isn't running. Cron inside WSL only fires while WSL is up, and WSL shuts down when idle. Runs missed while the laptop is asleep are fine, since the next run catches up.

Add a basic health check. If a collector errors, or a real download parses to 0 postings, post to a separate alerts webhook. A 304 (file unchanged, nothing downloaded) also returns 0 postings and must never alert: it happens on about half of all runs. At the end of each run, ping a free check-in service such as healthchecks.io, which emails you if the pings stop, because a run that never started can't report itself.

**Done when:**

- [ ] It runs on its own for 2–3 days and new posts show up without you doing anything.
- [ ] Breaking the Simplify URL on purpose posts an alert, and disabling the scheduled task triggers a healthchecks.io email.
- [ ] A posting that fails 3 times sends exactly one alert and is then skipped; setting `attempts` back to 0 makes the next run retry it.
- [ ] A run that gets a 304 sends no alert.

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
