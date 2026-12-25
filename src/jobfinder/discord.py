"""Posts jobs to my Discord forums, as a bot.

Two halves, kept apart so the first can be tested without posting anything:

1. Deciding what to post. scored_post() and failed_post() turn a posting into a Post:
   which forum, the thread's name, its text, its tags, and whether it pings me. No
   internet. A closed job gives None: it's posted nowhere.
2. Sending it. send() gives one Post to Discord. set_up_tags() creates the forum's tags
   (only `jobfinder discord-setup` calls it).

Design choices:

- Plain web requests (urllib), not the discord.py library. That library is for bots that
  stay online and react to people; we only send a few requests per run.
- A bot, not webhooks: a webhook can't create tags or list their IDs (PLAN.md 4.4).
- A post must name its tags by ID, not by name, and each forum has its own IDs. They're
  saved in data/discord_tags.json, so a normal run doesn't have to ask for them.
- A ping is a second, short message inside the thread. A tag in a thread's first message
  doesn't add me to the thread, so Discord showed no red number for it (tried Dec 24,
  2026). A tag in a second message does add me.
- Only my own user ID can ever be pinged (allowed_mentions), so "@everyone" in a job
  description does nothing.
- Failures are sorted into three kinds, like in score.py: BadPost (this post was
  refused), DiscordUnavailable (down for now: stop, the next run tries again),
  DiscordSetupBroken (bad token, wrong forum, missing permission: stop).
- A post that times out isn't sent again right away: Discord may have received it. The
  posting stays unsent, so the next run does post it again. A rare double post is better
  than a lost job (PLAN.md 4.5).
"""

import http.client
import json
import logging
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from jobfinder import score
from jobfinder.config import DiscordSettings, Thresholds
from jobfinder.get_posting_text import Fetched
from jobfinder.models import Posting

log = logging.getLogger(__name__)

API = "https://discord.com/api/v10"  # 10 is the newest version in Discord's docs (Dec 2026)
# Discord asks bots for this format: DiscordBot (url, version). The url is a placeholder:
# the token already tells Discord which bot this is.
USER_AGENT = "DiscordBot (https://example.com, 0.1)"

TAGS_PATH = Path("data/discord_tags.json")  # {forum ID: {tag name: tag ID}}

# Every tag, in the order they show up in the forum (PLAN.md 4.2). Names can be 20
# characters at most, and a forum can have 20 tags.
SCORE_TAGS = ("90+", "80s", "70s")
COUNTRY_TAGS = ("canada", "us", "uk")
CITY_TAGS = ("toronto", "ottawa", "waterloo", "montreal", "vancouver", "calgary")
CLEARANCE_TAG = "clearance/citizen"
SPONSORSHIP_TAG = "no sponsorship"
ALL_TAGS = (*SCORE_TAGS, *COUNTRY_TAGS, *CITY_TAGS, CLEARANCE_TAG, SPONSORSHIP_TAG)
MAX_FORUM_TAGS = 20  # Discord's limit for one forum

# Discord's own limits. Anything longer is refused.
MAX_NAME_CHARS = 100  # a thread's name; our longest company + title was 139
MAX_CONTENT_CHARS = 2000  # a message
# Our limits for the parts that can get long, so they always fit in one message together
# with the link. A reason is 2-3 sentences (about 400 characters); some jobs list dozens
# of locations.
MAX_REASON_CHARS = 700
MAX_LOCATION_CHARS = 200
# How much of the page's text a "needs a look" post shows: enough to tell a cookie
# banner from a job (PLAN.md 4.1).
EXCERPT_CHARS = 300

# Whether real posts show Discord's preview box under the link. Off keeps posts short.
# `discord-test --previews` shows what they look like with it.
SHOW_PREVIEWS = False
SUPPRESS_EMBEDS = 4  # Discord's number for "no preview boxes" in a message's flags

FORUM_CHANNEL = 15  # Discord's number for a channel of type Forum
TOO_MANY_THREADS = 160006  # Discord's error code for "the server has too many active threads"
# Threads move to the forum's "older posts" after this many minutes without activity.
# 10,080 = 7 days, the longest Discord allows, and the same 7 days I apply within.
ARCHIVE_AFTER_MINUTES = 10_080

# Discord normally answers in under a second; 30 s allows for a slow moment.
TIMEOUT_SECONDS = 30
# "Slow down" replies in a row before giving up. We wait as long as Discord asks each
# time, so one is usually enough; 5 means something else is wrong.
MAX_TRIES = 5
# If Discord asks us to wait longer than this, stop and leave it for the next run (15
# minutes later). Normal waits are a few seconds.
MAX_WAIT_SECONDS = 60


# ---------- Deciding what to post ----------

Forum = Literal["jobs", "needs a look"]


@dataclass(frozen=True)
class Post:
    """One forum post, ready to send."""

    forum: Forum
    name: str  # the thread's name
    content: str  # the message, without the ping
    tags: tuple[str, ...] = ()  # names, not IDs
    ping: bool = False


def _cut(text: str, limit: int) -> str:
    """The text, shortened to at most `limit` characters, ending in … if it was cut."""
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _job_name(posting: Posting) -> str:
    return f"{posting.company} – {posting.title}"


def _posted_line(posting: Posting) -> str:
    """When the company posted the job. The day only: some sources don't give a time."""
    return f"**Posted:** {posting.date_posted.strftime('%Y-%m-%d') if posting.date_posted else 'not given'}"


def tags_for(answer: score.Answer) -> tuple[str, ...]:
    """The tags a scored job gets: score, country, city, then the two flags. Five at
    most, which is also Discord's limit for one thread."""
    tags = []
    if answer.score >= 90:
        tags.append("90+")
    elif answer.score >= 80:
        tags.append("80s")
    elif answer.score >= 70:
        tags.append("70s")
    if answer.place in score.CANADIAN_PLACES:
        tags.append("canada")
    if answer.place in COUNTRY_TAGS or answer.place in CITY_TAGS:  # not "canada other" or None
        tags.append(answer.place)
    if answer.clearance_or_citizenship:
        tags.append(CLEARANCE_TAG)
    if answer.no_sponsorship:
        tags.append(SPONSORSHIP_TAG)
    return tuple(tags)


def scored_post(posting: Posting, fetched: Fetched, answer: score.Answer, thresholds: Thresholds) -> Post | None:
    """The post for a posting the LLM has answered. None if the job is closed."""
    if answer.page_kind == "closed":
        return None
    location = _cut(posting.location or "not given", MAX_LOCATION_CHARS)
    reason = _cut(answer.reason, MAX_REASON_CHARS)
    if answer.page_kind == "ok":
        flags = [name for name, on in ((CLEARANCE_TAG, answer.clearance_or_citizenship),
                                       (SPONSORSHIP_TAG, answer.no_sponsorship)) if on]
        lines = [
            f"**{_job_name(posting)}**",
            f"**Score:** {answer.score}",
            f"**Location:** {location}",
            _posted_line(posting),
            f"**Flags:** {', '.join(flags) or 'none'}",
            f"**Source:** {posting.source}",
            posting.normalized_url,
            "",
            reason,
        ]
        return Post(
            forum="jobs",
            name=_cut(f"{answer.score} · {_job_name(posting)}", MAX_NAME_CHARS),
            content=_cut("\n".join(lines), MAX_CONTENT_CHARS),
            tags=tags_for(answer),
            ping=score.should_ping(answer, thresholds),
        )
    kind = {"too_little": "too little text about the job", "not_a_job_page": "not a job page"}[answer.page_kind]
    excerpt = _cut(" ".join(fetched.text.split()), EXCERPT_CHARS)
    lines = [
        f"**{_job_name(posting)}**",
        f"**Problem:** {kind}",
        f"**Fetched with:** {fetched.method}",
        _posted_line(posting),
        posting.normalized_url,
        "",
        reason,
        f"> {excerpt}",
    ]
    return _needs_a_look(posting, lines)


def failed_post(posting: Posting, reason: str) -> Post:
    """The post for a posting whose description we couldn't get."""
    lines = [
        f"**{_job_name(posting)}**",
        "**Problem:** couldn't get the description",
        f"**Why:** {_cut(reason, MAX_REASON_CHARS)}",
        f"**Location:** {_cut(posting.location or 'not given', MAX_LOCATION_CHARS)}",
        _posted_line(posting),
        posting.normalized_url,
    ]
    return _needs_a_look(posting, lines)


def _needs_a_look(posting: Posting, lines: list[str]) -> Post:
    """Always pings: I have to open the link and check these myself (PLAN.md 4.1)."""
    return Post(
        forum="needs a look",
        name=_cut(_job_name(posting), MAX_NAME_CHARS),
        content=_cut("\n".join(lines), MAX_CONTENT_CHARS),
        ping=True,
    )


def describe(post: Post) -> str:
    """A post as plain text, for the commands' --dry-run."""
    body = "\n".join(f"  | {line}" for line in post.content.splitlines())
    return (
        f"  Forum: {post.forum}   Ping: {'yes' if post.ping else 'no'}   Tags: {', '.join(post.tags) or 'none'}\n"
        f"  Thread: {post.name}\n{body}"
    )


# ---------- The three kinds of failure ----------


class DiscordFailed(Exception):
    """Base class, so a caller can catch all three."""


class BadPost(DiscordFailed):
    """Discord refused this request as invalid (400). This post's fault: Step 5 counts
    a failed attempt."""


class DiscordUnavailable(DiscordFailed):
    """Discord is down, unreachable, or wants us to wait too long. Stop, and let the
    next run try again."""


class DiscordSetupBroken(DiscordFailed):
    """Bad token, wrong forum ID, missing permission, or tags not set up. Stop."""


# ---------- Talking to Discord ----------

# When each kind of request may be sent again, by (method, path), on time.monotonic()'s
# clock. Discord limits each kind separately, and says in every reply how many are left.
_ready_at: dict[tuple[str, str], float] = {}


def _wait(seconds: float) -> None:
    """Wait as long as Discord asked, or give up if that's too long."""
    if seconds > MAX_WAIT_SECONDS:
        raise DiscordUnavailable(f"Discord wants us to wait {seconds:.0f} s before the next request")
    if seconds > 0:
        log.info("waiting %.1f s for Discord's rate limit", seconds)
        time.sleep(seconds)


def _json(body: bytes) -> dict:
    """A reply's JSON, or {} if it isn't any (e.g. an HTML error page)."""
    try:
        data = json.loads(body)
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _seconds(value: object, default: float) -> float:
    """A number of seconds from a reply, or the default if it's missing or odd."""
    try:
        return float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default


def _failure(status: int, body: bytes) -> DiscordFailed:
    """The kind of failure an error reply means."""
    # 300 characters of the reply: enough to see which field was wrong.
    message = f"Discord HTTP {status}: {body.decode('utf-8', errors='replace')[:300]}"
    if status in (401, 403, 404):  # bad token, missing permission, wrong forum ID
        return DiscordSetupBroken(message)
    if status >= 500 or _json(body).get("code") == TOO_MANY_THREADS:
        return DiscordUnavailable(message)
    return BadPost(message)


def _request(method: str, path: str, token: str, body: dict | None = None) -> dict:
    """One request to Discord's API, waiting whenever Discord says to slow down."""
    key = (method, path)
    for _ in range(MAX_TRIES):
        _wait(_ready_at.get(key, 0.0) - time.monotonic())
        request = urllib.request.Request(
            API + path,
            data=None if body is None else json.dumps(body).encode(),
            method=method,
            headers={"Authorization": f"Bot {token}", "User-Agent": USER_AGENT, "Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
                reply, headers = _json(response.read()), response.headers
        except urllib.error.HTTPError as e:
            error_body = e.read()
            if e.code != 429:
                raise _failure(e.code, error_body) from e
            # "Slow down": wait as long as it says (5 s if it doesn't say), then try again.
            wait = _json(error_body).get("retry_after", e.headers.get("Retry-After"))
            _ready_at[key] = time.monotonic() + _seconds(wait, 5.0)
            continue
        except (urllib.error.URLError, http.client.HTTPException, OSError) as e:
            raise DiscordUnavailable(f"Discord not reachable: {type(e).__name__}: {e}") from e
        if headers.get("X-RateLimit-Remaining") == "0":  # that was the last one allowed for now
            _ready_at[key] = time.monotonic() + _seconds(headers.get("X-RateLimit-Reset-After"), 0.0)
        return reply
    raise DiscordUnavailable(f"Discord said \"slow down\" {MAX_TRIES} times in a row")


def send(
    post: Post, forum_id: str, tag_ids: dict[str, str], settings: DiscordSettings, previews: bool = SHOW_PREVIEWS
) -> None:
    """Create the post as a new thread in this forum, then ping me inside it if
    post.ping is set. tag_ids comes from load_tag_ids() and isn't used for a post with no tags.

    If only the ping fails, that's logged, not raised: the job is already posted, so the
    caller must mark it sent or it would be posted twice."""
    # parse: [] = nothing written in the text can ping anyone.
    message: dict = {"content": post.content, "allowed_mentions": {"parse": []}}
    if not previews:
        message["flags"] = SUPPRESS_EMBEDS
    thread = _request("POST", f"/channels/{forum_id}/threads", settings.token, {
        "name": post.name,
        "auto_archive_duration": ARCHIVE_AFTER_MINUTES,
        "applied_tags": [tag_ids[name] for name in post.tags],
        "message": message,
    })
    if not post.ping:
        return
    try:
        _request("POST", f"/channels/{thread.get('id')}/messages", settings.token, {
            # The name is there so the notification itself says which job it is.
            "content": f"<@{settings.user_id}> {post.name}",
            "allowed_mentions": {"parse": [], "users": [settings.user_id]},  # only me
        })
    except DiscordFailed as e:
        log.error("posted, but the ping failed: %s: %s", post.name, e)


# ---------- Tags ----------


def _read_tags_file() -> dict[str, dict[str, str]]:
    if not TAGS_PATH.is_file():
        return {}
    try:
        return json.loads(TAGS_PATH.read_text())
    except ValueError as e:
        raise DiscordSetupBroken(f"{TAGS_PATH} is damaged. Delete it and run `jobfinder discord-setup`.") from e


def load_tag_ids(forum_id: str) -> dict[str, str]:
    """This forum's tag IDs by name, from the file discord-setup wrote. Checked at the
    start of a run, so a missing tag doesn't stop it halfway."""
    ids = _read_tags_file().get(forum_id, {})
    missing = [name for name in ALL_TAGS if name not in ids]
    if missing:
        raise DiscordSetupBroken(f"no tag IDs saved for forum {forum_id} ({', '.join(missing)}). Run `jobfinder discord-setup`.")
    return ids


def set_up_tags(forum_id: str, token: str, dry_run: bool) -> list[str]:
    """Create the tags this forum doesn't have yet, save all its tag IDs to TAGS_PATH,
    and return the names of the new ones. With dry_run, only look."""
    path = f"/channels/{forum_id}"
    channel = _request("GET", path, token)
    if channel.get("type") != FORUM_CHANNEL:
        raise DiscordSetupBroken(f"channel {forum_id} ({channel.get('name')}) isn't a forum. Check its ID in config.yaml.")
    existing = channel.get("available_tags", [])
    missing = [name for name in ALL_TAGS if name not in {tag["name"] for tag in existing}]
    if len(existing) + len(missing) > MAX_FORUM_TAGS:
        raise DiscordSetupBroken(
            f"forum {channel.get('name')} has {len(existing)} tags and needs {len(missing)} more, "
            f"but Discord allows {MAX_FORUM_TAGS}. Delete some you don't use."
        )
    if dry_run:
        return missing
    if missing:
        # The docs don't say whether the list we send replaces the old one, so we send the
        # existing tags too, with their IDs. That's safe either way.
        channel = _request("PATCH", path, token, {"available_tags": existing + [{"name": name} for name in missing]})
    ids = {tag["name"]: tag["id"] for tag in channel.get("available_tags", [])}
    TAGS_PATH.parent.mkdir(parents=True, exist_ok=True)
    TAGS_PATH.write_text(json.dumps(_read_tags_file() | {forum_id: ids}, indent=2) + "\n")
    load_tag_ids(forum_id)  # raises if Discord didn't create them all
    return missing
