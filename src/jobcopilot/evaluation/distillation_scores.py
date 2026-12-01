"""Compare extraction systems per item on owner-labelled postings.

Counts use the same normalization as ``score_extractions``: Unicode, whitespace
and case only, with failed items counted as all missed and incorrect.
"""

import random
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from jobcopilot.evaluation.extraction import ExtractionReference
from jobcopilot.ingest.normalize import normalize_text

CATEGORICAL_FIELDS = ("seniority", "remote_type", "visa_sponsorship")


@dataclass(frozen=True)
class ItemScore:
    """Hold one item's skill counts and categorical matches."""

    identifier: str
    failed: bool
    true_positive: int
    false_positive: int
    false_negative: int
    categorical: Mapping[str, bool]


def _keys(values: Sequence[str]) -> set[str]:
    return {normalize_text(value).casefold() for value in values}


def score_item(reference: ExtractionReference, values: Mapping[str, Any] | None) -> ItemScore:
    """Score predicted values for one item; ``None`` means a failed extraction."""
    true_positive = false_positive = false_negative = 0
    for field, truth in (
        ("must_have_skills", reference.required),
        ("nice_to_have_skills", reference.preferred),
    ):
        expected = _keys(truth)
        actual = _keys(values[field]) if values is not None else set()
        true_positive += len(expected & actual)
        false_positive += len(actual - expected)
        false_negative += len(expected - actual)
    categorical = {
        field: values is not None and values[field] == getattr(reference, field)
        for field in CATEGORICAL_FIELDS
    }
    return ItemScore(
        reference.identifier,
        values is None,
        true_positive,
        false_positive,
        false_negative,
        categorical,
    )


def aggregate(scores: Sequence[ItemScore]) -> dict[str, Any]:
    """Return micro-averaged skill scores and categorical accuracies."""
    true_positive = sum(item.true_positive for item in scores)
    false_positive = sum(item.false_positive for item in scores)
    false_negative = sum(item.false_negative for item in scores)
    precision = (
        true_positive / (true_positive + false_positive) if true_positive + false_positive else 0.0
    )
    recall = (
        true_positive / (true_positive + false_negative) if true_positive + false_negative else 0.0
    )
    return {
        "items": len(scores),
        "failed_items": sum(item.failed for item in scores),
        "skill_true_positive": true_positive,
        "skill_false_positive": false_positive,
        "skill_false_negative": false_negative,
        "skill_precision": precision,
        "skill_recall": recall,
        "skill_f1": 2 * precision * recall / (precision + recall) if precision + recall else 0.0,
        "categorical_correct": {
            field: sum(item.categorical[field] for item in scores) for field in CATEGORICAL_FIELDS
        },
    }


def paired_bootstrap(
    first: Sequence[ItemScore],
    second: Sequence[ItemScore],
    *,
    resamples: int = 2000,
    seed: int = 20261201,
) -> dict[str, Any]:
    """Return the F1 difference (second minus first) with a 95% item-resampled interval."""
    if [item.identifier for item in first] != [item.identifier for item in second]:
        raise ValueError("Paired comparisons need the same items in the same order")
    generator = random.Random(seed)
    count = len(first)
    differences = []
    for _ in range(resamples):
        indexes = [generator.randrange(count) for _ in range(count)]
        differences.append(
            aggregate([second[index] for index in indexes])["skill_f1"]
            - aggregate([first[index] for index in indexes])["skill_f1"]
        )
    differences.sort()
    return {
        "difference": aggregate(second)["skill_f1"] - aggregate(first)["skill_f1"],
        "interval_95": [
            differences[int(0.025 * resamples)],
            differences[int(0.975 * resamples) - 1],
        ],
        "resamples": resamples,
        "seed": seed,
    }
