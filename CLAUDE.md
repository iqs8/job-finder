## Project

jobfinder is a personal pipeline that finds new-grad software jobs, scores each one against my resume with an LLM, and posts them to a Discord forum. I'm in Canada: Canadian roles are the priority, US roles are fine unless they need clearance or US citizenship.

## Intended design

Everything runs on one Windows laptop, inside WSL. A "posting" is one job listing (company, title, link). Each run does one pass, then exits:

1. **Collect.** One collector per source (Simplify's JSON now, other GitHub job repos later). Each downloads only recent postings, never a whole file or repo, and turns them into `Posting` objects. Runs every 15 minutes.
2. **Save new postings.** Add postings to SQLite (`data/jobfinder.db`) if they aren't there yet. Only new ones continue.
3. **Get the description.** Request the posting's page and extract the text with trafilatura. If that comes back empty or too short, load the page with Playwright and try again. If both fail, mark it low confidence and score it anyway.
4. **Score.** An LLM compares the posting to my resume and judges everything: fit, seniority, field, location, and eligibility flags (`no_sponsorship`, `citizenship_required`, `clearance_required`). There's no rule-based filter. With more than one resume, score against each and keep the best, noting which resume matched.
5. **Post.** Every scored posting goes to a Discord forum thread, tagged `match` or `below threshold`, plus the source, `no sponsorship` and `clearance`.
6. **Notify.** Ping me only on `match` (score at or above my threshold in `config.yaml`). Postings flagged clearance or citizenship required never ping.

The stages pass work to each other through the database. Each stage picks up the rows waiting for it, does its job and saves the result, so a crashed run resumes on the next one. `__main__.py` only calls the stages in order:

```python
COLLECTORS = [simplify.fetch]     # add new sources here

def run():
    for fetch in COLLECTORS:
        db.save_new(fetch())      # collector: download + clean; db: save unseen postings
    describe.fetch_missing()
    score.score_missing()
    discord.post_unposted()
```

The file layout is in Step 0 of `PLAN.md`.

## How we work

I want to stay in the loop and understand what gets built. For every step:

1. **Plan.** Read the step in `PLAN.md`. Explain what you'll build, which files you'll touch, and the alternatives you considered. Don't write code yet.
2. **Questions.** I'll ask "why X and not Y" or "explain this". Answer plainly. If my question shows the plan is wrong, say so.
3. **Go.** Only start writing code when I say go.
4. **Verify.** Tell me exactly what to run (`--dry-run` first) and what good output looks like. The step is done when its **Done when** list passes.
5. **Notes.** Write session notes (see Docs below).
6. **Commit.** Only when I ask.

Only work on the step I name. Later steps in `PLAN.md` are context, not tasks. LATER.md holds parked ideas: ignore it unless I move one into the plan. If something doesn't match the plan, stop and tell me instead of working around it.

## Code conventions

- Python, managed with `uv`. Dependencies in `pyproject.toml`.
- Small modules with type hints. Plain SQL through `sqlite3`, no ORM.
- `logging`, never `print`, except for CLI output meant for me.
- Every stage has a `--dry-run` flag that doesn't write to the DB or post to Discord.
- Secrets (API key, webhook URLs) only in `.env`. Everything else in `config.yaml`.
- Be polite to sites: timeouts, delays between requests, a real User-Agent. Don't scrape LinkedIn or simplify.jobs.
- Tests use saved copies of real data, not live requests.

## Docs

- **Session notes** go in `docs/sessions/YYYY-MM-DD-stepNN.md` (gitignored), written at the end of each session, in plain language for me. Headings: Goal for this session · What got built · How to run and check it · Questions I asked (each with its answer) · Problems and decisions · Next time.
- **Durable docs** in `docs/` are committed: `architecture.md`, `decisions.md` (one line each: date, choice, why), `adding-a-collector.md`, `runbook.md`. Update them only when something real changes, and tell me when you do.
- **`PLAN.md`** is the roadmap. If a step changes while we build it, propose the edit to `PLAN.md` rather than drifting from it.

## Roadmap

The line below makes Claude Code load `PLAN.md` at the start of every session.

@PLAN.md
