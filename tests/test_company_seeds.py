"""Check candidate-company metadata without contacting career sites."""

import json
from pathlib import Path
from urllib.parse import urlsplit

import pytest

SEED_PATH = Path(__file__).resolve().parents[1] / "config" / "companies.json"
BLOCKED_HOSTS = {"linkedin.com", "indeed.com"}
EXPECTED_FIELDS = {
    "name",
    "careers_url",
    "selection_status",
    "source_status",
    "source_url",
    "source_checked_on",
    "careers_url_status",
    "canada_eligibility_status",
    "current_openings_status",
    "access_permission_status",
}


def validate_seed_url(url: str) -> None:
    """Reject unsafe schemes, credentials and blocked job-site hosts."""
    parsed_url = urlsplit(url)
    hostname = parsed_url.hostname
    if (
        parsed_url.scheme != "https"
        or not hostname
        or parsed_url.username is not None
        or parsed_url.password is not None
        or parsed_url.port not in (None, 443)
        or parsed_url.fragment
        or parsed_url.query
        or any(hostname == host or hostname.endswith(f".{host}") for host in BLOCKED_HOSTS)
    ):
        raise ValueError("Invalid company seed URL")


def test_company_seed_schema_and_uniqueness() -> None:
    document = json.loads(SEED_PATH.read_text(encoding="utf-8"))
    assert set(document) == {"schema_version", "companies"}
    assert document["schema_version"] == 1
    companies = document["companies"]
    assert isinstance(companies, list)
    assert len(companies) == 100
    assert len({company["name"].casefold() for company in companies}) == len(companies)
    assert len({company["careers_url"].rstrip("/") for company in companies}) == len(companies)
    for company in companies:
        assert set(company) == EXPECTED_FIELDS
        assert isinstance(company["name"], str) and company["name"].strip() == company["name"]
        assert company["name"]
        assert isinstance(company["careers_url"], str)
        validate_seed_url(company["careers_url"])
        assert company["selection_status"] == "candidate"
        assert company["source_status"] in {"directory_association_verified", "unverified"}
        if company["source_status"] == "directory_association_verified":
            assert company["source_url"] == "https://vectorinstitute.ai/about/current-partners/"
            validate_seed_url(company["source_url"])
            assert company["source_checked_on"] == "2026-11-12"
        else:
            assert company["source_url"] is None
            assert company["source_checked_on"] is None
        for field in (
            "careers_url_status",
            "canada_eligibility_status",
            "current_openings_status",
            "access_permission_status",
        ):
            assert company[field] == "unverified"


@pytest.mark.parametrize(
    "url",
    [
        "https://linkedin.com/jobs/",
        "https://www.linkedin.com/jobs/",
        "https://ca.indeed.com/",
        "https://INDEED.COM/",
        "https://example.com@linkedin.com/jobs/",
        "http://careers.example.com/",
        "file:///tmp/jobs",
        "https://user:password@careers.example.com/",
    ],
)
def test_reject_blocked_seed_urls(url: str) -> None:
    with pytest.raises(ValueError):
        validate_seed_url(url)
