"""The SQLite database (data/jobfinder.db): its tables and every read and write.

A toolbox: there's no single main function. Other files call these at different points:

- every command: open_db() first, close() at the end
- scrapers (simplify.py): get_etag() / set_etag(), and has_source() / count_known()
  for the overlap check
- after collecting: save_new(), which saves the postings not seen before and returns them
- to_process(): returns the postings to work on this run, each one getting its
  description fetched, scored by the LLM and posted to Discord. A posting qualifies if
  it was posted in the last 7 days, hasn't been sent yet, and hasn't failed 3 times;
  oldest first. It ends its read straight away, so a long run doesn't stop other
  commands from saving. The reasons for these rules are in PLAN.md ("How a run works" for the 7 days,
  Step 5 for the failures).
- find_by_url(): one posting by its link (score-test uses it to name a saved text)
- mark_sent() / mark_closed(): called by `process` as soon as a posting is dealt with,
  so it's never handled again
- not written yet: recording failures (Step 5)

One connection per command, kept in this file, so other code calls these functions
without passing a connection around and run() can stay `db.save_new(fetch())`.

Nothing is written to the file until save_new(), mark_sent() or mark_closed() commits. set_etag() doesn't commit on
its own, so a scraper's ETag is saved in the same commit as its postings: a crash
in between saves neither, and the next run simply downloads again.
"""

import logging
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

from jobfinder.models import Posting

log = logging.getLogger(__name__)

DB_PATH = Path("data/jobfinder.db")

# How long a save waits for another command to let go of the DB before it fails with
# "database is locked". `collect` holds the DB for reading while it downloads. If
# `process` gave up during that (sqlite3's default is 5 s), a job already on Discord
# wouldn't be marked sent, and the next run would post it again. 60 s is far longer
# than that download normally takes.
# The other way round isn't covered: if `collect` tries to save while `process` is
# waiting, `collect` fails at once. That's safe: it saves nothing, not even the ETag, so
# the next run downloads again. Step 5's lock file will keep the two apart.
LOCK_WAIT_SECONDS = 60

# CREATE TABLE IF NOT EXISTS does nothing if the table is already there, even if
# columns were changed here since. Changing a column needs the DB deleted once.
#
# Every column for Steps 2-5 is created now so the table doesn't need rebuilding.
# Step 1 only fills the scraper's columns; the rest stay NULL until the posting
# has been processed and sent. Descriptions and LLM answers aren't stored: they
# live in memory for one posting, and Discord is the record.
SCHEMA = """
CREATE TABLE IF NOT EXISTS postings (
    id                 INTEGER PRIMARY KEY,
    -- Step 1: from the scraper (the Posting fields)
    normalized_url     TEXT NOT NULL UNIQUE,  -- the dedupe key
    source             TEXT NOT NULL,
    company            TEXT NOT NULL,
    title              TEXT NOT NULL,
    location           TEXT,                  -- free text; several joined with "; "
    date_posted        TEXT,                  -- UTC, 'YYYY-MM-DD HH:MM'
    -- Steps 2-4: saved when the posting is sent to Discord
    fetch_method       TEXT,                  -- plain, playwright or failed
    score              INTEGER,               -- 0-100; NULL if the text wasn't a real job description
    experience_level   TEXT,                  -- intern, new_grad or experienced
    sent_to_discord_at TEXT,                  -- UTC, 'YYYY-MM-DD HH:MM'; NULL = not sent yet
    -- Step 5: failures caused by the posting itself (not a service being down)
    attempts           INTEGER NOT NULL DEFAULT 0,  -- at 3 the posting is skipped
    last_error         TEXT                   -- stage and what went wrong, or 'closed'
);

-- The last ETag (fingerprint of the whole file) for each file a scraper downloads.
CREATE TABLE IF NOT EXISTS etags (
    url  TEXT PRIMARY KEY,
    etag TEXT NOT NULL
);
"""

_conn: sqlite3.Connection | None = None
_dry_run = False


# ---------- Opening and closing ----------


def open_db(path: Path | str = DB_PATH, dry_run: bool = False) -> None:
    """Open the database and create its tables if they don't exist yet.

    With dry_run, nothing is ever committed. If the file doesn't exist yet, a dry run
    uses an in-memory DB, so it doesn't even create an empty file.
    """
    global _conn, _dry_run
    if path != ":memory:" and dry_run and not Path(path).exists():
        path = ":memory:"
    if path != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    # autocommit=False: a transaction is always open, and nothing reaches the file
    # until commit(). That's what makes --dry-run safe.
    _conn = sqlite3.connect(path, timeout=LOCK_WAIT_SECONDS, autocommit=False)
    _conn.executescript(SCHEMA)
    _dry_run = dry_run


def close() -> None:
    """Close the database, throwing away anything not yet committed."""
    global _conn
    if _conn is not None:
        _conn.rollback()
        _conn.close()
        _conn = None


def _db() -> sqlite3.Connection:
    if _conn is None:
        raise RuntimeError("database not open: call db.open_db() first")
    return _conn


def _commit() -> None:
    if not _dry_run:
        _db().commit()


# ---------- Postings ----------


DATE_FORMAT = "%Y-%m-%d %H:%M"  # every date in the DB: UTC, sorts correctly as text


def _date_text(value: datetime | None) -> str | None:
    """Format a date for the DB. A date with no timezone is an error: Python would
    quietly treat it as the laptop's local time and shift it."""
    if value is None:
        return None
    if value.tzinfo is None:
        raise ValueError(f"date has no timezone: {value!r}")
    return value.astimezone(UTC).strftime(DATE_FORMAT)


def save_new(postings: list[Posting]) -> list[Posting]:
    """Save the postings whose link isn't in the DB yet, and return only those.

    "New" only ever means "normalized_url not in the DB", never a date. Also commits
    anything a scraper staged, like its ETag.
    """
    conn = _db()
    new: list[Posting] = []
    for p in postings:
        cur = conn.execute(
            """
            INSERT OR IGNORE INTO postings
                (normalized_url, source, company, title, location, date_posted)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (p.normalized_url, p.source, p.company, p.title, p.location, _date_text(p.date_posted)),
        )
        if cur.rowcount == 1:  # 0 means the link was already there
            new.append(p)
    _commit()
    log.info("saved %d new of %d postings%s", len(new), len(postings), " (dry run, not committed)" if _dry_run else "")
    return new


# Only postings this new get processed: I only apply to jobs about a week old or newer.
MAX_AGE_DAYS = 7
# Failures caused by the posting itself before it's skipped for good. One failure could
# be bad luck and two a coincidence; three in a row means the posting itself is broken.
MAX_ATTEMPTS = 3


def _parse_date(text: str | None) -> datetime | None:
    return datetime.strptime(text, DATE_FORMAT).replace(tzinfo=UTC) if text else None


def to_process(now: datetime | None = None) -> list[Posting]:
    """The postings the pipeline still has to handle, oldest first: date_posted in the
    last MAX_AGE_DAYS days, not sent to Discord yet, and attempts under MAX_ATTEMPTS.

    Oldest first, so a posting near the end of its 7 days isn't left waiting behind
    newer ones. A posting with no date_posted is never processed.
    """
    since = _date_text((now or datetime.now(UTC)) - timedelta(days=MAX_AGE_DAYS))
    rows = _db().execute(
        """
        SELECT source, company, title, normalized_url, location, date_posted
        FROM postings
        WHERE date_posted >= ? AND sent_to_discord_at IS NULL AND attempts < ?
        ORDER BY date_posted, id
        """,
        (since, MAX_ATTEMPTS),
    ).fetchall()
    # Reading locks the DB against saves by other commands until the transaction ends (the
    # lock starts in open_db(), which reads the file). A dry run never commits, so without
    # this it would hold the lock the whole time, and a real `process` couldn't mark its
    # jobs as sent. This also throws away anything not committed yet. That's fine: real
    # postings are committed by save_new() before this is called, and if `collect` crashed
    # partway, its ETag must not be saved without its postings. (In a dry run that collects
    # and then processes on one connection, a second to_process() wouldn't see the
    # postings that were never saved.)
    _db().rollback()
    return [_to_posting(row) for row in rows]


def _to_posting(row: tuple) -> Posting:
    """A (source, company, title, normalized_url, location, date_posted) row → Posting."""
    source, company, title, url, location, date_posted = row
    return Posting(
        source=source,
        company=company,
        title=title,
        normalized_url=url,
        location=location,
        date_posted=_parse_date(date_posted),
    )


def find_by_url(normalized_url: str) -> Posting | None:
    """The posting with this link, or None. Used by score-test to fill in a saved
    text's company, title and location."""
    row = _db().execute(
        "SELECT source, company, title, normalized_url, location, date_posted FROM postings WHERE normalized_url = ?",
        (normalized_url,),
    ).fetchone()
    return _to_posting(row) if row else None


def _update_one(sql: str, values: tuple, posting: Posting) -> None:
    """Run an UPDATE that must change exactly this posting's row, and commit it."""
    if _db().execute(sql, values).rowcount != 1:
        raise RuntimeError(f"posting isn't in the DB: {posting.normalized_url}")
    _commit()


def mark_sent(posting: Posting, fetch_method: str, score: int | None = None, experience_level: str | None = None) -> None:
    """Record that a posting is on Discord (jobs or "needs a look"), so it's never posted
    again. Commits straight away: if the program dies later in the run, this is kept."""
    _update_one(
        """
        UPDATE postings SET sent_to_discord_at = ?, fetch_method = ?, score = ?, experience_level = ?
        WHERE normalized_url = ?
        """,
        (_date_text(datetime.now(UTC)), fetch_method, score, experience_level, posting.normalized_url),
        posting,
    )


def mark_closed(posting: Posting) -> None:
    """Record that the job is closed: it's posted nowhere and never tried again. Setting
    attempts to the maximum is what makes to_process() skip it; last_error says it was
    closed, not broken. Commits straight away, like mark_sent()."""
    _update_one(
        "UPDATE postings SET attempts = ?, last_error = 'closed' WHERE normalized_url = ?",
        (MAX_ATTEMPTS, posting.normalized_url),
        posting,
    )


def has_source(source: str) -> bool:
    """Whether the DB holds any posting from this source (False on its first run)."""
    row = _db().execute("SELECT 1 FROM postings WHERE source = ? LIMIT 1", (source,)).fetchone()
    return row is not None


def count_known(urls: list[str]) -> int:
    """How many of these normalized URLs are already in the DB."""
    if not urls:
        return 0
    marks = ",".join("?" * len(urls))
    (count,) = _db().execute(
        f"SELECT COUNT(*) FROM postings WHERE normalized_url IN ({marks})", urls
    ).fetchone()
    return count


# ---------- ETags ----------


def get_etag(url: str) -> str | None:
    row = _db().execute("SELECT etag FROM etags WHERE url = ?", (url,)).fetchone()
    return row[0] if row else None


def set_etag(url: str, etag: str) -> None:
    """Stage the new ETag. It's committed by the next save_new(), with the postings."""
    _db().execute(
        "INSERT INTO etags (url, etag) VALUES (?, ?) ON CONFLICT(url) DO UPDATE SET etag = excluded.etag",
        (url, etag),
    )
