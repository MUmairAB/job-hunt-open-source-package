"""Score students and teacher per item on one owner-labelled split and compare them.

Student inputs are private owner-extraction reports with predicted values.
Teacher inputs are raw outputs validated here with the live extraction parser.
The private output keeps per-item counts; ``--public-output`` keeps aggregates.
"""

import argparse
import hashlib
import json
import os
from pathlib import Path
from typing import Any

from jobcopilot.evaluation.distillation import parse_generation
from jobcopilot.evaluation.distillation_scores import aggregate, paired_bootstrap, score_item
from jobcopilot.evaluation.owner_extraction import (
    load_owner_references,
    prediction_values,
    score_skill_variants,
)


def write_private(path: Path, value: object) -> None:
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as output:
        output.write(json.dumps(value, indent=2, ensure_ascii=False) + "\n")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--packet", type=Path, required=True)
    parser.add_argument("--split", choices=("development", "test"), required=True)
    parser.add_argument("--student", action="append", default=[], metavar="NAME=REPORT")
    parser.add_argument("--teacher", metavar="NAME=OUTPUTS")
    parser.add_argument("--pair", action="append", default=[], metavar="FIRST,SECOND")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--public-output", type=Path)
    arguments = parser.parse_args()
    references, _ = load_owner_references(arguments.packet, arguments.split)
    packet = json.loads(arguments.packet.read_text(encoding="utf-8"))
    job_ids = {item["item_id"]: item["job_id"] for item in packet["items"]}
    systems: dict[str, list[Any]] = {}
    sources: dict[str, dict[str, object]] = {}
    for entry in arguments.student:
        name, _, path = entry.partition("=")
        report = json.loads(Path(path).read_text(encoding="utf-8"))
        if report["split"] != arguments.split:
            raise SystemExit("student_split_mismatch")
        predictions = report["predictions"]
        scores = [
            score_item(reference, predictions.get(reference.identifier)) for reference in references
        ]
        # Per-item counts must reproduce the runner's own aggregate exactly.
        totals = aggregate(scores)
        for key in (
            "failed_items",
            "skill_true_positive",
            "skill_false_positive",
            "skill_false_negative",
        ):
            if totals[key] != report["metrics"][key]:
                raise SystemExit(f"{name}_aggregate_mismatch")
        systems[name] = scores
        sources[name] = {
            "kind": "student",
            "model": report["model"],
            "model_digest": report["model_digest"],
            "report_sha256": hashlib.sha256(Path(path).read_bytes()).hexdigest(),
            "latency_seconds": report["latency_seconds"],
            "secondary_skill_metrics": report["secondary_skill_metrics"],
        }
        # The run record adds the inventory digest and the sampled peak memory.
        run_path = Path(path).with_suffix(".memory.json")
        if run_path.exists():
            run = json.loads(run_path.read_text(encoding="utf-8"))
            if run.get("model_digest_before") != run.get("model_digest_after"):
                raise SystemExit(f"{name}_model_changed_during_run")
            sources[name] |= {
                "inventory_digest": run.get("model_digest_before"),
                "model_server_peak_rss_bytes": run.get("model_server_rss_bytes"),
            }
    if arguments.teacher:
        name, _, path = arguments.teacher.partition("=")
        outputs = {}
        with Path(path).open(encoding="utf-8") as source:
            for line in source:
                record = json.loads(line)
                outputs[record["job_id"]] = record
        scores = []
        extractions: dict[str, object] = {}
        failures = {"length": 0, "invalid": 0}
        for reference in references:
            record = outputs[job_ids[reference.identifier]]
            values = None
            extractions[reference.identifier] = None
            if record["finish_reason"] != "stop":
                failures["length"] += 1
            else:
                try:
                    extraction = parse_generation(reference.text, record["text"])
                    values = prediction_values({reference.identifier: extraction})[
                        reference.identifier
                    ]
                    extractions[reference.identifier] = extraction
                except (ValueError, TypeError, RecursionError):
                    failures["invalid"] += 1
            scores.append(score_item(reference, values))
        systems[name] = scores
        sources[name] = {
            "kind": "teacher",
            "outputs_sha256": hashlib.sha256(Path(path).read_bytes()).hexdigest(),
            "failures": failures,
            # The same secondary scorer the student runner applies to its predictions.
            "secondary_skill_metrics": score_skill_variants(references, extractions),
        }
    result: dict[str, Any] = {
        "split": arguments.split,
        "items": len(references),
        "systems": {name: aggregate(scores) | sources[name] for name, scores in systems.items()},
    }
    if arguments.pair:
        # Each pair resamples the same item indexes, since the seed is fixed.
        result["paired_bootstrap"] = []
        for pair in arguments.pair:
            first, second = pair.split(",")
            result["paired_bootstrap"].append(
                {"first": first, "second": second}
                | paired_bootstrap(systems[first], systems[second])
            )
    private = result | {
        "per_item": {
            name: [score.__dict__ | {"categorical": dict(score.categorical)} for score in scores]
            for name, scores in systems.items()
        }
    }
    write_private(arguments.output, private)
    if arguments.public_output is not None:
        arguments.public_output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
