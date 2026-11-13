"""Exercise offline board parsers using entirely synthetic provider responses."""

from copy import deepcopy
from datetime import UTC, datetime

import pytest

from jobcopilot.sources.boards import (
    SourcePayloadError,
    parse_ashby,
    parse_greenhouse,
    parse_lever,
)

FETCHED_AT = datetime(2026, 1, 1, tzinfo=UTC)


def greenhouse_job() -> dict[str, object]:
    return {
        "id": 123,
        "internal_job_id": 999,
        "title": "Synthetic engineer",
        "absolute_url": "https://boards.greenhouse.io/example/jobs/123",
        "content": "&lt;p&gt;Montréal &amp;amp; Python 🤖&lt;/p&gt;&lt;p&gt;SQL&lt;/p&gt;",
    }


def lever_job() -> dict[str, object]:
    return {
        "id": "job-1",
        "text": "Synthetic engineer",
        "hostedUrl": "https://jobs.lever.co/example/job-1",
        "description": "<p>Montréal &amp; Python 🤖</p>",
        "lists": [{"text": "Requirements", "content": "<ul><li>SQL</li><li>Python</li></ul>"}],
        "additional": "<p>Apply carefully</p>",
    }


def ashby_job() -> dict[str, object]:
    return {
        "title": "Synthetic engineer",
        "isListed": True,
        "jobUrl": "https://jobs.ashbyhq.com/example/job-1",
        "descriptionHtml": "<p>Montréal &amp; Python 🤖</p><p>SQL</p>",
    }


@pytest.mark.parametrize("source", ["greenhouse", "lever", "ashby"])
def test_original_job_and_stable_identity_are_preserved(source: str) -> None:
    job = {"greenhouse": greenhouse_job, "lever": lever_job, "ashby": ashby_job}[source]()
    parser = {"greenhouse": parse_greenhouse, "lever": parse_lever, "ashby": parse_ashby}[source]
    payload = [job] if source == "lever" else {"jobs": [job]}
    posting = parser(payload, "example", "Synthetic Company", FETCHED_AT)[0]
    assert posting.payload == job
    assert posting.company == "Synthetic Company"
    assert posting.location is None
    assert posting.fetched_at == FETCHED_AT
    assert posting.source == source
    assert (
        posting.source_id
        == parser(payload, "example", "Synthetic Company", FETCHED_AT)[0].source_id
    )
    assert posting.description_text.startswith("Montréal & Python 🤖\n")
    job["title"] = "Changed original payload"
    assert posting.title == "Synthetic engineer"
    assert posting.payload != job


def test_greenhouse_uses_posting_id_and_scopes_it_by_board() -> None:
    payload = {"jobs": [greenhouse_job()]}
    first = parse_greenhouse(payload, "example", "Synthetic Company", FETCHED_AT)[0]
    second = parse_greenhouse(payload, "other", "Synthetic Company", FETCHED_AT)[0]
    assert first.source_id == '["example", "123"]'
    assert first.source_id != second.source_id
    assert first.description_text == "Montréal & Python 🤖\nSQL"


def test_lever_includes_all_description_sections_without_executable_text() -> None:
    job = lever_job()
    job["description"] = (
        "<style>secret CSS</style><p>Bonjour <b>世界</b></p><script>secret JS</script>"
    )
    posting = parse_lever([job], "example", "Synthetic Company", FETCHED_AT)[0]
    assert posting.description_text == "Bonjour 世界\nRequirements\nSQL\nPython\nApply carefully"


def test_ashby_skips_unlisted_without_requiring_discovery_fields() -> None:
    result = parse_ashby(
        {"jobs": [{"isListed": False}, ashby_job()]}, "example", "Company", FETCHED_AT
    )
    assert len(result) == 1
    assert result[0].description_text == "Montréal & Python 🤖\nSQL"


@pytest.mark.parametrize("flag", [None, "true", 1])
def test_ashby_requires_explicit_boolean_listing_status(flag: object) -> None:
    job = ashby_job()
    job["isListed"] = flag
    with pytest.raises(SourcePayloadError):
        parse_ashby({"jobs": [job]}, "example", "Company", FETCHED_AT)


@pytest.mark.parametrize("source", ["greenhouse", "lever", "ashby"])
def test_duplicate_identity_rejects_whole_response(source: str) -> None:
    job = {"greenhouse": greenhouse_job, "lever": lever_job, "ashby": ashby_job}[source]()
    parser = {"greenhouse": parse_greenhouse, "lever": parse_lever, "ashby": parse_ashby}[source]
    jobs = [job, deepcopy(job)]
    payload = jobs if source == "lever" else {"jobs": jobs}
    with pytest.raises(SourcePayloadError, match="Duplicate"):
        parser(payload, "example", "Company", FETCHED_AT)


@pytest.mark.parametrize("payload", [None, [], {}, {"jobs": None}, {"jobs": [None]}])
def test_invalid_wrapped_response_fails_cleanly(payload: object) -> None:
    with pytest.raises(SourcePayloadError):
        parse_greenhouse(payload, "example", "Company", FETCHED_AT)


@pytest.mark.parametrize("payload", [None, {}, "secret", [None]])
def test_invalid_lever_response_fails_cleanly(payload: object) -> None:
    with pytest.raises(SourcePayloadError):
        parse_lever(payload, "example", "Company", FETCHED_AT)


@pytest.mark.parametrize(
    "field,value",
    [
        ("id", True),
        ("id", "123"),
        ("title", None),
        ("content", "<script>secret</script>"),
        ("absolute_url", "http://example.org/secret"),
    ],
)
def test_invalid_greenhouse_job_does_not_expose_payload(field: str, value: object) -> None:
    job = greenhouse_job()
    job[field] = value
    with pytest.raises(SourcePayloadError) as error:
        parse_greenhouse({"jobs": [job]}, "example", "Company", FETCHED_AT)
    assert "secret" not in str(error.value)


def test_ashby_rejects_unexpected_host() -> None:
    job = ashby_job() | {"jobUrl": "https://example.org/example/job-1"}
    with pytest.raises(SourcePayloadError):
        parse_ashby({"jobs": [job]}, "example", "Company", FETCHED_AT)


def test_ashby_accepts_documented_single_segment_url_and_ignores_undocumented_id() -> None:
    job = ashby_job() | {"jobUrl": "https://jobs.ashbyhq.com/example_job", "id": "unrelated"}
    posting = parse_ashby({"jobs": [job]}, "example", "Company", FETCHED_AT)[0]
    assert posting.source_id == '["example", "https://jobs.ashbyhq.com/example_job"]'
    assert posting.payload == job
    other = parse_ashby({"jobs": [job]}, "other", "Company", FETCHED_AT)[0]
    assert posting.source_id != other.source_id


@pytest.mark.parametrize("description", [None, ""])
def test_lever_retains_salary_evidence_with_missing_or_empty_opening(description: object) -> None:
    job = lever_job() | {"description": description, "salaryDescription": "<p>$90,000 CAD</p>"}
    posting = parse_lever([job], "example", "Company", FETCHED_AT)[0]
    assert posting.description_text == "Requirements\nSQL\nPython\nApply carefully\n$90,000 CAD"


def test_html_table_cells_preserve_word_boundaries() -> None:
    job = lever_job() | {
        "description": "<table><tr><th>Skills</th><th>Years</th></tr>"
        "<tr><td>Python</td><td>SQL</td></tr></table>"
    }
    posting = parse_lever([job], "example", "Company", FETCHED_AT)[0]
    assert posting.description_text.startswith("Skills\nYears\nPython\nSQL\n")


def test_lever_empty_final_description_is_rejected() -> None:
    job = lever_job() | {"description": "", "lists": [], "additional": ""}
    with pytest.raises(SourcePayloadError):
        parse_lever([job], "example", "Company", FETCHED_AT)


def test_payload_nonfinite_values_and_naive_timestamps_fail_cleanly() -> None:
    job = greenhouse_job() | {"extra": float("nan")}
    with pytest.raises(SourcePayloadError):
        parse_greenhouse({"jobs": [job]}, "example", "Company", FETCHED_AT)
    with pytest.raises(SourcePayloadError):
        parse_greenhouse({"jobs": [greenhouse_job()]}, "example", "Company", datetime(2026, 1, 1))
