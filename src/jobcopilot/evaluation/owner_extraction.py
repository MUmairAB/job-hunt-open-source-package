"""Score local extraction against owner-labelled postings for one approved split."""

import argparse
import hashlib
import json
import platform
import statistics
from collections.abc import Sequence
from datetime import date
from pathlib import Path
from typing import Any, Literal

from jobcopilot.config import load_settings
from jobcopilot.evaluation.extraction import (
    ExtractionReference,
    run_live_extraction,
    score_extractions,
)
from jobcopilot.extract.extractor import PROMPT_VERSION
from jobcopilot.extract.schema import Extraction, validate_extraction
from jobcopilot.extract.skills import count_skill_matches, skill_keys, strict_skill_keys
from jobcopilot.ingest.normalize import normalize_text
from jobcopilot.llm.ollama import OllamaGenerator

Split = Literal["development", "test"]
SCORED_REVIEW_STATUS = "HUMAN_REVIEWED"
CATEGORICAL_FIELDS = ("seniority", "remote_type", "visa_sponsorship")
SKILL_FIELDS = ("must_have_skills", "nice_to_have_skills")


class OwnerPacketError(ValueError):
    """Reject packets that are unapproved, altered or malformed."""


def _reviewed_labels(item: dict[str, Any]) -> Extraction:
    """Validate review provenance and every label span against the source text."""
    reviewer = item.get("reviewer_id")
    reviewed_at = item.get("reviewed_at")
    if (
        item.get("annotation_provenance") != "human_reviewed"
        or not isinstance(reviewer, str)
        or not reviewer.strip()
        or not isinstance(reviewed_at, str)
    ):
        raise OwnerPacketError("Reviewed items need human review provenance")
    labels = item.get("labels")
    # The runtime schema allows omitted facts; a reviewed label must state each
    # scored judgment explicitly, so blanks never become evaluator "unknown"s.
    if (
        not isinstance(labels, dict)
        or any(not isinstance(labels.get(field), list) for field in SKILL_FIELDS)
        or any(
            not isinstance(labels.get(field), dict) or "value" not in labels[field]
            for field in CATEGORICAL_FIELDS
        )
    ):
        raise OwnerPacketError("Reviewed labels must state every scored slot explicitly")
    try:
        date.fromisoformat(reviewed_at[:10])
        return validate_extraction(item["source_text"], item["labels"])
    except (ValueError, TypeError, KeyError):
        raise OwnerPacketError("Reviewed labels do not match the schema or source") from None


def _category(labels: Extraction, field: str) -> str:
    value = getattr(labels, field)
    return value.value if value is not None else "unknown"


def load_owner_references(
    path: Path, split: Split
) -> tuple[list[ExtractionReference], dict[str, Any]]:
    """Load reviewed items of one split from an approved owner packet.

    Only the requested split is converted. Items not marked human-reviewed are
    excluded and counted. Reviewed items must carry human review provenance and
    labels that pass the extraction schema, including exact source spans. Each
    source text must match its recorded hash, so a damaged or edited posting
    cannot be scored against labels made on another.
    """
    if split not in {"development", "test"}:
        raise OwnerPacketError("Unknown split")
    raw = path.read_bytes()
    packet = json.loads(raw)
    if packet.get("split_review_status") != "APPROVED":
        raise OwnerPacketError("The packet split has not been approved")
    groups: dict[str, str] = {}
    references: list[ExtractionReference] = []
    excluded = 0
    for item in packet["items"]:
        if item.get("split") not in {"development", "test"}:
            raise OwnerPacketError("Every item needs an approved split")
        if groups.setdefault(item["company_group_id"], item["split"]) != item["split"]:
            raise OwnerPacketError("A company group crosses splits")
        if item["split"] != split:
            continue
        if item.get("review_status") != SCORED_REVIEW_STATUS:
            excluded += 1
            continue
        text = item["source_text"]
        if hashlib.sha256(text.encode("utf-8")).hexdigest() != item["source_text_sha256"]:
            raise OwnerPacketError("Source text does not match its recorded hash")
        labels = _reviewed_labels(item)
        references.append(
            ExtractionReference(
                item["item_id"],
                text,
                tuple(label.value for label in labels.must_have_skills),
                tuple(label.value for label in labels.nice_to_have_skills),
                *(_category(labels, field) for field in CATEGORICAL_FIELDS),
            )
        )
    if not references:
        raise OwnerPacketError("No reviewed items in this split")
    metadata = {
        "packet_id": packet.get("packet_id"),
        "packet_file_sha256": hashlib.sha256(raw).hexdigest(),
        "split": split,
        "scored_items": len(references),
        "excluded_unreviewed_items": excluded,
        "company_groups": len(
            {item["company_group_id"] for item in packet["items"] if item["split"] == split}
        ),
    }
    return references, metadata


def _key(value: str) -> str:
    return normalize_text(value).casefold()


def describe_items(
    references: Sequence[ExtractionReference], predictions: dict[str, object]
) -> list[dict[str, Any]]:
    """List per-item differences for development error analysis only."""
    rows = []
    for reference in references:
        prediction = predictions.get(reference.identifier)
        row: dict[str, Any] = {"item_id": reference.identifier, "failed": prediction is None}
        if isinstance(prediction, Extraction):
            for field, truth in (
                ("must_have_skills", reference.required),
                ("nice_to_have_skills", reference.preferred),
            ):
                # Compare with the scorer's normalization so listed errors match metrics.
                actual = {_key(item.value): item.value for item in getattr(prediction, field)}
                expected = {_key(value): value for value in truth}
                row[field] = {
                    "missed": sorted(expected[key] for key in expected.keys() - actual.keys()),
                    "extra": sorted(actual[key] for key in actual.keys() - expected.keys()),
                }
            for field in CATEGORICAL_FIELDS:
                value = getattr(prediction, field)
                row[field] = {
                    "owner": getattr(reference, field),
                    "model": value.value if value is not None else "unknown",
                }
        rows.append(row)
    return rows


def _rates(true_positive: int, false_positive: int, false_negative: int) -> dict[str, Any]:
    predicted, expected = true_positive + false_positive, true_positive + false_negative
    precision = true_positive / predicted if predicted else 0.0
    recall = true_positive / expected if expected else 0.0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    return {
        "true_positive": true_positive,
        "false_positive": false_positive,
        "false_negative": false_negative,
        "precision": precision,
        "recall": recall,
        "f1": f1,
    }


def score_skill_variants(
    references: Sequence[ExtractionReference], predictions: dict[str, object]
) -> dict[str, Any]:
    """Report secondary skill scores; failed items still count as all missed.

    ``alias_per_list`` keeps required and preferred lists separate but matches
    common aliases, abbreviations and experience phrasing. The ``any_list``
    variants ignore which list a skill was placed in.
    """
    totals = {name: [0, 0, 0] for name in ("alias_per_list", "strict_any_list", "alias_any_list")}
    for reference in references:
        prediction = predictions.get(reference.identifier)
        required = preferred = []
        if isinstance(prediction, Extraction):
            required = [item.value for item in prediction.must_have_skills]
            preferred = [item.value for item in prediction.nice_to_have_skills]
        pairs = (
            ("alias_per_list", reference.required, required, skill_keys),
            ("alias_per_list", reference.preferred, preferred, skill_keys),
            (
                "strict_any_list",
                reference.required + reference.preferred,
                required + preferred,
                strict_skill_keys,
            ),
            (
                "alias_any_list",
                reference.required + reference.preferred,
                required + preferred,
                skill_keys,
            ),
        )
        for name, truth, actual, keys in pairs:
            for index, count in enumerate(count_skill_matches(truth, actual, keys)):
                totals[name][index] += count
    return {name: _rates(*counts) for name, counts in totals.items()}


def prediction_values(predictions: dict[str, object]) -> dict[str, Any]:
    """Keep predicted values, without quotes, for later private rescoring."""
    values: dict[str, Any] = {}
    for identifier, prediction in predictions.items():
        if not isinstance(prediction, Extraction):
            values[identifier] = None
            continue
        values[identifier] = {
            "must_have_skills": [item.value for item in prediction.must_have_skills],
            "nice_to_have_skills": [item.value for item in prediction.nice_to_have_skills],
            **{
                field: (value.value if (value := getattr(prediction, field)) else "unknown")
                for field in CATEGORICAL_FIELDS
            },
        }
    return values


def main(arguments: Sequence[str] | None = None) -> None:
    """Run one live split evaluation and write a private report."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--packet", type=Path, required=True)
    parser.add_argument("--split", choices=("development", "test"), required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--timeout-seconds", type=float, default=120)
    options = parser.parse_args(arguments)
    if not options.live:
        parser.error("Real model evaluation requires --live")
    settings = load_settings(options.config)
    if settings.models.model is None:
        parser.error("Configure an installed local model")
    references, metadata = load_owner_references(options.packet, options.split)
    if not 1 <= options.timeout_seconds <= 3600:
        parser.error("Timeout must be between 1 and 3600 seconds")
    run = run_live_extraction(
        references,
        OllamaGenerator(settings.models),
        settings.models.model,
        timeout_seconds=options.timeout_seconds,
    )
    report: dict[str, Any] = {
        "report_version": "1.0",
        "provenance": "owner_labelled_job_postings",
        "human_review_status": "OWNER_REVIEWED",
        **metadata,
        "model": settings.models.model,
        "model_digest": run.digest if run.unverified_failures == 0 else None,
        "unverified_revision_failures": run.unverified_failures,
        "rejected_evidence_entries": run.rejected_evidence,
        "prompt_version": PROMPT_VERSION,
        "max_output_tokens": 2048,
        "max_attempts": 1,
        "timeout_seconds_per_item": options.timeout_seconds,
        "platform": platform.system(),
        "architecture": platform.machine(),
        "python": platform.python_version(),
        "observed_device": None,
        "peak_memory_status": "NOT_MEASURED",
        "metrics": score_extractions(references, run.predictions),
        "secondary_skill_metrics": score_skill_variants(references, run.predictions),
        "predictions": prediction_values(run.predictions),
        "metric_definition": (
            "Skills match after Unicode, whitespace and case normalization only; failed "
            "items count as missed skills and incorrect categories."
        ),
        "latency_seconds": {
            "min": min(run.elapsed),
            "median": statistics.median(run.elapsed),
            "max": max(run.elapsed),
            "total": sum(run.elapsed),
        },
        "implementation_sha256": {
            name: hashlib.sha256(Path(module).read_bytes()).hexdigest()
            for name, module in (
                ("owner_extraction.py", __file__),
                ("extraction.py", Path(__file__).with_name("extraction.py")),
                ("skills.py", Path(__file__).parents[1] / "extract" / "skills.py"),
            )
        },
    }
    if options.split == "development":
        report["items"] = describe_items(references, run.predictions)
    options.output.parent.mkdir(parents=True, exist_ok=True)
    with options.output.open("x", encoding="utf-8") as stream:
        stream.write(json.dumps(report, indent=2, sort_keys=True, ensure_ascii=False) + "\n")
    print(json.dumps(report["metrics"], indent=2))


if __name__ == "__main__":
    main()
