"""Check the ranking split, metrics and bootstrap with a synthetic packet."""

import math
import os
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


def test_sparse_machine_reference_is_distinct_from_human_balance() -> None:
    labelled = packet(["not"] * 40)
    split = propose_split(labelled)
    positive = {split["development"][0], split["test"][0]}
    for item in labelled["items"]:
        item["label"] = "interested" if item["item_id"] in positive else "not"
    labelled.update(
        review_status="NOT_REVIEWED",
        status="LABELLED_MACHINE_PROPOSED",
        annotation_provenance="machine_proposed_for_fictional_persona",
    )
    assert check_balance(labelled, split) == {"development": 1, "test": 1}
    with pytest.raises(RankingEvaluationError, match="too few"):
        check_balance(
            dict(labelled, review_status="HUMAN_REVIEWED", annotation_provenance="human_reviewed"),
            split,
        )
    for item in labelled["items"]:
        item["label"] = "not"
    with pytest.raises(RankingEvaluationError, match="too few"):
        check_balance(labelled, split)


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
        "inputs": {"extractor_version": "v", "target_settings_sha256": "t", "input_sha256": "i"},
        "labels": {"provenance": "human_reviewed_for_fictional_persona"},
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
    # Windows forbids "?" in file names; "%3F" still must not be decoded as a URI escape.
    source = tmp_path / ("run#1 %3F.sqlite3" if os.name == "nt" else "run#1?.sqlite3")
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


def test_machine_proposals_require_explicit_unreviewed_provenance() -> None:
    labelled = dict(
        packet(["interested"] * 40),
        review_status="NOT_REVIEWED",
        status="LABELLED_MACHINE_PROPOSED",
        annotation_provenance="machine_proposed_for_fictional_persona",
    )
    split = propose_split(labelled)
    assert split_labels(labelled, split, "development")
    with pytest.raises(RankingEvaluationError):
        split_labels(dict(labelled, status="DRAFT"), split, "development")


def test_all_runtime_inputs_are_pinned_without_labels(tmp_path: Path) -> None:
    import hashlib
    from copy import deepcopy

    from jobcopilot.config import TargetSettings
    from jobcopilot.evaluation.ranking import input_fingerprint, prepare

    with closing(connect_database(tmp_path / "synthetic.sqlite3")) as connection:
        migrate_database(connection)
        import_persona(connection)
        connection.execute(
            "INSERT INTO companies(id, name, normalized_name) VALUES(1, 'Example', 'example')"
        )
        for job in (1, 2):
            connection.execute(
                "INSERT INTO jobs(id, company_id, title, location, url_canonical, "
                "description_text, first_seen, last_seen) VALUES(?, 1, 'Python Engineer', "
                "'Toronto, ON', ?, 'Python', 'now', 'now')",
                (job, f"https://example.test/{job}"),
            )
        labelled = {
            "items": [
                {
                    "item_id": f"item-{job}",
                    "job_id": job,
                    "company": "Example",
                    "company_group_id": "g",
                    "title": "Python Engineer",
                    "location": "Toronto, ON",
                    "description_text": "Python",
                    "description_sha256": hashlib.sha256(b"Python").hexdigest(),
                    "label": "interested",
                    "reason": None,
                }
                for job in (1, 2)
            ]
        }
        target = TargetSettings(roles=["Python Engineer"])
        original = prepare(connection, labelled, {1: True}, target, "v").input_sha256
        relabelled = deepcopy(labelled)
        relabelled["items"][0].update(label="not", reason="changed")
        assert input_fingerprint(connection, relabelled, "v") == original
        connection.execute(
            "INSERT INTO job_fields(job_id, field, value, span_start, span_end, extractor_version) "
            "VALUES(2, 'years_experience', '{\"minimum\": 99}', 0, 1, 'v')"
        )
        assert prepare(connection, labelled, {1: True}, target, "v").input_sha256 != original
        connection.execute("DELETE FROM job_fields")
        assert input_fingerprint(connection, labelled, "v") == original
        connection.execute("UPDATE evidence SET text = text || ' changed' WHERE source = 'github'")
        assert input_fingerprint(connection, labelled, "v") != original
        connection.execute("UPDATE jobs SET title = 'Sales Director' WHERE id = 2")
        with pytest.raises(RankingEvaluationError, match="Stored text differs"):
            prepare(connection, labelled, {1: True}, target, "v")
        connection.execute("UPDATE jobs SET title = 'Python Engineer', location = 'Remote - US'")
        with pytest.raises(RankingEvaluationError, match="Stored text differs"):
            prepare(connection, labelled, {1: True}, target, "v")


def test_test_attempt_is_consumed_only_after_preflight(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import hashlib
    import json
    from types import SimpleNamespace

    from jobcopilot.config import ModelSettings, TargetSettings
    from jobcopilot.evaluation import ranking
    from jobcopilot.llm.embeddings import EmbeddingModel
    from jobcopilot.llm.ollama import OllamaError
    from jobcopilot.match.similarity import EmbeddingCache, Similarities

    database = tmp_path / "source.sqlite3"
    target_path = tmp_path / "target.toml"
    target_text = '[target]\nroles = ["Python Engineer"]\n'
    target_path.write_text(target_text, encoding="utf-8", newline="\n")
    items = []
    with closing(connect_database(database)) as connection:
        migrate_database(connection)
        import_persona(connection)
        for company in (1, 2):
            connection.execute(
                "INSERT INTO companies(id, name, normalized_name) VALUES(?, ?, ?)",
                (company, f"Example {company}", f"example-{company}"),
            )
        for job in range(1, 13):
            company = 1 if job <= 6 else 2
            connection.execute(
                "INSERT INTO jobs(id, company_id, title, location, url_canonical, "
                "description_text, first_seen, last_seen) VALUES(?, ?, 'Python Engineer', "
                "NULL, ?, 'Python', 'now', 'now')",
                (job, company, f"https://example.test/{job}"),
            )
            items.append(
                {
                    "item_id": f"item-{job}",
                    "job_id": job,
                    "company": f"Example {company}",
                    "company_group_id": str(company),
                    "title": "Python Engineer",
                    "location": None,
                    "description_text": "Python",
                    "description_sha256": hashlib.sha256(b"Python").hexdigest(),
                    "label": "interested",
                    "reason": None,
                }
            )
        connection.commit()
    labelled = {
        "packet_id": "synthetic",
        "items": items,
        "review_status": "NOT_REVIEWED",
        "status": "LABELLED_MACHINE_PROPOSED",
        "annotation_provenance": "machine_proposed_for_fictional_persona",
    }
    split = propose_split(labelled)
    with evaluation_database(database) as connection:
        prepared = ranking.prepare(
            connection,
            labelled,
            ranking.split_labels(labelled, split, "development"),
            TargetSettings(roles=["Python Engineer"]),
            "v",
        )
    frozen = freeze(
        {
            "selected": {
                "embedding_model": "synthetic",
                "embedding_digest": "d" * 64,
                "weights": {"coverage": 1, "profile": 1, "role": 1},
                "nice_to_have_weight": NICE_TO_HAVE_WEIGHT,
                "related_skill_credit": RELATED_SKILL_CREDIT,
            },
            "inputs": {
                "extractor_version": "v",
                "target_settings_sha256": ranking._sha(target_text),
                "input_sha256": prepared.input_sha256,
            },
            "labels": {"provenance": labelled["annotation_provenance"]},
            "split_sha256": ranking._sha(json.dumps(split, sort_keys=True)),
            "packet_id": "synthetic",
            "implementation_sha256": _implementation(),
        }
    )
    model = EmbeddingModel("synthetic", "d" * 64, "plain", 8192, 2)
    monkeypatch.setattr(
        ranking, "OllamaEmbedder", lambda *args: SimpleNamespace(describe=lambda: model)
    )
    marker = tmp_path / "scored"
    cache = EmbeddingCache(tmp_path / "cache.sqlite3")

    def run() -> dict[str, Any]:
        return ranking.run_test(
            labelled,
            split,
            database,
            target_path,
            ModelSettings(),
            frozen,
            cache,
            marker=marker,
        )

    target_path.write_text(target_text + "# changed\n", encoding="utf-8", newline="\n")
    with pytest.raises(RankingEvaluationError, match="Target settings changed"):
        run()
    assert not marker.exists()
    target_path.write_text(target_text, encoding="utf-8", newline="\n")
    with closing(connect_database(database)) as connection:
        connection.execute(
            "INSERT INTO job_fields(job_id, field, value, span_start, span_end, extractor_version) "
            "VALUES(1, 'years_experience', '{\"minimum\": 99}', 0, 1, 'v')"
        )
        connection.commit()
    with pytest.raises(RankingEvaluationError, match="Ranking inputs changed"):
        run()
    assert not marker.exists()
    with closing(connect_database(database)) as connection:
        connection.execute("DELETE FROM job_fields")
        connection.commit()

    def unavailable(*args: Any, **kwargs: Any) -> Similarities:
        raise OllamaError("Synthetic daemon unavailable")

    monkeypatch.setattr(ranking, "compute_similarities", unavailable)
    with pytest.raises(OllamaError, match="unavailable"):
        run()
    assert not marker.exists()

    def similarities(*args: Any, **kwargs: Any) -> Similarities:
        assert kwargs["expected_digest"] == "d" * 64
        jobs = args[4]
        scores = {job.job_id: 0.5 for job in jobs}
        return Similarities(scores, scores, model, 8192, 0, False)

    monkeypatch.setattr(ranking, "compute_similarities", similarities)
    report = run()
    assert marker.exists()
    assert report["labels"]["provenance"] == "machine_proposed_for_fictional_persona"
    assert "not been human reviewed" in report["limitations"][0]
    with pytest.raises(RankingEvaluationError, match="already scored"):
        run()
