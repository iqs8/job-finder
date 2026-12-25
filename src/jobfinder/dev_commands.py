"""Commands for trying stages out by hand during development: simplify-test,
fetch-test, score-test, score-check, discord-test.

These aren't part of the pipeline: run() never calls them. They run a stage against
live sites and print what came back, so you can see how it behaves before wiring it in.
They never write to the DB, and only discord-test posts to Discord, only in the test forum.
(score-test, score-check and discord-test do call the real LLM, which costs a little: that's
the point of a hand check.) __main__.py parses the
arguments and calls them here, which keeps __main__.py down to the real commands.
"""

import logging
import textwrap
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit

import yaml

from jobfinder import config, db, discord, get_posting_text, score, simplify
from jobfinder.config import Prices
from jobfinder.models import Posting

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
    sources = Counter(r.source for r in results if r.method not in ("failed", "closed"))
    print(f"\nplain download not enough: {not_enough} of {len(tried)} tried"
          f" ({len(results) - len(tried)} skipped straight to the browser)")
    print(f"description read from: json-ld {sources['json-ld']}, trafilatura {sources['trafilatura']}")
    print(f"total time: {sum(seconds):.0f} s, average {sum(seconds) / max(len(seconds), 1):.1f} s per URL")
    print("by method: " + ", ".join(f"{m} {methods[m]}" for m in ("plain", "playwright", "failed", "closed"))
          + f" (and {methods['retry']} site down for now, would retry next run)")
    print(f"HTML and text saved in {FETCH_TEST_DIR}/. Nothing written to the DB.")
    log.info("fetch-test methods: %s", dict(methods))


# The most postings score-test --from-db will score, so it never runs on the whole DB.
# 20 is enough to see a spread of scores and costs a few cents at most.
SCORE_TEST_MAX = 20

# Long text (the reason, the description preview) is wrapped to this many characters
# per line, so it reads well in a normal-width terminal.
LINE_WIDTH = 100

# How much of the description score-test shows: enough to see it's the right job.
PREVIEW_CHARS = 200

LABEL = "  {:<14}"  # the label column in score-test's INPUT and OUTPUT blocks

# Where score-test saves each description it fetches live, in fetch-test's format, so
# the same texts can be read in full or scored again later. Emptied at the start of
# each live run: copy it elsewhere to keep a run.
SCORE_TEST_RUN_DIR = Path("data/score-test/last-run")


@dataclass
class _TestItem:
    """One posting for score-test: the posting, its text (None = fetch it live), and
    what happened to it, filled in as it goes."""

    posting: Posting
    text: str | None
    in_db: bool
    text_from: str = ""  # e.g. "fetched live (plain)" or "saved file data/score-test/x.txt"
    result: score.Result | None = None
    problem: str = ""  # why it wasn't scored, e.g. "no description (171 chars)"


def _find_posting(link: str) -> tuple[Posting, bool]:
    """The posting for a link, from the DB if it's there (tried cleaned up, then as
    typed). If not, a posting with only the link, and company and title 'unknown'."""
    clean = simplify.normalize_url(link.strip())
    found = db.find_by_url(clean) or db.find_by_url(link.strip())
    if found:
        return found, True
    return Posting(source="score-test", company="unknown", title="unknown", normalized_url=clean), False


def _read_saved_text(path: Path) -> _TestItem:
    """A saved text in fetch-test's format: first line the link, then the text."""
    link, _, text = path.read_text().partition("\n")
    posting, in_db = _find_posting(link)
    return _TestItem(posting, text.strip(), in_db, text_from=f"saved file {path}")


def _line(label: str, value: str) -> None:
    """One 'Label:   value' line, with long values wrapped under the value column."""
    prefix = LABEL.format(label + ":" if label else "")  # no label: the value just continues the line above
    # Never split a word or a link across lines, so links stay whole to copy.
    print(textwrap.fill(value, LINE_WIDTH, initial_indent=prefix, subsequent_indent=" " * len(prefix),
                        break_long_words=False, break_on_hyphens=False))


def _cost_text(usage: score.Usage, prices: Prices | None) -> str:
    dollars = score.cost(usage, prices)
    money = "cost unknown (no prices in config.yaml)" if dollars is None else f"${dollars:.5f}"
    return (f"{money}   (input {usage.input:,} · cache write {usage.cache_write:,}"
            f" · cache read {usage.cache_read:,} · output {usage.output:,} tokens)")


def _flags(answer: score.Answer) -> str:
    flags = [name for name, on in (("clearance/citizenship", answer.clearance_or_citizenship),
                                   ("no sponsorship", answer.no_sponsorship)) if on]
    return ", ".join(flags) or "none"


def _print_input(item: _TestItem) -> None:
    p = item.posting
    note = "" if item.in_db else " (not in the DB)"
    print("INPUT")
    _line("Company", p.company + note)
    _line("Title", p.title + note)
    _line("Location", p.location or "not given")
    _line("Posted", p.date_posted.strftime("%Y-%m-%d") if p.date_posted else "-")
    _line("Link", p.normalized_url)


def _print_description(item: _TestItem) -> None:
    text = item.text or ""
    _line("Description", f"{len(text):,} chars, {item.text_from}")
    preview = " ".join(text[:PREVIEW_CHARS].split())
    if preview:
        _line("", f'"{preview}…"')


def _print_output(item: _TestItem, settings: config.Settings) -> None:
    print("OUTPUT")
    if item.result is None:
        _line("Not scored", item.problem)
        return
    a = item.result.answer
    if a.page_kind != "ok":
        match = "(not a job description, so never a match)"
    else:
        verdict = "match" if score.is_match(a, settings.thresholds) else "not a match"
        match = f"{verdict} (threshold {score.threshold_for(a.place, settings.thresholds)})"
    _line("Score", f"{a.score} / 100   {match}")
    _line("Page", a.page_kind)
    _line("Level", a.experience_level)
    _line("Place", a.place or "none")
    _line("Flags", _flags(a))
    _line("Reason", a.reason)
    _line("Cost", _cost_text(item.result.usage, settings.prices))
    if item.result.tries > 1:
        _line("Note", f"needed {item.result.tries} tries: the first answer was bad")


def _print_summary(items: list[_TestItem], total: score.Usage, settings: config.Settings) -> None:
    # Column widths fit the longest usual value in each: "not_a_job_page" (14),
    # "experienced" (11), "canada other" (12), "clearance/citizenship" (21, with 1 to spare).
    # A not-scored row spans those four columns and the spaces between them:
    # 14 + 1 + 11 + 1 + 12 + 1 + 22 = 62. The 40-character ━ line is only decoration.
    print(f"\n━━━ Summary {'━' * 40}")
    print(f"{'#':>3}  {'score':>5}  {'page':<14} {'level':<11} {'place':<12} {'flags':<22}  company – title")
    for i, item in enumerate(items, 1):
        name = f"{item.posting.company} – {item.posting.title}"
        if item.result is None:
            # The problem up to its first ";" or ":" is short enough for the table (the
            # full text is in the posting's OUTPUT block above).
            short = item.problem.split(";")[0].split(":")[0]
            print(f"{i:>3}  {'-':>5}  {'not scored: ' + short:<62}  {name}")
            continue
        a = item.result.answer
        flags = _flags(a) if a.clearance_or_citizenship or a.no_sponsorship else "-"
        print(f"{i:>3}  {a.score:>5}  {a.page_kind:<14} {a.experience_level:<11} {a.place or '-':<12} {flags:<22}  {name}")
    scored = sum(item.result is not None for item in items)
    print(f"\nScored {scored} of {len(items)}. Total {_cost_text(total, settings.prices)}")
    print("Nothing saved to the DB, nothing posted.")


def score_test(files: list[Path], from_db: int | None, urls: list[str] | None = None) -> None:
    """Scores a few postings with the real LLM and prints what went in and what came
    out, so I can review them by hand. Saves nothing.

    Command (Step 3a), three ways to pick the postings:
    - `jobfinder score-test FILE...`: saved texts in fetch-test's format (first line
      the link, then the text), e.g. data/score-test/*.txt.
    - `jobfinder score-test --from-db N`: the N oldest waiting postings (at most 20).
    - `jobfinder score-test --url LINK...`: these links, pasted as they are; looked up
      in the DB cleaned up, then as typed.
    With --from-db and --url, each description is fetched live first, like the
    pipeline will. Company, title and location come from the DB; a link that isn't
    there is still scored, with them shown as "unknown (not in the DB)".
    Prints: how many postings it will test, and a numbered list of them with their
    links; then for each, an INPUT block (company, title, location, date, link,
    description length and its first 200 chars) and an OUTPUT block (score and
    whether it's a match, page kind, level, place, flags, reason, cost and tokens);
    then a summary table and the total cost. A broken setup (bad API key) or a
    browser that can't start stops it early, still printing the summary so far.
    Saves: with --from-db and --url, each fetched description to data/score-test/last-run/
    (emptied first), in fetch-test's format, so it can be read or scored again.
    Nothing to the DB, and it posts nothing. It does call the real API, so it costs
    a little (well under a cent per posting with Haiku).
    """
    if from_db is not None and not 1 <= from_db <= SCORE_TEST_MAX:
        print(f"--from-db must be from 1 to {SCORE_TEST_MAX}, so it never runs on the whole DB.")
        return
    try:
        settings = config.load()
    except config.ConfigError as e:
        print(f"Settings problem: {e}")
        return

    db.open_db(dry_run=True)  # read only
    try:
        if from_db is not None:
            items = [_TestItem(p, None, True) for p in db.to_process()[:from_db]]
            picked = f"the {len(items)} oldest waiting postings in the DB"
        elif urls:
            items = [_TestItem(posting, None, in_db) for posting, in_db in map(_find_posting, urls)]
            picked = "the links given"
        else:
            items = [_read_saved_text(path) for path in files]
            picked = "saved texts"
    finally:
        db.close()

    live = any(item.text is None for item in items)
    print(f"Testing {len(items)} posting{'s' if len(items) != 1 else ''} ({picked}). "
          f"Model {settings.model}, effort {settings.effort}.")
    print(("Each one: fetch the description live, then score it. " if live else "Each one: score the saved text. ")
          + "Nothing saved to the DB, nothing posted.")
    if live:
        print(f"Fetched descriptions are saved in {SCORE_TEST_RUN_DIR}/ (emptied first).")
        SCORE_TEST_RUN_DIR.mkdir(parents=True, exist_ok=True)
        for old in SCORE_TEST_RUN_DIR.glob("*.txt"):  # last run's texts, so runs don't mix
            old.unlink()

    # All the postings up front, with their links, so I can open them while reading.
    # The numbers match the "N of M" blocks and the summary table.
    print()
    for i, item in enumerate(items, 1):
        p = item.posting
        print(f"{i:>3}. {p.company} – {p.title} ({p.location or 'no location'})")
        print(f"     {p.normalized_url}")

    client = score.make_client(settings)
    total = score.Usage()
    try:
        for i, item in enumerate(items, 1):
            print(f"\n━━━ {i} of {len(items)} {'━' * 40}")
            _print_input(item)
            if item.text is None:  # get the description now, like the pipeline
                try:
                    fetched = get_posting_text.fetch(item.posting)
                except get_posting_text.SiteUnavailable as e:
                    item.problem = f"site down for now: {e}"
                    _print_output(item, settings)
                    continue
                item.text, item.text_from = fetched.text, f"fetched live ({fetched.method})"
                saved = SCORE_TEST_RUN_DIR / f"{i:02}-{urlsplit(item.posting.normalized_url).hostname}.txt"
                saved.write_text(f"{item.posting.normalized_url}\n\n{fetched.text}")
                if fetched.method in ("failed", "closed"):
                    _print_description(item)
                    item.problem = ("the page says the job is closed; would be posted nowhere" if fetched.method == "closed"
                                    else f"no usable description; would go to \"needs a look\" ({fetched.reason})")
                    _print_output(item, settings)
                    continue
            _print_description(item)
            try:
                item.result = score.score(item.posting, item.text, settings, client)
            except (score.BadAnswer, score.ApiUnavailable) as e:
                item.problem = f"{type(e).__name__}: {e}"
                total.add(e.usage)
            else:
                total.add(item.result.usage)
            _print_output(item, settings)
    except score.SetupBroken as e:
        print(f"\nSetup problem, stopping: {e}")
    except get_posting_text.BrowserUnavailable as e:
        # Every later posting that needs the browser would fail too, so stop, like run() will.
        print(f"\nThe browser can't start or has crashed, stopping: {e}")
    finally:
        get_posting_text.close()

    _print_summary(items, total, settings)


# The postings score-check scores: one text file each (score-test's format), and
# expected.yaml, which lists them with my own guess for each. Not in git (data/).
SCORE_CHECK_DIR = Path("data/score-check")

# How many times score-check scores each posting unless told otherwise. The LLM's score
# moves a little between runs; 3 shows how much without costing much.
SCORE_CHECK_RUNS = 3

# How many postings score-check scores at the same time. 48 answers one by one take
# minutes; 8 at once take under a minute, and stay far below the API's rate limits.
SCORE_CHECK_WORKERS = 8


@dataclass
class _CheckItem:
    """One posting for score-check: the posting, its saved text, my guess, and the
    LLM's answers, filled in as it goes."""

    posting: Posting
    text: str
    guess: str
    answers: list[score.Answer]


def _read_check_items(folder: Path) -> list[_CheckItem]:
    """The postings listed in the folder's expected.yaml, with their saved texts."""
    items = []
    for entry in yaml.safe_load((folder / "expected.yaml").read_text()):
        link, _, text = (folder / entry["file"]).read_text().partition("\n")
        posting = Posting(source="score-check", company=entry["company"], title=entry["title"],
                          normalized_url=link.strip(), location=entry.get("location"))
        items.append(_CheckItem(posting, text.strip(), str(entry["guess"]), []))
    return items


def _would_ping(answers: list[score.Answer], thresholds: config.Thresholds) -> str:
    """yes, no, or "2 of 3" if the runs disagree. A match pings unless it needs
    clearance or citizenship (PLAN.md 4.2)."""
    pings = sum(score.should_ping(a, thresholds) for a in answers)
    return "no" if pings == 0 else "yes" if pings == len(answers) else f"{pings} of {len(answers)}"


def score_check(runs: int) -> None:
    """Scores my saved postings with the real LLM and prints the scores next to my own
    guesses, to check that a change to the prompt or preferences made things better.

    Command: `jobfinder score-check` (Step 3b), or `--runs N` to score each one N times
    (default 3). The postings and guesses are in data/score-check/. It uses saved texts,
    not live pages, so when a score changes, my edit (or the LLM's own small
    variation, which the repeat runs show) caused it.
    Prints: a table with each posting's guess, its scores, its place, its flags and
    whether it would ping me; then the first run's reason for each; then the cost.
    Saves nothing and posts nothing. It costs a few cents with Haiku.
    """
    if runs < 1:
        print("--runs must be at least 1.")
        return
    try:
        settings = config.load()
        items = _read_check_items(SCORE_CHECK_DIR)
    except config.ConfigError as e:
        print(f"Settings problem: {e}")
        return
    except FileNotFoundError as e:
        print(f"{e.filename} not found. score-check needs {SCORE_CHECK_DIR}/expected.yaml and the texts it lists.")
        return

    t = settings.thresholds
    print(f"Scoring {len(items)} saved postings, {runs} time{'s' if runs != 1 else ''} each. "
          f"Model {settings.model}, effort {settings.effort}. Pings at {t.canada} in Canada, {t.other} elsewhere.")

    client = score.make_client(settings)
    total = score.Usage()

    def score_one(item: _CheckItem) -> score.Result | score.ScoringFailed:
        try:
            return score.score(item.posting, item.text, settings, client)
        except score.SetupBroken:
            raise  # every other call would fail too, so stop
        except score.ScoringFailed as e:
            return e

    jobs = items * runs
    try:
        # The first one runs alone, so the prompt is in the API's cache before the rest
        # start. Otherwise the first few would each pay to save it.
        results = [score_one(job) for job in jobs[:1]]
        with ThreadPoolExecutor(SCORE_CHECK_WORKERS) as pool:
            results += pool.map(score_one, jobs[1:])
    except score.SetupBroken as e:
        print(f"\nSetup problem, stopping: {e}")
        return

    problems = []
    for item, result in zip(jobs, results):
        total.add(result.usage)
        if isinstance(result, score.Result):
            item.answers.append(result.answer)
        else:
            problems.append(f"{item.posting.company} – {item.posting.title}: {type(result).__name__}: {result}")

    # Widths fit the longest usual value: "60s to low 70s" (14), three scores like
    # "92, 92, 92" (10), "canada other" (12), "clearance/citizenship" (21).
    print(f"\n{'my guess':<15} {'scores':<12} {'ping':<7} {'place':<13} {'flags':<22} company – title")
    for item in items:
        name = f"{item.posting.company} – {item.posting.title}"
        a = item.answers
        # If the runs disagree on a place or a flag, show every value they gave.
        places = "/".join(dict.fromkeys(x.place or "none" for x in a)) or "-"
        flags = " / ".join(dict.fromkeys(_flags(x) for x in a)) or "-"
        scores = ", ".join(str(x.score) for x in a) or "none"
        ping = _would_ping(a, t) if a else "-"
        print(f"{item.guess:<15} {scores:<12} {ping:<7} {places:<13} {flags:<22} {name}")

    print("\nReasons (first run):")
    for item in items:
        if item.answers:
            text = f"{item.posting.company} – {item.posting.title} ({item.answers[0].score}): {item.answers[0].reason}"
            print(textwrap.fill(text, LINE_WIDTH, initial_indent="- ", subsequent_indent="  "))
    for problem in problems:
        print(f"Not scored: {problem}")
    print(f"\nTotal {_cost_text(total, settings.prices)}")
    print("Nothing saved, nothing posted.")


def _discord_test_items(files: list[Path]) -> list[tuple[Posting, str, str]]:
    """(posting, saved text, my guess) for discord-test: all of score-check's postings, or
    only the given files. A file from score-check's list keeps its company, title and
    guess; any other saved text is looked up in the DB, like in score-test."""
    listed = {}
    if not files or (SCORE_CHECK_DIR / "expected.yaml").is_file():
        listed = {item.posting.normalized_url: item for item in _read_check_items(SCORE_CHECK_DIR)}
    if not files:
        return [(item.posting, item.text, item.guess) for item in listed.values()]
    items = []
    db.open_db(dry_run=True)  # read only
    try:
        for path in files:
            link = path.read_text().partition("\n")[0].strip()
            if link in listed:
                item = listed[link]
                items.append((item.posting, item.text, item.guess))
            else:
                saved = _read_saved_text(path)
                items.append((saved.posting, saved.text or "", "-"))
    finally:
        db.close()
    return items


def discord_test(files: list[Path], dry_run: bool, previews: bool) -> None:
    """Scores saved postings with the real LLM and posts them to the test forum, to check
    the scores, tags, pings and look of the posts together.

    Command: `jobfinder discord-test` (Step 4) for score-check's 16 postings, or
    `jobfinder discord-test FILE...` for these saved texts (first line the link, then the
    text), e.g. data/score-test/gruve-outer-page.txt. Each is scored once.
    With --previews, posts show Discord's preview box under the link. With --dry-run it
    still scores (which costs a little), but prints each post instead of sending it, and
    doesn't need Discord to be set up.
    Prints: each posting's score next to my guess and where a real run would post it;
    then how many were posted and the cost.
    Saves nothing to the DB. Matches really ping me. Running it again posts everything
    again: delete old test threads by hand.
    """
    try:
        settings = config.load()
        items = _discord_test_items(files)
        target = None if dry_run else config.load_discord()
        tag_ids = discord.load_tag_ids(target.test_forum) if target else {}
    except (config.ConfigError, discord.DiscordSetupBroken) as e:
        print(f"Settings problem: {e}")
        return
    except FileNotFoundError as e:
        print(f"{e.filename} not found.")
        return

    where = "Dry run: nothing is posted." if dry_run else "Posting to the test forum."
    print(f"Scoring {len(items)} saved posting{'s' if len(items) != 1 else ''}. Model {settings.model}. {where}")
    client = score.make_client(settings)
    total = score.Usage()
    posted = 0
    try:
        for posting, text, guess in items:
            print(f"\n{posting.company} – {posting.title}")
            try:
                result = score.score(posting, text, settings, client)
            except score.BadAnswer as e:
                total.add(e.usage)
                print(f"  not scored: {e}")
                continue
            total.add(result.usage)
            # "plain" because the texts are saved copies: nothing is fetched here.
            fetched = get_posting_text.Fetched(text, "plain")
            post = discord.scored_post(posting, fetched, result.answer, settings.thresholds)
            print(f"  score {result.answer.score}, my guess: {guess}. Would go to: {post.forum if post else 'nowhere (closed)'}")
            if post is None:
                continue
            post = replace(post, content=f"*Test. A real run would post this in: {post.forum}*\n{post.content}")
            if target is None:
                print(discord.describe(post))
                continue
            try:
                discord.send(post, target.test_forum, tag_ids, target, previews)
            except discord.BadPost as e:
                print(f"  not posted: {e}")
                continue
            posted += 1
    except (score.ApiUnavailable, score.SetupBroken) as e:
        total.add(e.usage)
        print(f"\nLLM problem, stopping: {e}")
    except (discord.DiscordUnavailable, discord.DiscordSetupBroken) as e:
        print(f"\nDiscord problem, stopping: {e}")
    print(f"\nPosted {posted} of {len(items)} to the test forum. Total {_cost_text(total, settings.prices)}")
    print("Nothing saved to the DB.")
