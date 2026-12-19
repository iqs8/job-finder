## Project

jobfinder is a personal pipeline that finds new-grad software jobs, scores each one against my resume with an LLM, and posts them to a Discord forum. I'm in Canada: Canadian roles are the priority, US roles are fine unless they need clearance or US citizenship.

## Intended design

Everything runs on one Windows laptop, inside WSL. A "posting" is one job listing (company, title, link). Each run does one pass, then exits:

1. **Collect.** One scraper per source (Simplify's JSON now, other GitHub job repos later). Each downloads only recent postings, never a whole file or repo, and turns them into `Posting` objects. Runs every 15 minutes.
2. **Save new postings.** Add postings to SQLite (`data/jobfinder.db`) if they aren't there yet. The DB only remembers which postings exist and whether they've been sent; it doesn't store descriptions or LLM answers.
3. **Get the description.** Request the posting's page and read the description from its JSON-LD `JobPosting` block, or with trafilatura. If that comes back empty or too short, load the page with Playwright and try again. If both fail, it isn't scored; it goes to the "couldn't fetch posting" channel.
4. **Score.** An LLM compares the posting to my resume and judges everything: fit, seniority, field, location, and eligibility flags (`no_sponsorship`, `citizenship_required`, `clearance_required`, and `tn_mentioned`, which is only shown on the post). There's no rule-based filter. With more than one resume, score against each and keep the best.
5. **Post.** Every scored posting whose text is a real description goes to a Discord forum thread, tagged `match` or `below threshold`, plus the source, `no sponsorship` and `clearance`. Text that isn't the job (too little, a cookie or login page) goes to a "couldn't read posting" channel, closed jobs are skipped, and postings we couldn't fetch go to a "couldn't fetch posting" channel (Step 4 in `PLAN.md`). Discord is the record of the description and the LLM's answer.
6. **Notify.** Ping me only on `match` (score at or above my threshold in `config.yaml`). Postings flagged clearance or citizenship required never ping.

Stages 3–6 above handle one posting at a time, start to finish: get its description, score it, post it, then mark it sent. The description and the LLM's answer only live in memory for that posting. Only postings with `date_posted` in the last 7 days that haven't been sent yet are processed. If anything fails for a posting (including the Discord post), log it and move on; it isn't marked sent, so the next run redoes it from the start. Failures caused by the posting itself (a page that crashes, bad JSON twice, a `400`) add 1 to its `attempts`; at 3 it's skipped for good and one alert is sent. A service being down (`5xx`, `429`, unreachable) or our setup being broken (`401`/`403`) doesn't count. The full table is in Step 5 of `PLAN.md`. `__main__.py`:

```python
SCRAPERS = [simplify.fetch]     # add new sources here

def run():
    for fetch in SCRAPERS:
        db.save_new(fetch())      # scraper: download + clean; db: save unseen postings
    for posting in db.to_process():          # last 7 days, not sent yet, attempts < 3
        text, method = get_posting_text.fetch(posting)  # description (in memory only) + fetch_method
        result = score.score(posting, text)     # LLM answer, in memory only
        discord.post(posting, result)
        db.mark_sent(posting, method, result)   # saves fetch_method, score, experience_level, sent time
```

The file layout is in Step 0 of `PLAN.md`.

## How we work

I want to stay in the loop and understand what gets built. For every step:

1. **Plan.** Read the step in `PLAN.md` (what and why), then in `SPEC.md` (how it's built). Explain what you'll build, which files you'll touch, and the alternatives you considered. Don't write code yet.
2. **Questions.** I'll ask "why X and not Y" or "explain this". Answer plainly. If my question shows the plan is wrong, say so.
3. **Go.** Only start writing code when I say go.
4. **Verify.** Tell me exactly what to run (`--dry-run` first) and what good output looks like. The step is done when its **Done when** list passes.
5. **Notes.** Write session notes (see Docs below).
6. **Commit.** Only when I ask. Messages start with the step, e.g. `step 2: add Playwright fallback`, or with the part, `step 1b: add ETag check`. Work outside a step starts with `docs:` (docs only) or `chore:` (setup, tooling, cleanup).

Only work on the step I name. Later steps in `PLAN.md` are context, not tasks. LATER.md holds parked ideas: ignore it unless I move one into the plan. If something doesn't match the plan, stop and tell me instead of working around it.

## Writing

Write everything in simple, plain English: docs, `PLAN.md`, `SPEC.md`, code comments, docstrings, and replies to me. Use short sentences and everyday words. If a technical term is needed, explain it the first time. If something can be said more simply, say it more simply. Explain things for someone new to the project: say what each thing is and why it exists, name the exact file, function and step, and don't assume they know the terms.

## Code conventions

- Python, managed with `uv`. Dependencies in `pyproject.toml`.
- Small modules with type hints. Plain SQL through `sqlite3`, no ORM.
- `logging`, never `print`, except for CLI output meant for me.
- Every stage has a `--dry-run` flag that doesn't write to the DB or post to Discord.
- Secrets (API key, webhook URLs) only in `.env`. Everything else in `config.yaml` (gitignored; `config.example.yaml` is the committed template).
- Be polite to sites: timeouts, delays between requests, a real User-Agent. Don't scrape LinkedIn or simplify.jobs.
- Tests use saved copies of real data, not live requests.
- Every module in `src/jobfinder/` starts with a docstring saying what the file is for, its main design choices and why. Keep it current when the file changes.
- Every number we hardcode has a comment explaining why we chose it.
- Every command function (in `__main__.py` and `dev_commands.py`) has a docstring that says what it does, which command runs it, which step it belongs to, what it prints, and whether it saves anything.

## Docs

- **Session notes** go in `docs/sessions/YYYY-MM-DD-stepNN.md` (gitignored), written at the end of each session, in plain language for me. Headings: Goal for this session · What got built · How to run and check it · Questions I asked (each with its answer) · Problems and decisions · Next time.
- **Code map** in `docs/notes/code-map.md` (gitignored): my bare-bones overview. The folders, the files in each, the functions in each file, and one short sentence per function saying what it does. Nothing else (no call trees, no settings). Update it whenever a step adds, removes or renames a file or function.
- **Durable docs** in `docs/` are committed: `architecture.md`, `decisions.md` (only gotchas and rejected alternatives that `PLAN.md` and `SPEC.md` don't make obvious, grouped by step, each line dated; most decisions belong in those two), `adding-a-scraper.md`, `runbook.md`. Update them only when something real changes, and tell me when you do.
- **`PLAN.md`** is the roadmap, in plain English: what each phase does, how it works and why, and each step's **Done when** list. No function names or code details.
- **`SPEC.md`** is how each step is built: files, functions, call order, settings (with why), database tables, and what we measured. Same step numbers as `PLAN.md`, written assuming you've read that step there.
- If a step changes while we build it, propose the edit to `PLAN.md` and `SPEC.md` rather than drifting from them. When code changes, keep `SPEC.md` matching it.

## Roadmap

The lines below make Claude Code load `PLAN.md` and `SPEC.md` at the start of every session.

@PLAN.md

@SPEC.md
