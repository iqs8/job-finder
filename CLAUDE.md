## Project

jobfinder is a personal pipeline that finds new-grad software jobs, scores each one against my resume with an LLM, and posts them to a Discord forum. What it does and why is in `PLAN.md`; how each step is built is in `SPEC.md`. This file only covers how we work.

## How we work

I want to stay in the loop and understand what gets built. For every step:

1. **Plan.** Read the step in `PLAN.md` (what and why), then in `SPEC.md` (how it's built). Explain what you'll build, which files you'll touch, and the alternatives you considered. Don't write code yet.
2. **Questions.** I'll ask "why X and not Y" or "explain this". Answer plainly. If my question shows the plan is wrong, say so.
3. **Go.** Only start writing code when I say go.
4. **Verify.** Tell me exactly what to run (`--dry-run` first) and what good output looks like. The step is done when its **Done when** list passes.
5. **Notes.** Write session notes (see Docs below).
6. **Commit.** Only when I ask. Messages start with the `PLAN.md` number of what changed (not `SPEC.md`'s, since we build from the plan): a step, `step 2: add Playwright fallback`; a part, `step 1b: add ETag check`; or a section, `step 1.4: skip Quant, Product and Hardware categories`. Work outside a step starts with `docs:` (docs only) or `chore:` (setup, tooling, cleanup).

Only work on the step I name. Later steps in `PLAN.md` are context, not tasks. LATER.md holds parked ideas: ignore it unless I move one into the plan. If something doesn't match the plan, stop and tell me instead of working around it.

Outside a step too: before you edit anything, tell me in 1–2 lines what you're changing and why. Don't refactor or rename things I didn't ask about.

## Writing

Write everything in simple, plain English: docs, `PLAN.md`, `SPEC.md`, code comments, docstrings, and replies to me. Use short sentences and everyday words. Start with the big picture, then build up in order, so nothing relies on something you haven't explained yet. If a technical term is needed, explain it the first time. If something can be said more simply, say it more simply. Explain things for someone new to the project: say what each thing is and why it exists, name the exact file, function and step, and don't assume they know the terms.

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
- **Durable docs** in `docs/` are committed: `decisions.md` (only gotchas and rejected alternatives that `PLAN.md` and `SPEC.md` don't make obvious, grouped by step, each line dated; most decisions belong in those two) and `runbook.md` (written in Step 5). Update them only when something real changes, and tell me when you do.
- **`PLAN.md`** is the roadmap, in plain English: what each step does, how it works and why, and each step's **Done when** list. No function names or code details.
- **`SPEC.md`** records how each step was built: files, functions, call order, settings (with why), database tables, and what we measured. For steps not built yet, it only has short notes for when we get there; the full section is written when the step is built. Same step numbers as `PLAN.md`, written assuming you've read that step there.
- If a step changes while we build it, propose the edit to `PLAN.md` and `SPEC.md` rather than drifting from them. When code changes, keep `SPEC.md` matching it.

## Voice calls

When I start a voice call from this project, remind me to set the voice up, because these settings only last for one call:

- **Speed:** the fastest available (1.2x as of Dec 19, 2026).
- **Voice:** Airy. My default seems to be a British one; I haven't found where to change the default yet (maybe the Claude app's voice settings).

## Roadmap

`PLAN.md` is loaded at the start of every session (the line below does it).

`SPEC.md` is not loaded. Before planning, changing or explaining how a step's code works, read that step's section in it. It uses the same step numbers as `PLAN.md`; run `grep -n '^##' SPEC.md` to find the section, and read only that.

@PLAN.md
