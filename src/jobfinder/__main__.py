"""Commands (run, fetch-test…); run() calls the stages in order."""

import argparse
import logging
from collections import Counter
from datetime import UTC, datetime, timedelta

from jobfinder import db, simplify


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

    args = parser.parse_args()
    if args.command == "simplify-test":
        simplify_test(args.chunk_bytes)
    elif args.command == "collect":
        collect(args.dry_run, not args.ignore_etag, args.chunk_bytes)
    else:
        parser.print_help()


if __name__ == "__main__":
    main()
