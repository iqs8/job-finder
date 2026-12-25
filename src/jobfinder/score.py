"""Scores one posting against my resume and preferences with an LLM (Claude).

score(posting, text, settings) sends the LLM my resume, my preferences and the
posting (title, company, location, description), and returns its Answer: a score
from 0 to 100, the experience level, two flags, a place, a short reason, and whether
the text is really the job (page_kind). Plus the tokens it used, for the cost.

Design choices:

- The answer's shape is written once, as the pydantic model Answer. Its JSON schema
  is sent with the request (output_config.format, "structured outputs"), so the API
  holds the model to that shape. When the answer comes back, Answer checks every
  field again (e.g. score 0-100), because an answer cut off at max_tokens, or a
  refusal, isn't valid. One description for both, so they can't drift apart.
- We call client.messages.create(), not the library's messages.parse() helper, so we
  own the "bad answer → ask once more" step (PLAN.md 3.3), and tests can fake a plain
  text answer.
- The system prompt is prompt.md, then the resume, then the preferences, marked for
  caching. They're the same on every call, so after the first call in a run the API
  reads them from its cache at a tenth of the price. The posting goes in the user
  message, after the cached part.
- Thinking: Haiku 5.5 thinks by default (adaptive thinking), and settings.effort
  sets how much. We don't turn it off: lowering effort is the way to spend less.
- Failures are sorted into three kinds, because Step 5 handles each differently
  (same pattern as SiteUnavailable / BrowserUnavailable in get_posting_text.py):
  BadAnswer (this posting's answer was bad: count a failed attempt), ApiUnavailable
  (the API is down for now: try next run), SetupBroken (bad key or model: stop).
- Whether a score is a match is decided here too (is_match), by our code. There are
  two thresholds, one for Canada and one for everywhere else, so the score itself only
  says how good the job is, and the LLM is told not to change it for the country.
- The description and the answer are never stored: the caller passes them on.
"""

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import anthropic
from anthropic.types import Message
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from jobfinder.config import Prices, Settings, Thresholds
from jobfinder.models import Posting

log = logging.getLogger(__name__)

PROMPT_PATH = Path(__file__).with_name("prompt.md")

# Descriptions longer than this are cut, so one odd page can't cost a lot or go over
# the API's size limit. Measured Dec 18, 2026 on 25 saved texts: median about 4,900
# chars, longest about 10,300 (J&J's), which loses only its last few lines
# (accommodation note, privacy links). Every cut is logged, so we can raise it.
MAX_DESCRIPTION_CHARS = 10_000

# The most the model may write, thinking included. The answer itself is a few hundred
# tokens; the rest is room for thinking, so an answer is never cut off by it. Only
# the tokens actually written are billed, so a high limit costs nothing extra.
MAX_TOKENS = 16_000

# How long to wait for one answer before giving up. Haiku answers in seconds; two
# minutes leaves room for a slow moment without one call hanging a whole run. (The
# library's default is 10 minutes.)
TIMEOUT_SECONDS = 120

# Bad answers before giving up on a posting: the first try, then ask once more
# (PLAN.md 3.3). One bad answer can be bad luck; two means something's wrong.
MAX_TRIES = 2


# ---------- The answer ----------

PageKind = Literal["ok", "closed", "too_little", "not_a_job_page"]
ExperienceLevel = Literal["intern", "new_grad", "experienced"]
Place = Literal["toronto", "ottawa", "waterloo", "montreal", "vancouver", "calgary", "canada other", "us", "uk"]

# Places that use the canada threshold. Everything else (us, uk, or no place) uses other.
CANADIAN_PLACES: frozenset[Place] = frozenset(
    {"toronto", "ottawa", "waterloo", "montreal", "vancouver", "calgary", "canada other"}
)


# The LLM's answer for one posting. The field order is the order the model writes
# them: score last, so it works through the posting before giving a number. The
# Field descriptions go into the schema, so the model sees them. (This is a comment,
# not a docstring, because a docstring would go into the schema too.)
class Answer(BaseModel):
    model_config = ConfigDict(extra="forbid")  # an unknown field is a bad answer

    page_kind: PageKind = Field(description="what the text is (see the prompt)")
    experience_level: ExperienceLevel
    clearance_or_citizenship: bool = Field(description="needs a US security clearance or US citizenship")
    no_sponsorship: bool = Field(description="says it won't sponsor a visa")
    place: Place | None = Field(description="where the job is; null if elsewhere or unknown")
    reason: str = Field(description="2-3 sentences at most")
    score: int = Field(ge=0, le=100, description="how well I fit, 0-100")


# The schema we send. transform_schema (from the anthropic library) turns pydantic's
# schema into one the API accepts: it adds "no other fields allowed", and moves rules
# the API doesn't enforce (score's 0-100) into the field's description. Answer still
# checks those rules when the answer comes back.
ANSWER_SCHEMA = anthropic.transform_schema(Answer)


# ---------- What score() returns ----------


@dataclass
class Usage:
    """Tokens used, as the API counts them. input is the uncached part of the prompt;
    cache_write is the part saved to the cache this call; cache_read the part read
    back from it. Each kind has its own price."""

    input: int = 0
    cache_write: int = 0
    cache_read: int = 0
    output: int = 0  # thinking included

    def add(self, other: "Usage") -> None:
        self.input += other.input
        self.cache_write += other.cache_write
        self.cache_read += other.cache_read
        self.output += other.output


@dataclass
class Result:
    answer: Answer
    usage: Usage  # all calls for this posting, the retry included
    tries: int  # 1, or 2 if the first answer was bad


def threshold_for(place: Place | None, thresholds: Thresholds) -> int:
    """The score a job in this place needs to be a match. An unknown place uses the
    threshold for outside Canada."""
    return thresholds.canada if place in CANADIAN_PLACES else thresholds.other


def is_match(answer: Answer, thresholds: Thresholds) -> bool:
    """Whether a posting is a match: a real job description that scores high enough for
    its place. Our code decides this, not the LLM, which never sees the thresholds.
    (A match that needs clearance or citizenship still doesn't ping: should_ping().)"""
    return answer.page_kind == "ok" and answer.score >= threshold_for(answer.place, thresholds)


def should_ping(answer: Answer, thresholds: Thresholds) -> bool:
    """Whether a posting pings me: a match I'm allowed to apply to (PLAN.md 4.2). The
    no-sponsorship flag doesn't stop a ping, because a TN visa often still works."""
    return is_match(answer, thresholds) and not answer.clearance_or_citizenship


def cost(usage: Usage, prices: Prices | None) -> float | None:
    """What the tokens cost in dollars, or None if the prices aren't set."""
    if prices is None:
        return None
    per_token = 1 / 1_000_000  # prices are per million tokens
    return per_token * (
        usage.input * prices.input
        + usage.cache_write * prices.cache_write
        + usage.cache_read * prices.cache_read
        + usage.output * prices.output
    )


# ---------- The three kinds of failure (PLAN.md 3.3) ----------


class ScoringFailed(Exception):
    """Base class, so a caller can catch all three. usage is what the failed calls
    used (they're still billed)."""

    def __init__(self, message: str, usage: Usage | None = None) -> None:
        super().__init__(message)
        self.usage = usage or Usage()


class BadAnswer(ScoringFailed):
    """The answer was bad twice (invalid JSON, a failed check, cut off, a refusal), or
    the API rejected this request as invalid (400). This posting's fault: Step 5
    counts a failed attempt."""


class ApiUnavailable(ScoringFailed):
    """The API is down for now (5xx, 429, a timeout, a connection error). Not the
    posting's fault: leave it for the next run."""


class SetupBroken(ScoringFailed):
    """Our setup is wrong (bad API key, no credit, unknown model). Stop the run."""


# ---------- Building the request ----------


def system_prompt(settings: Settings) -> list[dict]:
    """prompt.md, the resume and the preferences, as one cached block."""
    text = (
        PROMPT_PATH.read_text().strip()
        + "\n\n# My resume\n\n" + settings.resume
        + "\n\n# What I'm looking for\n\n" + settings.preferences
    )
    # ephemeral: the API keeps it for 5 minutes after each use. Postings in one run
    # come seconds apart, so all but the first read it from the cache.
    return [{"type": "text", "text": text, "cache_control": {"type": "ephemeral"}}]


def user_message(posting: Posting, text: str) -> str:
    """The posting: title, company, location, then the description (cut if long)."""
    if len(text) > MAX_DESCRIPTION_CHARS:
        log.warning(
            "description cut from %d to %d chars: %s – %s",
            len(text), MAX_DESCRIPTION_CHARS, posting.company, posting.title,
        )
        text = text[:MAX_DESCRIPTION_CHARS]
    return (
        f"Title: {posting.title}\n"
        f"Company: {posting.company}\n"
        f"Location: {posting.location or 'not given'}\n\n"
        f"Description:\n{text}"
    )


def make_client(settings: Settings) -> anthropic.Anthropic:
    """An API client. Make one per run and pass it to score() for every posting."""
    return anthropic.Anthropic(api_key=settings.api_key, timeout=TIMEOUT_SECONDS)


# ---------- Calling the API ----------


def _call(client: anthropic.Anthropic, settings: Settings, system: list[dict], message: str) -> Message:
    """One API call. Turns the library's errors into our three kinds.

    The library already retries 429s, 5xx and connection errors twice (with waits)
    before raising, so an ApiUnavailable here means it stayed down."""
    try:
        return client.messages.create(
            model=settings.model,
            max_tokens=MAX_TOKENS,
            system=system,
            messages=[{"role": "user", "content": message}],
            output_config={
                "effort": settings.effort,
                "format": {"type": "json_schema", "schema": ANSWER_SCHEMA},
            },
        )
    except (anthropic.AuthenticationError, anthropic.PermissionDeniedError, anthropic.NotFoundError) as e:
        # 401 bad key, 403 key not allowed, 404 unknown model
        raise SetupBroken(f"API {e.status_code}: {e.message}") from e
    except anthropic.RateLimitError as e:  # 429
        raise ApiUnavailable(f"API {e.status_code}: {e.message}") from e
    except anthropic.APIConnectionError as e:  # no answer, or a timeout
        raise ApiUnavailable(f"API not reachable: {e}") from e
    except anthropic.APIStatusError as e:
        if e.status_code >= 500 or e.status_code == 408:  # broken on their side / request timeout
            raise ApiUnavailable(f"API {e.status_code}: {e.message}") from e
        if e.status_code == 402:  # out of credit
            raise SetupBroken(f"API {e.status_code}: {e.message}") from e
        # 400 and any other 4xx: this request is invalid. Sending it again won't help.
        raise BadAnswer(f"API {e.status_code}: {e.message}") from e


def _usage(response: Message) -> Usage:
    u = response.usage
    return Usage(
        input=u.input_tokens,
        cache_write=u.cache_creation_input_tokens or 0,
        cache_read=u.cache_read_input_tokens or 0,
        output=u.output_tokens,
    )


def _read_answer(response: Message) -> Answer:
    """The Answer in one response. Raises ValueError saying why it's bad."""
    if response.stop_reason == "refusal":
        raise ValueError("the model refused")
    if response.stop_reason == "max_tokens":
        raise ValueError(f"the answer was cut off at max_tokens ({MAX_TOKENS})")
    # Read blocks by type: the answer can start with thinking blocks.
    text = "".join(block.text for block in response.content if block.type == "text")
    try:
        return Answer.model_validate_json(text)
    except ValidationError as e:
        # First 200 chars of the text: enough to see what came back, short enough for a log line.
        raise ValueError(f"invalid answer ({e.error_count()} problems): {text[:200]!r}") from e


def score(
    posting: Posting, text: str, settings: Settings, client: anthropic.Anthropic | None = None
) -> Result:
    """Score one posting's description. Asks once more if the first answer is bad.

    Raises BadAnswer, ApiUnavailable or SetupBroken (see above)."""
    client = client or make_client(settings)
    system = system_prompt(settings)
    message = user_message(posting, text)
    usage = Usage()
    problem = ""
    for tries in range(1, MAX_TRIES + 1):
        try:
            response = _call(client, settings, system, message)
        except ScoringFailed as e:
            e.usage = usage
            raise
        usage.add(_usage(response))
        try:
            answer = _read_answer(response)
        except ValueError as e:
            problem = str(e)
            log.warning("bad answer (try %d of %d) for %s – %s: %s",
                        tries, MAX_TRIES, posting.company, posting.title, problem)
            continue
        return Result(answer=answer, usage=usage, tries=tries)
    raise BadAnswer(f"bad answer {MAX_TRIES} times, last: {problem}", usage)
