"""Check the ranking split, metrics and bootstrap with a synthetic packet."""

import math
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from jobcopilot.db import connect_database, migrate_database
from jobcopilot.evaluation.persona_evidence import import_persona
from jobcopilot.evaluation.ranking import (
    MIN_INTERESTED_PER_SPLIT,
    NICE_TO_HAVE_WEIGHT,
    RELATED_SKILL_CREDIT,
    RankingEvaluationError,
    _implementation,
    average_precision,
    bootstrap,
    check_balance,
    check_frozen,
    claim_test_run,
    evaluation_database,
    freeze,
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


def test_freezing_pins_settings_code_and_a_single_test_run(tmp_path: Path) -> None:
    development = {
        "selected": {
            "embedding_model": "synthetic-embed",
            "embedding_digest": "d" * 64,
            "weights": {"coverage": 1.0, "profile": 1.0, "role": 0.5},
            "nice_to_have_weight": NICE_TO_HAVE_WEIGHT,
            "related_skill_credit": RELATED_SKILL_CREDIT,
        },
        "inputs": {"extractor_version": "v", "target_settings_sha256": "t"},
        "split_sha256": "s",
        "packet_id": "p",
        "implementation_sha256": _implementation(),
    }
    frozen = freeze(development)
    check_frozen(frozen)
    with pytest.raises(RankingEvaluationError, match="Fixed ranking settings"):
        check_frozen(dict(frozen, related_skill_credit=1.0))
    changed = dict(frozen["implementation_sha256"], **{"src/jobcopilot/config.py": "0" * 64})
    with pytest.raises(RankingEvaluationError, match="code changed"):
        check_frozen(dict(frozen, implementation_sha256=changed))
    marker = tmp_path / "split.json.test-scored"
    claim_test_run(marker)
    with pytest.raises(RankingEvaluationError, match="already scored"):
        claim_test_run(marker)


def test_evaluation_copy_handles_odd_paths_and_refuses_rejected_evidence(tmp_path: Path) -> None:
    source = tmp_path / "run#1?.sqlite3"
    with closing(connect_database(source)) as connection:
        migrate_database(connection)
        import_persona(connection)
        connection.commit()
    with evaluation_database(source) as copy:
        assert (
            copy.execute(
                "SELECT COUNT(*) FROM evidence WHERE review_status = 'confirmed'"
            ).fetchone()[0]
            == 35
        )
    assert sorted(path.name for path in tmp_path.iterdir()) == ["run#1?.sqlite3"]
    with closing(connect_database(source)) as connection:
        connection.execute("UPDATE evidence SET review_status = 'rejected' WHERE id = 'EV-001'")
        connection.commit()
    with pytest.raises(RankingEvaluationError, match="pending or confirmed"):
        with evaluation_database(source):
            pass
