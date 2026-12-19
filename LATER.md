# LATER.md

Nov 30, 2026 · @will

Ideas parked until the GitHub-only pipeline in `PLAN.md` works. Claude Code doesn't load this file. When an idea gets pulled in, it gets a step number in `PLAN.md` and comes out of here.

## Small cleanups

- **Rename "collector" to "scraper" in the code and in this file.** On Dec 13, 2026, `PLAN.md` and `CLAUDE.md` switched to "scraper", including the names `SCRAPERS` and `scrapers:`. The code comments and docstrings in `simplify.py`, `db.py`, `models.py`, `tests/test_db.py` and `tests/test_simplify.py` still say "collector", and so do the sections below. It's only wording: no code name uses the word.

## Discord control

### Discord settings bot

**Task:** Write a small discord.py bot that runs as a systemd service inside WSL (turn on systemd in `/etc/wsl.conf`). It's only online while the laptop is on and WSL is running. Slash commands: `/threshold <n>` sets the ping threshold for whoever runs it, and `/settings` shows their current settings. The bot saves to a `settings` table, and the hourly run reads from it, falling back to `config.yaml`. Turn on SQLite WAL mode so the bot and the run can both write. Posting stays on the webhooks.

**Done when:**

- [ ] `/threshold 80` changes who gets pinged on the next run.
- [ ] The bot comes back on its own after the laptop restarts.

## ATS collectors

Poll target companies directly, with one collector per ATS. Adding a company is then one config line.

**Why bother:** call each company's ATS endpoint directly only for a short watchlist of companies we can't afford to miss, even though their jobs may show up on Simplify anyway. It's faster (no wait for Simplify's \~30-minute update) and catches roles Simplify skips. Jobs found by both need deduping: normalize Workday links to one form, and fall back to company + title + location before posting.

### Company list and Greenhouse, Lever and Ashby collectors

**Task:** Add a `companies.yaml` file with entries like `name`, `ats`, `slug`. Write collectors for:

- Greenhouse: `boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true`
- Lever: `api.lever.co/v0/postings/{slug}?mode=json`
- Ashby: `api.ashbyhq.com/posting-api/job-board/{slug}`

These return descriptions directly, so they skip the description fetch. Add a helper script that reads the Simplify JSON's URLs and suggests company → ATS → slug entries to start the list.

**Done when:**

- [ ] 10–20 companies poll successfully.
- [ ] Their jobs flow through the existing filter, scoring and Discord steps.

### Workday collector

**Task:** Config fields are `tenant`, `dc` (wd1/wd3/wd5…) and `site`, all copied from the company's careers URL. The collector POSTs to `https://{tenant}.{dc}.myworkdayjobs.com/wday/cxs/{tenant}/{site}/jobs` with `{"appliedFacets":{}, "limit":20, "offset":N, "searchText":""}` and pages through until it reaches the total. Fetch full descriptions only for jobs that pass the cheap filter. Use a polite delay between pages.

**Done when:**

- [ ] RBC, Cisco and 3+ other Workday companies return jobs.
- [ ] Page counts match what the careers site shows.

### Company-built career sites

**Task:** For companies the other sources miss that don't use a supported ATS (for example Google or Amazon), write one small collector per company. It calls the JSON endpoint behind the careers site, which you find in the browser's DevTools under Network. Only add one when real misses show up.

**Done when:**

- [ ] One company collector returns jobs that flow through the pipeline.

## Health alerts

**Task:** Building on the basic check in `PLAN.md` Step 5, record each collector's job count and errors on every run in a `collector_runs` table. Alert a separate Discord channel (its own webhook) if a collector errors, returns 0, or drops more than 70% below its 7-day average. Add a weekly summary post: jobs per source, number scored, number pinged, and LLM cost.

**Done when:**

- [ ] Breaking a source on purpose triggers an alert on the next run.

## Move to K3s

The laptop schedule works fine, so there's no rush. Moving to the cluster is mainly for reliability and the resume story.

### Containerize

**Task:** Write a small Dockerfile (python-slim, non-root user) that runs `jobfinder run` once and exits. Config comes from env vars and a mounted `config.yaml`. The DB path is configurable.

**Done when:**

- [ ] `docker run` with a mounted `data/` folder does one full run.

### K3s CronJob

**Task:** Write Kubernetes manifests:

- A CronJob (hourly, `concurrencyPolicy: Forbid`, `backoffLimit: 1`, keeping the last few successful and failed jobs).
- A PVC on local-path storage for the SQLite file and logs.
- A Secret for the API key and webhooks.
- A ConfigMap for `config.yaml`.
- A Deployment (one replica) for the settings bot, if it exists by then.

Optionally, manage them with ArgoCD or Kustomize.

**Done when:**

- [ ] Runs show up in `kubectl get jobs`.
- [ ] Posts arrive in Discord.
- [ ] The laptop's scheduled task and bot are turned off.

## Extras

- **Separate intern profile.** A second user-style profile with a strict company allowlist, term filter and high threshold, posting to its own channel. Falcon covers most of this already.
- **Friends.** Add an entry to `users:` in `config.yaml`. Jobs are collected once and scored once per user. Each friend gives you their webhook URL.
- **LinkedIn email alerts.** Read LinkedIn's saved-search alert emails (Gmail API or IMAP) into the same pipeline. Don't scrape LinkedIn itself.
- **Discovery searches.** Use a search API with queries like `"new grad" SRE site:myworkdayjobs.com Canada` to find companies to add to `companies.yaml`. Search APIs change pricing and availability often, so check what's current.
- **Feedback.** Extend the settings bot to read 👍/👎 reactions on posts and feed them back into the scoring prompt.
- **Postgres on K3s.** Move to Postgres when SQLite in WAL mode stops being enough, or to have it on your resume.
- **Coverage check.** When Falcon posts something your pipeline missed, add that company.
- **Recruiter lookup.** Find recruiters or hiring managers for high-scoring jobs, without scraping LinkedIn.
- **Hacker News "Who is hiring?".** The monthly thread, read through the free HN API. It's free text, so the LLM pulls out company, role and location. Few new-grad roles, so this comes last.
