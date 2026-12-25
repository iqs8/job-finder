"""This file tells jobfinder which commands you can run. Commands look like
`jobfinder some-command` (e.g. `jobfinder collect`). The command names are 
defined here, in main().

Each command calls a function. Some of those functions are written here, others in
another file:

- `collect` and `process` are written here because they're the pipeline's two halves:
  `collect` downloads new postings and saves them to the DB; `process` gets each one's
  text, scores it and posts it to Discord. `run`, both in a row, will be too (Step 5).
- `discord-setup` is written here because it changes something real: it creates the
  forums' tags. You only run it when the tags change.
- The dev commands (`simplify-test`, `fetch-test`, `score-test`, `score-check`,
  `discord-test`) call functions in dev_commands.py.
  They're like bigger test functions: you run them by hand to try a stage on live
  sites and look at the output. They're not part of the pipeline, so they're kept
  separate, and they never change the DB. (They're not in tests/ either: those are
  automated checks that use saved data and never touch the network.)
"""

import argparse
import logging
from collections import Counter
from pathlib import Path

import anthropic

from jobfinder import config, db, dev_commands, discord, get_posting_text, score, simplify
from jobfinder.models import Posting

log = logging.getLogger(__name__)

# `process` stops after this many unexpected errors in a row. One or two can be odd
# postings; three suggests something of ours is broken (e.g. prompt.md is missing), and
# going on would download every waiting page for nothing.
MAX_UNEXPECTED_IN_A_ROW = 3


class UnexpectedError(Exception):
    """Fetching or scoring one posting, or building its post, raised an error we didn't
    plan for. The original error is its __cause__."""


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


def _process_one(
    posting: Posting,
    settings: config.Settings,
    client: anthropic.Anthropic,
    target: config.DiscordSettings | None,
    tag_ids: dict[str, str],
) -> str:
    """Take one posting through Steps 2-4: get its text, score it, post it, mark it.
    Returns where it went: "jobs", "needs a look" or "closed". With no target (a dry run)
    it prints the post instead of sending it, and marks nothing.

    An error we didn't plan for becomes UnexpectedError, but only before sending: until
    then nothing has happened, so it's safe to skip this posting. While sending or
    saving, it's raised as it is and stops the run. Otherwise, if saving kept failing,
    every job would be posted without being marked sent, and posted again next run."""
    name = f"{posting.company} – {posting.title}"
    try:
        fetched = get_posting_text.fetch(posting)
        answer = None
        if fetched.method == "closed":
            post = None
        elif fetched.method == "failed":
            post = discord.failed_post(posting, fetched.reason)
        else:
            answer = score.score(posting, fetched.text, settings, client).answer
            post = discord.scored_post(posting, fetched, answer, settings.thresholds)
    except (get_posting_text.SiteUnavailable, get_posting_text.BrowserUnavailable, score.ScoringFailed):
        raise  # the failures we planned for: process() handles each kind
    except Exception as e:
        raise UnexpectedError(f"{type(e).__name__}: {e}") from e

    if target is None:
        print(f"\n{name}\n{discord.describe(post) if post else '  Closed: posted nowhere.'}")
        return post.forum if post else "closed"
    if post is None:
        db.mark_closed(posting)
        log.info("closed, posted nowhere: %s", name)
        return "closed"
    if post.forum == "jobs":
        discord.send(post, target.jobs_forum, tag_ids, target)
    else:
        discord.send(post, target.needs_a_look_forum, {}, target)  # that forum has no tags
    # Straight after posting: anything that goes wrong in between posts the job twice.
    # A score is only saved for a real description; otherwise it's a meaningless 0.
    scored = answer if answer and answer.page_kind == "ok" else None
    try:
        db.mark_sent(posting, fetched.method, scored.score if scored else None, scored.experience_level if scored else None)
    except Exception:
        log.error("on Discord but not marked sent, so the next run will post it again: %s (%s)", name, posting.normalized_url)
        raise  # stops the run
    log.info("posted to %s%s: %s", post.forum, " with a ping" if post.ping else "", post.name)
    return post.forum


def process(dry_run: bool, limit: int | None) -> None:
    """Takes each waiting posting through Steps 2-4, one at a time, start to finish: gets
    its description, scores it, posts it to Discord, and marks it sent.

    Command: `jobfinder process` (Step 4), or `--limit N` for only the N oldest waiting
    postings. Run `jobfinder collect` first to have new ones.
    If one posting fails (its website is down, a bad answer, a post Discord refuses), it's
    left for the next run and the rest go on. If Discord or the LLM is down, or our setup
    is broken (a bad key or token, no browser), it stops: every other posting would fail
    too. They stay waiting for the next run.
    An error we didn't plan for while fetching or scoring is logged in full, and that
    posting is left for the next run too. After 3 of those in a row it stops, because then
    our setup is probably broken. An unplanned error while posting or saving always stops it.
    Saves, straight after each posting: that it was sent, when, how its text was fetched,
    its score and level. Closed jobs are marked done.
    Prints: why it stopped, if it did, and how many postings went where. With --dry-run
    it still fetches and scores (which costs a little), but prints each post instead of
    sending it, saves nothing, and doesn't need Discord to be set up.
    """
    if limit is not None and limit < 1:
        print("--limit must be at least 1.")
        return
    try:
        settings = config.load()
        target = None if dry_run else config.load_discord()
        tag_ids = discord.load_tag_ids(target.jobs_forum) if target else {}
    except (config.ConfigError, discord.DiscordSetupBroken) as e:
        print(f"Settings problem: {e}")
        return

    client = score.make_client(settings)
    results: Counter[str] = Counter()
    unexpected = 0  # in a row: back to 0 when a posting gets all the way through
    db.open_db(dry_run=dry_run)
    try:
        postings = db.to_process()[:limit]
        for posting in postings:
            try:
                results[_process_one(posting, settings, client, target, tag_ids)] += 1
                unexpected = 0
            except (get_posting_text.SiteUnavailable, score.BadAnswer, discord.BadPost) as e:
                # Only this posting's problem. Step 5 will count the last two as attempts.
                log.warning("left for the next run: %s – %s: %s: %s", posting.company, posting.title, type(e).__name__, e)
                # These don't change `unexpected`: they say nothing about our own code.
                results["left for the next run"] += 1
            except UnexpectedError as e:
                log.error("unexpected error, left for the next run: %s – %s (%s)",
                          posting.company, posting.title, posting.normalized_url, exc_info=e.__cause__)
                results["left for the next run"] += 1
                unexpected += 1
                if unexpected == MAX_UNEXPECTED_IN_A_ROW:
                    print(f"\n{unexpected} unexpected errors in a row, stopping. The rest wait for the next run. Look at "
                          "the errors in the log above: if they're all the same, our setup is probably broken; if they "
                          "differ, it's more likely the postings.")
                    break
    except (score.ApiUnavailable, discord.DiscordUnavailable) as e:
        print(f"\nThe LLM or Discord is down for now, stopping. The rest wait for the next run. ({e})")
    except (score.SetupBroken, discord.DiscordSetupBroken, get_posting_text.BrowserUnavailable) as e:
        print(f"\nSetup problem, stopping: {e}")
    finally:
        get_posting_text.close()
        db.close()

    counts = ", ".join(f"{where} {n}" for where, n in results.items()) or "none"
    print(f"\n{'DRY RUN, nothing posted or saved. ' if dry_run else ''}Handled {results.total()} of {len(postings)} postings: {counts}")


def discord_setup(dry_run: bool) -> None:
    """Creates the tags in the test and jobs forums, and saves their IDs.

    Command: `jobfinder discord-setup` (Step 4). Run it once, then again only if the tag
    list changes. Tags that already exist are left alone.
    Saves: every tag's name and ID to data/discord_tags.json. Nothing to the DB.
    Prints: which tags it created in each forum. With --dry-run it only looks: it needs
    the bot to be set up, but creates and saves nothing.
    """
    try:
        settings = config.load_discord()
        # The test forum first: if something's wrong, better there than in the real one.
        for name, forum_id in (("test", settings.test_forum), ("jobs", settings.jobs_forum)):
            new = discord.set_up_tags(forum_id, settings.token, dry_run)
            print(f"{name} forum: {'would create' if dry_run else 'created'} {len(new)} tags{': ' + ', '.join(new) if new else ''}")
    except config.ConfigError as e:
        print(f"Settings problem: {e}")
    except discord.DiscordFailed as e:
        print(f"Discord problem: {e}")
    else:
        print("Dry run, nothing changed." if dry_run else f"Tag IDs saved in {discord.TAGS_PATH}.")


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

    pr = commands.add_parser(
        "process", help="get the text of each waiting posting, score it, post it to Discord and mark it sent"
    )
    pr.add_argument("--dry-run", action="store_true", help="fetch and score, but print the posts instead of sending them; save nothing")
    pr.add_argument("--limit", type=int, metavar="N", help="only the N oldest waiting postings")

    ds = commands.add_parser("discord-setup", help="create the forums' tags and save their IDs (run once)")
    ds.add_argument("--dry-run", action="store_true", help="only show which tags are missing")

    dt = commands.add_parser(
        "discord-test", help="score saved postings and post them to the test forum (writes nothing to the DB)"
    )
    dt.add_argument(
        "files", nargs="*", type=Path,
        help="saved texts, e.g. data/score-check/instalily.txt (default: all of data/score-check/)",
    )
    dt.add_argument("--dry-run", action="store_true", help="score, but print the posts instead of sending them")
    dt.add_argument("--previews", action="store_true", help="show Discord's preview box under the link")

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
    elif args.command == "process":
        process(args.dry_run, args.limit)
    elif args.command == "discord-setup":
        discord_setup(args.dry_run)
    elif args.command == "discord-test":
        dev_commands.discord_test(args.files, args.dry_run, args.previews)
    else:
        parser.print_help()


if __name__ == "__main__":
    main()
