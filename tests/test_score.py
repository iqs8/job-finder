"""Tests for score.py, config.py and the score-check command. No network: a fake client stands in for the API
and hands back answers we write here, or raises the library's real error classes."""

import logging
from pathlib import Path
from types import SimpleNamespace
from typing import get_args

import anthropic
import httpx2
import pytest

from jobfinder import config, dev_commands, score
from jobfinder.config import ConfigError, Prices, Settings, Thresholds
from jobfinder.models import Posting
from jobfinder.score import ApiUnavailable, BadAnswer, SetupBroken

SETTINGS = Settings(
    resume="# Test Person\nSRE intern.",
    preferences="SRE or backend, new grad, Canada.",
    model="claude-haiku-5-5",
    effort="medium",
    thresholds=Thresholds(canada=77, other=88),
    prices=None,
    api_key="test-key",
)
POSTING = Posting(source="simplify", company="Acme", title="SRE I", normalized_url="https://acme.com/1", location="Toronto, ON")
GOOD = (
    '{"page_kind": "ok", "experience_level": "new_grad", "clearance_or_citizenship": false,'
    ' "no_sponsorship": false, "place": "toronto", "reason": "An SRE role in Toronto.", "score": 88}'
)


def _response(text: str, stop_reason: str = "end_turn") -> SimpleNamespace:
    """What client.messages.create() returns, with only the fields score.py reads.
    A thinking block comes first, as with Haiku 5.5's default thinking."""
    return SimpleNamespace(
        content=[SimpleNamespace(type="thinking", thinking=""), SimpleNamespace(type="text", text=text)],
        stop_reason=stop_reason,
        usage=SimpleNamespace(input_tokens=1000, cache_creation_input_tokens=0, cache_read_input_tokens=2000, output_tokens=300),
    )


class FakeClient:
    """Stands in for anthropic.Anthropic: each call to messages.create() returns (or
    raises) the next item in replies, and the request is kept in calls."""

    def __init__(self, *replies: object) -> None:
        self.replies = list(replies)
        self.calls: list[dict] = []
        self.messages = self

    def create(self, **kwargs: object) -> object:
        self.calls.append(kwargs)
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


def _status_error(cls: type[anthropic.APIStatusError], status: int) -> anthropic.APIStatusError:
    request = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
    return cls("test error", response=httpx2.Response(status, request=request), body=None)


# ---------- A good answer ----------


def test_good_answer() -> None:
    client = FakeClient(_response(GOOD))
    result = score.score(POSTING, "A job description.", SETTINGS, client)
    assert result.answer.score == 88 and result.answer.place == "toronto"
    assert result.tries == 1
    assert result.usage == score.Usage(input=1000, cache_write=0, cache_read=2000, output=300)


def test_request_has_cached_system_and_the_schema() -> None:
    client = FakeClient(_response(GOOD))
    score.score(POSTING, "A job description.", SETTINGS, client)
    call = client.calls[0]
    system = call["system"][0]
    assert system["cache_control"] == {"type": "ephemeral"}
    assert "SRE intern." in system["text"] and "new grad, Canada." in system["text"]
    assert call["output_config"]["format"]["schema"] is score.ANSWER_SCHEMA
    assert call["output_config"]["effort"] == "medium"
    message = call["messages"][0]["content"]
    assert message.startswith("Title: SRE I\nCompany: Acme\nLocation: Toronto, ON")
    assert "threshold" not in message + system["text"]  # the LLM never sees the thresholds


# ---------- Bad answers: ask once more, then BadAnswer ----------


def test_invalid_json_is_retried_once_then_works() -> None:
    client = FakeClient(_response("not json"), _response(GOOD))
    result = score.score(POSTING, "text", SETTINGS, client)
    assert result.tries == 2 and len(client.calls) == 2
    assert result.usage.output == 600  # both calls are counted


def test_invalid_json_twice_is_logged_and_raises_bad_answer(caplog: pytest.LogCaptureFixture) -> None:
    client = FakeClient(_response("not json"), _response("{still not json"))
    with caplog.at_level(logging.WARNING), pytest.raises(BadAnswer) as e:
        score.score(POSTING, "text", SETTINGS, client)
    assert len(client.calls) == 2  # asked once more, not more
    assert sum("bad answer" in r.message for r in caplog.records) == 2
    assert e.value.usage.output == 600


@pytest.mark.parametrize(
    "bad",
    [
        _response(GOOD.replace('"score": 88', '"score": 140')),  # out of range
        _response(GOOD.replace('"toronto"', '"london"')),  # not a place on the list
        _response(GOOD.replace('"score": 88', '"score": 88, "extra": 1')),  # unknown field
        _response(GOOD[:60], stop_reason="max_tokens"),  # cut off
        _response("", stop_reason="refusal"),  # the model refused
    ],
)
def test_failed_checks_count_as_bad_answers(bad: SimpleNamespace) -> None:
    client = FakeClient(bad, bad)
    with pytest.raises(BadAnswer):
        score.score(POSTING, "text", SETTINGS, client)
    assert len(client.calls) == 2


# ---------- The three kinds of failure ----------


@pytest.mark.parametrize(
    ("error", "kind"),
    [
        (_status_error(anthropic.BadRequestError, 400), BadAnswer),
        (_status_error(anthropic.RateLimitError, 429), ApiUnavailable),
        (_status_error(anthropic.InternalServerError, 500), ApiUnavailable),
        (_status_error(anthropic.InternalServerError, 529), ApiUnavailable),  # overloaded
        (anthropic.APITimeoutError(request=httpx2.Request("POST", "https://api.anthropic.com")), ApiUnavailable),
        (anthropic.APIConnectionError(request=httpx2.Request("POST", "https://api.anthropic.com")), ApiUnavailable),
        (_status_error(anthropic.AuthenticationError, 401), SetupBroken),
        (_status_error(anthropic.PermissionDeniedError, 403), SetupBroken),
        (_status_error(anthropic.NotFoundError, 404), SetupBroken),
    ],
)
def test_each_failure_is_its_own_kind(error: Exception, kind: type[Exception]) -> None:
    client = FakeClient(error)
    with pytest.raises(kind):
        score.score(POSTING, "text", SETTINGS, client)
    assert len(client.calls) == 1  # API errors aren't asked again here (the library already retried)


def test_the_three_kinds_are_different() -> None:
    assert not issubclass(BadAnswer, (ApiUnavailable, SetupBroken))
    assert not issubclass(ApiUnavailable, (BadAnswer, SetupBroken))
    assert not issubclass(SetupBroken, (BadAnswer, ApiUnavailable))


# ---------- Cutting long descriptions ----------


def test_long_description_is_cut_and_logged(caplog: pytest.LogCaptureFixture) -> None:
    client = FakeClient(_response(GOOD))
    with caplog.at_level(logging.WARNING):
        score.score(POSTING, "x" * (score.MAX_DESCRIPTION_CHARS + 500), SETTINGS, client)
    message = client.calls[0]["messages"][0]["content"]
    assert message.count("x") == score.MAX_DESCRIPTION_CHARS
    assert any("description cut" in r.message for r in caplog.records)


def test_short_description_is_not_cut(caplog: pytest.LogCaptureFixture) -> None:
    client = FakeClient(_response(GOOD))
    with caplog.at_level(logging.WARNING):
        score.score(POSTING, "x" * 500, SETTINGS, client)
    assert not any("description cut" in r.message for r in caplog.records)


# ---------- Is it a match? ----------


def _answer(**changes: object) -> score.Answer:
    return score.Answer.model_validate_json(GOOD).model_copy(update=changes)


@pytest.mark.parametrize(
    ("place", "points", "match"),
    [
        ("toronto", 80, True), ("canada other", 80, True), ("toronto", 79, False),
        ("us", 83, True), ("us", 82, False), ("uk", 83, True), ("uk", 82, False),
        (None, 83, True), (None, 82, False),  # an unknown place counts as outside Canada
    ],
)
def test_match_threshold_depends_on_place(place: str | None, points: int, match: bool) -> None:
    assert score.is_match(_answer(place=place, score=points), Thresholds(canada=80, other=83)) is match


def test_every_place_but_us_and_uk_is_canadian() -> None:
    """So a place added later can't silently get the wrong threshold."""
    assert set(get_args(score.Place)) - score.CANADIAN_PLACES == {"us", "uk"}


def test_only_a_real_description_can_match() -> None:
    assert not score.is_match(_answer(page_kind="closed", score=100), Thresholds(canada=80, other=83))


# ---------- score-check ----------


def test_score_check_table(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture) -> None:
    """Scores land next to the right guess, clearance never pings, and runs that
    disagree show up as "1 of 2"."""
    names = ("Alpha", "Bravo", "Charlie", "Delta")
    (tmp_path / "expected.yaml").write_text("".join(
        f"- {{file: {n}.txt, company: {n}, title: Dev, location: Toronto, guess: guess-{n}}}\n" for n in names))
    for n in names:
        (tmp_path / f"{n}.txt").write_text(f"https://x.com/{n}\n\nJob text for {n}.")
    replies = {"Alpha": [_answer(score=90)] * 2, "Bravo": [_answer(score=95, clearance_or_citizenship=True)] * 2,
               "Charlie": [_answer(score=76), _answer(score=78)]}

    def fake_score(posting: Posting, text: str, settings: Settings, client: object) -> score.Result:
        assert text == f"Job text for {posting.company}."
        if posting.company == "Delta":
            raise BadAnswer("bad twice")
        return score.Result(replies[posting.company].pop(), score.Usage(input=1), 1)

    monkeypatch.setattr(dev_commands, "SCORE_CHECK_DIR", tmp_path)
    monkeypatch.setattr(config, "load", lambda: SETTINGS)
    monkeypatch.setattr(score, "score", fake_score)
    dev_commands.score_check(runs=2)
    out = capsys.readouterr().out
    rows = {n: next(line for line in out.splitlines() if line.startswith(f"guess-{n}")) for n in names}
    assert "90, 90" in rows["Alpha"] and " yes " in rows["Alpha"]
    assert "95, 95" in rows["Bravo"] and " no " in rows["Bravo"]
    assert "1 of 2" in rows["Charlie"]
    assert "none" in rows["Delta"] and out.count("Not scored: Delta") == 2


def test_score_check_without_the_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture) -> None:
    monkeypatch.setattr(dev_commands, "SCORE_CHECK_DIR", tmp_path / "nope")
    monkeypatch.setattr(config, "load", lambda: SETTINGS)
    dev_commands.score_check(runs=1)
    assert "expected.yaml" in capsys.readouterr().out


# ---------- Cost ----------


def test_cost_with_prices() -> None:
    usage = score.Usage(input=1_000_000, cache_write=1_000_000, cache_read=1_000_000, output=1_000_000)
    assert score.cost(usage, Prices(input=0.10, output=0.50, cache_write=0.125, cache_read=0.01)) == pytest.approx(0.735)


def test_cost_unknown_without_prices() -> None:
    assert score.cost(score.Usage(input=10), None) is None


# ---------- config.load() ----------


def _write_config(tmp_path: Path, text: str, resume: str = "My resume", preferences: str = "My preferences") -> Path:
    (tmp_path / "resume.md").write_text(resume)
    (tmp_path / "preferences.md").write_text(preferences)
    path = tmp_path / "config.yaml"
    path.write_text(text.replace("DIR", str(tmp_path)))
    return path


CONFIG = """
resume: DIR/resume.md
preferences: DIR/preferences.md
model: claude-haiku-5-5
effort: medium
thresholds:
  canada: 80
  other: 83
prices:
  input: 0.10
  output: 0.50
  cache_write: 0.125
  cache_read: 0.01
"""


@pytest.fixture
def api_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")


def test_load_reads_everything(tmp_path: Path, api_key: None) -> None:
    s = config.load(_write_config(tmp_path, CONFIG), tmp_path / "no.env")
    assert s.resume == "My resume" and s.preferences == "My preferences"
    assert s.model == "claude-haiku-5-5" and s.thresholds == Thresholds(canada=80, other=83)
    assert s.prices == Prices(input=0.10, output=0.50, cache_write=0.125, cache_read=0.01)
    assert "test-key" not in repr(s)  # the key never shows up in a printed Settings


def test_load_reads_the_key_from_env_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    env = tmp_path / ".env"
    env.write_text("ANTHROPIC_API_KEY=from-file\n")
    assert config.load(_write_config(tmp_path, CONFIG), env).api_key == "from-file"


def test_blank_price_means_unknown_cost(tmp_path: Path, api_key: None) -> None:
    s = config.load(_write_config(tmp_path, CONFIG.replace("output: 0.50", "output:")), tmp_path / "no.env")
    assert s.prices is None


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda t: None, "not found"),  # no config.yaml
        (lambda t: _write_config(t, CONFIG.replace("model: claude-haiku-5-5", "")), "missing: model"),
        (lambda t: _write_config(t, CONFIG.replace("DIR/resume.md", "DIR/nope.md")), "doesn't exist"),
        (lambda t: _write_config(t, CONFIG, preferences="  "), "is empty"),
        (lambda t: _write_config(t, CONFIG.replace("effort: medium", "effort: huge")), "effort must be"),
        (lambda t: _write_config(t, CONFIG.replace("canada: 80", "canada: 180")), "canada must be"),
        (lambda t: _write_config(t, CONFIG.replace("  other: 83\n", "")), "other must be"),
        # The old single setting, from before Step 3b.
        (lambda t: _write_config(t, CONFIG.replace("thresholds:\n  canada: 80\n  other: 83", "threshold: 70")), "missing: thresholds"),
        (lambda t: _write_config(t, CONFIG.replace("thresholds:\n  canada: 80\n  other: 83", "thresholds: 70")), "canada and other"),
        # YAML reads `true` as a bool, and Python counts True as the int 1.
        (lambda t: _write_config(t, CONFIG.replace("other: 83", "other: true")), "other must be"),
    ],
)
def test_load_says_what_to_fix(tmp_path: Path, api_key: None, change, message: str) -> None:
    path = change(tmp_path) or tmp_path / "config.yaml"
    with pytest.raises(ConfigError, match=message):
        config.load(path, tmp_path / "no.env")


def test_load_without_api_key(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    with pytest.raises(ConfigError, match="ANTHROPIC_API_KEY"):
        config.load(_write_config(tmp_path, CONFIG), tmp_path / "no.env")
