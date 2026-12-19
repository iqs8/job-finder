"""The Posting dataclass every scraper returns."""

from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True)
class Posting:
    """One job listing, in the same shape no matter which source found it.

    Scrapers fill in what their source gives them; optional fields stay None.
    """

    source: str  # which scraper found it, e.g. "simplify"
    company: str
    title: str
    normalized_url: str  # the link, already normalized; the dedupe key
    location: str | None = None  # several locations joined with "; "
    date_posted: datetime | None = None  # always UTC; midnight if the source only gives a day
    category: str | None = None  # the source's own label; scrapers filter on it, the DB doesn't store it
