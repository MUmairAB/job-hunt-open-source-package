"""Check the ranking split, metrics and bootstrap with a synthetic packet."""

import math
from typing import Any

import pytest

from jobcopilot.evaluation.ranking import (
    MIN_INTERESTED_PER_SPLIT,
    RankingEvaluationError,
    average_precision,
    bootstrap,
    check_balance,
    metrics,
    ndcg_at_k,
    propose_split,
    split_labels,
    validate_split,
    weight_grid,
)


def packet(labels: list[str | None] | None = None) -> dict[str, Any]:
    items = []
    for index in range(40):
        items.append(
            {
                "item_id": f"ranking-job-{index}",
                "job_id": index,
                "company_group_id": f"company-{index % 10}",
                "label": None if labels is None else labels[index],
            }
        )
    return {"packet_id": "persona-ranking-sha256:test", "items": items}


def test_split_is_deterministic_grouped_and_label_blind() -> None:
    blank = packet()
    split = propose_split(blank)
    assert split == propose_split(packet(["interested"] * 40))
    validate_split(blank, split)
    assert split["counts"]["development"]["items"] >= 20
    assert len(split["development"]) + len(split["test"]) == 40
    assert propose_split(blank, "another-seed") != split


def test_split_validation_rejects_crossing_and_gaps() -> None:
    blank = packet()
    split = propose_split(blank)
    moved = dict(split, test=split["test"] + [split["development"][0]])
    with pytest.raises(RankingEvaluationError):
        validate_split(blank, moved)
    with pytest.raises(RankingEvaluationError):
        validate_split(blank, dict(split, packet_id="other"))
    crossing = dict(
        split,
        development=split["development"][1:],
        test=split["test"] + split["development"][:1],
    )
    with pytest.raises(RankingEvaluationError, match="both splits"):
        validate_split(blank, crossing)


def test_labels_and_balance_rule() -> None:
    labels: list[str | None] = ["interested" if index % 4 == 0 else "not" for index in range(40)]
    labelled = dict(packet(labels), review_status="HUMAN_REVIEWED")
    split = propose_split(labelled)
    development = split_labels(labelled, split, "development")
    assert len(development) == len(split["development"])
    counts = {
        name: sum(split_labels(labelled, split, name).values()) for name in ("development", "test")
    }
    if min(counts.values()) >= MIN_INTERESTED_PER_SPLIT:
        assert check_balance(labelled, split) == counts
    sparse = dict(packet(["not"] * 40), review_status="HUMAN_REVIEWED")
    with pytest.raises(RankingEvaluationError, match="too few"):
        check_balance(sparse, split)
    with pytest.raises(RankingEvaluationError, match="owner labels"):
        split_labels(packet(labels), split, "test")
    with pytest.raises(RankingEvaluationError):
        split_labels(labelled, split, "train")


def test_ranking_metrics() -> None:
    assert ndcg_at_k([1, 2, 3], {1: 1}) == 1.0
    assert ndcg_at_k([2, 1, 3], {1: 1}) == pytest.approx(1 / math.log2(3))
    assert ndcg_at_k([1, 2], {}) == 0.0
    assert average_precision([1, 2, 3, 4], {1, 3}) == pytest.approx((1 + 2 / 3) / 2)
    scores = metrics([3, 1, 2], {1: True, 2: False, 3: False})
    assert scores["interested_in_top_10"] == 1 and scores["precision@10"] == 0.1


def test_bootstrap_is_seeded_and_paired() -> None:
    labels = {job: job % 3 == 0 for job in range(30)}
    groups = {job: f"g{job % 6}" for job in range(30)}
    perfect = sorted(labels, key=lambda job: (not labels[job], job))
    reverse = list(reversed(perfect))
    first = bootstrap(
        {"method": perfect, "baseline": reverse}, labels, groups, [("method", "baseline")]
    )
    again = bootstrap(
        {"method": perfect, "baseline": reverse}, labels, groups, [("method", "baseline")]
    )
    assert first == again
    assert first["ndcg@10_95_percent_interval"]["method"] == [1.0, 1.0]
    # Resamples holding only interested postings tie, so the share is just below 1.
    paired = first["paired_differences"][0]
    assert 0.99 < paired["share_method_better"] < 1.0
    assert paired["difference_95_percent_interval"][0] > 0


def test_weight_grid_order() -> None:
    grid = weight_grid()
    assert len(grid) == 26 and grid[0] == (1.0, 1.0, 1.0)
    assert (0.0, 0.0, 0.0) not in grid
