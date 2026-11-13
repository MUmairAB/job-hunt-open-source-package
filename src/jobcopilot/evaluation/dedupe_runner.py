"""Measure an exact-URL baseline on synthetic development pairs only."""

import json
from pathlib import Path
from typing import Any

from jobcopilot.evaluation.dedupe import evaluate_dedupe, load_dedupe_dataset
from jobcopilot.ingest.dedupe import BASELINE_VERSION, DedupeInput, are_duplicates


def run_development_dedupe(dataset_path: Path | None = None) -> dict[str, Any]:
    """Score development inputs while keeping annotations outside the baseline.

    The existing dataset loader validates whole-file integrity and split grouping.
    Only development pairs are selected for predictions and scoring. Test labels,
    scenarios and rationales are never passed to the method or used for tuning.
    """
    dataset = load_dedupe_dataset(dataset_path)
    pairs = [pair for pair in dataset.pairs if pair.split == "development"]
    if len(pairs) != 60:
        raise ValueError("Expected 60 synthetic development pairs")
    selected_ids = {
        identifier for pair in pairs for identifier in (pair.left_record_id, pair.right_record_id)
    }
    inputs: dict[str, DedupeInput] = {}
    input_errors: set[str] = set()
    for record in dataset.records:
        if record.record_id not in selected_ids:
            continue
        try:
            inputs[record.record_id] = DedupeInput(
                company=record.company, url=record.url, requisition_id=record.requisition_id
            )
        except ValueError:
            input_errors.add(record.record_id)
    predictions: dict[str, object] = {}
    for pair in pairs:
        if pair.left_record_id in input_errors or pair.right_record_id in input_errors:
            continue
        predictions[pair.pair_id] = are_duplicates(
            inputs[pair.left_record_id], inputs[pair.right_record_id]
        )
    score = evaluate_dedupe(dataset, predictions, split="development")
    return {
        "report_version": "1.0",
        "dataset_version": dataset.version,
        "provenance": "synthetic",
        "human_review_status": "NOT_REVIEWED",
        "baseline": BASELINE_VERSION,
        "method_inputs": ["company", "url", "requisition_id"],
        "settings": {"dedupe_rule": "exact_canonical_url_with_identity_conflict_veto"},
        "split_counts": {"development_evaluated": len(pairs), "test_evaluated": 0},
        "errors": {
            "invalid_input_records": len(input_errors),
            "missing_predictions": score.missing_predictions,
            "invalid_predictions": score.invalid_predictions,
        },
        "metrics": score.model_dump(),
        "quality_scope": "synthetic development pairs only; no real-world or holdout claim",
        "limitations": [
            "Synthetic labels have not been reviewed by a human.",
            "No fuzzy matching, embeddings, company alias resolution or model inference.",
            "Distinct canonical URLs remain separate even when requisition IDs match.",
            "Latency, memory and live source behavior were not measured.",
        ],
    }


def main() -> None:
    """Write a deterministic source-checkout development report."""
    report = run_development_dedupe()
    output = Path(__file__).resolve().parents[3] / "eval" / "reports" / "dedupe-development.json"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
