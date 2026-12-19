"""Commands for trying stages out by hand during development: simplify-test, fetch-test.

These aren't part of the pipeline: run() never calls them. They run a stage against
live sites and print what came back, so you can see how it behaves before wiring it in.
They never write to the DB. __main__.py parses the arguments and calls them here, which
keeps __main__.py down to the real commands.
"""

import logging
import time
from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit

from jobfinder import db, get_posting_text, simplify

log = logging.getLogger(__name__)


def simplify_test(chunk_bytes: int) -> None:
    """Checks that downloading from Simplify works, without touching the DB.

    Command: `jobfinder simplify-test` (Step 1a).
    Downloads the last 300 KB of Simplify's listings.json and turns it into postings.
    Prints: how many postings are in the chunk, how many are open, counts by category,
    how many were added late, and the newest 10 (the bottom of the file).
    Saves nothing.
    """
    raws = simplify.fetch_raw(chunk_bytes).raws
    postings = simplify.to_postings(raws)
    n_open = sum(simplify.is_open(r) for r in raws)

    print(f"Postings in chunk: {len(raws)}")
    print(f"Open:              {n_open}")
    print(f"Kept as Postings:  {len(postings)} (open, minus SKIP_CATEGORIES {sorted(simplify.SKIP_CATEGORIES)})")

    print("\nOpen postings by category:")
    for category, count in Counter(r.get("category") for r in raws if simplify.is_open(r)).most_common():
        print(f"  {count:4}  {category}")

    # The file is in the order Simplify added postings. A big drop in date_posted
    # means a posting was added late, with the company's older date. "Big" = more
    # than a day (86,400 seconds), so postings added a few hours apart don't count.
    dates = [r.get("date_posted") or 0 for r in raws]
    late = sum(1 for prev, cur in zip(dates, dates[1:]) if cur < prev - 86_400)
    # Same window as the pipeline (db.MAX_AGE_DAYS), so the two can't drift apart.
    week_ago = datetime.now(UTC) - timedelta(days=db.MAX_AGE_DAYS)
    recent = sum(1 for p in postings if p.date_posted and p.date_posted >= week_ago)
    print(f"\nAdded out of date order (>1 day older than the one before): {late}")
    print(f"Kept postings with date_posted in the last {db.MAX_AGE_DAYS} days: {recent}")

    # 10: enough to check against the top of Simplify's README, short enough to read.
    print("\nNewest 10 open postings (end of the file, newest last):")
    for p in postings[-10:]:
        when = p.date_posted.strftime("%Y-%m-%d %H:%M") if p.date_posted else "?"
        print(f"  {when}  [{p.category}]  {p.company} – {p.title}")
        print(f"      {p.normalized_url}")


FETCH_TEST_DIR = Path("data/fetch-test")

SITE_TYPES = {  # host contains → label, for the fetch-test table
    "myworkdayjobs": "Workday",
    "greenhouse.io": "Greenhouse",
    "lever.co": "Lever",
    "ashbyhq": "Ashby",
    "icims": "iCIMS",
    "workable": "Workable",
    "smartrecruiters": "SmartRecruiters",
    "oraclecloud": "Oracle",
    "avature": "Avature",
    "eightfold": "Eightfold",
}


def site_type(url: str) -> str:
    host = urlsplit(url).hostname or ""
    return next((label for key, label in SITE_TYPES.items() if key in host), "other")


def _reading(reading: get_posting_text.Reading) -> str:
    """One page's reading for fetch-test, e.g. '4970 chars from json-ld'."""
    if not reading.source:
        return "nothing found"
    return f"{len(reading.text)} chars from {reading.source}{'' if reading.enough else ' (not enough)'}"


def fetch_test(urls_file: Path | None, from_db: int | None, use_browser: bool) -> None:
    """Checks how well we can get job descriptions, without touching the DB.

    Command: `jobfinder fetch-test urls.txt` or `jobfinder fetch-test --from-db N` (Step 2).
    For each link (from the file, or the N oldest postings waiting in the DB), downloads
    the page and reads the description. Uses the browser if the plain download isn't
    enough (turn that off with --no-browser).
    Prints: for each link, where the text came from, how long it is, its first 300
    characters and how long it took; then a table and totals for all of them.
    Saves: each page's HTML and text to data/fetch-test/, so you can look at them
    (the last run's files are deleted first). Nothing to the DB.
    """
    if from_db is not None:
        db.open_db(dry_run=True)  # read only
        try:
            urls = [p.normalized_url for p in db.to_process()[:from_db]]
        finally:
            db.close()
        print(f"{len(urls)} postings from the DB (to_process(), oldest first)")
    else:
        assert urls_file is not None
        lines = urls_file.read_text().splitlines()
        urls = [line.strip() for line in lines if line.strip() and not line.strip().startswith("#")]

    FETCH_TEST_DIR.mkdir(parents=True, exist_ok=True)
    for old in FETCH_TEST_DIR.glob("*.*"):  # last run's output, so files don't mix
        old.unlink()

    results: list[get_posting_text.PageResult] = []
    seconds: list[float] = []  # per URL, including the polite wait before it
    try:
        for i, url in enumerate(urls, 1):
            print(f"\n[{i}/{len(urls)}] {site_type(url)}  {url}")
            start = time.monotonic()
            r = get_posting_text.fetch_url(url, use_browser=use_browser)
            seconds.append(time.monotonic() - start)
            results.append(r)
            if r.url != url:
                print(f"  fetched instead: {r.url}")
            plain = "skipped (straight to browser)" if r.plain_skipped else r.plain_error or _reading(r.plain)
            print(f"  plain:   {plain}")
            if r.rendered_html is not None or r.rendered_error:
                print(f"  browser: {r.rendered_error or _reading(r.rendered)}")
                if r.rendered_frame:
                    # First 100 chars of the window's link: enough to see which site it is.
                    print(f"  (read from an embedded window: {r.rendered_frame[:100]})")
            if r.retry_later:
                print(f"  → site down for now, would retry next run ({r.retry_later}), {seconds[-1]:.1f} s")
            else:
                print(f"  → {r.method}, {len(r.text)} chars from {r.source or 'nothing'}, {seconds[-1]:.1f} s")
            # First 300 chars: enough to tell a real description from a cookie banner.
            preview = " ".join(r.text[:300].split())
            print(f"  {preview or '(no text)'}")

            stem = f"{i:02}-{urlsplit(url).hostname}"
            if r.plain_html is not None:
                (FETCH_TEST_DIR / f"{stem}.html").write_text(r.plain_html)
            if r.rendered_html is not None:
                (FETCH_TEST_DIR / f"{stem}.rendered.html").write_text(r.rendered_html)
            (FETCH_TEST_DIR / f"{stem}.txt").write_text(f"{r.url}\n\n{r.text}")
    finally:
        get_posting_text.close()

    # The summary table. The numbers in {…:>7} etc. are column widths, picked so each
    # column fits its longest usual value; links are cut to 70 chars to fit one line.
    print(f"\n{'#':>2}  {'site':<15} {'plain':>7} {'browser':>7}  {'result':<10} {'from':<11} {'chars':>6} {'secs':>5}  url")
    for i, (url, r, secs) in enumerate(zip(urls, results, seconds), 1):
        plain = "skip" if r.plain_skipped else "err" if r.plain_error else str(len(r.plain.text))
        browser = "-" if r.rendered_html is None and not r.rendered_error else ("err" if r.rendered_error else str(len(r.rendered.text)))
        result = "retry" if r.retry_later else r.method
        print(f"{i:>2}  {site_type(url):<15} {plain:>7} {browser:>7}  {result:<10} {r.source or '-':<11} "
              f"{len(r.text):>6} {secs:>5.1f}  {url[:70]}")

    tried = [r for r in results if not r.plain_skipped]
    not_enough = sum(not r.plain.enough for r in tried)
    methods = Counter("retry" if r.retry_later else r.method for r in results)
    sources = Counter(r.source for r in results if r.method != "failed")
    print(f"\nplain download not enough: {not_enough} of {len(tried)} tried"
          f" ({len(results) - len(tried)} skipped straight to the browser)")
    print(f"description read from: json-ld {sources['json-ld']}, trafilatura {sources['trafilatura']}")
    print(f"total time: {sum(seconds):.0f} s, average {sum(seconds) / max(len(seconds), 1):.1f} s per URL")
    print("by method: " + ", ".join(f"{m} {methods[m]}" for m in ("plain", "playwright", "failed"))
          + f" (and {methods['retry']} site down for now, would retry next run)")
    print(f"HTML and text saved in {FETCH_TEST_DIR}/. Nothing written to the DB.")
    log.info("fetch-test methods: %s", dict(methods))
