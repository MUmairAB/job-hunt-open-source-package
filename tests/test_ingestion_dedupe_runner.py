"""Check runtime-ingestion dedupe accounting and evaluator-only label handling."""

import json
from collections import Counter
from pathlib import Path
from typing import Any

from jobcopilot.evaluation.dedupe import default_dataset_dir
from jobcopilot.evaluation.ingestion_dedupe import run_ingestion_dedupe


def test_every_development_pair_has_one_accounted_outcome() -> None:
    report = run_ingestion_dedupe("development")
    assert report["pairs_evaluated"] == 60
    assert sum(report["outcome_counts"].values()) == 60
    assert set(report["outcome_counts"]) <= {
        "confirmed",
        "candidate",
        "separate",
        "refused",
        "unlinked",
    }
    for score in report["metrics"].values():
        counted = sum(
            score[key]
            for key in (
                "true_positive",
                "false_positive",
                "true_negative",
                "false_negative",
                "invalid_predictions",
                "missing_predictions",
            )
        )
        assert counted == 60
        invalid = report["outcome_counts"].get("refused", 0)
        invalid += report["outcome_counts"].get("unlinked", 0)
        assert score["invalid_predictions"] == invalid
    assert sum(item["pairs"] for item in report["outcomes_by_scenario"]) == 60


def test_labels_change_scores_but_never_ingestion_outcomes(tmp_path: Path) -> None:
    dataset = json.loads((default_dataset_dir() / "dedupe.json").read_text(encoding="utf-8"))
    for pair in dataset["pairs"]:
        pair["duplicate"] = not pair["duplicate"]
        pair["scenario"] = "hidden"
        pair["rationale"] = "hidden"
    flipped = tmp_path / "dedupe.json"
    flipped.write_text(json.dumps(dataset), encoding="utf-8", newline="\n")
    original = run_ingestion_dedupe("development")
    changed = run_ingestion_dedupe("development", flipped)
    assert original["outcome_counts"] == changed["outcome_counts"]
    for policy, score in original["metrics"].items():
        other = changed["metrics"][policy]
        # Flipping labels swaps positives with false positives and negatives with misses.
        assert score["true_positive"] == other["false_positive"]
        assert score["false_positive"] == other["true_positive"]
        assert score["true_negative"] == other["false_negative"]
        assert score["false_negative"] == other["true_negative"]

    def outcomes(report: dict[str, Any]) -> Counter[str]:
        counts: Counter[str] = Counter()
        for item in report["outcomes_by_scenario"]:
            counts[item["outcome"]] += item["pairs"]
        return counts

    assert outcomes(original) == outcomes(changed)
