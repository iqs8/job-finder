"""Tests for the DB and the Simplify scraper's ETag and overlap checks.

Uses an in-memory DB and the saved slice of listings.json. No network.
"""

from collections.abc import Iterator
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from jobfinder import db, simplify
from jobfinder.models import Posting
from jobfinder.simplify import Download, NotModified, parse_chunk

FIXTURE = (Path(__file__).parent / "fixtures" / "simplify_tail.json.part").read_bytes()
RAWS = parse_chunk(FIXTURE)
POSTINGS = simplify.to_postings(RAWS)


@pytest.fixture(autouse=True)
def memory_db() -> Iterator[None]:
    db.open_db(":memory:")
    yield
    db.close()


def _count() -> int:
    return db._db().execute("SELECT COUNT(*) FROM postings").fetchone()[0]


# ---------- save_new ----------


def test_first_save_returns_everything() -> None:
    assert db.save_new(POSTINGS) == POSTINGS
    assert _count() == len(POSTINGS)


def test_second_save_returns_nothing() -> None:
    db.save_new(POSTINGS)
    assert db.save_new(POSTINGS) == []
    assert _count() == len(POSTINGS)


def test_deleting_one_row_gives_exactly_one_new() -> None:
    db.save_new(POSTINGS)
    gone = POSTINGS[-1]
    db._db().execute("DELETE FROM postings WHERE normalized_url = ?", (gone.normalized_url,))
    assert db.save_new(POSTINGS) == [gone]


def test_dates_are_stored_as_utc_minutes() -> None:
    db.save_new(POSTINGS[:1])
    (stored,) = db._db().execute("SELECT date_posted FROM postings").fetchone()
    assert stored == POSTINGS[0].date_posted.strftime("%Y-%m-%d %H:%M")
    assert len(stored) == len("2026-12-01 14:37")


def test_dates_convert_to_utc() -> None:
    eastern = datetime(2026, 12, 1, 21, 30, tzinfo=timezone(timedelta(hours=-5)))
    assert db._date_text(eastern) == "2026-12-02 02:30"
    assert db._date_text(None) is None


def test_date_without_timezone_is_an_error() -> None:
    with pytest.raises(ValueError):
        db._date_text(datetime(2026, 12, 1, 21, 30))


def test_dry_run_on_missing_file_does_not_create_it(tmp_path: Path) -> None:
    path = tmp_path / "jobfinder.db"
    db.close()
    db.open_db(path, dry_run=True)
    db.save_new(POSTINGS)
    db.close()
    assert not path.exists()


def test_new_postings_start_with_zero_attempts() -> None:
    db.save_new(POSTINGS[:1])
    assert db._db().execute("SELECT attempts, last_error FROM postings").fetchone() == (0, None)


def test_dry_run_commits_nothing(tmp_path: Path) -> None:
    path = tmp_path / "jobfinder.db"
    db.close()
    db.open_db(path)  # a real run creates the file and tables
    db.save_new(POSTINGS[:1])
    db.close()

    db.open_db(path, dry_run=True)
    assert len(db.save_new(POSTINGS)) == len(POSTINGS) - 1
    db.set_etag(simplify.URL, '"abc"')
    db.close()

    db.open_db(path)
    assert _count() == 1
    assert db.get_etag(simplify.URL) is None


# ---------- lookups ----------


def test_reading_the_waiting_list_does_not_block_a_save(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A dry run in another terminal must not stop `process` from marking a job sent."""
    monkeypatch.setattr(db, "LOCK_WAIT_SECONDS", 0.2, raising=False)  # fail fast if it does
    path = tmp_path / "jobfinder.db"  # a real file: an in-memory DB has no locks between connections
    p = replace(POSTINGS[0], date_posted=datetime.now(timezone.utc))
    db.open_db(path)
    db.save_new([p])
    db.close()
    db.open_db(path, dry_run=True)
    assert len(db.to_process()) == 1
    dry_run = db._conn  # kept open, like a dry run that's still going
    assert dry_run is not None
    try:
        db.open_db(path)
        db.mark_sent(p, "plain")
        assert db.to_process() == []
    finally:
        db.close()
        dry_run.close()


def test_count_known_and_has_source() -> None:
    assert not db.has_source("simplify")
    db.save_new(POSTINGS[:3])
    assert db.has_source("simplify")
    assert not db.has_source("some-readme-repo")
    urls = [p.normalized_url for p in POSTINGS[:5]]
    assert db.count_known(urls) == 3
    assert db.count_known(["https://example.com/not-a-job"]) == 0
    assert db.count_known([]) == 0


def _posting(url: str, posted: datetime) -> Posting:
    return Posting(source="simplify", company="Co", title="Dev", normalized_url=url, date_posted=posted)


def test_to_process_picks_recent_unsent_under_three_attempts() -> None:
    now = datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc)
    db.save_new([
        _posting("https://a/new", now - timedelta(days=1)),
        _posting("https://a/older", now - timedelta(days=6)),
        _posting("https://a/too-old", now - timedelta(days=8)),
        _posting("https://a/sent", now - timedelta(days=1)),
        _posting("https://a/given-up", now - timedelta(days=1)),
        _posting("https://a/two-tries", now - timedelta(days=1)),
    ])
    conn = db._db()
    conn.execute("UPDATE postings SET sent_to_discord_at = '2026-12-02 10:00' WHERE normalized_url = 'https://a/sent'")
    conn.execute("UPDATE postings SET attempts = 3 WHERE normalized_url = 'https://a/given-up'")
    conn.execute("UPDATE postings SET attempts = 2 WHERE normalized_url = 'https://a/two-tries'")

    got = db.to_process(now)
    # Oldest first; too old, sent and given-up are left out.
    assert [p.normalized_url for p in got] == ["https://a/older", "https://a/new", "https://a/two-tries"]


def test_to_process_gives_back_the_saved_posting() -> None:
    now = datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc)
    p = POSTINGS[-1]
    p = Posting(**{**p.__dict__, "category": None, "date_posted": now - timedelta(hours=3)})
    db.save_new([p])
    assert db.to_process(now) == [p]  # same fields, date back in UTC; category isn't stored


def test_etag_round_trip() -> None:
    assert db.get_etag(simplify.URL) is None
    db.set_etag(simplify.URL, '"one"')
    db.set_etag(simplify.URL, '"two"')
    assert db.get_etag(simplify.URL) == '"two"'


# ---------- simplify.fetch: ETag and overlap checks, with the download faked ----------


def _fake_downloads(monkeypatch: pytest.MonkeyPatch, *results: Download | Exception) -> list[dict[str, Any]]:
    """Make simplify.fetch_raw return these in order. Returns a log of the calls."""
    calls: list[dict[str, Any]] = []
    queue = list(results)

    def fake(chunk_bytes: int = simplify.CHUNK_BYTES, etag: str | None = None) -> Download:
        calls.append({"chunk_bytes": chunk_bytes, "etag": etag})
        result = queue.pop(0)
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr(simplify, "fetch_raw", fake)
    return calls


def test_fetch_sends_saved_etag_and_stops_on_304(monkeypatch: pytest.MonkeyPatch) -> None:
    db.set_etag(simplify.URL, '"old"')
    calls = _fake_downloads(monkeypatch, NotModified())
    assert simplify.fetch() == []
    assert calls[0]["etag"] == '"old"'


def test_fetch_stages_new_etag(monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_downloads(monkeypatch, Download(RAWS, '"new"', 1))
    db.save_new(simplify.fetch())
    assert db.get_etag(simplify.URL) == '"new"'


def test_first_run_does_not_retry(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _fake_downloads(monkeypatch, Download(RAWS, None, 1))
    assert len(simplify.fetch()) == len(POSTINGS)
    assert len(calls) == 1


N = len(RAWS)


def test_overlap_passes_without_retry(monkeypatch: pytest.MonkeyPatch) -> None:
    """Normal run, with real data: the DB has the older postings, the chunk starts
    among them and has some new ones at the end."""
    db.save_new(simplify.to_postings(RAWS[: N * 3 // 4]))
    calls = _fake_downloads(monkeypatch, Download(RAWS[N // 4 :], None, 1))
    simplify.fetch()
    assert len(calls) == 1


def test_old_posting_moved_to_end_does_not_fool_overlap(monkeypatch: pytest.MonkeyPatch) -> None:
    """Simplify moves an old posting to the end while a bulk import pushes the
    postings we last saw out of the chunk. The moved one is in the DB, but only at
    the end, so the check must still see that the chunk doesn't reach back."""
    known = RAWS[: N // 3]
    db.save_new(simplify.to_postings(known))
    moved = next(r for r in known if simplify.is_open(r))
    chunk = RAWS[N // 3 + 10 :] + [moved]  # 10 postings in the gap, never downloaded
    assert db.count_known([simplify.normalize_url(r["url"]) for r in chunk]) == 1  # the trap

    calls = _fake_downloads(monkeypatch, Download(chunk, None, 1), Download(RAWS, None, 1))
    simplify.fetch()
    assert len(calls) == 2  # it retried with a bigger chunk


def test_moved_postings_in_oldest_quarter_do_not_fool_overlap(monkeypatch: pytest.MonkeyPatch) -> None:
    """Two old postings were moved during a gap, and later additions pushed them up
    into the oldest quarter of the chunk. Two matches isn't a real overlap."""
    known = RAWS[: N // 3]
    db.save_new(simplify.to_postings(known))
    moved = [r for r in known if simplify.is_open(r)][:2]
    chunk = moved + RAWS[N // 3 + 10 :]  # the two moved ones sit at the very start
    assert db.count_known([simplify.normalize_url(r["url"]) for r in chunk[: len(chunk) // 4]]) == 2

    calls = _fake_downloads(monkeypatch, Download(chunk, None, 1), Download(RAWS, None, 1))
    simplify.fetch()
    assert len(calls) == 2  # it retried with a bigger chunk


def test_no_overlap_retries_with_bigger_chunk(monkeypatch: pytest.MonkeyPatch) -> None:
    db.save_new(POSTINGS[:10])  # the DB knows only the oldest postings in the slice
    calls = _fake_downloads(monkeypatch, Download(RAWS[-5:], None, 1), Download(RAWS, None, 1))
    result = simplify.fetch(chunk_bytes=5_000)
    assert [c["chunk_bytes"] for c in calls] == [5_000, simplify.RETRY_CHUNK_BYTES]
    assert len(result) == len(POSTINGS)


def test_still_no_overlap_saves_everything(monkeypatch: pytest.MonkeyPatch) -> None:
    db.save_new(POSTINGS[:10])
    calls = _fake_downloads(monkeypatch, Download(RAWS[-5:], None, 1), Download(RAWS[-20:], None, 1))
    result = simplify.fetch(chunk_bytes=5_000)
    assert len(calls) == 2
    assert result == simplify.to_postings(RAWS[-20:])
