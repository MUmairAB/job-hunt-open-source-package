"""Check owner-packet loading boundaries with synthetic labelled items."""

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

from jobcopilot.evaluation.owner_extraction import (
    OwnerPacketError,
    describe_items,
    load_owner_references,
)
from jobcopilot.extract.schema import validate_extraction


def item(identifier: str, group: str, split: str, text: str, **changes: Any) -> dict[str, Any]:
    start = text.index("Python")
    values: dict[str, Any] = {
        "item_id": identifier,
        "company_group_id": group,
        "split": split,
        "source_text": text,
        "source_text_sha256": hashlib.sha256(text.encode()).hexdigest(),
        "review_status": "HUMAN_REVIEWED",
        "annotation_provenance": "human_reviewed",
        "reviewer_id": "owner",
        "reviewed_at": "2026-11-14",
        "labels": {
            "must_have_skills": [
                {"value": "Python", "span": {"start": start, "end": start + 6, "quote": "Python"}}
            ],
            "nice_to_have_skills": [],
            "seniority": {"value": "unknown", "span": None},
            "remote_type": {"value": "unknown", "span": None},
            "visa_sponsorship": {"value": "unknown", "span": None},
        },
    }
    return values | changes


def write(tmp_path: Path, items: list[dict[str, Any]], **changes: Any) -> Path:
    path = tmp_path / "packet.json"
    packet = {"packet_id": "synthetic", "split_review_status": "APPROVED", "items": items}
    path.write_text(json.dumps(packet | changes), encoding="utf-8", newline="\n")
    return path


def test_only_reviewed_items_of_the_requested_split_are_loaded(tmp_path: Path) -> None:
    path = write(
        tmp_path,
        [
            item("a", "g1", "development", "Development Python text"),
            item("b", "g1", "development", "Pending Python text", review_status="DRAFT"),
            item("c", "g2", "test", "SEALED TEST Python text"),
        ],
    )
    references, metadata = load_owner_references(path, "development")
    assert [reference.identifier for reference in references] == ["a"]
    assert all("SEALED" not in reference.text for reference in references)
    assert metadata["scored_items"] == 1
    assert metadata["excluded_unreviewed_items"] == 1
    assert references[0].required == ("Python",)


@pytest.mark.parametrize("problem", ["unapproved", "hash", "group", "unsplit"])
def test_unsafe_packets_are_refused(tmp_path: Path, problem: str) -> None:
    items = [
        item("a", "g1", "development", "Development Python text"),
        item("c", "g2", "test", "Test Python text"),
    ]
    changes: dict[str, Any] = {}
    if problem == "unapproved":
        changes["split_review_status"] = "NOT_REVIEWED"
    elif problem == "hash":
        items[0]["source_text"] = "Edited Python text"
    elif problem == "group":
        items[1]["company_group_id"] = "g1"
    else:
        items[1]["split"] = "UNASSIGNED"
    with pytest.raises(OwnerPacketError):
        load_owner_references(write(tmp_path, items, **changes), "development")


def test_development_differences_name_missed_and_extra_values(tmp_path: Path) -> None:
    text = "Python and SQL required. Remote."
    references, _ = load_owner_references(
        write(tmp_path, [item("a", "g1", "development", text)]), "development"
    )
    prediction = validate_extraction(
        text,
        {
            "must_have_skills": [
                {"value": "SQL", "span": {"start": 11, "end": 14, "quote": "SQL"}}
            ],
            "remote_type": {
                "value": "remote",
                "span": {"start": 25, "end": 31, "quote": "Remote"},
            },
        },
    )
    row = describe_items(references, {"a": prediction})[0]
    assert row["must_have_skills"] == {"missed": ["Python"], "extra": ["SQL"]}
    upper = validate_extraction(
        text,
        {
            "must_have_skills": [
                {"value": "PYTHON", "span": {"start": 0, "end": 6, "quote": "Python"}}
            ]
        },
    )
    assert describe_items(references, {"a": upper})[0]["must_have_skills"] == {
        "missed": [],
        "extra": [],
    }
    assert row["remote_type"] == {"owner": "unknown", "model": "remote"}
    assert describe_items(references, {"a": None})[0] == {"item_id": "a", "failed": True}


def test_secondary_scores_separate_alias_and_list_errors(tmp_path: Path) -> None:
    from jobcopilot.evaluation.extraction import ExtractionReference
    from jobcopilot.evaluation.owner_extraction import prediction_values, score_skill_variants

    text = "Experience with Go. NLP is a plus."
    reference = ExtractionReference("a", text, ("Go",), ("NLP",), "unknown", "unknown", "unknown")
    failed = ExtractionReference("b", text, ("Go",), (), "unknown", "unknown", "unknown")
    prediction = validate_extraction(
        text,
        {
            "must_have_skills": [
                {"value": "NLP", "span": {"start": 20, "end": 23, "quote": "NLP"}},
            ],
            "nice_to_have_skills": [
                {
                    "value": "Experience with Go",
                    "span": {"start": 0, "end": 18, "quote": "Experience with Go"},
                },
            ],
        },
    )
    scores = score_skill_variants([reference, failed], {"a": prediction, "b": None})
    assert scores["alias_per_list"]["true_positive"] == 0
    assert scores["strict_any_list"]["true_positive"] == 1
    assert scores["alias_any_list"]["true_positive"] == 2
    assert scores["alias_any_list"]["false_negative"] == 1
    values = prediction_values({"a": prediction, "b": None})
    assert values["b"] is None
    assert values["a"]["must_have_skills"] == ["NLP"]
    assert values["a"]["seniority"] == "unknown"


@pytest.mark.parametrize(
    "problem", ["offsets", "enum", "unsupported", "reviewer", "provenance", "date"]
)
def test_reviewed_labels_and_provenance_are_validated_before_scoring(
    tmp_path: Path, problem: str
) -> None:
    entry = item("a", "g1", "development", "Development Python text")
    labels = entry["labels"]
    if problem == "offsets":
        labels["must_have_skills"][0]["span"] = {"start": 999, "end": 1000, "quote": "x"}
    elif problem == "enum":
        labels["seniority"] = {"value": "not a valid seniority", "span": None}
    elif problem == "unsupported":
        labels["remote_type"] = {"value": "remote", "span": None}
    elif problem == "reviewer":
        entry["reviewer_id"] = None
    elif problem == "provenance":
        entry["annotation_provenance"] = "assistant_drafted"
    else:
        entry["reviewed_at"] = "yesterday"
    with pytest.raises(OwnerPacketError):
        load_owner_references(write(tmp_path, [entry]), "development")


@pytest.mark.parametrize("problem", ["empty", "missing_skills", "null_category", "no_value"])
def test_blank_scored_slots_are_not_treated_as_unknown(tmp_path: Path, problem: str) -> None:
    entry = item("a", "g1", "development", "Development Python text")
    if problem == "empty":
        entry["labels"] = {}
    elif problem == "missing_skills":
        del entry["labels"]["nice_to_have_skills"]
    elif problem == "null_category":
        entry["labels"]["visa_sponsorship"] = None
    else:
        entry["labels"]["seniority"] = {"span": None}
    with pytest.raises(OwnerPacketError, match="every scored slot"):
        load_owner_references(write(tmp_path, [entry]), "development")
