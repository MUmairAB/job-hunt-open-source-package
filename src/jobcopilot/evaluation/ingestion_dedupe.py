"""Measure duplicate handling through runtime ingestion on one synthetic split."""

import argparse
import hashlib
import json
from collections import Counter
from collections.abc import Sequence
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from jobcopilot.db import connect_database, migrate_database
from jobcopilot.evaluation.dedupe import DedupeRecord, Split, evaluate_dedupe, load_dedupe_dataset
from jobcopilot.ingest import matching, normalize, repository
from jobcopilot.ingest.repository import INGESTION_DEDUPE_VERSION, IngestionError, ingest_postings
from jobcopilot.sources import identity
from jobcopilot.sources.models import RawPosting

EXPECTED_PAIRS = {"development": 60, "test": 40}
OBSERVED_AT = datetime(2026, 1, 1, tzinfo=UTC)
# Declared before measurement. Each pair crosses two sources so provider
# identities never collide: Greenhouse carries its requisition field, while
# Lever has no employer requisition field and so drops it.
PROTOCOL = {
    "database": "fresh in-memory database per pair, migrated to the current schema",
    "left_record": "greenhouse posting with requisition_id in its payload, ingested first",
    "right_record": "lever posting without a requisition field, ingested second, 1 s later",
    "confirmed": "both postings linked to the same job",
    "candidate": "a duplicate_candidates row links the two postings' jobs",
    "refused": "ingestion raised IngestionError; counted as an invalid prediction",
    "unlinked": "a posting was stored without a job link; counted as an invalid prediction",
}
INVALID_OUTCOMES = frozenset({"refused", "unlinked"})


def _posting(record: DedupeRecord, side: str) -> RawPosting:
    """Pass posting facts only; groups, labels and scenarios stay evaluator-side."""
    greenhouse = side == "left"
    payload = {"requisition_id": record.requisition_id} if greenhouse else {}
    return RawPosting(
        source="greenhouse" if greenhouse else "lever",
        source_id=json.dumps([f"evaluation-{side}", record.record_id]),
        url=record.url,
        fetched_at=OBSERVED_AT if greenhouse else OBSERVED_AT + timedelta(seconds=1),
        title=record.title,
        company=record.company,
        location=record.location,
        description_text=record.description,
        payload_json=json.dumps(payload),
    )


def _outcome(left: DedupeRecord, right: DedupeRecord) -> str:
    """Ingest both records into an empty database and classify the result."""
    with closing(connect_database(Path(":memory:"))) as connection:
        migrate_database(connection)
        try:
            ingest_postings(connection, [_posting(left, "left")])
            ingest_postings(connection, [_posting(right, "right")])
        except IngestionError:
            return "refused"
        job_ids = [
            int(row[0])
            for row in connection.execute(
                "SELECT job_sources.job_id FROM job_sources "
                "JOIN raw_postings ON raw_postings.id = job_sources.raw_posting_id "
                "ORDER BY raw_postings.id"
            )
        ]
        if len(job_ids) != 2:
            return "unlinked"
        if job_ids[0] == job_ids[1]:
            return "confirmed"
        queued = connection.execute(
            "SELECT count(*) FROM duplicate_candidates WHERE job_id = ? AND other_job_id = ?",
            (min(job_ids), max(job_ids)),
        ).fetchone()[0]
        return "candidate" if queued else "separate"


def run_ingestion_dedupe(split: Split, dataset_path: Path | None = None) -> dict[str, Any]:
    """Score one split through ingest_postings without exposing references."""
    dataset = load_dedupe_dataset(dataset_path)
    pairs = [pair for pair in dataset.pairs if pair.split == split]
    if len(pairs) != EXPECTED_PAIRS[split]:
        raise ValueError("Unexpected synthetic pair count for this split")
    records = {record.record_id: record for record in dataset.records}
    outcomes = {
        pair.pair_id: _outcome(records[pair.left_record_id], records[pair.right_record_id])
        for pair in pairs
    }
    metrics: dict[str, Any] = {}
    for policy, accepted in (
        ("confirmed_only", {"confirmed"}),
        ("confirmed_or_review_candidate", {"confirmed", "candidate"}),
    ):
        predictions: dict[str, object] = {
            pair_id: outcome if outcome in INVALID_OUTCOMES else outcome in accepted
            for pair_id, outcome in outcomes.items()
        }
        metrics[policy] = evaluate_dedupe(dataset, predictions, split=split).model_dump()
    by_scenario = Counter((pair.scenario, pair.duplicate, outcomes[pair.pair_id]) for pair in pairs)
    modules = (repository, matching, normalize, identity)
    return {
        "report_version": "1.0",
        "dataset_version": dataset.version,
        "provenance": "synthetic",
        "human_review_status": "NOT_REVIEWED",
        "method": INGESTION_DEDUPE_VERSION,
        "matcher": "identity-matching-v2",
        "route": "jobcopilot.ingest.repository.ingest_postings",
        "protocol": PROTOCOL,
        "implementation_sha256": {
            Path(module.__file__ or "").name: hashlib.sha256(
                Path(module.__file__ or "").read_bytes()
            ).hexdigest()
            for module in modules
        },
        "split": split,
        "pairs_evaluated": len(pairs),
        "primary_policy": "confirmed_only",
        "outcome_counts": dict(sorted(Counter(outcomes.values()).items())),
        "metrics": metrics,
        "outcomes_by_scenario": [
            {"scenario": scenario, "duplicate": duplicate, "outcome": outcome, "pairs": count}
            for (scenario, duplicate, outcome), count in sorted(by_scenario.items())
        ],
        "quality_scope": "synthetic pairs through runtime ingestion; no real-world claim",
        "limitations": [
            "Synthetic labels have not been reviewed by a human.",
            "Only Greenhouse supplies employer requisitions, so requisition-only merges "
            "cannot occur between current sources.",
            "Refused ingestion stores neither posting's job link; it counts as an error.",
            "No description similarity or embeddings are used.",
            "Latency, memory and live source behavior were not measured.",
        ],
    }


def main(arguments: Sequence[str] | None = None) -> None:
    """Write a deterministic source-checkout report for one split."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--split", choices=("development", "test"), default="development")
    split = parser.parse_args(arguments).split
    report = run_ingestion_dedupe(split)
    output = (
        Path(__file__).resolve().parents[3] / "eval" / "reports" / f"dedupe-ingestion-{split}.json"
    )
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
