"""Check synthetic dedupe boundaries and error-inclusive scoring."""

import pytest
from pydantic import ValidationError

from jobcopilot.evaluation.dedupe import (
    DedupeDataset,
    evaluate_dedupe,
    load_dedupe_dataset,
)


def test_fixture_counts_and_oracle_scoring() -> None:
    dataset = load_dedupe_dataset()
    assert len(dataset.records) == 200
    assert sum(pair.duplicate for pair in dataset.pairs) == 50
    for split, count in (("development", 60), ("test", 40)):
        pairs = [pair for pair in dataset.pairs if pair.split == split]
        assert len(pairs) == count
    score = evaluate_dedupe(dataset, {pair.pair_id: pair.duplicate for pair in dataset.pairs})
    assert (score.true_positive, score.true_negative) == (50, 50)
    assert score.precision == score.recall == score.f1 == 1.0


def test_confusion_counts_include_failed_items() -> None:
    dataset = load_dedupe_dataset()
    predictions: dict[str, object] = {pair.pair_id: pair.duplicate for pair in dataset.pairs}
    predictions["DP-001"] = False
    predictions["DP-006"] = True
    del predictions["DP-002"]
    predictions["DP-007"] = 1
    score = evaluate_dedupe(dataset, predictions)
    assert (score.true_positive, score.false_positive) == (48, 1)
    assert (score.true_negative, score.false_negative) == (48, 1)
    assert (score.missing_predictions, score.invalid_predictions) == (1, 1)
    assert score.precision == score.recall == pytest.approx(48 / 51)
    assert score.total == 100


@pytest.mark.parametrize("invalid", [None, "true", 0, 1, [], {}])
def test_invalid_predictions_cannot_disappear(invalid: object) -> None:
    score = evaluate_dedupe(load_dedupe_dataset(), {"DP-001": invalid})
    assert score.invalid_predictions == 1
    assert score.missing_predictions == 99
    assert score.precision == score.recall == score.f1 == 0.0


def test_unknown_and_out_of_split_predictions_fail() -> None:
    dataset = load_dedupe_dataset()
    with pytest.raises(ValueError, match="prediction IDs"):
        evaluate_dedupe(dataset, {"unknown": True})
    with pytest.raises(ValueError, match="prediction IDs"):
        evaluate_dedupe(dataset, {"DP-001": True}, split="test")
    assert evaluate_dedupe(dataset, {}, split="test").total == 40


@pytest.mark.parametrize(
    "mutation",
    [
        "count",
        "record_id",
        "pair_id",
        "reference",
        "group",
        "split",
        "url_leak",
        "text_leak",
        "requisition_leak",
        "review",
        "self_pair",
        "repeated_pair",
        "url",
    ],
)
def test_invalid_fixture_rejected(mutation: str) -> None:
    document = load_dedupe_dataset().model_dump()
    if mutation == "count":
        document["pairs"].pop()
    elif mutation == "record_id":
        document["records"][1]["record_id"] = document["records"][0]["record_id"]
    elif mutation == "pair_id":
        document["pairs"][1]["pair_id"] = document["pairs"][0]["pair_id"]
    elif mutation == "reference":
        document["pairs"][0]["left_record_id"] = "absent"
    elif mutation == "group":
        document["pairs"][0]["group_id"] = "wrong"
    elif mutation == "split":
        document["pairs"][0]["split"] = "test"
    elif mutation == "url_leak":
        document["records"][120]["url"] = document["records"][0]["url"] + "?tracking=x"
    elif mutation == "text_leak":
        document["records"][120]["description"] = document["records"][0]["description"]
    elif mutation == "requisition_leak":
        for field in ("company", "requisition_id"):
            document["records"][120][field] = document["records"][0][field]
    elif mutation == "review":
        document["review_status"] = "APPROVED"
    elif mutation == "self_pair":
        document["pairs"][0]["left_record_id"] = document["pairs"][0]["right_record_id"]
    elif mutation == "repeated_pair":
        for field in ("left_record_id", "right_record_id"):
            document["pairs"][1][field] = document["pairs"][0][field]
    elif mutation == "url":
        document["records"][0]["url"] = "https://real.com/jobs/1"
    with pytest.raises(ValidationError):
        DedupeDataset.model_validate(document)


def test_scoring_revalidates_mutated_dataset() -> None:
    dataset = load_dedupe_dataset()
    dataset.pairs.clear()
    with pytest.raises(ValidationError, match="100 labelled pairs"):
        evaluate_dedupe(dataset, {})


def test_scoring_revalidates_mutated_nested_reference() -> None:
    dataset = load_dedupe_dataset()
    dataset.pairs[0].left_record_id = "absent"
    with pytest.raises(ValidationError, match="Unknown record reference"):
        evaluate_dedupe(dataset, {})


def test_scoring_revalidates_constructed_nested_models() -> None:
    dataset = load_dedupe_dataset()
    pair_type = type(dataset.pairs[0])
    fields = dataset.pairs[0].model_dump()
    fields["duplicate"] = "true"
    dataset.pairs[0] = pair_type.model_construct(**fields)
    with pytest.raises(ValidationError, match="valid boolean"):
        evaluate_dedupe(dataset, {})


def test_scoring_revalidates_constructed_nested_records() -> None:
    dataset = load_dedupe_dataset()
    record_type = type(dataset.records[0])
    fields = dataset.records[0].model_dump()
    fields["company"] = 123
    dataset.records[0] = record_type.model_construct(**fields)
    with pytest.raises(ValidationError, match="valid string"):
        evaluate_dedupe(dataset, {})
