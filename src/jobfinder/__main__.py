"""This file tells jobfinder which commands you can run. Commands look like
`jobfinder some-command` (e.g. `jobfinder collect`). The command names are 
defined here, in main().

Each command calls a function. Some of those functions are written here, others in
another file:

- `collect` is written here because it's part of the pipeline (it downloads new
  postings and saves them to the DB). `run`, the whole pipeline, will be too (Step 5).
- The dev commands (`simplify-test`, `fetch-test`, `score-test`, `score-check`) call
  functions in dev_commands.py.
  They're like bigger test functions: you run them by hand to try a stage on live
  sites and look at the output. They're not part of the pipeline, so they're kept
  separate, and they never change the DB. (They're not in tests/ either: those are
  automated checks that use saved data and never touch the network.)
"""

import argparse
import logging
from pathlib import Path

from jobfinder import db, dev_commands, simplify

log = logging.getLogger(__name__)


def collect(dry_run: bool, use_etag: bool, chunk_bytes: int) -> None:
    """Gets new postings from Simplify and saves them to the DB.

    Command: `jobfinder collect` (Step 1b).
    Downloads the bottom of Simplify's listings.json (only if the file changed since
    last time), turns it into postings, and saves the ones not already in the DB.
    Saves: the new postings, and the file's fingerprint (ETag) so the next run can tell
    if it changed.
    Prints, so you can see what was saved: how many open postings were collected, how
    many are new, and the new ones (the newest 10 if there are more than 10, all of them
    if fewer). With --dry-run it prints the same but saves nothing.
    """
    db.open_db(dry_run=dry_run)
    try:
        postings = simplify.fetch(chunk_bytes, use_etag)
        new = db.save_new(postings)
    finally:
        db.close()

    print(f"\n{'DRY RUN, nothing saved. ' if dry_run else ''}Open postings collected: {len(postings)}, new: {len(new)}")
    for p in new[-10:]:  # 10: enough to see what came in, short enough to read
        when = p.date_posted.strftime("%Y-%m-%d") if p.date_posted else "?"
        print(f"  {when}  {p.company} – {p.title}")
    if len(new) > 10:
        print(f"  (and {len(new) - 10} more; newest 10 shown)")


def main() -> None:
    """Every `jobfinder <command>` you type starts here: all of them, including the dev
    commands whose code is in dev_commands.py (see the top of this file for why).

    To be able to run a function from the terminal, it has to be added here: a block
    below gives the command its name and options, and a line at the bottom calls the
    function. For example, `jobfinder fetch-test --from-db 3` ends up calling
    dev_commands.fetch_test(from_db=3).

    This isn't the pipeline itself; that will be run() (Step 5). (pyproject.toml is
    what connects the `jobfinder` command to this function.)
    """
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    # The HTTP library under anthropic logs every request at INFO ("HTTP Request:
    # POST ... 200 OK"). Only show its warnings and errors, so problems still appear.
    logging.getLogger("httpx2").setLevel(logging.WARNING)
    parser = argparse.ArgumentParser(
        prog="jobfinder",
        description="Find new-grad software jobs, score them against your resume, and post them to Discord.",
    )

    # The commands you can type, their options, and their --help text. Each add_parser
    # block adds one command; without its block, typing that command gives an error.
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

    sc = commands.add_parser(
        "score-test", help="score saved texts, a few DB postings or given links with the real LLM and print the answers (writes nothing)"
    )
    sc_source = sc.add_mutually_exclusive_group(required=True)
    sc_source.add_argument(
        "files", nargs="*", type=Path, default=[],
        help="saved texts in fetch-test's format (first line the link), e.g. data/score-test/*.txt",
    )
    sc_source.add_argument(
        "--from-db", type=int, metavar="N",
        help=f"score the N oldest waiting postings, fetching each description live (at most {dev_commands.SCORE_TEST_MAX})",
    )
    sc_source.add_argument(
        "--url", nargs="+", metavar="LINK",
        help="score these links (paste them as they are), fetching each description live",
    )

    sk = commands.add_parser(
        "score-check", help="score the saved postings in data/score-check/ and compare with my guesses (writes nothing)"
    )
    sk.add_argument(
        "--runs", type=int, default=dev_commands.SCORE_CHECK_RUNS, metavar="N",
        help=f"how many times to score each posting (default {dev_commands.SCORE_CHECK_RUNS})",
    )

    # Read what was typed, then call the function for that command.
    args = parser.parse_args()
    if args.command == "simplify-test":
        dev_commands.simplify_test(args.chunk_bytes)
    elif args.command == "collect":
        collect(args.dry_run, not args.ignore_etag, args.chunk_bytes)
    elif args.command == "fetch-test":
        dev_commands.fetch_test(args.urls_file, args.from_db, not args.no_browser)
    elif args.command == "score-test":
        dev_commands.score_test(args.files, args.from_db, args.url)
    elif args.command == "score-check":
        dev_commands.score_check(args.runs)
    else:
        parser.print_help()


if __name__ == "__main__":
    main()
