"""Verify posting fields read from a page captured by the browser extension."""

import json
import time

import pytest
from pydantic import ValidationError

from jobcopilot.sources.capture import (
    MAX_PAGE_TEXT,
    CapturedPage,
    CaptureError,
    is_blocked_host,
    markup_text,
    read_captured_page,
)

DESCRIPTION = (
    "<p>Build evaluation pipelines for retrieval systems.</p>"
    "<ul><li>Python and PyTorch</li><li>SQL</li></ul>"
    "<script>alert('ignored')</script><style>p{}</style>"
)


def _ld(**fields: object) -> str:
    return json.dumps({"@context": "https://schema.org", "@type": "JobPosting", **fields})


def test_structured_data_supplies_every_field() -> None:
    preview = read_captured_page(
        CapturedPage(
            url="https://boards.example.org/acme/jobs/42?gh_src=x#apply",
            title="Job Application for ML Engineer at Acme",
            json_ld=[
                _ld(
                    title="Machine Learning Engineer &amp; Researcher",
                    hiringOrganization={"@type": "Organization", "name": "Acme Robotics"},
                    jobLocation={
                        "@type": "Place",
                        "address": {
                            "addressLocality": "Fredericton",
                            "addressRegion": "NB",
                            "addressCountry": {"name": "Canada"},
                        },
                    },
                    description=DESCRIPTION.replace("<", "&lt;").replace(">", "&gt;"),
                )
            ],
            text="Navigation Apply now " * 10,
        )
    )
    assert preview.url == "https://boards.example.org/acme/jobs/42?gh_src=x"
    assert preview.title == "Machine Learning Engineer & Researcher"
    assert preview.company == "Acme Robotics"
    assert preview.location == "Fredericton, NB, Canada"
    assert preview.text == (
        "Build evaluation pipelines for retrieval systems.\nPython and PyTorch\nSQL"
    )
    assert preview.text_source == "structured_data" and preview.structured_data


def test_graph_type_lists_string_organizations_and_remote_locations() -> None:
    graph = {
        "@context": "https://schema.org",
        "@graph": [
            {"@type": "WebPage", "name": "Careers"},
            {
                "@type": ["Thing", "http://schema.org/JobPosting"],
                "name": "Data Scientist",
                "hiringOrganization": "Northwind Analytics",
                "jobLocation": [
                    {"address": {"addressLocality": "Toronto", "addressCountry": "CA"}},
                    {"address": "Halifax, NS"},
                ],
                "jobLocationType": "TELECOMMUTE",
                "description": DESCRIPTION,
            },
        ],
    }
    preview = read_captured_page(
        CapturedPage(url="https://careers.example.org/ds", json_ld=["{not json", json.dumps(graph)])
    )
    assert (preview.title, preview.company) == ("Data Scientist", "Northwind Analytics")
    assert preview.location == "Toronto, CA; Halifax, NS; Remote"


def test_page_without_structured_data_uses_selection_then_page_text() -> None:
    posting = "Senior Analyst. You will model demand with Python and SQL for a retail team."
    selected = read_captured_page(
        CapturedPage(
            url="https://example.org/jobs/1",
            title="  Senior Analyst | Example Retail ",
            site_name="Example Retail",
            selection=posting,
            text="Home About " + posting,
        )
    )
    assert (selected.title, selected.company, selected.location) == (
        "Senior Analyst | Example Retail",
        "Example Retail",
        None,
    )
    assert selected.text == posting and selected.text_source == "selection"
    assert not selected.structured_data
    whole = read_captured_page(
        CapturedPage(url="https://example.org/jobs/1", selection="short", text=posting)
    )
    assert whole.text == posting and whole.text_source == "page"


def test_page_metadata_heading_and_description_section_fill_missing_fields() -> None:
    description = "Platform Engineer. Build Kubernetes services and Python platform libraries."
    preview = read_captured_page(
        CapturedPage(
            url="https://boards.example.org/acme/jobs/7",
            title="Job Application for Platform Engineer at Acme Robotics | Careers",
            meta_title="Platform Engineer",
            heading="Ignored when metadata names the role",
            section_text=description,
            text="Back to jobs " + description + " First Name Last Name Resume/CV Submit",
        )
    )
    assert (preview.title, preview.company) == ("Platform Engineer", "Acme Robotics")
    assert preview.text == description and preview.text_source == "page"
    headed = read_captured_page(
        CapturedPage(
            url="https://example.org/jobs/8",
            title="Careers",
            heading=" Data Analyst ",
            text=description,
        )
    )
    assert (headed.title, headed.company) == ("Data Analyst", None)


@pytest.mark.parametrize(
    ("page_title", "employer"),
    [
        ("Senior Analyst at Example Retail - Jobs", "Example Retail"),
        ("Applications for senior analyst AT Example Retail", "Example Retail"),
        ("Senior Analyst | Example Retail", None),
        ("Analyst at Example Retail", None),
    ],
)
def test_employer_is_read_from_title_only_after_the_role(
    page_title: str, employer: str | None
) -> None:
    preview = read_captured_page(
        CapturedPage(
            url="https://example.org/jobs/9",
            title=page_title,
            meta_title="Senior Analyst",
            text="Senior Analyst. Model demand with Python and SQL for a retail team.",
        )
    )
    assert preview.company == employer


def test_short_structured_description_falls_back_but_keeps_its_fields() -> None:
    preview = read_captured_page(
        CapturedPage(
            url="https://example.org/jobs/2",
            json_ld=[_ld(title="ML Engineer", hiringOrganization="Acme", description="Apply.")],
            text="ML Engineer at Acme. Train ranking models in Python and ship them to users.",
        )
    )
    assert (preview.title, preview.company, preview.text_source) == ("ML Engineer", "Acme", "page")


def test_page_with_too_little_text_is_refused() -> None:
    with pytest.raises(CaptureError, match="No posting text found"):
        read_captured_page(CapturedPage(url="https://example.org/", text="Sign in"))


@pytest.mark.parametrize(
    "host",
    [
        "linkedin.com",
        "www.linkedin.com",
        "ca.linkedin.com",
        "linkedin.cn",
        "lnkd.in",
        "indeed.com",
        "ca.indeed.com",
        "secure.indeed.com",
        "indeed.co.uk",
        "WWW.INDEED.CA.",
        "www-linkedin-com.translate.goog",
        "www-indeed-com.translate.goog",
        "www-linkedin-com.cdn.ampproject.org",
        "\uff4c\uff49\uff4e\uff4b\uff45\uff44\uff49\uff4e.com",
        "linkedin\u3002com",
    ],
)
def test_linkedin_and_indeed_pages_are_never_read(host: str) -> None:
    assert is_blocked_host(host)
    with pytest.raises(CaptureError, match="LinkedIn or Indeed"):
        read_captured_page(CapturedPage(url=f"https://{host}/jobs/view/1", text="x" * 100))


@pytest.mark.parametrize(
    "host", ["boards.greenhouse.io", "jobs.lever.co", "jobs.ashbyhq.com", "notlinkedin.com"]
)
def test_other_hosts_are_allowed(host: str) -> None:
    assert not is_blocked_host(host)


@pytest.mark.parametrize(
    "url",
    [
        "https://web.archive.org/web/2026/https://www.linkedin.com/jobs/view/1",
        "https://web.archive.org/web/2026/https%3A%2F%2Fca.indeed.com%2Fviewjob",
        "https://proxy.example.org/fetch?u=lnkd.in/abc",
    ],
)
def test_copies_of_linkedin_and_indeed_pages_are_never_read(url: str) -> None:
    with pytest.raises(CaptureError, match="LinkedIn or Indeed"):
        read_captured_page(CapturedPage(url=url, text="x" * 100))


def test_markup_text_keeps_text_and_line_breaks() -> None:
    source = (
        "<p>Build <b>pipelines</b> &amp; tools.</p><ul><li>Python</li></ul>"
        "<script>if (a<b) {}</script><style>p{}</style><!-- note -->"
        "<!DOCTYPE x>pay < 50k"
    )
    assert markup_text(source).split() == ["Build", "pipelines", "&", "tools.", "Python"] + [
        "pay",
        "<",
        "50k",
    ]
    assert markup_text("<p>Role</p><![ x").split()[0] == "Role"


@pytest.mark.parametrize(
    "description",
    [
        "<p>Role</p><![ x",
        "<a" * 99_000,
        "<!--" * 49_000,
        "<a" * 99_000 + ">",
        "<script>" * 24_000,
        "</" * 99_000,
    ],
)
def test_hostile_descriptions_are_read_quickly(description: str) -> None:
    started = time.monotonic()
    preview = read_captured_page(
        CapturedPage(
            url="https://example.org/jobs/4",
            json_ld=[_ld(title="Role", description=description)],
            text="Role at Example. Build services in Python for a small platform team.",
        )
    )
    assert time.monotonic() - started < 2
    assert preview.title == "Role"


def test_selection_wins_over_structured_text_and_names_the_role() -> None:
    selected = "Platform Engineer\nBuild Kubernetes services and Python libraries for teams."
    preview = read_captured_page(
        CapturedPage(
            url="https://example.org/jobs/5",
            title="Careers at Example",
            selection=selected,
            json_ld=[_ld(hiringOrganization="Example", description="Hidden text " * 20)],
        )
    )
    assert preview.text == selected and preview.text_source == "selection"
    assert (preview.title, preview.company) == ("Platform Engineer", "Example")


@pytest.mark.parametrize(
    "url",
    [
        "chrome://extensions",
        "file:///srv/postings/posting.html",
        "javascript:alert(1)",
        "ftp://example.org/job",
        "https://user:secret@example.org/job",
        "https://[::1/job",
    ],
)
def test_pages_other_than_http_postings_are_refused(url: str) -> None:
    with pytest.raises(CaptureError, match="http or https"):
        read_captured_page(CapturedPage(url=url, text="x" * 100))


def test_capture_fields_are_bounded() -> None:
    with pytest.raises(ValidationError):
        CapturedPage.model_validate({"url": "https://example.org", "html": "<p>"})
    with pytest.raises(ValidationError):
        CapturedPage(url="https://example.org", json_ld=["{}"] * 11)
    with pytest.raises(ValidationError):
        CapturedPage(url="https://example.org", text="x" * (MAX_PAGE_TEXT + 1))


def test_deeply_nested_structured_data_is_ignored() -> None:
    nested = "[" * 5000 + "]" * 5000
    deep = {"@graph": {"@graph": {"@graph": {"@graph": {"@graph": {"@graph": {}}}}}}}
    for _ in range(5):
        deep = {"@graph": deep}
    preview = read_captured_page(
        CapturedPage(
            url="https://example.org/jobs/3",
            json_ld=[nested, json.dumps(deep)],
            text="Platform engineer building Python services and Kubernetes tooling.",
        )
    )
    assert not preview.structured_data and preview.text_source == "page"
