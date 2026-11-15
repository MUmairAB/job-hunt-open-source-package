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
    path.write_text(json.dumps(packet | changes), encoding="utf-8")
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
