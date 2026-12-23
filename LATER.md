# LATER.md

Nov 30, 2026 · @will

Ideas parked until the GitHub-only pipeline in `PLAN.md` works. Claude Code doesn't load this file. When an idea gets pulled in, it gets a step number in `PLAN.md` and comes out of here.

## Next up: scraper and scoring ideas

Parked on Dec 18, 2026, to look at before or alongside Step 3.

- **Skip some Simplify categories.** Don't save Quant, Hardware and similar postings. Simplify's labels are "Software", "AI/ML/Data", "Hardware", "Product" and "Quant". `simplify.py` already has `SKIP_CATEGORIES` (empty for now), so it's a one-line change. Open decision: `PLAN.md` says there's no rule-based filter and the LLM judges everything; skipping a category is a rule, but it saves one LLM call per skipped posting.
- **Canada first.** I'm in Canada: Canadian roles are the priority, US roles are fine unless they need clearance or US citizenship. We look at all jobs, US included, so this may not be needed. If kept, it belongs in the preferences text in `config.yaml` for the scoring prompt (Step 3), not in code.
- **More than one resume.** Score each posting against each resume and keep the best. `SPEC.md` 3a assumes one resume for now.

## Getting the job text (Step 2)

- **Try Firecrawl for job pages.** Firecrawl is a paid service that opens a link in its own browser and sends back the page's text. It could replace or back up our Playwright fallback (`PLAN.md` 2.3), for example on pages that end as `failed` today. Check first: what it costs at about 100 postings a day, and whether its text is as clean as what we get from JSON-LD.

## Discord control

### Discord settings bot

**Task:** Write a small discord.py bot that runs as a systemd service inside WSL (turn on systemd in `/etc/wsl.conf`). It's only online while the laptop is on and WSL is running. Slash commands: `/threshold <n>` sets the ping threshold for whoever runs it, and `/settings` shows their current settings. The bot saves to a `settings` table, and the hourly run reads from it, falling back to `config.yaml`. Turn on SQLite WAL mode so the bot and the run can both write. Posting stays on the webhooks.

**Done when:**

- [ ] `/threshold 80` changes who gets pinged on the next run.
- [ ] The bot comes back on its own after the laptop restarts.

## ATS scrapers

Poll target companies directly, with one scraper per ATS. Adding a company is then one config line.

**Why bother:** call each company's ATS endpoint directly only for a short watchlist of companies we can't afford to miss, even though their jobs may show up on Simplify anyway. It's faster (no wait for Simplify's \~30-minute update) and catches roles Simplify skips. Jobs found by both need deduping: normalize Workday links to one form, and fall back to company + title + location before posting.

### Company list and Greenhouse, Lever and Ashby scrapers

**Task:** Add a `companies.yaml` file with entries like `name`, `ats`, `slug`. Write scrapers for:

- Greenhouse: `boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true`
- Lever: `api.lever.co/v0/postings/{slug}?mode=json`
- Ashby: `api.ashbyhq.com/posting-api/job-board/{slug}`

These return descriptions directly, so they skip the description fetch. Add a helper script that reads the Simplify JSON's URLs and suggests company → ATS → slug entries to start the list.

**Done when:**

- [ ] 10–20 companies poll successfully.
- [ ] Their jobs flow through the existing filter, scoring and Discord steps.

### Workday scraper

**Task:** Config fields are `tenant`, `dc` (wd1/wd3/wd5…) and `site`, all copied from the company's careers URL. The scraper POSTs to `https://{tenant}.{dc}.myworkdayjobs.com/wday/cxs/{tenant}/{site}/jobs` with `{"appliedFacets":{}, "limit":20, "offset":N, "searchText":""}` and pages through until it reaches the total. Fetch full descriptions only for jobs that pass the cheap filter. Use a polite delay between pages.

**Done when:**

- [ ] RBC, Cisco and 3+ other Workday companies return jobs.
- [ ] Page counts match what the careers site shows.

### Company-built career sites

**Task:** For companies the other sources miss that don't use a supported ATS (for example Google or Amazon), write one small scraper per company. It calls the JSON endpoint behind the careers site, which you find in the browser's DevTools under Network. Only add one when real misses show up.

**Done when:**

- [ ] One company scraper returns jobs that flow through the pipeline.

## Health alerts

**Task:** Building on the basic check in `PLAN.md` Step 5, record each scraper's job count and errors on every run in a `scraper_runs` table. Alert a separate Discord channel (its own webhook) if a scraper errors, returns 0, or drops more than 70% below its 7-day average. Add a weekly summary post: jobs per source, number scored, number pinged, and LLM cost.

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
- **Internships for summer 2027.** The only season I can still apply for, and postings open around January 2027. Needs my own conditions in the preferences (they don't mention internships yet), and probably its own source: Simplify's new-grad list has few internships. Could be a first, simpler version of the intern profile above.
- **Friends.** Add an entry to `users:` in `config.yaml`. Jobs are collected once and scored once per user. Each friend gives you their webhook URL.
- **LinkedIn email alerts.** Read LinkedIn's saved-search alert emails (Gmail API or IMAP) into the same pipeline. Don't scrape LinkedIn itself.
- **Discovery searches.** Use a search API with queries like `"new grad" SRE site:myworkdayjobs.com Canada` to find companies to add to `companies.yaml`. Search APIs change pricing and availability often, so check what's current.
- **Feedback.** Extend the settings bot to read 👍/👎 reactions on posts and feed them back into the scoring prompt.
- **Postgres on K3s.** Move to Postgres when SQLite in WAL mode stops being enough, or to have it on your resume.
- **Coverage check.** When Falcon posts something your pipeline missed, add that company.
- **Recruiter lookup.** Find recruiters or hiring managers for high-scoring jobs, without scraping LinkedIn.
- **Hacker News "Who is hiring?".** The monthly thread, read through the free HN API. It's free text, so the LLM pulls out company, role and location. Few new-grad roles, so this comes last.
