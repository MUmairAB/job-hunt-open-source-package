"""Measure identity-aware duplicate matching on one synthetic split."""

import argparse
import hashlib
import json
from collections import Counter
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from jobcopilot.evaluation.dedupe import (
    DedupeDataset,
    DedupeRecord,
    Split,
    evaluate_dedupe,
    load_dedupe_dataset,
)
from jobcopilot.ingest import matching, normalize
from jobcopilot.ingest.matching import DuplicateDecision, MatchingRecord, decide_duplicate

METHOD_VERSION = "identity-matching-v1"
# Declared before test-split measurement. The primary policy merges only confirmed
# identities; review candidates are reported separately and never auto-merged.
POLICIES = ("confirmed_only", "confirmed_or_review_candidate")
EXPECTED_PAIRS = {"development": 60, "test": 40}


def _record(record: DedupeRecord, *, use_requisition: bool) -> MatchingRecord:
    """Pass posting facts only; groups, labels and scenarios stay evaluator-side."""
    return MatchingRecord(
        company=record.company,
        title=record.title,
        location=record.location,
        url=record.url,
        description=record.description,
        employer_requisition_id=record.requisition_id if use_requisition else None,
    )


def _decisions(
    dataset: DedupeDataset, split: Split, *, use_requisition: bool
) -> dict[str, DuplicateDecision]:
    records = {record.record_id: record for record in dataset.records}
    return {
        pair.pair_id: decide_duplicate(
            _record(records[pair.left_record_id], use_requisition=use_requisition),
            _record(records[pair.right_record_id], use_requisition=use_requisition),
        )
        for pair in dataset.pairs
        if pair.split == split
    }


def _score(
    dataset: DedupeDataset, split: Split, decisions: dict[str, DuplicateDecision]
) -> dict[str, Any]:
    scores: dict[str, Any] = {}
    for policy in POLICIES:
        accepted = {"duplicate"} if policy == "confirmed_only" else {"duplicate", "candidate"}
        predictions: dict[str, object] = {
            pair_id: decision.status in accepted for pair_id, decision in decisions.items()
        }
        scores[policy] = evaluate_dedupe(dataset, predictions, split=split).model_dump()
    return scores


def run_matching_dedupe(split: Split, dataset_path: Path | None = None) -> dict[str, Any]:
    """Score one split without exposing references to the matching method."""
    dataset = load_dedupe_dataset(dataset_path)
    pair_count = sum(pair.split == split for pair in dataset.pairs)
    if pair_count != EXPECTED_PAIRS[split]:
        raise ValueError("Unexpected synthetic pair count for this split")
    decisions = _decisions(dataset, split, use_requisition=True)
    without_requisition = _decisions(dataset, split, use_requisition=False)
    labels = {pair.pair_id: pair for pair in dataset.pairs if pair.split == split}
    outcomes = Counter(
        (labels[pair_id].scenario, labels[pair_id].duplicate, decision.status)
        for pair_id, decision in decisions.items()
    )
    implementation = {
        Path(module.__file__ or "").name: hashlib.sha256(
            Path(module.__file__ or "").read_bytes()
        ).hexdigest()
        for module in (matching, normalize)
    }
    return {
        "report_version": "1.0",
        "dataset_version": dataset.version,
        "provenance": "synthetic",
        "human_review_status": "NOT_REVIEWED",
        "method": METHOD_VERSION,
        "implementation_sha256": implementation,
        "split": split,
        "pairs_evaluated": pair_count,
        "method_inputs": ["company", "title", "location", "url", "description", "requisition_id"],
        "settings": {"similarity_threshold": 0.95, "embeddings": None},
        "primary_policy": "confirmed_only",
        "metrics": _score(dataset, split, decisions),
        "ablation_without_requisition_ids": _score(dataset, split, without_requisition),
        "outcomes_by_scenario": [
            {"scenario": scenario, "duplicate": duplicate, "decision": status, "pairs": count}
            for (scenario, duplicate, status), count in sorted(outcomes.items())
        ],
        "quality_scope": "synthetic pairs only; no real-world posting claim",
        "limitations": [
            "Synthetic labels have not been reviewed by a human.",
            "Every synthetic record has an employer requisition ID; real postings often lack one.",
            "No embeddings were supplied, so description similarity was not used.",
            "Company legal-form handling was chosen after development error analysis.",
            "Latency, memory and live source behavior were not measured.",
        ],
    }


def main(arguments: Sequence[str] | None = None) -> None:
    """Write a deterministic source-checkout report for one split."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--split", choices=("development", "test"), default="development")
    split = parser.parse_args(arguments).split
    report = run_matching_dedupe(split)
    output = (
        Path(__file__).resolve().parents[3] / "eval" / "reports" / f"dedupe-matching-{split}.json"
    )
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
