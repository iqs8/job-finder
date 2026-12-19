"""Scraper for Simplify's listings.json: gets the newest postings as Postings.

fetch() is the only function the rest of the program needs. Each run it:

1. Asks GitHub whether the file changed since last time, by sending the ETag (the
   file's fingerprint) saved in the DB's `etags` table (its own small table, one row
   per file; not the `postings` table). If it hasn't changed, it stops: nothing is
   downloaded, and it returns [].
2. Downloads only the end of the file, where Simplify adds new postings, never the
   whole file (it's many MB). The cut-off chunk is cleaned into valid JSON.
3. Makes sure the chunk was big enough (the overlap check): its start should hold
   postings we already have. If it doesn't, more was added since the last run than
   fits in the chunk (say, the laptop was off for days), so it downloads a bigger one
   instead. This is a check for missed postings, not for new ones.
4. Returns every open posting in the chunk whose category we keep (see
   SKIP_CATEGORIES) as a list of Postings, each with its link normalized (the dedupe
   key). It doesn't sort out which ones are new:
   db.save_new() takes this list, saves the ones not already in the `postings` table,
   and returns those.

GitHub gets an honest User-Agent that says this is a script; only job sites get a
browser one (see get_posting_text.py). Full reasoning in PLAN.md Step 1.
"""

import json
import logging
import re
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from jobfinder import db
from jobfinder.models import Posting

log = logging.getLogger(__name__)

URL = "https://raw.githubusercontent.com/SimplifyJobs/New-Grad-Positions/dev/.github/scripts/listings.json"
SOURCE = "simplify"

# How much of the end of the file to download: ~400 postings, about a week of
# additions. Smaller would make the overlap check fail and retry more often; bigger
# downloads more on every run for nothing.
CHUNK_BYTES = 300_000
# The bigger retry, used if the first chunk doesn't parse or doesn't overlap:
# ~1,300 postings, 3-4 weeks of the file. Covers the laptop being off for a long time
# or a bulk import, and is still a small download.
RETRY_CHUNK_BYTES = 1_000_000
# Known postings needed in a chunk's oldest part. A real overlap matches ~90; postings
# Simplify moved to the end match 1 or 2. So 3 tells them apart. See _overlaps().
MIN_OVERLAP = 3
# Judgment call, not measured: GitHub normally answers in under a second, so this
# only trips when it's really stuck.
TIMEOUT_SECONDS = 30
USER_AGENT = "jobfinder/0.1 (personal new-grad job alert script; python-urllib)"

# Simplify's category labels to drop. Seen values: "Software", "AI/ML/Data",
# "Hardware", "Product", "Quant". These three aren't software jobs I'd apply to, and
# dropping them here saves a page fetch and an LLM call each. AI/ML/Data is kept on
# purpose: it includes data-engineering jobs (docs/decisions.md, Step 1).
SKIP_CATEGORIES: set[str] = {"Quant", "Product", "Hardware"}

# Query params that only track where a click came from. Everything else is kept,
# because some sites put the job ID in a param (gh_jid, opportunityId, ShowJob...).
TRACKING_PARAMS = {"ref", "gh_src", "source"}

# Between two postings in the file: "}" then "," then "{", with any whitespace.
_SEPARATOR = re.compile(rb"\}\s*,\s*\{")


# ---------- URL normalizing ----------


def normalize_url(url: str) -> str:
    """Return one canonical form of a job link, so the same job matches across sources.

    Lowercases the scheme and host (paths can be case-sensitive, so not the path),
    drops tracking params (utm_*, ref, gh_src, source), keeps every other param
    exactly as written, and strips the trailing slash.
    """
    parts = urlsplit(url.strip())
    kept = [
        pair
        for pair in parts.query.split("&")
        if pair and not _is_tracking(pair.split("=", 1)[0])
    ]
    path = parts.path.rstrip("/")
    return urlunsplit(
        (parts.scheme.lower(), parts.netloc.lower(), path, "&".join(kept), parts.fragment)
    )


def _is_tracking(key: str) -> bool:
    key = key.lower()
    return key.startswith("utm_") or key in TRACKING_PARAMS


# ---------- Downloading ----------


class NotModified(Exception):
    """GitHub answered 304: the file hasn't changed since the ETag we sent."""


@dataclass
class Download:
    raws: list[dict[str, Any]]  # Simplify's own dicts, oldest first
    etag: str | None  # fingerprint of the whole file, to send back next time
    n_bytes: int  # size of the chunk downloaded


def _request(method: str, headers: dict[str, str] | None = None) -> urllib.request.Request:
    return urllib.request.Request(
        URL, method=method, headers={"User-Agent": USER_AGENT, **(headers or {})}
    )


def _head(etag: str | None) -> tuple[int, str | None]:
    """Ask for the file's size and ETag. Raises NotModified if it still matches etag."""
    headers = {"If-None-Match": etag} if etag else {}
    try:
        with urllib.request.urlopen(_request("HEAD", headers), timeout=TIMEOUT_SECONDS) as resp:
            return int(resp.headers["Content-Length"]), resp.headers.get("ETag")
    except urllib.error.HTTPError as err:
        if err.code == 304:
            raise NotModified from None
        raise


def _download_tail(size: int, n_bytes: int) -> tuple[bytes, str | None]:
    """Download the last n_bytes of the file with a Range request. Returns (bytes, ETag)."""
    start = max(size - n_bytes, 0)
    req = _request("GET", {"Range": f"bytes={start}-{size - 1}"})
    with urllib.request.urlopen(req, timeout=TIMEOUT_SECONDS) as resp:
        # 206 = the server honored the range. Anything else would be the whole
        # file, so close without reading the body.
        if resp.status != 206:
            raise RuntimeError(f"expected 206 Partial Content, got {resp.status}")
        return resp.read(), resp.headers.get("ETag")


# ---------- Parsing ----------


def parse_chunk(chunk: bytes) -> list[dict[str, Any]]:
    """Turn the tail of listings.json into a list of complete postings.

    The first posting in the chunk is cut off, so drop everything before the first
    separator between postings and put "[" in front. This works on raw bytes, so a
    multi-byte character cut in half at the start is discarded, never decoded.
    Raises ValueError if the chunk can't be parsed.
    """
    if chunk.lstrip().startswith(b"["):  # the chunk is the whole file
        return json.loads(chunk)
    match = _SEPARATOR.search(chunk)
    if match is None:
        raise ValueError("no separator between postings found in chunk")
    # match.end() - 1 is the "{" that starts the first complete posting.
    return json.loads(b"[" + chunk[match.end() - 1 :])


def _download(chunk_bytes: int, etag: str | None) -> Download:
    size, head_etag = _head(etag)
    log.info("listings.json is %d bytes; downloading the last %d", size, chunk_bytes)
    chunk, chunk_etag = _download_tail(size, chunk_bytes)
    # Prefer the ETag that came with the chunk: it matches the bytes we actually got.
    return Download(parse_chunk(chunk), chunk_etag or head_etag, len(chunk))


def fetch_raw(chunk_bytes: int = CHUNK_BYTES, etag: str | None = None) -> Download:
    """Download and parse the newest postings, as Simplify's own dicts.

    Raises NotModified if etag still matches the file (0 bytes downloaded).
    If the chunk doesn't parse, retry once with a bigger one, asking for the size
    again in case the file changed in between.
    """
    try:
        return _download(chunk_bytes, etag)
    except ValueError as err:  # json.JSONDecodeError is a ValueError
        bigger = _bigger(chunk_bytes)
        log.warning("chunk of %d bytes didn't parse (%s); retrying with %d", chunk_bytes, err, bigger)
        return _download(bigger, None)


def _bigger(chunk_bytes: int) -> int:
    # At least double the first try, so the retry is always bigger, even when
    # testing with a chunk bigger than RETRY_CHUNK_BYTES.
    return max(RETRY_CHUNK_BYTES, chunk_bytes * 2)


# ---------- Turning dicts into Postings ----------


def is_open(raw: dict[str, Any]) -> bool:
    """Simplify marks closed postings active=false and hidden ones is_visible=false."""
    return bool(raw.get("active")) and bool(raw.get("is_visible", True))


def to_posting(raw: dict[str, Any]) -> Posting | None:
    """Convert one Simplify entry, or return None if it should be skipped."""
    if not is_open(raw) or raw.get("category") in SKIP_CATEGORIES:
        return None
    try:
        company, title, url = raw["company_name"], raw["title"], raw["url"]
    except KeyError as err:
        log.warning("skipping Simplify entry %s: missing %s", raw.get("id"), err)
        return None
    posted = raw.get("date_posted")
    return Posting(
        source=SOURCE,
        company=company,
        title=title,
        normalized_url=normalize_url(url),
        location="; ".join(raw.get("locations") or []) or None,
        date_posted=datetime.fromtimestamp(posted, UTC) if posted else None,
        category=raw.get("category"),
    )


def to_postings(raws: list[dict[str, Any]]) -> list[Posting]:
    return [p for p in map(to_posting, raws) if p is not None]


# ---------- The scraper ----------


def _overlaps(older_part: list[dict[str, Any]]) -> bool:
    """Whether this older part of a chunk reaches back to postings already in the DB.

    Callers pass only the older part, never the newest entries: Simplify sometimes
    moves an old posting to the end of the file, and that one is already in the DB.
    At least MIN_OVERLAP must match, because a posting moved during a gap can drift
    up into the older part; a real overlap matches ~90, moved ones 1 or 2. See
    PLAN.md 1.3. Closed entries are checked too, for more chances to match.
    On Simplify's first run the DB has nothing to overlap with, so that counts as fine.
    """
    if not db.has_source(SOURCE):
        return True
    urls = [normalize_url(r["url"]) for r in older_part if r.get("url")]
    needed = max(1, min(MIN_OVERLAP, len(urls)))  # all of them if fewer are checked
    return db.count_known(urls) >= needed


def fetch(chunk_bytes: int = CHUNK_BYTES, use_etag: bool = True) -> list[Posting]:
    """The scraper: newest open postings from Simplify, as Postings.

    Needs the DB open (db.open_db). Returns [] if the file hasn't changed since the
    last run. Stages the new ETag, which save_new() commits with the postings.
    """
    etag = db.get_etag(URL) if use_etag else None
    try:
        dl = fetch_raw(chunk_bytes, etag)
    except NotModified:
        log.info("listings.json unchanged (304): downloaded 0 bytes")
        return []
    log.info("downloaded %d bytes: %d entries in the chunk", dl.n_bytes, len(dl.raws))

    # Check the oldest quarter: does the chunk reach back to what we already have?
    # Only a quarter (~110 entries in a 300 KB chunk): enough to hold the ~90 known
    # postings of a normal overlap, while staying clear of the newest entries, where
    # a posting Simplify moved to the end would fool the check (PLAN.md 1.3).
    if not _overlaps(dl.raws[: max(1, len(dl.raws) // 4)]):
        bigger = _bigger(chunk_bytes)
        log.warning(
            "fewer than %d of the oldest entries in the chunk are in the DB, so more was "
            "added than the chunk holds; retrying with %d bytes", MIN_OVERLAP, bigger,
        )
        n_small = len(dl.raws)
        dl = fetch_raw(bigger)
        log.info("downloaded %d bytes: %d entries in the chunk", dl.n_bytes, len(dl.raws))
        # Check everything older than the first chunk. (Its oldest quarter would be
        # 3-4 weeks old, older than anything a young DB holds.)
        if not _overlaps(dl.raws[: max(1, len(dl.raws) - n_small)]):
            log.warning("still no overlap with %d bytes; saving everything", bigger)

    if dl.etag:
        db.set_etag(URL, dl.etag)
    return to_postings(dl.raws)
