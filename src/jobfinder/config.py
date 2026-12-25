"""Loads my settings (config.yaml) and secrets (.env), once per run.

Where things live:

- config.yaml (gitignored; config.example.yaml is the committed template): where my
  resume and preferences are, the model, how hard it thinks (effort), the two
  match thresholds, the model's prices, the Discord forums and my Discord user ID.
- data/resume.md and data/preferences.md: plain markdown I edit directly. config.yaml
  only holds their paths, so editing them never touches the settings file.
- .env (gitignored): the API key and the Discord bot's token. Secrets never go in config.yaml.

Design choices:

- One Settings dataclass, not a dict. Code writes settings.model, so a typo like
  settings.modle is flagged by the editor before anything runs; config["modle"] would
  only fail when that line runs, maybe in the middle of a run.
- load() reads and checks everything up front. Anything missing (the file, a key, the
  resume, the API key) raises ConfigError with a message saying what to fix, so a run
  stops at the start instead of failing partway through.
- Discord's settings are separate (DiscordSettings, load_discord()), so score-test and
  score-check work without Discord set up. Only commands that talk to Discord load them.
- Tests build their own Settings (a made-up resume, no prices) and pass it to scoring,
  without a real config.yaml.
"""

import os
from dataclasses import dataclass, field
from pathlib import Path

import yaml
from dotenv import load_dotenv

CONFIG_PATH = Path("config.yaml")
ENV_PATH = Path(".env")

# The effort levels the API accepts. Effort sets how much the model thinks.
EFFORTS = ("low", "medium", "high", "xhigh", "max")


class ConfigError(Exception):
    """A setting, file or secret is missing or wrong. The message says what to fix."""


@dataclass(frozen=True)
class Prices:
    """The model's prices in dollars per million tokens, as typed into config.yaml.

    Four, not two plus fixed multipliers, because how cache prices relate to the
    input price differs by model."""

    input: float
    output: float
    cache_write: float
    cache_read: float


@dataclass(frozen=True)
class Thresholds:
    """The score (0-100) a job needs to be a match, by where it is. Two, because a job
    outside Canada has to be better to be worth applying to."""

    canada: int  # any Canadian place, remote in Canada included
    other: int  # the US, the UK, or a place that couldn't be worked out


@dataclass(frozen=True)
class Settings:
    resume: str  # the resume's text, not its path
    preferences: str  # the preferences' text, not its path
    model: str  # e.g. claude-haiku-5-5
    effort: str  # one of EFFORTS
    thresholds: Thresholds  # a score at or above the one for its place is a match
    prices: Prices | None  # None if any price is blank: cost is then "unknown"
    api_key: str = field(repr=False)  # repr=False: printing Settings never shows the key


@dataclass(frozen=True)
class DiscordSettings:
    """What we need to post to Discord. The IDs are text, not numbers: Discord's API
    sends and expects them as text."""

    jobs_forum: str
    needs_a_look_forum: str
    test_forum: str  # discord-test posts here, real runs never do
    user_id: str  # me, for pings
    token: str = field(repr=False)  # the bot's password; repr=False as for api_key


def _read_text(config: dict, key: str) -> str:
    """Read the file a config.yaml key points to, e.g. resume: data/resume.md."""
    path = Path(str(config[key]))
    if not path.is_file():
        raise ConfigError(f"{key}: {path} doesn't exist. Create it, or fix the path in config.yaml.")
    text = path.read_text().strip()
    if not text:
        raise ConfigError(f"{key}: {path} is empty.")
    return text


def _prices(raw: object) -> Prices | None:
    """Prices from config.yaml, or None if the section or any of the four is blank."""
    if not isinstance(raw, dict):
        return None
    names = ("input", "output", "cache_write", "cache_read")
    if any(raw.get(name) in (None, "") for name in names):
        return None
    try:
        return Prices(*(float(raw[name]) for name in names))
    except (TypeError, ValueError) as e:
        raise ConfigError(f"prices: each one must be a number (dollars per million tokens): {e}") from e


def _thresholds(raw: object) -> Thresholds:
    """The two thresholds from config.yaml, each checked to be a whole number, 0-100."""
    if not isinstance(raw, dict):
        raise ConfigError("thresholds must have two settings under it, canada and other. See config.example.yaml.")
    for name in ("canada", "other"):
        value = raw.get(name)
        # bool is checked first because Python counts True and False as whole numbers.
        if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 100:
            raise ConfigError(f"thresholds: {name} must be a whole number from 0 to 100, not {value!r}.")
    return Thresholds(canada=raw["canada"], other=raw["other"])


def _read_config(config_path: Path) -> dict:
    """config.yaml as a dict, not checked any further."""
    if not config_path.is_file():
        raise ConfigError(
            f"{config_path} not found. Copy config.example.yaml to {config_path} and fill it in."
        )
    config = yaml.safe_load(config_path.read_text()) or {}
    if not isinstance(config, dict):
        raise ConfigError(f"{config_path} should be a list of `key: value` settings.")
    return config


def _secret(name: str, what: str, env_path: Path) -> str:
    """A secret from .env. `what` says what it is, for the error message."""
    # load_dotenv puts .env's values into the environment, without replacing any
    # already set there. A missing .env is fine if the secret is set some other way.
    load_dotenv(env_path)
    value = os.environ.get(name, "").strip()
    if not value:
        raise ConfigError(f"{name} isn't set. Copy .env.example to {env_path} and put {what} in it.")
    return value


def load(config_path: Path = CONFIG_PATH, env_path: Path = ENV_PATH) -> Settings:
    """Read config.yaml, the resume, the preferences and .env, check them, and return
    a Settings. Raises ConfigError saying what to fix if anything is missing."""
    config = _read_config(config_path)

    missing = [k for k in ("resume", "preferences", "model", "effort", "thresholds") if config.get(k) in (None, "")]
    if missing:
        raise ConfigError(
            f"{config_path} is missing: {', '.join(missing)}. See config.example.yaml for what each one is."
        )

    effort = str(config["effort"])
    if effort not in EFFORTS:
        raise ConfigError(f"effort must be one of {', '.join(EFFORTS)}, not {effort!r}.")

    api_key = _secret("ANTHROPIC_API_KEY", "your API key", env_path)

    return Settings(
        resume=_read_text(config, "resume"),
        preferences=_read_text(config, "preferences"),
        model=str(config["model"]),
        effort=effort,
        thresholds=_thresholds(config["thresholds"]),
        prices=_prices(config.get("prices")),
        api_key=api_key,
    )


def load_discord(config_path: Path = CONFIG_PATH, env_path: Path = ENV_PATH) -> DiscordSettings:
    """Read the discord section of config.yaml and the bot's token from .env, check
    them, and return a DiscordSettings. Raises ConfigError saying what to fix."""
    raw = _read_config(config_path).get("discord")
    names = ("jobs_forum", "needs_a_look_forum", "test_forum", "user_id")
    if not isinstance(raw, dict):
        raise ConfigError(f"discord must have {', '.join(names)} under it. See config.example.yaml.")
    ids = {name: str(raw.get(name) or "").strip() for name in names}
    for name, value in ids.items():
        # isascii too, because isdigit alone also accepts digits from other alphabets.
        if not (value.isascii() and value.isdigit()):
            raise ConfigError(f"discord: {name} must be a Discord ID (a long number), not {value!r}. See config.example.yaml.")
    # The same forum twice would put test posts in the real one.
    if len({ids[name] for name in names[:3]}) < 3:
        raise ConfigError("discord: jobs_forum, needs_a_look_forum and test_forum must be three different forums.")
    return DiscordSettings(**ids, token=_secret("DISCORD_BOT_TOKEN", "your bot's token", env_path))
