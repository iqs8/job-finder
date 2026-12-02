"""The Posting dataclass every collector returns."""

from dataclasses import dataclass
from datetime import date, datetime


@dataclass(frozen=True)
class Posting:
    """One job listing, in the same shape no matter which source found it.

    Collectors fill in what their source gives them; optional fields stay None.
    """

    source: str  # which collector found it, e.g. "simplify"
    company: str
    title: str
    normalized_url: str  # the link, already normalized; the dedupe key
    location: str | None = None  # several locations joined with "; "
    date_posted: datetime | date | None = None  # UTC datetime, or a date if the source has no time
    category: str | None = None  # the source's own category label, if it has one
