"""Score synthetic development extraction with failed cases in the denominator."""

import argparse
import hashlib
import json
import platform
import statistics
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from jobcopilot.config import ModelSettings, load_settings
from jobcopilot.evaluation.validation import default_dataset_dir, validate_datasets
from jobcopilot.extract.extractor import PROMPT_VERSION, ExtractionError, extract_description
from jobcopilot.extract.schema import Extraction, validate_extraction
from jobcopilot.ingest.normalize import normalize_text
from jobcopilot.llm.ollama import OllamaGenerator


@dataclass(frozen=True)
class ExtractionReference:
    """Keep evaluator-only facts separate from the description sent to a model."""

    identifier: str
    text: str
    required: tuple[str, ...]
    preferred: tuple[str, ...]
    seniority: str
    remote_type: str
    visa_sponsorship: str


def load_synthetic_development() -> list[ExtractionReference]:
    """Load reviewed-for-integrity synthetic references, not human judgments."""
    validate_datasets()
    document = json.loads((default_dataset_dir() / "postings.json").read_text(encoding="utf-8"))
    references = []
    for item in document["items"]:
        if item["split"] != "development":
            continue
        fields = {label["field"]: label["value"] for label in item["labels"]}
        references.append(
            ExtractionReference(
                item["id"],
                item["text"],
                (fields["must_have_skill"],),
                (fields["nice_to_have_skill"],),
                fields["seniority"],
                fields["remote_type"],
                fields["visa_sponsorship"],
            )
        )
    return references


def score_extractions(
    references: Sequence[ExtractionReference], predictions: Mapping[str, object]
) -> dict[str, Any]:
    """Count failed items as missed reference skills and incorrect categories.

    Skill values normalize Unicode, whitespace and case only; no alias expansion.
    An absent categorical value means unknown only on an otherwise valid result.
    This evaluates skills and three categorical fields, not salary or experience.
    """
    ids = {reference.identifier for reference in references}
    if not references or len(ids) != len(references) or set(predictions) - ids:
        raise ValueError("Expected distinct references and known prediction identities")
    true_positive = false_positive = false_negative = failures = 0
    correct = dict.fromkeys(("seniority", "remote_type", "visa_sponsorship"), 0)
    for reference in references:
        candidate = predictions.get(reference.identifier)
        try:
            if not isinstance(candidate, Extraction):
                raise ValueError("Missing extraction")
            checked = validate_extraction(reference.text, candidate)
        except (ValueError, TypeError):
            checked = None
            failures += 1
        for name, expected in (
            ("must_have_skills", reference.required),
            ("nice_to_have_skills", reference.preferred),
        ):
            truth = {normalize_text(skill).casefold() for skill in expected}
            actual = (
                {normalize_text(item.value).casefold() for item in getattr(checked, name)}
                if checked is not None
                else set()
            )
            true_positive += len(truth & actual)
            false_positive += len(actual - truth)
            false_negative += len(truth - actual)
        if checked is not None:
            for field in correct:
                value = getattr(checked, field)
                actual_value = value.value if value is not None else "unknown"
                correct[field] += actual_value == getattr(reference, field)
    precision = (
        true_positive / (true_positive + false_positive) if true_positive + false_positive else 0.0
    )
    recall = (
        true_positive / (true_positive + false_negative) if true_positive + false_negative else 0.0
    )
    return {
        "items": len(references),
        "failed_items": failures,
        "skill_true_positive": true_positive,
        "skill_false_positive": false_positive,
        "skill_false_negative": false_negative,
        "skill_precision": precision,
        "skill_recall": recall,
        "skill_f1": 2 * precision * recall / (precision + recall) if precision + recall else 0.0,
        "categorical_exact_match": {
            name: {"correct": count, "total": len(references), "accuracy": count / len(references)}
            for name, count in correct.items()
        },
    }


@dataclass(frozen=True)
class LiveRun:
    """Keep predictions with the revision evidence needed to interpret them."""

    predictions: dict[str, object]
    elapsed: list[float]
    digest: str | None
    unverified_failures: int
    rejected_evidence: int = 0


def run_live_extraction(
    references: Sequence[ExtractionReference],
    generator: OllamaGenerator,
    model: str,
    *,
    timeout_seconds: float = 120,
    progress: bool = True,
) -> LiveRun:
    """Send only each reference's source text and refuse mixed model revisions."""
    predictions: dict[str, object] = {}
    elapsed: list[float] = []
    digest: str | None = None
    unverified_failures = 0
    rejected: list[str] = []
    for index, reference in enumerate(references, start=1):
        started = time.perf_counter()
        try:
            predictions[reference.identifier] = extract_description(
                reference.text,
                generator,
                model,
                timeout_seconds=timeout_seconds,
                max_output_tokens=2048,
                rejected_evidence=rejected,
            )
        except ExtractionError:
            predictions[reference.identifier] = None
        finally:
            current = generator.validated_model_digest
            if current is None:
                if predictions.get(reference.identifier) is not None:
                    raise RuntimeError("Successful generation has no verified revision")
                unverified_failures += 1
            else:
                if digest is not None and current != digest:
                    raise RuntimeError("Model revision changed; discard this evaluation run")
                digest = current
        elapsed.append(time.perf_counter() - started)
        if progress:
            print(f"Completed {index}/{len(references)} items", flush=True)
    return LiveRun(predictions, elapsed, digest, unverified_failures, len(rejected))


def build_synthetic_report(
    models: ModelSettings, *, timeout_seconds: float = 120, progress: bool = True
) -> dict[str, Any]:
    """Run the 20 synthetic development postings through a configured local model."""
    if models.model is None:
        raise ValueError("Configure an installed local model")
    generator = OllamaGenerator(models)
    references = load_synthetic_development()
    run = run_live_extraction(
        references, generator, models.model, timeout_seconds=timeout_seconds, progress=progress
    )
    return {
        "report_version": "1.0",
        "provenance": "synthetic",
        "split": "development",
        "human_review_status": "NOT_REVIEWED",
        "model": models.model,
        "model_digest": run.digest if run.unverified_failures == 0 else None,
        "validated_generation_digest": run.digest,
        "unverified_revision_failures": run.unverified_failures,
        "revision_scope": "All cases"
        if run.unverified_failures == 0
        else "Validated generations only; failed unverified cases remain in pipeline metrics",
        "prompt_version": PROMPT_VERSION,
        "max_output_tokens": 2048,
        "max_attempts": 1,
        "timeout_seconds_per_item": timeout_seconds,
        "platform": platform.system(),
        "architecture": platform.machine(),
        "python": platform.python_version(),
        "observed_device": None,
        "peak_memory_status": "NOT_MEASURED",
        "metrics": score_extractions(references, run.predictions),
        "rejected_evidence_entries": run.rejected_evidence,
        "latency_seconds": {
            "min": min(run.elapsed),
            "median": statistics.median(run.elapsed),
            "max": max(run.elapsed),
            "total": sum(run.elapsed),
        },
        "latency_scope": "Wall time including preflight/load/generation/validation; keep_alive=0",
        "dataset_sha256": hashlib.sha256(
            (default_dataset_dir() / "postings.json").read_bytes()
        ).hexdigest(),
        "implementation_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "limitations": [
            "20 synthetic development templates; no human or holdout quality claim.",
            "Salary, experience, title and location metrics are not measured here.",
            "Prompt versions were developed on these items and on owner development postings.",
            "No NVIDIA or CPU-specific performance measurement.",
        ],
    }


def main() -> None:
    """Run a local development pilot only when explicitly enabled."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument(
        "--output", type=Path, default=Path("data/eval/extraction-development.json")
    )
    arguments = parser.parse_args()
    if not arguments.live:
        parser.error("Real model evaluation requires --live")
    settings = load_settings(arguments.config)
    if settings.models.model is None:
        parser.error("Configure an installed local model")
    report = build_synthetic_report(settings.models)
    arguments.output.parent.mkdir(parents=True, exist_ok=True)
    arguments.output.write_text(
        json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    print(json.dumps(report["metrics"], indent=2))


if __name__ == "__main__":
    main()
