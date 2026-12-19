"""Tests for the Simplify scraper, using a saved slice of the real listings.json."""

from datetime import UTC, datetime
from pathlib import Path

import pytest

from jobfinder import simplify
from jobfinder.simplify import normalize_url, parse_chunk, to_posting

# The last 60 KB of listings.json, saved Dec 1, 2026. Starts mid-posting, like a real chunk.
FIXTURE = (Path(__file__).parent / "fixtures" / "simplify_tail.json.part").read_bytes()


# ---------- normalize_url ----------


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        # Real URLs from the file: nothing to strip, params kept as written.
        (
            "https://jobs.ashbyhq.com/shield/f4f24ca8-3345-4078-bdfb-f4da4dbd30cc/application?embed=true",
            "https://jobs.ashbyhq.com/shield/f4f24ca8-3345-4078-bdfb-f4da4dbd30cc/application?embed=true",
        ),
        (
            "https://jobs.jobvite.com/synqor-careers/job/opKeAfwH?nl=1&nl=1&fr=false",
            "https://jobs.jobvite.com/synqor-careers/job/opKeAfwH?nl=1&nl=1&fr=false",
        ),
        # The job ID lives in a param: keep it.
        (
            "https://x.company/careers/8959513002?gh_jid=8959513002",
            "https://x.company/careers/8959513002?gh_jid=8959513002",
        ),
        (
            "https://recruiting.ultipro.com/AME1073/JobBoard/3ab22f45-0d00-7f95-def8-c8ca6a23d48f/OpportunityDetail?opportunityId=f1e43996-efa6-4910-8b46-cef7d4443d1d",
            "https://recruiting.ultipro.com/AME1073/JobBoard/3ab22f45-0d00-7f95-def8-c8ca6a23d48f/OpportunityDetail?opportunityId=f1e43996-efa6-4910-8b46-cef7d4443d1d",
        ),
        # Trailing slash on the path is stripped, the query stays.
        (
            "https://careers.duke.edu/job/Durham-Developer-Analytics-Engineer-Department-of-Pharmacy-NC-27710/1431149100/?ats=successfactors",
            "https://careers.duke.edu/job/Durham-Developer-Analytics-Engineer-Department-of-Pharmacy-NC-27710/1431149100?ats=successfactors",
        ),
        # Host is lowercased; the path (with its capitals and %20) is not touched.
        (
            "https://Jobs.AshbyHQ.com/Karman%20Industries/79d3076d-9b38-4bbd-b956-2bd4d33254d2/application?embed=true",
            "https://jobs.ashbyhq.com/Karman%20Industries/79d3076d-9b38-4bbd-b956-2bd4d33254d2/application?embed=true",
        ),
        # Simplify's README adds utm_source and ref to links: both dropped, the job ID kept.
        (
            "https://job-boards.eu.greenhouse.io/thirdbridge/jobs/5054904101?gh_jid=5054904101&utm_source=Simplify&ref=Simplify",
            "https://job-boards.eu.greenhouse.io/thirdbridge/jobs/5054904101?gh_jid=5054904101",
        ),
        # Only tracking params: the "?" goes too.
        (
            "https://boards.greenhouse.io/acme/jobs/123/?gh_src=abc&source=LinkedIn&UTM_Medium=x",
            "https://boards.greenhouse.io/acme/jobs/123",
        ),
    ],
)
def test_normalize_url(url: str, expected: str) -> None:
    assert normalize_url(url) == expected


def test_normalize_url_is_stable() -> None:
    url = "https://Example.com/jobs/1/?utm_source=x&id=5"
    assert normalize_url(normalize_url(url)) == normalize_url(url)


# ---------- parse_chunk ----------

LAST_ID = parse_chunk(FIXTURE)[-1]["id"]


@pytest.mark.parametrize("cut", [0, 1, 7, 100, 999, 5_000, 12_345, 30_000, 45_678])
def test_parse_chunk_any_cut(cut: int) -> None:
    """Cutting the chunk anywhere still parses, and always ends at the newest posting."""
    postings = parse_chunk(FIXTURE[cut:])
    assert postings
    assert postings[-1]["id"] == LAST_ID
    assert all("company_name" in p for p in postings)


def test_parse_chunk_drops_half_a_character() -> None:
    """A multi-byte UTF-8 character cut in half at the start is thrown away, not decoded."""
    chunk = "é broken\",\n        \"x\": 1\n    },\n    {\"title\": \"Développeur\"}\n]".encode()[1:]
    assert parse_chunk(chunk) == [{"title": "Développeur"}]


def test_parse_chunk_whole_file() -> None:
    assert parse_chunk(b'[\n    {"id": "a"},\n    {"id": "b"}\n]') == [{"id": "a"}, {"id": "b"}]


def test_parse_chunk_without_separator_fails() -> None:
    with pytest.raises(ValueError):
        parse_chunk(b'"title": "half a posting"')


# ---------- to_posting ----------

RAW = {
    "source": "Simplify",
    "category": "Software",
    "company_name": "ATA Engineering",
    "id": "c5e70d7d-27e5-4a31-8461-7071143a1fad",
    "title": "Engineering Software Programmer",
    "active": True,
    "date_updated": 1796169618,
    "date_posted": 1796169449,
    "url": "https://ataengineering.applytojob.com/apply/EvvzVh9qKF/Engineering-Software-Programmer",
    "locations": ["Lakewood, CO", "Huntsville, AL", "San Diego, CA"],
    "is_visible": True,
}


def test_to_posting() -> None:
    p = to_posting(RAW)
    assert p is not None
    assert p.source == "simplify"
    assert p.company == "ATA Engineering"
    assert p.location == "Lakewood, CO; Huntsville, AL; San Diego, CA"
    assert p.date_posted == datetime.fromtimestamp(1796169449, UTC)
    assert p.category == "Software"


@pytest.mark.parametrize("change", [{"active": False}, {"is_visible": False}])
def test_to_posting_skips_closed_and_hidden(change: dict) -> None:
    assert to_posting(RAW | change) is None


@pytest.mark.parametrize("category", ["Quant", "Product", "Hardware"])
def test_to_posting_skips_categories(category: str) -> None:
    """Entries in a skipped category never become Postings, so they're never saved."""
    assert to_posting(RAW | {"category": category}) is None


@pytest.mark.parametrize("category", ["Software", "AI/ML/Data"])
def test_to_posting_keeps_categories(category: str) -> None:
    """Software and AI/ML/Data are kept and left to the LLM to score."""
    p = to_posting(RAW | {"category": category})
    assert p is not None
    assert p.category == category


def test_fixture_converts() -> None:
    """Every open posting in a kept category in the real slice converts without errors."""
    raws = parse_chunk(FIXTURE)
    postings = simplify.to_postings(raws)
    kept = [
        r for r in raws if simplify.is_open(r) and r.get("category") not in simplify.SKIP_CATEGORIES
    ]
    assert len(postings) == len(kept)
