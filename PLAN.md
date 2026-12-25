The plan for jobfinder, in plain English: what it does, how it works and why. Each step is one stage of the program, explained in the order it runs. How each step is built (files, functions, numbers, database tables) is in `SPEC.md`, with the same step numbers: read the step here first, then there. How we work and the code rules are in `CLAUDE.md`. Parked ideas (scrapers for company job sites, a Discord bot, K3s and more) are in `LATER.md`.

## What jobfinder is

jobfinder finds new-grad software jobs for me and tells me which ones are worth applying to. It runs every 15 minutes. Each run does five things:

1. **Find postings.** A scraper downloads the newest job postings from a job site. For now the only source is Simplify's New-Grad-Positions repo on GitHub; other GitHub job repos come later, each with its own scraper.
2. **Save the new ones.** Save each posting's link, company, title, location and date in a database, so each posting is only handled once.
3. **Get the job text.** Open each new posting's link and pull out the job description.
4. **Score it.** Ask an LLM to compare the description with my resume and what I'm looking for, and give a score from 0 to 100 for how well I fit.
5. **Send it to Discord.** Post every scored job to a Discord forum. Only jobs that score high enough ping me, plus the few I have to check myself.

## How a run works

A run first collects: each scraper gets its new postings, and the new ones are saved (Step 1). Then it handles the saved postings that are still waiting, **one at a time, start to finish**: get the description (Step 2), score it (Step 3), post it to Discord and mark it sent (Step 4). Only then does it move on to the next posting.

- **Which postings are waiting:** posted in the last 7 days (I only apply to jobs about a week old or newer), not sent to Discord yet, and not failed 3 times.
- **Nothing big is stored.** The description and the LLM's answer are only kept in memory while that one posting is being handled. Discord is the record of them.
- **If anything goes wrong partway,** the posting isn't marked sent, so the next run starts it again from the beginning (Step 5).

## The steps at a glance

| Step | Stage | Built in parts |
|---|---|---|
| 0 | the project, its folders and files | |
| 1 | get new postings and save them | 1a download and read · 1b database, "has it changed?" check, "did we miss any?" check |
| 2 | get each posting's description | 2a test on a list of links · 2b test on real postings · 2c real-browser fallback |
| 3 | score each posting with an LLM | 3a scoring · 3b check the scores and tune the prompt |
| 4 | post each posting to Discord | |
| 5 | run on its own every 15 minutes, and handle failures | |
| 6 | add more sources | 6a first README repo · 6b a few more |

Each step is explained in the order the program runs it. Its parts are listed in the order we build them, so each part can be tested on its own.

*Old step numbers (Dec 2026, before the merge): old 1–2 → 1a–1b, old 3 → 2, old 4–5 → 3a–3b, old 6 → 4, old 7 → 5, old 8–9 → 6a–6b. Commits and session notes from before then use the old numbers.*

## Step 0: Repo setup

**Goal:** create the Python project with its full layout now, so the structure is decided once. Each file starts as a stub: a one-line note saying what it will hold. The step that fills a file in explains it in detail. We work inside WSL (Linux on the Windows laptop), and `uv` installs Python and the libraries.

```
jobfinder/
├── src/jobfinder/
│   ├── __main__.py
│   ├── dev_commands.py
│   ├── models.py
│   ├── simplify.py
│   ├── db.py
│   ├── get_posting_text.py
│   ├── config.py
│   ├── score.py
│   ├── prompt.md
│   └── discord.py
├── tests/
│   └── fixtures/
├── data/
├── docs/  (sessions/, notes/)
├── config.example.yaml, config.yaml
├── .env.example, .env
├── .gitignore, pyproject.toml
└── CLAUDE.md, PLAN.md, SPEC.md, LATER.md
```

**The program (`src/jobfinder/`)**, in the order the steps build it:

- **`__main__.py`** (Steps 0, 1, 4, 5): where the program starts. It defines every command you can type (like `jobfinder run` or `jobfinder fetch-test`) and links each one to a function. The code for the real commands is written here, because they're the actual pipeline: `jobfinder run` does one full pass (scrape, save, get text, score, post), `jobfinder collect` does just the scrape-and-save part, and `jobfinder process` does the rest (get text, score, post). `jobfinder discord-setup` creates the forum tags, and you only run it when they change. The task scheduler runs `jobfinder run` every 15 minutes. The dev commands' code lives in `dev_commands.py`.
- **`dev_commands.py`** (Steps 1, 2, 3, 4): the code behind the dev commands. These are like bigger tests you run by hand: each one tries one stage on real sites and prints what happened. For example, `jobfinder fetch-test` downloads a few job pages and shows what text it got. Their names are defined in `__main__.py` with all the other commands, but their code lives here because they aren't part of the real pipeline. They never change the database, and only `discord-test` posts to Discord, only in the test forum. Unlike `tests/`, they use the live internet, and you read the output yourself.
- **`models.py`** (Step 1): defines a `Posting`, the information we keep about each job: company, title, link, location and date posted. Every scraper turns what it finds into `Posting`s, so the rest of the program treats all job sites the same way. These are what get saved in the database.
- **`simplify.py`** (Step 1): the scraper for Simplify. It downloads the newest part of Simplify's job list from GitHub and turns each job into a `Posting`. Each later source gets its own scraper file.
- **`db.py`** (Steps 1, 2, 4, 5): everything that reads or writes the database. It creates the database the first time, saves postings we haven't seen before, picks which postings still need to be handled, marks a posting as sent to Discord, and counts failures.
- **`get_posting_text.py`** (Steps 2, 4): opens a posting's link and pulls out the job description. It first tries a plain download. If that gives too little text (common on pages built with JavaScript), it opens the page in a real browser in the background.
- **`config.py`** (Steps 3, 4): loads your settings from `config.yaml` (where your resume and preferences are, the model, the score thresholds, the Discord forums) and your secrets from `.env` (API key, Discord bot token), so other files can use them. It loads and checks them once, at the start of a run, so a missing file or key stops the run straight away with a clear message.
- **`score.py`** (Step 3): sends one posting plus your resume and preferences to the LLM. It gets back a score from 0 to 100, a short reason (2–3 sentences at most), and flags like "needs US citizenship".
- **`prompt.md`** (Step 3): the instructions we give the LLM, as plain text. `score.py` reads this file. It's kept separate so the wording is easy to edit while tuning.
- **`discord.py`** (Step 4): posts each scored job to your Discord forum with tags (`canada`, `90+`, `no sponsorship`…), and pings you for matches and for postings you have to check yourself. It also creates those tags in the first place.

**Everything else:**

- **`tests/`**: automated checks, run with `uv run pytest`. They never use the internet. **`fixtures/`** holds saved copies of real pages and Simplify data for them to check against.
- **`data/`** (not in git): the files the program makes and uses while it runs. That's the database (`jobfinder.db`), your resume, the list of Discord tag IDs (Step 4), and the log files. The logs are what the main program writes as it runs on its own every 15 minutes: one line per event, like "12 new postings" or "posting 123: page returned 403". They're how you check afterwards what happened. `data/` also holds output from the dev commands, e.g. pages `fetch-test` saved so you can look at them.
- **`docs/`**: docs about the project. `sessions/` (my notes after each session) and `notes/` (the code map: which function is in which file) aren't in git.
- **`config.example.yaml` → `config.yaml`**: your settings. The example is in git with placeholder values. You copy it to `config.yaml` and fill in your own, and that copy isn't in git because it holds personal details.
- **`.env.example` → `.env`**: same idea for secrets (API key, Discord bot token). Never in git.
- **`.gitignore`**: the list of files git must never save (`data/`, `.env`, `config.yaml`…).
- **`pyproject.toml`**: the project's name and the libraries it needs. `uv` reads it to install them.
- **`CLAUDE.md`, `PLAN.md`, `SPEC.md`, `LATER.md`**: how we work; this plan (what and why, in plain English); the spec (how each step is built: files, functions, numbers); and parked ideas.

**Done when:**

- [ ] `python -m jobfinder --help` runs.
- [ ] Every file in the layout exists with its one-line note.
- [ ] The first commit is in, and `git status` stays clean after creating a test file in `data/`.
- [ ] Session notes for this step exist in `docs/sessions/`.

## Step 1: Get new postings

Every run, we get Simplify's new postings and save the ones we haven't seen before.

**Where the postings come from.** Simplify keeps its whole job list on GitHub in one big file, `listings.json` (its address is in `SPEC.md`). JSON is a common text format for data. The file holds every posting Simplify has ever listed, as one long list, and the table on their README page is built from it. Simplify adds new postings **at the end** of the file. (Checked Nov 30, 2026 against older copies: all 240 postings added over 6 days landed at the end. Old entries only get edited, deleted, or now and then moved to the end, which saving handles: see 1.4.)

### 1.1 Is there anything new?

First we open our database, `data/jobfinder.db`. On the very first run it doesn't exist yet, so it's created with its tables.

Every file on GitHub has an **ETag**: a hash of the file's contents. If the file changes, its ETag changes. After each download we save the file's ETag in its own table, `etags`, in the same database.

So each run starts by looking in the `etags` table for a saved ETag for this file:

- **None saved** (the very first run): there's nothing to compare. We just ask GitHub for the file's size and its ETag, and go on to download.
- **One saved:** we send it to GitHub with our first request, and GitHub compares it with the file's current ETag.
  - **Same:** the file hasn't changed. GitHub answers `304 Not Modified` and sends nothing, and we stop collecting here. Simplify updates the file about every 30 minutes, so this happens on about half of our 15-minute runs. (The rest of the run still goes ahead, to finish postings an earlier run didn't get to.)
  - **Different:** the file has changed. GitHub sends the new ETag and the file's total size, and we go on. The new ETag is saved later, in 1.4.

That first request is a **HEAD request**: it asks for the file's details (ETag, size), not its contents, so it costs almost nothing.

### 1.2 Download the newest part, and make it readable

The file is large and almost all of it is old, so we never download the whole thing. We only download its last 300 KB (300,000 bytes): about 400 postings, roughly a week of new ones.

To ask for part of a file, we send a **`Range` request**: "send me only bytes X to Y". GitHub only accepts exact positions here. It refuses "send me the last 300,000 bytes" (that gets an error, `501`). So we use the total size from 1.1 to work out the positions ourselves:

```
file size:        5,000,000 bytes
we want:          the last 300,000
so we ask for:    bytes 4,700,000 to 4,999,999   (the first byte is number 0)
```

The file is one long list: `[ {posting}, {posting}, … ]`. Our piece ends cleanly with the last posting and the closing `]`, but it starts in the middle of some posting:

```
…"title":"Data Analyst"},{"company":"RBC","title":"Software Developer",…},{…}]
 └─ half a posting ────┘ └─ keep from here ──────────────────────────────────┘
```

We throw away everything up to and including the first `},` (the half posting and the comma after it), keeping the `{` where the next posting starts, and put `[` in front:

```
[{"company":"RBC","title":"Software Developer",…},{…}]
```

Now it's a valid list we can read.

- We do this cut before turning the bytes into text. A letter like `é` takes more than one byte, so if one was cut in half at the start, turning it into text would fail. Cutting first throws the broken half away.
- If the result still can't be read, we try once more with a bigger piece.

### 1.3 Did we miss anything? (the overlap check)

**The problem.** Our piece holds the newest ~400 postings. Normally that's far more than was added since the last run, 15 minutes ago. But if more than ~400 were added (Simplify added a big batch at once, or the laptop was off for days), the extra ones sit above our piece, and we'd never see them:

```
A           ← last posting we saw
163 new     ← missed: above our piece
437 new     ← our piece: nothing we know at its start → retry bigger
```

**The check.** We look at the start of **our piece** (not the whole file): its oldest quarter, about 110 of its ~400 postings. That's the part furthest from the bottom, where moved postings land (see the tricky cases below). If our piece reaches back far enough, many of those are postings we saved on an earlier run (normally about 55 of the 110). So the rule is: **at least 3 postings at the start of our piece must already be in the database.** Then we know nothing was missed.

The file's total size doesn't matter here. It grows and shrinks as postings are added and deleted, but we only ever look at its end.

**If the check fails**, more was added than our piece holds. We download a bigger piece, about 1 MB (~1,300 postings, 3–4 weeks of additions), and check again.

**If it fails again**, we stop trying. We save all ~1,300 postings, write a warning to the log so you know it happened, and carry on as normal. There's no third, bigger download. This needs weeks of postings to pile up (e.g. the laptop off for weeks). Anything still missed would be more than ~1,300 postings back: weeks old, so outside our 7-day window anyway.

(The bigger piece also holds a few hundred older postings we never had. They get saved too, but the 7-day window keeps them from being handled. On the very first run the database is empty, so there's nothing to compare with and the check is skipped.)

**Two tricky cases, and why the rule is "at least 3 in the oldest quarter":**

- **Why only the oldest quarter, not the whole piece?** Simplify sometimes moves an old posting to the end of the file (about once a day). We already have it, so if it lands near the end of our piece, checking the whole piece would find it and wrongly decide there's no gap. Checking only the start of the piece keeps away from the end.
- **Why 3, not 1?** A moved posting can still end up near the start of our piece, if it was moved in the middle of a gap and more postings were added after it:

  ```
  A           ← last posting we saw
  163 new     ← missed
  X           ← old posting we already have, moved here   ┐
  436 new                                                 ┘ our piece
  ```

  With a rule of 1, X alone would pass the check, and the 163 would be missed with no warning. A real overlap has about 55 known postings at the start; moved ones are 1, maybe 2. So 3 tells them apart. If 3 ever causes a retry we didn't need, the only cost is one 1 MB download.

(Closed postings and skipped categories (1.4) are never saved, so some of the start won't match even in a normal overlap. About 85% of entries are open, and about 60% of those are in a category we keep, which still leaves far more than 3.)

### 1.4 Save the new ones

**First, turn each entry into a `Posting`.** A **`Posting`** (our data model, written once in `models.py`) is a small bundle holding the facts we keep about a job: source, company, title, link, location, date posted. It's a convenience for the code, to make job data easy to read and pass around. The database never sees it.

- **A scraper fills one in for each job it finds.** Simplify's entries use their own names and formats (the date is seconds since 1970, the locations are a list), and other sources (Step 6) will differ again. Converting once, in the scraper, means nothing after it has to care where a job came from.
- **Saving** pulls the plain values out of each `Posting` and writes them into the `postings` table as one ordinary row, with a normal SQL `INSERT`. The database only stores plain text and numbers.
- **Reading** is where it helps most. The database hands back each row as a bare list of values in column order. The code turns each row into a `Posting` (the date text becomes a real date again), so later steps can write `posting.title` instead of remembering which position in the row the title is.
- **Passing between steps:** getting the description, scoring and posting to Discord each take one `Posting`, not six separate values.

The fields:

| Field | Required? | What it holds |
|---|---|---|
| `source` | yes | which scraper found it: `simplify` |
| `company`, `title` | yes | |
| `normalized_url` | yes | the job's link, cleaned up (below). Two postings with the same link are the same job. |
| `location` | no | Simplify's list of places, joined with `; ` |
| `date_posted` | no | the date in Simplify's entry: usually when the company posted it, sometimes later (see "What the database remembers"). Always in UTC (one world time, so dates from different places compare correctly). Saved in the DB as `YYYY-MM-DD HH:MM`. Sources that only give a day use midnight. |
| `category` | no | Simplify's label, like "Software". Used to skip some, never saved. |

Entries Simplify marks closed or hidden are skipped here, so they never reach the database. So are categories we've chosen to skip: Quant, Product and Hardware. Software and AI/ML/Data are kept, and the LLM scores them (AI/ML/Data includes data-engineering jobs).

**Cleaning up links.** The same job can show up with slightly different links, e.g. one with `?utm_source=simplify` on the end. Since the link is how we tell postings apart, we clean it up first:

- make the site name lowercase (not the rest: some sites care about case there);
- remove tracking parts that don't change the page (like `utm_source=…`), but keep every other part;
- remove a `/` at the very end.

**Then save.** Save each posting whose link isn't in the database yet, and skip the ones that are. This is also what handles postings Simplify moved to the end of the file: we already have them, so they're skipped.

**The ETag from 1.1 is saved here too, at the very end.** A saved ETag means "we've already handled this version of the file". So it must only be saved once the postings are really in the database. If the program crashed after saving the ETag but before saving the postings, the next run would send that ETag, GitHub would answer "unchanged", and we'd stop, so those postings would never be saved. That's why the postings and the ETag are saved together, in one go: a crash saves neither, and the next run simply downloads again.

### What the database remembers, and the rules

For each posting: its details (the `Posting` fields), and later whether it's been sent to Discord, its score, and how many times it failed. It never stores the description or the LLM's answer. All the columns are created at the start, so the table never has to be rebuilt.

- **A posting is new if its link isn't in the database.** Never by date.
- **One date: the one in Simplify's entry for the job.** It's usually the day the company posted it, and sometimes later (likely when Simplify added it). `collect` saves it in our database, and the Discord post shows it as "Posted". We don't save when we first saw a job ourselves. A posting Simplify adds more than a week late is outside the 7-day window, so it's skipped on purpose.
- **First run** (empty database): save every posting in the piece. The 7-day window keeps the old ones from being handled.

### Built in two parts

- **1a. Download and read** (1.2 and 1.4, without saving): download the end of the file, make it valid JSON, turn each entry into a `Posting`. A dev command, `jobfinder simplify-test`, prints a summary so you can check.
- **1b. The database** (1.1, 1.3 and the saving in 1.4): the database, the ETag check, the overlap check, and the `jobfinder collect` command, which runs all of Step 1 once.

**Done when:**

- [ ] 1a: Running it prints the summary, and the top few postings in the README's software section are in the chunk.
- [ ] 1a: Cutting the chunk at a few different sizes always parses cleanly.
- [ ] 1a: There are unit tests for `normalize_url` on a few real URLs from the file.
- [x] 1b: A second run right after the first reports 0 new.
- [x] 1b: Deleting one row and re-running reports exactly 1 new.
- [x] 1b: A run with the file unchanged gets a 304 and downloads 0 bytes.
- [ ] 1b: A run after an update downloads only the bottom chunk, and the overlap check passes.
- [x] 1b: Forcing the overlap check to fail (delete the newest ~20 rows, then use a 5 KB chunk) retries with a bigger chunk. Expect a few hundred new, not 20: the 1 MB retry also saves older postings the 300 KB chunk never held. Delete the DB and run `collect` again afterwards to get back to normal.
- [x] 1b: A test using the real saved Simplify slice shows an old posting moved to the end doesn't fool the overlap check.
- [x] 1b: A test shows two moved postings sitting in the oldest quarter still trigger the retry.

## Step 2: Get each posting's description

From the database, take the postings that are waiting (see "How a run works"), oldest first. For each one, Simplify only gives us a link, so we open the posting's page and pull out the job description.

### 2.1 The right page

Some links go to the application form instead of the posting. On sites where the posting is the same link minus the last part (Lever, Ashby, Workable), we open the posting instead.

### 2.2 A plain download first

Download the page's HTML (the code a browser turns into a page), without running any of its JavaScript. This is fast and light. Then read the description from it, best way first:

1. **The hidden job block (JSON-LD).** Many job pages include a hidden block of structured data meant for Google Jobs. It holds the company's own description, cleanly. We use it if it's long enough to be a full description, not a summary.
2. **The page's main text.** Otherwise a library (trafilatura) guesses which part of the page is the main text. We use it if it's long enough. Its wrong guesses (a cookie banner, a menu) are usually short.

### 2.3 A real browser if needed

Some pages are built by JavaScript, so a plain download is almost empty. Then we open the page in a real browser running in the background, with no window (Playwright, a tool that drives Chrome), let it build the page, and read it the same two ways.

- Some sites skip straight to the browser, because their plain download never works (Workday).
- Some company pages show the job inside a window from a job site (e.g. Greenhouse). The browser reads those windows too, and prefers them to the company's outer page.
- **We never get around bot checks.** If a site shows a CAPTCHA to automated browsers (iCIMS does), we don't try to get past it.

### 2.4 How it can end

| What happened | What we do |
|---|---|
| We got the description | go on to scoring (Step 3) |
| Blocked or gone: a bot check, a dead page, too little text even in the browser | no score; it goes to the "needs a look" forum (Step 4) and is marked sent |
| Closed: Workday's page says "The page you are looking for doesn't exist." | no score, posted nowhere, marked done (added in Step 4) |
| The site is down for now (it's broken on its side, or says "slow down", or doesn't answer) | leave the posting alone; the next run tries again |
| Our browser can't start or has crashed | stop the whole run: otherwise every posting that needs the browser would end up "blocked" |

### Built in three parts

- **2a.** A dev command, `jobfinder fetch-test`, that tries a file of links I picked (Workday, Greenhouse, Lever, Ashby, iCIMS, Oracle, Workable, and company-built pages). It prints how much text it got and where from, and saves each page for me to look at. Nothing goes in the database.
- **2b.** Picking the waiting postings from the database, and a way to run the same test on them. Still nothing saved.
- **2c.** The real-browser fallback (2.3).

**Done when:**

- [x] The fetch test runs on the URL list and writes nothing to the DB.
- [x] You know roughly what share of URLs trafilatura alone can't read (about 2 in 3 before JSON-LD; about 2 in 5 need the browser with it).
- [x] Rerunning the fetch test with the Playwright fallback shows the Workday URLs now return full text.
- [x] 2b runs on 20 new postings without crashing, and the log shows a count per method.

## Step 3: Score each posting

Scoring happens inside the per-posting loop (see "How a run works"). As soon as Step 2 gets one posting's description, it goes straight to the LLM, and the answer goes straight to Discord (Step 4), before the next posting is started. Nothing is scored in a batch, and the description is never saved.

### 3.1 Ask the LLM

Send the LLM (Claude, through the Anthropic API) my resume, what I'm looking for (my preferences), and the posting: title, company, location and description. A very long description is cut to 10,000 characters first, so one odd page can't cost a lot or go over the API's size limit. Real descriptions are about 4,900 characters on average; the longest one we've saved (J&J's, about 10,300) loses only its last few lines, a disability-accommodation note and privacy links. Every cut is logged, so if cuts start losing lines that matter (like a citizenship line at the very bottom), we raise the limit. The only filter before this is Simplify's category (1.4): the LLM judges everything else, including fit, seniority, field and location.

We use Claude Haiku, the cheapest model; 3.5 explains how we checked it's good enough.

**Paying less for the part that never changes: prompt caching.** Every request has two parts. The first is the same every time: the instructions (`prompt.md`), my resume and my preferences, about 3,900 tokens. The second is the posting, which is different every time. Without help, the API would charge full price to read that same first part again for every posting.

The API can remember the start of a request for a short while. This is called **prompt caching**, and the remembered part is the **cache**. It works like this:

- We mark where the unchanging part ends. The first request after a while sends it as usual, and the API saves it. That costs a little extra: 1.25× the normal input price, once.
- For the next 5 minutes, any request that starts with exactly the same text reads that part from the cache at a tenth of the normal price (0.1×). Each read restarts the 5 minutes.
- The match goes from the very start, and any change, even one letter, means no match. That's why the unchanging part goes first and the posting goes last. Editing my resume or the prompt is fine: the next request just saves the new version once.

So in a run, postings come seconds apart: the first one saves the cache and the rest read it. Runs are 15 minutes apart, so the cache has expired by the next run, and each run that has postings to score saves it once again.

Measured Dec 19, 2026 on 5 saved texts: the first request wrote 3,892 tokens to the cache, and the other four each read the same 3,892 back. A posting cost about $0.0002–0.0007 (mostly depending on how long its description is), roughly half of what it would cost without the cache. The amounts are tiny either way; caching is still worth it because it's one setting and makes nothing harder. (A 1-hour cache also exists and would last between runs, but saving it costs 2× instead of 1.25×; at these prices the difference is a few cents a day, so we keep the 5-minute one.)

It answers in a fixed format (JSON). We send the API the exact shape the answer must have (which fields, and which values each can take), and the API holds the model to it, so a field can't go missing and a place can't be made up. When the answer comes back, our code still checks every field (e.g. the score is a whole number from 0 to 100), because an answer cut off partway, or a refusal, can still be wrong. An answer that fails the check counts as a bad answer (3.3).

**How the answer is described and checked: pydantic.** Pydantic is a Python library for describing data and checking it. We write the answer's shape once, as a small class listing each field and what it may hold (the score is a whole number from 0 to 100, the place is one from the list below, and so on). That one description does two jobs, both about the **answer** (the request we send is just text):

- **Before:** pydantic turns it into a JSON schema (a standard way of writing down a JSON shape), which we send with the request. That's the "exact shape" the API holds the model to.
- **After:** pydantic reads the answer's JSON text, checks every field against the description, and turns it into a Python object, so later code can write `answer.score`, like `posting.title` (1.4). If any field is wrong, it raises an error, and that's how our code knows the answer was bad.

Writing the shape once means the schema we send and the check we run can't drift apart. The answer has:

- a **score** from 0 to 100: how well I fit. 3.5 explains how it's worked out. The LLM never sees my thresholds, so it doesn't decide what counts as a match: our code does;
- the **experience level**: `intern`, `new_grad` or `experienced`;
- two **flags**, kept separate from the score. They become tags on the Discord post (Step 4):
  - **clearance or citizenship**: the job needs a US security clearance, or is only open to US citizens, or to a list such as US citizens, green card holders and refugees (often called an export control rule). I can't apply to these, so they never ping me. A Canadian clearance doesn't set this flag, because I can get one;
  - **no sponsorship**: the job says it won't sponsor a visa. This usually means the H-1B visa, and a TN (a US work visa for Canadians) often still works, so it doesn't block anything. It's tagged for me to review;
- a **place**: one tag for where the job is (below);
- a short **reason**: 2–3 sentences at most;
- whether the text is really the job (3.2).

**The place.** The LLM picks one from a fixed list. It goes by the posting's location, which we pass in the prompt, and the description. The location comes from Simplify and is almost always there, but it's written many different ways, and it's optional (a source may leave it out), so the description is the backup. In Step 4 it becomes a country tag, plus a city tag for the Canadian cities, so I can filter the forum by either.

| Place | Covers |
|---|---|
| `toronto` | Toronto, the GTA (Mississauga, Markham…), and remote in Canada |
| `ottawa` | Ottawa and Gatineau |
| `waterloo` | Kitchener-Waterloo |
| `montreal` | the Montreal area |
| `vancouver` | the Vancouver area |
| `calgary` | Calgary |
| `canada other` | anywhere else in Canada |
| `us` | anywhere in the US, remote included |
| `uk` | anywhere in the UK, remote included |
| none | anywhere else, or the place can't be worked out |

If a posting lists several places, the LLM picks in this order:

1. `toronto`, if any of the places counts as Toronto.
2. Otherwise the first Canadian city listed, or `canada other`. A job I can take in Canada beats a US one.
3. Otherwise `us`, if any place is in the US.
4. Otherwise `uk`, if any place is in the UK.
5. Otherwise none.

For example, a job in SF, NYC or remote in Canada gets `toronto`; a job in Vancouver or Seattle gets `vancouver`.

Postings we couldn't get a description for (Step 2) aren't scored: a score from the title alone isn't worth it.

My settings live in `config.yaml` (where my resume and preferences are, the model, how hard it thinks, the two thresholds, and the model's prices) and the API key in `.env`. The resume and preferences are markdown files in `data/` (`resume.md` and `preferences.md`). `config.yaml` only points to them, so I can edit them without touching the settings file.

**How the settings are loaded: a `Settings` bundle.** At the start of a run, the settings are read once and put into a `Settings`: a small bundle with one named field per setting (the resume text, the preferences text, the model, and so on). It's the same idea as a `Posting` (1.4): code writes `settings.model` instead of `config["model"]`. That matters for three reasons:

- **Mistakes show up early.** A typo like `settings.modle` is flagged by the editor before anything runs. With `config["modle"]`, the typo would only be found when that line runs, possibly in the middle of a run.
- **Everything is checked once, up front.** If anything is missing (the settings file, the resume, the preferences, the API key), the run stops straight away with a message saying what to fix, instead of failing partway through.
- **Easy to test.** A test can make its own `Settings` (a made-up resume, no prices) and hand it to scoring, without needing a real `config.yaml`.

### 3.2 Is the text really the job?

A page can download fine and still not be the posting: the text can be a cookie banner, a login or error page, a CAPTCHA, or the site's menus and marketing with no job in it. So the LLM also says what the text is:

| Answer | Meaning | Where it goes (Step 4) |
|---|---|---|
| ok | a real job description | the jobs forum |
| closed | the page says the job is closed | nowhere: logged and skipped |
| too little | only a line or two about the job | the "needs a look" forum |
| not a job page | a cookie, login, error or CAPTCHA page, or menus and marketing | the "needs a look" forum |

Closed jobs are expected now and then (Simplify can add a posting days late), so they're skipped quietly. The other two mean the scraper or the site is off, and you'll want to look.

### 3.3 When scoring fails

If the LLM's answer isn't valid JSON or fails our check (3.1), we ask once more. If scoring still fails, it says which of three kinds of failure happened, because Step 5 handles each one differently:

| What happened | Example | What Step 5 does |
|---|---|---|
| The answer was bad | invalid JSON or a failed check, twice; the answer cut off; the model refused | counts a failed attempt for this posting |
| The API is down for now | it's broken on its side (`5xx`), says "slow down" (`429`), or doesn't answer | tries again next run |
| Our setup is broken | a bad API key | stops and sends an alert |

### 3.4 Token count and cost

Scoring prints how many tokens (the pieces of text the LLM counts and charges by) it used, and what that cost. The token count comes back with every answer from the API. The cost needs the model's prices, which I type into `config.yaml` myself. If they're not set, it prints "cost: unknown" and carries on.

### 3.5 How a score is worked out, and checking it

**What the scores mean: bands.** A bare number like 74 is hard to judge, so each range of scores has a plain meaning:

| Score | Meaning |
|---|---|
| 90–100 | dream job: definitely apply |
| 80–89 | strong fit |
| 70–79 | decent fit |
| 60–69 | maybe: I could apply if I wanted to |
| below 60 | skip |

**How the LLM gets to a number.** Left to pick a number freely, Haiku gave most good jobs about 80. So it follows steps instead:

1. **Pick the role tier**, from 1 (cloud, SRE, DevOps: what I want most) to 5 (graphics, ML research, non-software). It goes by the work described, not the job title: a cloud job on a robotics team is a cloud job.
2. **Pick the company group.** A is well-known tech companies (Amazon, GitLab, Shopify). B is other big, established companies (the banks, IBM, Walmart). C is everyone else.
3. **Look up the range** for that tier and group:

| | A | B | C |
|---|---|---|---|
| Tier 1 | 95–100 | 90–94 | 85–89 |
| Tier 2 | 90–94 | 85–89 | 80–84 |
| Tier 3 | 84–88 | 75–79 | 70–74 |
| Tier 4 | 65–69 | 62–66 | 60–64 |
| Tier 5 | 0–59 | 0–59 | 0–59 |

4. **Place the job in that range** by how well it fits my resume and preferences. It only goes below the range for a real problem, like asking for 3+ years of experience.

The tiers and groups are in `data/preferences.md`, and the steps and the table are in `prompt.md`.

**What the score leaves out.** The score only says how good the job is. These are handled separately:

- **The country.** Canada, the US and the UK are scored the same. Canada comes first through the thresholds below.
- **Whether I'm allowed to apply.** The flags handle that (3.1).
- **My chances of getting it.** The LLM would only be guessing.

**The two thresholds.** A job is a match, and can ping me, at **80 in Canada** and **83 anywhere else** (the US, the UK, or a place that couldn't be worked out). A job outside Canada has to be a bit better to be worth it. The LLM never sees these numbers.

**Checking the scores.** I picked 16 real postings and wrote down my own guess for each. A dev command, `jobfinder score-check`, scores all of them and prints the results next to my guesses. Run it after any change to the prompt, my preferences or the model.

- It scores each posting 3 times, because the LLM's score moves a little from run to run.
- It uses saved descriptions, not the live links. A live page can change or close. With saved text the input is always the same, so I can tell what my edit did.

**The model: Haiku.** With these steps it agrees with me closely enough, for about $0.0005 a posting. Sonnet costs about 13 times more, so it's only worth trying again if Haiku starts getting clear cases wrong.

### Built in two parts

- **3a.** Scoring (3.1 to 3.4), the settings files, and a dev command, `jobfinder score-test`, for the hand checks below. It scores a few saved texts, the oldest N waiting postings (at most 20, so never the whole database), or links I paste in. For each one it prints what went in (company, title, location, date, link, the start of the description) and what came out (score, page kind, level, place, flags, reason, token count and cost), then a summary table of all of them. It saves nothing to the database and posts nothing.
  - **Trying it on real postings:** first pick the postings with a quick database query (e.g. Canadian postings from the last 5 days), then paste their links into `score-test`. It fetches and scores them one at a time, like a real run. It keeps a copy of each description it fetched, so the same texts can be scored again after a prompt change.
- **3b.** Tuning the prompt and preferences, the two thresholds, and `jobfinder score-check`, which scores the hand-picked list and prints the results next to my guesses (3.5).

**Done when:**

Two kinds of check below. A **test** runs with `uv run pytest`, never uses the internet, and fakes the LLM's answer. A **hand check** sends real text to the real LLM (a few cents); you run it and read the output.

- [x] 3a (test): Invalid JSON is retried once, then logged and skipped.
- [x] 3a (test): Each of the three kinds of failure in 3.3 is reported as its own kind.
- [x] 3a (hand check): A page that isn't the job (Gruve's outer page, saved from before Step 2 learned to read its embedded window: menus and marketing, no job) comes back `not_a_job_page`, a closed Workday page `closed`, and a normal posting `ok`.
- [x] 3a (hand check): Scoring prints the token count and the cost, or "cost: unknown" when the prices aren't set.
- [x] 3a: The API key loads from `.env`, and `.env` isn't in git.
- [x] 3b: You're happy with the model choice and the thresholds, and both are written into `config.yaml`.

## Step 4: Post to Discord

### 4.1 Where each posting goes

There are three Discord forums. In a forum, every post is its own thread.

- **jobs:** every job we scored.
- **needs a look:** jobs we couldn't score properly, so I can check them myself.
- **test:** everything `jobfinder discord-test` posts (4.6). Real runs never post here.

Where a real posting goes:

| Case | Forum | The post has | Ping? |
|---|---|---|---|
| Scored, a real description | **jobs** | score, reason, location, date posted, flags, source, link | only if it's a match |
| Scored, but too little or not a job page | **needs a look** | company, title, link, date posted, how we fetched it, the LLM's reason, the first ~300 characters | yes |
| Couldn't get the description | **needs a look** | company, title, location, date posted, link, why it failed (e.g. "HTTP 403") | yes |
| Closed | nowhere | | |

**Needs a look** is one forum, not two, because I do the same thing in both cases: open the link and see for myself. Every post there pings me, the same way a match does (4.2), because the score can't tell me whether the job is worth it. Some of it will be noise: iCIMS jobs always land there, because its CAPTCHA blocks us.

**Closed Workday jobs.** Workday shows "The page you are looking for doesn't exist." for a closed job. That page is usually too short to count as a description, so it would land in "needs a look". Step 2 is changed to spot that sentence on Workday pages and call the job closed. We go by the sentence, not just by the site being Workday, so a valid Workday job that fails to load still reaches me.

Step 5 adds a fourth place, for alerts about the program itself.

### 4.2 The tags

In the jobs forum, each thread's name shows the score, and the thread gets tags. Tags are what I filter the forum by. This is the full list, 14 in all:

| Kind | Tags | When a job gets one |
|---|---|---|
| Score | **90+**, **80s**, **70s** | the range the score is in: 90 to 100, 80 to 89, or 70 to 79. Below 70: no score tag |
| Country | **canada**, **us**, **uk** | from the LLM's place (3.1). Remote counts. None if the place couldn't be worked out |
| City | **toronto**, **ottawa**, **waterloo**, **montreal**, **vancouver**, **calgary** | the LLM's place is that city. The job gets `canada` too. Anywhere else in Canada gets only `canada` |
| Can I apply? | **clearance/citizen** | the LLM's clearance-or-citizenship flag is set: the job needs a **US** security clearance, or is only open to US citizens (or a list like citizens and green card holders). A Canadian clearance doesn't count: I can get one. (The name is short because Discord allows 20 characters) |
| | **no sponsorship** | the LLM's no-sponsorship flag is set: the job says it won't sponsor a visa |

**Combining them.** With the forum's tag matching set to "Match All", a post must have every tag I select. So `canada` + `90+` shows the best Canadian jobs, `canada` + `80s` the next best, and `toronto` + `80s` narrows it to one city. Each job has only one score tag, so seeing the 90s and the 80s of one country takes two looks.

To turn it on in Discord: open the forum, click **Sort & View**, and choose **Match All**. Without it, picking `canada` + `90+` shows every post that has either tag.

**Why these and no more.** Discord allows 5 tags on a thread. The most a job can get is exactly 5: a score, `canada`, a city, and both of the last two. So two things are left out:

- **No "match" tag.** The score tags say more. "Match" only decides pings now (below).
- **No tag for the source** (e.g. Simplify). It's written in the post instead.

**Pings.** In the jobs forum, only matches ping me: 80 or more in Canada, 83 or more elsewhere (3.5). Our code decides this, not the LLM. So a US job scoring 81 gets `80s` but doesn't ping. The last two tags affect pings differently:

- **clearance/citizen never pings**, whatever the score. I can't apply to these.
- **no sponsorship still pings** if it's a match. Often the company only means the H-1B visa, and would still hire me on a TN (a US work visa for Canadians). Not always, so the tag tells me to check before applying.

**How a ping reaches me: a message inside the post.** Every post in a forum is also a small chat, and its first message is the job itself. For a match, and for every "needs a look" post, the bot does two things:

1. It creates the post, with no mention of me.
2. It sends a short message inside that post that tags me, with the job's score and name.

The second message is what gives me the red number. It makes Discord add me to the post; a tag in the first message doesn't, and only showed "1 NEW". Jobs in the jobs forum that aren't matches only get step 1.

If step 2 fails, the job still counts as posted, so it isn't posted twice, and the failure is logged.

### 4.3 Posting

Discord limits how fast we can post, so posting slows down when it has to. To say *why* a description couldn't be fetched, Step 2 is changed to report the reason, not just "failed".

### 4.4 How we talk to Discord: a bot

A **bot** is a Discord account that a program uses instead of a person. It has a **token** (its password), and our program sends the token with every request, so Discord knows who's asking. The bot isn't a separate program that has to keep running, and it doesn't decide anything: our code picks the forum, the tags and the pings.

**Why not webhooks?** A webhook is a secret link that posts into one channel. It's simpler, but posting is all it can do, and we also need to create tags and get their IDs. A bot does all of it, so one bot replaces a webhook per forum. The cost: a leaked bot token can do more damage than a leaked webhook. So the bot only gets the permissions it needs, and the token stays in `.env`.

**Tags need a one-time setup.** Discord gives every tag a long number, its ID, and a post has to use the ID, not the name. `jobfinder discord-setup` creates any missing tags in the jobs and test forums, leaves existing ones alone, and writes every tag's name and ID to a file in `data/`. I run it once, then again only if we change the tag list. Normal runs just read the file.

**What I set up by hand:** the three forums, the bot and its permissions, "Match All" in the jobs forum, the bot's token in `.env`, and the forums' IDs and my own user ID (for pings) in `config.yaml`.

### 4.5 Handle each waiting posting, and mark it sent

`jobfinder process` takes each waiting posting through Steps 2–4, one at a time: get the text, score it, post it, mark it sent. Step 5's `jobfinder run` will be `collect`, then `process`.

Once the post succeeds, save in the database that it was sent, when, and how its description was fetched, plus its score and experience level. This is saved after every posting, not at the end of the run. A sent posting is never handled again, so nothing is posted twice. Postings sent to "needs a look" are marked sent too. Closed ones are marked done so they're not tried again.

One rare case is left: if the program dies after posting but before saving, that job gets posted twice. That's better than the other order, which could lose a job.

Until Step 5 counts failures, a posting that fails is logged and left for the next run, and `process` moves on to the next one. This covers one job's website being down. It also covers one odd posting that crashes our code while it's being fetched or scored. If 3 postings in a row do that, `process` stops, because our setup is probably broken. An unexpected error while posting or saving always stops it, so jobs aren't posted without being marked sent.

`process` stops completely if Discord or the LLM is down, since every other posting would fail too. It also stops for a bad API key, a bad bot token or a broken browser. The postings it didn't get to stay waiting for the next run.

### 4.6 Trying it out: `discord-test`

A dev command, `jobfinder discord-test`, scores saved postings and posts them to the test forum. It saves nothing to the database.

- By default it uses the 16 postings from `score-check` (3.5), once each, and prints each score next to my guess. The same postings every time means I can check the scores and the posts together.
- It can also take other saved texts, such as a closed page or one that isn't the job.
- `--previews` shows Discord's preview box under each link, so I can compare posts with and without it. Real posts leave it out unless I decide otherwise.
- Everything goes to the test forum, with a line saying which forum it would really go to. Matches ping me here too, so I can check that pings work.

`process` and `discord-test` are built together, because they share almost all their code. We check `discord-test` first, then `process` on a few real postings.

**Done when:**

- [x] `discord-setup` creates the tags, and running it again changes nothing.
- [x] `discord-test` posts show up as threads in the test forum with the right tags, and the scores are close to my guesses.
- [x] With "Match All", `canada` + `90+` shows only Canadian jobs scoring 90 or more, and `canada` + `80s` only those scoring 80 to 89.
- [x] A posting in several places is tagged for one place, by the order in 3.1 (e.g. SF + remote in Canada → `canada` and `toronto`).
- [x] Matches and "needs a look" posts ping you, and everything else doesn't.
- [x] A high-scoring posting flagged clearance/citizen posts but doesn't ping, and one flagged only no sponsorship does ping.
- [x] A job that needs a Canadian clearance isn't tagged clearance/citizen.
- [x] `process` posts real postings to the jobs forum, and re-running it doesn't post duplicates.
- [x] A `not_a_job_page` posting and an iCIMS posting go to "needs a look", a closed one (including a closed Workday page) goes nowhere, and none of them go to the jobs forum.

## Step 5: Run on its own

`jobfinder run` does one full pass: `collect` (every scraper, Step 1), then `process` (every waiting posting through Steps 2–4).

### 5.1 The schedule

Windows Task Scheduler starts a run every 15 minutes, inside WSL. Runs missed while the laptop is asleep are fine: the next run catches up. Two runs never overlap: a lock file makes a second one stop straight away. It also covers `collect` and `process` when I run them by hand, because two at once could post a job twice. Each run writes what it did to log files in `data/logs/`; old ones are deleted automatically.

### 5.2 When something goes wrong

If a posting fails partway, the run logs it, sorts the failure into one of these types, and moves on to the next posting. The failed posting isn't marked sent, so the next run redoes it from the start.

| Type | Examples | What happens |
|---|---|---|
| The posting itself is broken | its page crashes our code; the LLM gives a bad answer twice; Discord or the LLM rejects the request as invalid (`400`) | count a failed attempt. At 3 attempts, send one alert and skip it from then on |
| A service is down | Discord, the LLM or the posting's site is unreachable, broken on its side (`5xx`), or says "slow down" (`429`) | don't count it; the next run tries again. If it's Discord or the LLM, stop this run, because every other posting would fail too |
| Our setup is broken | a bad API key or bot token (`401`/`403`); the browser can't start | don't count it (or every posting would use up its attempts within an hour). Stop the run, and send one alert, not one per run |

**Unexpected errors count as failed attempts.** If a posting crashes our code while it's being fetched or scored, that's one failed attempt. If 3 postings in a row do that, the run stops and sends an alert naming them. This is the one case where a broken setup can use up attempts, because the program can't tell it apart from 3 odd postings. If it was the setup, fix it and set those postings' attempts back to 0.

**If saving fails,** the run stops and sends an alert naming the job that's on Discord but not marked sent. No more jobs are posted until saving works again. Otherwise each run would post that job again, up to 96 times a day.

These aren't failures, since they end with the posting marked sent or done: no description (Step 2), not really the job or the job closed (Step 3).

To retry a skipped posting after looking at it, set its attempt count back to 0 (the command will be in `docs/runbook.md`). A skipped posting also stops mattering once it's more than 7 days old.

**To decide in this step: a site that stays "down".** "Down for now" means "try again next run", but some sites always answer bots that way. Left alone, such a posting would be fetched every 15 minutes for 7 days (about 670 requests to that site, which isn't polite) and never reach Discord. Suggested: after about 3 hours of "down", give up and send it to "needs a look" with the reason.

### 5.3 Health checks

If a scraper breaks, or a real download has 0 postings in it, an alert goes to the alerts channel. (A "file unchanged" run also has 0 postings and must never alert: that's half of all runs.) And at the end of each run, the program checks in with a free service (healthchecks.io) that emails me if the check-ins stop, because a run that never started can't report itself.

**Done when:**

- [ ] It runs on its own for 2–3 days and new posts show up without you doing anything.
- [ ] Breaking the Simplify URL on purpose posts an alert, and disabling the scheduled task triggers a healthchecks.io email.
- [ ] A posting that fails 3 times sends exactly one alert and is then skipped; setting `attempts` back to 0 makes the next run retry it.
- [ ] A run that gets a 304 sends no alert.
- [ ] Starting `process` by hand while a run is going stops straight away with a clear message.
- [ ] If saving fails, one alert is sent, and later runs post nothing until saving works again.

## Step 6: Add more sources

Add other GitHub job repos, mainly Canada-focused ones. These only publish a table in their README page, not a data file like Simplify's. Only the scraper is new: saving, getting descriptions, scoring and posting work unchanged, because every scraper hands over the same `Posting`s.

One scraper reads a README table, so it works for many repos. It downloads only the repo's README file (with the same "has it changed?" check as Simplify), reads each row of the table, and keeps rows posted in the last 7 days. It handles the usual quirks of these tables (rows that mean "same company as above", closed postings marked 🔒). Adding a repo is one line in `config.yaml`, or a small extra piece of code if its table is unusual.

### Built in two parts

- **6a.** The README scraper, with one Canada repo.
- **6b.** 2–3 more repos (Canada ones, plus a US one with an international section).

**Done when:**

- [ ] 6a: One Canada repo is added, and its postings show up in the DB with the right source.
- [ ] 6a: Postings already seen from Simplify are recognized as duplicates and aren't scored again.
- [ ] 6b: Each repo has a test that uses a saved copy of its README.
- [ ] 6b: A changed README format causes a logged error, not a crash.

## Reference: HTTP codes

Every reply from a website starts with a number saying how it went. The ones this plan mentions:

| Code | Meaning |
|---|---|
| 200 OK | here's what you asked for |
| 206 Partial Content | here's the piece of the file you asked for |
| 304 Not Modified | unchanged since the ETag you sent, so nothing sent |
| 400 Bad Request | the request itself is invalid (e.g. a Discord thread name too long, an LLM prompt too long) |
| 401 / 403 | not allowed: bad API key or bot token, or a site blocking us |
| 404 / 410 | no page at that address / the page is gone for good |
| 429 Too Many Requests | slow down |
| 501 Not Implemented | the server can't do that kind of request |
| 5xx (500, 502, 503) | the server's side is broken |
