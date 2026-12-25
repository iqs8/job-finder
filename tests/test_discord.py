"""Tests for discord.py, `process`, `discord-setup` and Discord's settings. No network:
Discord's replies are written here, and fetching and scoring are faked."""

import io
import itertools
import json
import sqlite3
import urllib.error
from dataclasses import replace
from datetime import UTC, datetime
from email.message import Message
from pathlib import Path
from typing import get_args

import pytest

from jobfinder import __main__ as cli
from jobfinder import config, db, dev_commands, discord, get_posting_text, score
from jobfinder.config import ConfigError, DiscordSettings, Settings, Thresholds
from jobfinder.discord import BadPost, DiscordSetupBroken, DiscordUnavailable, Post
from jobfinder.get_posting_text import Fetched
from jobfinder.models import Posting

THRESHOLDS = Thresholds(canada=80, other=83)
SETTINGS = Settings(resume="r", preferences="p", model="m", effort="medium", thresholds=THRESHOLDS, prices=None, api_key="k")
TARGET = DiscordSettings(jobs_forum="1", needs_a_look_forum="2", test_forum="3", user_id="42", token="secret-token")
TAG_IDS = {name: f"id-{name}" for name in discord.ALL_TAGS}
TEXT = Fetched("A job description.", "plain")


def _posting(n: int = 1, **changes: object) -> Posting:
    fields = {"source": "simplify", "company": "Acme", "title": f"SRE {n}", "normalized_url": f"https://acme.com/{n}",
              "location": "Toronto, ON", "date_posted": db.datetime.now(db.UTC)}
    return Posting(**(fields | changes))  # type: ignore[arg-type]


def _answer(**changes: object) -> score.Answer:
    fields = {"page_kind": "ok", "experience_level": "new_grad", "clearance_or_citizenship": False,
              "no_sponsorship": False, "place": "toronto", "reason": "A good fit.", "score": 92}
    return score.Answer(**(fields | changes))  # type: ignore[arg-type]


# ---------- Tags ----------


def test_every_combination_fits_discords_limits() -> None:
    places = [*get_args(score.Place), None]
    for points, place, clearance, sponsor in itertools.product(range(101), places, (True, False), (True, False)):
        tags = discord.tags_for(_answer(score=points, place=place, clearance_or_citizenship=clearance, no_sponsorship=sponsor))
        assert len(tags) <= 5 and len(set(tags)) == len(tags) and set(tags) <= set(discord.ALL_TAGS)
    assert len(discord.ALL_TAGS) == 14 and all(len(name) <= 20 for name in discord.ALL_TAGS)


@pytest.mark.parametrize(
    ("points", "place", "tags"),
    [
        (90, "toronto", ("90+", "canada", "toronto")),
        (89, "canada other", ("80s", "canada")),
        (80, "us", ("80s", "us")),
        (79, "uk", ("70s", "uk")),
        (69, None, ()),
    ],
)
def test_score_and_place_tags(points: int, place: str | None, tags: tuple[str, ...]) -> None:
    assert discord.tags_for(_answer(score=points, place=place)) == tags


# ---------- What gets posted ----------


@pytest.mark.parametrize(
    ("changes", "ping"),
    [
        ({"score": 80}, True),
        ({"score": 79}, False),
        ({"score": 81, "place": "us"}, False),
        ({"score": 83, "place": "us"}, True),
        ({"score": 99, "clearance_or_citizenship": True}, False),
        ({"score": 85, "no_sponsorship": True}, True),
    ],
)
def test_who_gets_a_ping(changes: dict, ping: bool) -> None:
    post = discord.scored_post(_posting(), TEXT, _answer(**changes), THRESHOLDS)
    assert post and post.forum == "jobs" and post.ping is ping


@pytest.mark.parametrize("kind", ["too_little", "not_a_job_page"])
def test_not_a_real_description_goes_to_needs_a_look(kind: str) -> None:
    post = discord.scored_post(_posting(), Fetched("Accept cookies? " * 100, "playwright"), _answer(page_kind=kind, score=95), THRESHOLDS)
    assert post and post.forum == "needs a look" and post.ping and post.tags == ()
    assert "Accept cookies?" in post.content and "playwright" in post.content and "https://acme.com/1" in post.content


def test_closed_is_posted_nowhere() -> None:
    assert discord.scored_post(_posting(), TEXT, _answer(page_kind="closed", score=0), THRESHOLDS) is None


def test_failed_post_says_why() -> None:
    post = discord.failed_post(_posting(), "plain download: HTTP 403")
    assert post.forum == "needs a look" and "HTTP 403" in post.content and "Toronto, ON" in post.content and post.ping


def test_every_post_shows_when_the_job_was_posted() -> None:
    posting = _posting(date_posted=datetime(2026, 12, 19, 2, 4, tzinfo=UTC))
    posts = [discord.scored_post(posting, TEXT, _answer(), THRESHOLDS), discord.failed_post(posting, "HTTP 403"),
             discord.scored_post(posting, TEXT, _answer(page_kind="too_little"), THRESHOLDS)]
    assert all(post and "**Posted:** 2026-12-19" in post.content for post in posts)
    assert "**Posted:** not given" in discord.failed_post(_posting(date_posted=None), "HTTP 403").content


def test_long_values_are_cut_but_the_link_stays() -> None:
    posting = _posting(title="T" * 200, location="Somewhere; " * 300)
    post = discord.scored_post(posting, TEXT, _answer(reason="Because. " * 500), THRESHOLDS)
    assert post and len(post.name) == 100 and len(post.content) <= 2000 and "https://acme.com/1" in post.content


# ---------- Talking to Discord ----------


class FakeDiscord:
    """Stands in for urlopen: gives the next reply, (status, body, headers) or an
    exception, and keeps each request."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, *replies: object) -> None:
        self.replies, self.requests, self.waits = list(replies), [], []
        self.now = 1000.0
        monkeypatch.setattr(discord.urllib.request, "urlopen", self.open)
        monkeypatch.setattr(discord.time, "sleep", self.sleep)
        monkeypatch.setattr(discord.time, "monotonic", lambda: self.now)
        monkeypatch.setattr(discord, "_ready_at", {})

    def sleep(self, seconds: float) -> None:
        self.waits.append(seconds)
        self.now += seconds

    def open(self, request: object, timeout: float) -> object:
        self.requests.append(request)
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        status, body, extra = reply  # type: ignore[misc]
        headers = Message()
        for name, value in extra.items():
            headers[name] = value
        data = io.BytesIO(body if isinstance(body, bytes) else json.dumps(body).encode())
        if status >= 400:
            raise urllib.error.HTTPError("https://discord.com", status, "error", headers, data)
        data.headers = headers  # type: ignore[attr-defined]
        return data

    def body(self, i: int = 0) -> dict:
        return json.loads(self.requests[i].data)


POST = Post(forum="jobs", name="92 · Acme", content="hello @everyone", tags=("90+", "canada"))


def test_send_request(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeDiscord(monkeypatch, (201, {}, {}))
    discord.send(POST, "1", TAG_IDS, TARGET)
    request, body = fake.requests[0], fake.body()
    assert request.full_url.endswith("/channels/1/threads") and request.method == "POST"
    assert request.get_header("Authorization") == "Bot secret-token"
    assert request.get_header("User-agent").startswith("DiscordBot (")
    assert body["applied_tags"] == ["id-90+", "id-canada"]
    assert body["message"]["content"] == "hello @everyone"
    assert body["message"]["allowed_mentions"] == {"parse": []}
    assert len(fake.requests) == 1  # not a match: no second message
    assert body["message"]["flags"] == discord.SUPPRESS_EMBEDS


def test_ping_is_a_second_message_in_the_thread(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeDiscord(monkeypatch, (201, {"id": "77"}, {}), (200, {}, {}))
    discord.send(replace(POST, ping=True), "1", TAG_IDS, TARGET)
    assert "<@42>" not in fake.body(0)["message"]["content"]
    assert fake.requests[1].full_url.endswith("/channels/77/messages")
    assert fake.body(1) == {"content": "<@42> 92 · Acme", "allowed_mentions": {"parse": [], "users": ["42"]}}


@pytest.mark.parametrize("reply", [(403, {"code": 50001}, {}), (502, {}, {}), TimeoutError("timed out")])
def test_failed_ping_is_logged_not_raised(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, reply: object
) -> None:
    """The job is already posted: raising would leave it unsent, and post it twice."""
    FakeDiscord(monkeypatch, (201, {"id": "77"}, {}), reply)
    discord.send(replace(POST, ping=True), "1", TAG_IDS, TARGET)
    assert "ping failed" in caplog.text


def test_no_ping_and_previews(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeDiscord(monkeypatch, (201, {}, {}))
    discord.send(Post(forum="jobs", name="n", content="<@42>"), "1", {}, TARGET, previews=True)
    message = fake.body()["message"]
    assert message["allowed_mentions"] == {"parse": []} and "flags" not in message


def test_slow_down_waits_then_sends(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeDiscord(monkeypatch, (429, {"retry_after": 2.5}, {}), (201, {}, {}))
    discord.send(POST, "1", TAG_IDS, TARGET)
    assert fake.waits == [2.5] and len(fake.requests) == 2


def test_waits_when_no_requests_are_left(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeDiscord(monkeypatch, (201, {}, {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset-After": "4"}), (201, {}, {}))
    discord.send(POST, "1", TAG_IDS, TARGET)
    assert fake.waits == []
    discord.send(POST, "1", TAG_IDS, TARGET)
    assert fake.waits == [4.0]


@pytest.mark.parametrize(
    ("reply", "kind"),
    [
        ((400, {"message": "Invalid Form Body"}, {}), BadPost),
        ((400, {"code": discord.TOO_MANY_THREADS}, {}), DiscordUnavailable),
        ((401, {}, {}), DiscordSetupBroken),
        ((403, {}, {}), DiscordSetupBroken),
        ((404, {}, {}), DiscordSetupBroken),
        ((429, {"retry_after": 900}, {}), DiscordUnavailable),
        ((502, b"<html>bad gateway</html>", {}), DiscordUnavailable),
        (TimeoutError("timed out"), DiscordUnavailable),
    ],
)
def test_kinds_of_failure(monkeypatch: pytest.MonkeyPatch, reply: object, kind: type[Exception]) -> None:
    """Each is raised after one request: a timed-out post isn't sent twice."""
    fake = FakeDiscord(monkeypatch, reply)
    with pytest.raises(kind) as e:
        discord.send(POST, "1", TAG_IDS, TARGET)
    assert len(fake.requests) == 1 and "secret-token" not in str(e.value)


# ---------- discord-setup ----------


def _tags(names: tuple[str, ...]) -> list[dict]:
    return [{"id": f"id-{name}", "name": name} for name in names]


def test_setup_creates_missing_tags_and_keeps_the_others(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(discord, "TAGS_PATH", tmp_path / "tags.json")
    old = _tags(("mine", "canada"))
    full = {"type": 15, "name": "jobs", "available_tags": _tags(("mine", *discord.ALL_TAGS))}
    fake = FakeDiscord(monkeypatch, (200, {"type": 15, "name": "jobs", "available_tags": old}, {}), (200, full, {}), (200, full, {}))
    assert len(discord.set_up_tags("1", "t", dry_run=False)) == 13
    assert fake.body(1)["available_tags"][:2] == old
    assert discord.load_tag_ids("1")["toronto"] == "id-toronto"
    # Again: only looks, changes nothing.
    assert discord.set_up_tags("1", "t", dry_run=False) == [] and len(fake.requests) == 3


def test_setup_dry_run_changes_nothing(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(discord, "TAGS_PATH", tmp_path / "tags.json")
    fake = FakeDiscord(monkeypatch, (200, {"type": 15, "available_tags": []}, {}))
    assert len(discord.set_up_tags("1", "t", dry_run=True)) == 14
    assert len(fake.requests) == 1 and not discord.TAGS_PATH.exists()


@pytest.mark.parametrize(
    "channel",
    [{"type": 0, "available_tags": []}, {"type": 15, "available_tags": _tags(tuple(f"t{i}" for i in range(7)))}],
)
def test_setup_refuses_a_text_channel_or_too_many_tags(monkeypatch: pytest.MonkeyPatch, channel: dict) -> None:
    FakeDiscord(monkeypatch, (200, channel, {}))
    with pytest.raises(DiscordSetupBroken):
        discord.set_up_tags("1", "t", dry_run=False)


def test_missing_tags_file_says_run_setup(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(discord, "TAGS_PATH", tmp_path / "tags.json")
    with pytest.raises(DiscordSetupBroken, match="discord-setup"):
        discord.load_tag_ids("1")


# ---------- The database ----------


def test_sent_and_closed_are_not_handled_again(tmp_path: Path) -> None:
    path = tmp_path / "t.db"
    sent, closed, waiting = _posting(1), _posting(2), _posting(3)
    db.open_db(path)
    db.save_new([sent, closed, waiting])
    db.mark_sent(sent, "plain", 92, "new_grad")
    db.mark_closed(closed)
    db.close()  # throws away anything not committed, so this checks both commit on their own
    db.open_db(path)
    try:
        assert [p.title for p in db.to_process()] == ["SRE 3"]
        row = db._db().execute("SELECT fetch_method, score, experience_level, sent_to_discord_at FROM postings WHERE title = 'SRE 1'").fetchone()
        assert row[:3] == ("plain", 92, "new_grad") and row[3]
        assert db._db().execute("SELECT last_error, sent_to_discord_at FROM postings WHERE title = 'SRE 2'").fetchone() == ("closed", None)
        with pytest.raises(RuntimeError):
            db.mark_sent(_posting(9), "plain")
    finally:
        db.close()


# ---------- process ----------


@pytest.fixture
def pipeline(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> dict:
    """Three waiting postings in a real DB file, with fetching, scoring and sending
    faked. Tests replace entries in "fetch" and "send" (by title) with an exception."""
    path = tmp_path / "t.db"
    db.open_db(path)
    db.save_new([_posting(1), _posting(2), _posting(3)])
    db.close()
    world: dict = {"fetch": {}, "score": {}, "send": {}, "sent": [], "path": path}
    open_db = db.open_db
    monkeypatch.setattr(db, "open_db", lambda dry_run=False: open_db(path, dry_run=dry_run))
    monkeypatch.setattr(config, "load", lambda: SETTINGS)
    monkeypatch.setattr(config, "load_discord", lambda: TARGET)
    monkeypatch.setattr(discord, "load_tag_ids", lambda forum_id: TAG_IDS)

    def pick(stage: str, title: str, default: object) -> object:
        value = world[stage].get(title, default)
        if isinstance(value, Exception):
            raise value
        return value

    monkeypatch.setattr(get_posting_text, "fetch", lambda p: pick("fetch", p.title, TEXT))
    monkeypatch.setattr(score, "score", lambda p, *rest: score.Result(pick("score", p.title, _answer()), score.Usage(), 1))

    def send(post: Post, forum_id: str, *rest: object, **options: object) -> None:
        for title, error in world["send"].items():
            if title in post.name:
                raise error
        world["sent"].append((forum_id, post.name))

    monkeypatch.setattr(discord, "send", send)
    return world


def _waiting(world: dict) -> list[str]:
    db.open_db(dry_run=True)
    try:
        return [p.title for p in db.to_process()]
    finally:
        db.close()


def test_process_posts_each_once(pipeline: dict) -> None:
    pipeline["fetch"] = {"SRE 2": Fetched("", "failed", "plain download: HTTP 403"), "SRE 3": Fetched("gone", "closed")}
    cli.process(dry_run=False, limit=None)
    assert pipeline["sent"] == [("1", "92 · Acme – SRE 1"), ("2", "Acme – SRE 2")]
    assert _waiting(pipeline) == []
    cli.process(dry_run=False, limit=None)
    assert len(pipeline["sent"]) == 2


def test_process_dry_run_sends_and_saves_nothing(pipeline: dict, capsys: pytest.CaptureFixture[str]) -> None:
    cli.process(dry_run=True, limit=2)
    assert pipeline["sent"] == [] and len(_waiting(pipeline)) == 3
    assert "Handled 2 of 2" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("stage", "error"),
    [("fetch", get_posting_text.SiteUnavailable("503")), ("score", score.BadAnswer("bad")), ("send", BadPost("400"))],
)
def test_one_postings_problem_does_not_stop_the_rest(pipeline: dict, stage: str, error: Exception) -> None:
    pipeline[stage] = {"SRE 1": error}
    cli.process(dry_run=False, limit=None)
    assert len(pipeline["sent"]) == 2 and _waiting(pipeline) == ["SRE 1"]


@pytest.mark.parametrize(
    ("stage", "error"),
    [
        ("fetch", get_posting_text.BrowserUnavailable("no browser")),
        ("score", score.ApiUnavailable("529")),
        ("score", score.SetupBroken("401")),
        ("send", DiscordUnavailable("502")),
        ("send", DiscordSetupBroken("401")),
    ],
)
def test_down_or_broken_stops_and_keeps_the_rest_waiting(pipeline: dict, stage: str, error: Exception) -> None:
    pipeline[stage] = {"SRE 2": error}
    cli.process(dry_run=False, limit=None)
    assert len(pipeline["sent"]) == 1 and _waiting(pipeline) == ["SRE 2", "SRE 3"]


@pytest.mark.parametrize("stage", ["fetch", "score"])
def test_an_odd_posting_does_not_block_the_rest(pipeline: dict, caplog: pytest.LogCaptureFixture, stage: str) -> None:
    pipeline[stage] = {"SRE 1": ValueError("odd page")}
    cli.process(dry_run=False, limit=None)
    assert len(pipeline["sent"]) == 2 and _waiting(pipeline) == ["SRE 1"]
    assert "Traceback" in caplog.text and "odd page" in caplog.text


@pytest.mark.parametrize("error", [RuntimeError("isn't in the DB"), sqlite3.OperationalError("database is locked")])
def test_a_failed_save_stops_the_run(
    pipeline: dict, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, error: Exception
) -> None:
    """Going on would post every job without marking any as sent. The log names the job."""
    def broken(*args: object) -> None:
        raise error

    monkeypatch.setattr(db, "mark_sent", broken)
    with pytest.raises(type(error)):
        cli.process(dry_run=False, limit=None)
    assert len(pipeline["sent"]) == 1
    assert "not marked sent" in caplog.text and "Acme – SRE 1 (https://acme.com/1)" in caplog.text


def test_an_unexpected_error_while_posting_stops_the_run(pipeline: dict) -> None:
    pipeline["send"] = {"SRE 1": ValueError("bug")}
    with pytest.raises(ValueError):
        cli.process(dry_run=False, limit=None)
    assert pipeline["sent"] == [] and len(_waiting(pipeline)) == 3


def _add_postings(world: dict, *numbers: int) -> None:
    db.open_db()
    db.save_new([_posting(n) for n in numbers])
    db.close()


@pytest.mark.parametrize("dry_run", [False, True])
def test_unexpected_errors_in_a_row_stop_the_run(
    pipeline: dict, capsys: pytest.CaptureFixture[str], caplog: pytest.LogCaptureFixture, dry_run: bool
) -> None:
    """A site being down in between neither counts nor resets the count."""
    _add_postings(pipeline, 4, 5)
    odd = ValueError("odd")
    pipeline["fetch"] = {"SRE 1": odd, "SRE 2": get_posting_text.SiteUnavailable("503"), "SRE 3": odd, "SRE 4": odd}
    cli.process(dry_run=dry_run, limit=None)
    assert pipeline["sent"] == [] and len(_waiting(pipeline)) == 5
    out = capsys.readouterr().out
    assert "3 unexpected errors in a row" in out and "SRE 5" not in out
    assert caplog.text.count("Traceback") == 3


@pytest.mark.parametrize("done", [TEXT, Fetched("gone", "closed")])
def test_a_finished_posting_resets_the_count(pipeline: dict, done: Fetched) -> None:
    _add_postings(pipeline, 4, 5, 6)
    odd = ValueError("odd")
    pipeline["fetch"] = {"SRE 1": odd, "SRE 2": odd, "SRE 3": done, "SRE 4": odd, "SRE 5": odd}
    cli.process(dry_run=False, limit=None)
    assert pipeline["sent"][-1] == ("1", "92 · Acme – SRE 6")
    assert _waiting(pipeline) == ["SRE 1", "SRE 2", "SRE 4", "SRE 5"]


def test_discord_test_only_uses_the_test_forum(pipeline: dict, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(dev_commands, "SCORE_CHECK_DIR", tmp_path / "none")
    saved = tmp_path / "saved.txt"
    saved.write_text("https://acme.com/1\n\nA job description.")
    dev_commands.discord_test([saved], dry_run=False, previews=False)
    assert pipeline["sent"] == [("3", "92 · Acme – SRE 1")] and len(_waiting(pipeline)) == 3


# ---------- Settings ----------


def _config(tmp_path: Path, **ids: str) -> tuple[Path, Path]:
    lines = {"jobs_forum": "1", "needs_a_look_forum": "2", "test_forum": "3", "user_id": "42"} | ids
    path = tmp_path / "config.yaml"
    path.write_text("discord:\n" + "".join(f"  {k}: {v}\n" for k, v in lines.items()))
    return path, tmp_path / ".env"


def test_load_discord(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DISCORD_BOT_TOKEN", "secret-token")
    settings = config.load_discord(*_config(tmp_path))
    assert settings == TARGET and "secret-token" not in repr(settings)


@pytest.mark.parametrize("ids", [{"user_id": ""}, {"jobs_forum": "general"}, {"test_forum": "1"}])
def test_wrong_discord_ids(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ids: dict[str, str]) -> None:
    monkeypatch.setenv("DISCORD_BOT_TOKEN", "secret-token")
    with pytest.raises(ConfigError, match="discord"):
        config.load_discord(*_config(tmp_path, **ids))


def test_missing_token(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DISCORD_BOT_TOKEN", "")
    with pytest.raises(ConfigError, match="DISCORD_BOT_TOKEN"):
        config.load_discord(*_config(tmp_path))
