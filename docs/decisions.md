# Decisions

Most decisions live in `PLAN.md`, in the step they belong to. This file is only for gotchas and rejected alternatives that someone reading just `PLAN.md` could miss and undo by accident. Grouped by step, each line dated.

## Step 3: Fetch descriptions

- 2026-12-02: Workday's plain-download 429 is a Cloudflare "enable JavaScript and cookies" bot check, not a rate limit. Rejected: changing headers or faking a browser fingerprint to get past it (getting around their bot protection, and brittle). Workday goes straight to the browser, which passes the check honestly.
- 2026-12-02: The description is read from the page's `JobPosting` JSON-LD first (enough at 300 chars), then trafilatura (enough at 1,000 chars). trafilatura can pick the wrong part of a page and still pass a 300-char check (Garmin: 809 chars of store banners). JSON-LD text counts as `fetch_method = plain`.
- 2026-12-02: iCIMS on `*.icims.com` shows a CAPTCHA to automated browsers (a real Chrome gets through). We don't solve CAPTCHAs: those postings are scored without a description (`fetch_method = failed`).
- 2026-12-02: The browser keeps one session (context) for the whole run, not one per posting, so a passed bot check's cookie carries over to the next page from that site.
- 2026-12-02: trafilatura can return a page's JSON data blob as "text" (Eightfold), which passes the 300-character check. Text starting with `{` or `[` counts as empty.
- 2026-12-02: JSON-LD is read in full: `description` plus `responsibilities`, `qualifications`, `skills`, `educationRequirements`, `experienceRequirements`, `jobBenefits`, each skipped if already inside the description (Workable repeats all of them there). Checked on 121 saved pages: the extra fields only added a line or two (e.g. "Education: High School Graduate").
- 2026-12-02: Oracle's JSON-LD can stop before the qualifications (Stantec) or be missing, so `.oraclecloud.com` is in `PAGE_TEXT_FIRST_HOSTS`: trafilatura first there. Rejected: trafilatura first everywhere. On the same 121 pages it gave only part of the description on 6 (Post Holdings 35%), mixed a "Similar jobs" list of other postings into 36, and pulled in page junk on a few (Microsoft 485k chars, a disability self-ID form), with no page where it had real job content that full JSON-LD lacked, except Oracle.
- 2026-12-02: A site cutting a page off partway raises `http.client.IncompleteRead`, which is not an `OSError` or `URLError`: catch `http.client.HTTPException` too, or one bad page stops the whole run (TikTok did, twice).
- 2026-12-02: `posting_page_url()` only changes the page downloaded, not `normalized_url`, so dedupe keys don't change. Moving it into `normalize_url` would help cross-source dedupe later (Step 8) but means deleting the DB once.
