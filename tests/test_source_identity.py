"""Check employer requisition reading from synthetic source payloads."""

import json

import pytest

from jobcopilot.sources.identity import employer_requisition_id


@pytest.mark.parametrize(
    "value,expected",
    [
        ("REQ-1042", "REQ-1042"),
        ("  4471 ", "4471"),
        ("R  2026\n 17", "R 2026 17"),
        (None, None),
        ("", None),
        ("12", None),
        ("TBD-role", None),
        ("x" * 99 + "1", "x" * 99 + "1"),
        ("x" * 100 + "1", None),
        (4471, None),
    ],
)
def test_greenhouse_requisitions_must_be_specific(value: object, expected: str | None) -> None:
    payload = json.dumps({"requisition_id": value, "internal_job_id": 999})
    assert employer_requisition_id("greenhouse", payload) == expected


@pytest.mark.parametrize("source", ["lever", "ashby", "paste", "adzuna"])
def test_sources_without_an_employer_requisition_field_return_none(source: str) -> None:
    payload = json.dumps({"requisition_id": "REQ-1042", "requisitionCode": "REQ-1042"})
    assert employer_requisition_id(source, payload) is None


@pytest.mark.parametrize("payload", ["not json", "[]", '"REQ-1042"', "{}"])
def test_malformed_or_missing_payload_fields_return_none(payload: str) -> None:
    assert employer_requisition_id("greenhouse", payload) is None


def test_provider_job_identifier_is_not_treated_as_a_requisition() -> None:
    payload = json.dumps({"internal_job_id": 4471})
    assert employer_requisition_id("greenhouse", payload) is None
