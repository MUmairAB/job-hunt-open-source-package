"""Exercise transparent duplicate decisions using handcrafted synthetic facts."""

from dataclasses import FrozenInstanceError, replace
from typing import Any

import pytest

from jobcopilot.ingest.matching import MatchingRecord, decide_duplicate
from jobcopilot.ingest.normalize import company_match_key, normalize_company_name


def record(**changes: Any) -> MatchingRecord:
    values = dict(
        company="Synthetic Company",
        title="ML Engineer",
        location="Montréal",
        url="https://jobs.example/one",
        description="Python and SQL",
    )
    return MatchingRecord(**(values | changes))


def test_exact_url_normalizes_tracking_but_confirms_identity_only_without_conflicts() -> None:
    decision = decide_duplicate(
        record(), record(url="https://JOBS.EXAMPLE:443/one?utm_source=test")
    )
    assert (decision.status, decision.reason) == ("duplicate", "matching_canonical_url")
    assert decision.similarity is None


@pytest.mark.parametrize(
    "changes,reason",
    [
        ({"company": "Other Company"}, "company_identity_conflict"),
        ({"source": "lever", "provider_id": "board:2"}, "provider_identity_conflict"),
        ({"employer_requisition_id": "REQ-2"}, "employer_requisition_conflict"),
    ],
)
def test_known_identity_conflicts_veto_identical_urls_and_embeddings(
    changes: dict[str, Any], reason: str
) -> None:
    left = record(source="lever", provider_id="board:1", employer_requisition_id="REQ-1")
    right = replace(left, **changes)
    decision = decide_duplicate(left, right, left_embedding=[1, 0], right_embedding=[1, 0])
    assert (decision.status, decision.reason) == ("distinct", reason)


def test_employer_requisition_can_confirm_across_source_urls() -> None:
    left = record(source="lever", provider_id="board:1", employer_requisition_id="REQ-1")
    right = record(
        source="greenhouse",
        provider_id="board:99",
        employer_requisition_id="REQ-1",
        url="https://employer.example/careers?req=1",
        title="Machine Learning Engineer",
    )
    decision = decide_duplicate(left, right)
    assert (decision.status, decision.reason) == ("duplicate", "matching_employer_requisition")


def test_text_match_is_review_candidate_with_distinct_requisition_urls() -> None:
    decision = decide_duplicate(record(), record(url="https://jobs.example/two"))
    assert (decision.status, decision.reason) == ("candidate", "matching_title_and_location")


def test_unicode_case_and_whitespace_normalization_proposes_candidate() -> None:
    decision = decide_duplicate(
        record(url=None),
        record(
            company=" synthetic   COMPANY ",
            title="ml   engineer",
            location="MONTRE\u0301AL",
            url=None,
        ),
    )
    assert decision.status == "candidate"


def test_missing_location_does_not_count_as_matching_location() -> None:
    assert (
        decide_duplicate(record(url=None, location=None), record(url=None, location=None)).status
        == "distinct"
    )


@pytest.mark.parametrize(
    "company", ["SYNTHETIC COMPANY, Inc.", "Synthetic-Company Ltd", "Synthetic Company Corp."]
)
def test_legal_form_and_punctuation_do_not_split_one_employer(company: str) -> None:
    decision = decide_duplicate(record(), record(company=company))
    assert (decision.status, decision.reason) == ("duplicate", "matching_canonical_url")


@pytest.mark.parametrize("company", ["Synthetic", "Synthetic Company Labs", "Synthetic Co"])
def test_meaningful_company_words_still_separate_employers(company: str) -> None:
    decision = decide_duplicate(record(), record(company=company))
    assert decision.reason == "company_identity_conflict"


def test_company_match_key_keeps_names_made_only_of_legal_forms() -> None:
    assert company_match_key("Montréal Labs Ltée") == "montreal labs"
    assert company_match_key("Inc.") == "inc."
    assert company_match_key("Limited Inc") == "limited inc"
    assert company_match_key("!!!") == "!!!"
    assert normalize_company_name("Synthetic, Inc.") == "synthetic, inc."


def test_high_similarity_proposes_review_without_automatic_merge() -> None:
    decision = decide_duplicate(
        record(),
        record(url="https://jobs.example/two", title="AI Engineer", location="Toronto"),
        left_embedding=[1, 0],
        right_embedding=[0.99, 0.01],
    )
    assert decision.status == "candidate"
    assert decision.reason == "similar_description_requires_identity_review"
    assert decision.similarity is not None and decision.similarity > 0.95


def test_low_similarity_and_different_title_are_distinct() -> None:
    decision = decide_duplicate(
        record(),
        record(url=None, title="Accountant"),
        left_embedding=[1, 0],
        right_embedding=[-1, 0],
    )
    assert decision.status == "distinct" and decision.similarity == -1


def test_large_finite_vectors_do_not_overflow() -> None:
    decision = decide_duplicate(
        record(), record(url=None), left_embedding=[1e308, 1e308], right_embedding=[1e308, 1e308]
    )
    assert decision.similarity == pytest.approx(1)


@pytest.mark.parametrize(
    "left,right",
    [
        ([], []),
        ([0, 0], [0, 0]),
        ([1], [1, 0]),
        ([1], None),
        ([True], [1]),
        ([float("nan")], [1]),
        ([float("inf")], [1]),
        (["1"], [1]),
        ([1] * (65_536 + 1), [1] * (65_536 + 1)),
    ],
)
def test_malformed_embeddings_are_rejected(left: Any, right: Any) -> None:
    with pytest.raises(ValueError):
        decide_duplicate(record(), record(), left_embedding=left, right_embedding=right)


@pytest.mark.parametrize("threshold", [-0.1, 1.1, True, float("nan"), float("inf"), "0.95"])
def test_invalid_threshold_rejected(threshold: Any) -> None:
    with pytest.raises(ValueError):
        decide_duplicate(record(), record(), similarity_threshold=threshold)


def test_records_and_decisions_are_immutable() -> None:
    posting = record()
    decision = decide_duplicate(posting, posting)
    with pytest.raises(FrozenInstanceError):
        posting.title = "Changed"
    with pytest.raises(FrozenInstanceError):
        decision.status = "distinct"


@pytest.mark.parametrize(
    "changes",
    [
        {"company": ""},
        {"title": ""},
        {"description": ""},
        {"url": "http://jobs.example/one"},
        {"provider_id": "1", "source": None},
        {"employer_requisition_id": ""},
    ],
)
def test_malformed_identity_facts_are_rejected(changes: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        record(**changes)
