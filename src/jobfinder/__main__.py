"""Commands (run, fetch-test…); run() calls the stages in order."""

import argparse
import logging
import time
from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit

from jobfinder import db, describe, simplify

log = logging.getLogger(__name__)


def simplify_test(chunk_bytes: int) -> None:
    """Download the newest Simplify postings and print a summary. Writes nothing."""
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
    # means a posting was added late, with the company's older date.
    dates = [r.get("date_posted") or 0 for r in raws]
    late = sum(1 for prev, cur in zip(dates, dates[1:]) if cur < prev - 86_400)
    week_ago = datetime.now(UTC) - timedelta(days=7)
    recent = sum(1 for p in postings if p.date_posted and p.date_posted >= week_ago)
    print(f"\nAdded out of date order (>1 day older than the one before): {late}")
    print(f"Kept postings with date_posted in the last 7 days: {recent}")

    print("\nNewest 10 open postings (end of the file, newest last):")
    for p in postings[-10:]:
        when = p.date_posted.strftime("%Y-%m-%d %H:%M") if p.date_posted else "?"
        print(f"  {when}  [{p.category}]  {p.company} – {p.title}")
        print(f"      {p.normalized_url}")


def collect(dry_run: bool, use_etag: bool, chunk_bytes: int) -> None:
    """Download the newest Simplify postings and save the new ones to the DB."""
    db.open_db(dry_run=dry_run)
    try:
        postings = simplify.fetch(chunk_bytes, use_etag)
        new = db.save_new(postings)
    finally:
        db.close()

    print(f"\n{'DRY RUN, nothing saved. ' if dry_run else ''}Open postings collected: {len(postings)}, new: {len(new)}")
    for p in new[-10:]:
        when = p.date_posted.strftime("%Y-%m-%d") if p.date_posted else "?"
        print(f"  {when}  {p.company} – {p.title}")
    if len(new) > 10:
        print(f"  (and {len(new) - 10} more; newest 10 shown)")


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


def _reading(reading: describe.Reading) -> str:
    """One page's reading for fetch-test, e.g. '4970 chars from json-ld'."""
    if not reading.source:
        return "nothing found"
    return f"{len(reading.text)} chars from {reading.source}{'' if reading.enough else ' (not enough)'}"


def fetch_test(urls_file: Path | None, from_db: int | None, use_browser: bool) -> None:
    """Fetch descriptions for a list of URLs (or postings from the DB) and show what
    came back. Saves the HTML and text to data/fetch-test/. Never writes to the DB."""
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

    results: list[describe.PageResult] = []
    seconds: list[float] = []  # per URL, including the polite wait before it
    try:
        for i, url in enumerate(urls, 1):
            print(f"\n[{i}/{len(urls)}] {site_type(url)}  {url}")
            start = time.monotonic()
            r = describe.fetch_url(url, use_browser=use_browser)
            seconds.append(time.monotonic() - start)
            results.append(r)
            if r.url != url:
                print(f"  fetched instead: {r.url}")
            plain = "skipped (straight to browser)" if r.plain_skipped else r.plain_error or _reading(r.plain)
            print(f"  plain:   {plain}")
            if r.rendered_html is not None or r.rendered_error:
                print(f"  browser: {r.rendered_error or _reading(r.rendered)}")
                if r.rendered_frame:
                    print(f"  (read from an embedded window: {r.rendered_frame[:100]})")
            if r.retry_later:
                print(f"  → site down for now, would retry next run ({r.retry_later}), {seconds[-1]:.1f} s")
            else:
                print(f"  → {r.method}, {len(r.text)} chars from {r.source or 'nothing'}, {seconds[-1]:.1f} s")
            preview = " ".join(r.text[:300].split())
            print(f"  {preview or '(no text)'}")

            stem = f"{i:02}-{urlsplit(url).hostname}"
            if r.plain_html is not None:
                (FETCH_TEST_DIR / f"{stem}.html").write_text(r.plain_html)
            if r.rendered_html is not None:
                (FETCH_TEST_DIR / f"{stem}.rendered.html").write_text(r.rendered_html)
            (FETCH_TEST_DIR / f"{stem}.txt").write_text(f"{r.url}\n\n{r.text}")
    finally:
        describe.close()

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


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    parser = argparse.ArgumentParser(
        prog="jobfinder",
        description="Find new-grad software jobs, score them against your resume, and post them to Discord.",
    )
    commands = parser.add_subparsers(dest="command")

    st = commands.add_parser(
        "simplify-test", help="download the newest Simplify postings and print a summary (writes nothing)"
    )
    st.add_argument(
        "--chunk-bytes",
        type=int,
        default=simplify.CHUNK_BYTES,
        help=f"how many bytes to download from the end of the file (default {simplify.CHUNK_BYTES})",
    )

    co = commands.add_parser("collect", help="download new Simplify postings and save them to the DB")
    co.add_argument("--dry-run", action="store_true", help="do everything but save nothing to the DB")
    co.add_argument(
        "--ignore-etag",
        action="store_true",
        help="download even if the file hasn't changed (for testing)",
    )
    co.add_argument(
        "--chunk-bytes",
        type=int,
        default=simplify.CHUNK_BYTES,
        help=f"how many bytes to download from the end of the file (default {simplify.CHUNK_BYTES})",
    )

    ft = commands.add_parser(
        "fetch-test", help="fetch descriptions for a list of URLs and show what came back (writes nothing to the DB)"
    )
    source = ft.add_mutually_exclusive_group(required=True)
    source.add_argument("urls_file", nargs="?", type=Path, help="text file with one URL per line (# for comments)")
    source.add_argument(
        "--from-db", type=int, metavar="N", help="use the first N postings from to_process() instead of a file"
    )
    ft.add_argument("--no-browser", action="store_true", help="trafilatura only, no Playwright fallback")

    args = parser.parse_args()
    if args.command == "simplify-test":
        simplify_test(args.chunk_bytes)
    elif args.command == "collect":
        collect(args.dry_run, not args.ignore_etag, args.chunk_bytes)
    elif args.command == "fetch-test":
        fetch_test(args.urls_file, args.from_db, not args.no_browser)
    else:
        parser.print_help()


if __name__ == "__main__":
    main()
