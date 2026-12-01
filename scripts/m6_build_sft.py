"""Validate teacher outputs locally and write private training examples."""

import argparse
import hashlib
import json
import os
from collections import Counter
from pathlib import Path

from jobcopilot.evaluation.distillation import build_pool, load_held_out, teacher_target


def read_jsonl(path: Path) -> list[dict[str, object]]:
    with path.open(encoding="utf-8") as source:
        return [json.loads(line) for line in source if line.strip()]


def write_private(path: Path, lines: list[dict[str, object]]) -> str:
    data = "".join(json.dumps(line, ensure_ascii=False) + "\n" for line in lines).encode()
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "wb") as output:
        output.write(data)
    return hashlib.sha256(data).hexdigest()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inputs", type=Path, required=True)
    parser.add_argument("--teacher", type=Path, required=True)
    parser.add_argument("--database", type=Path, required=True)
    parser.add_argument("--packet", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    arguments = parser.parse_args()
    exported = json.loads((arguments.inputs / "manifest.json").read_text())
    held = load_held_out(arguments.packet)
    records, manifest = build_pool(arguments.database, held)
    if manifest["pool_job_ids_sha256"] != exported["pool_job_ids_sha256"]:
        raise SystemExit("pool_changed_since_export")
    descriptions = {record.job_id: record for record in records}
    held_ids = {posting.job_id for posting in held}
    held_hashes = {posting.text_sha256 for posting in held}
    arguments.output.mkdir(mode=0o700, parents=True, exist_ok=False)
    summary: dict[str, object] = {"pool_job_ids_sha256": exported["pool_job_ids_sha256"]}
    for subset in ("train", "validation"):
        inputs = {line["id"]: line for line in read_jsonl(arguments.inputs / f"{subset}.jsonl")}
        outputs = read_jsonl(arguments.teacher / f"{subset}-teacher.jsonl")
        if {line["id"] for line in outputs} != set(inputs) or len(outputs) != len(inputs):
            raise SystemExit(f"{subset}_teacher_membership")
        reasons: Counter[str] = Counter()
        rejected_entries = 0
        examples = []
        for output in outputs:
            source = inputs[output["id"]]
            record = descriptions[int(str(source["job_id"]))]
            prompt = str(source["prompt"])
            if (
                output["prompt_sha256"] != hashlib.sha256(prompt.encode()).hexdigest()
                or record.text_sha256 != source["text_sha256"]
            ):
                raise SystemExit("teacher_input_mismatch")
            # A training example must never be an evaluation posting.
            if record.job_id in held_ids or record.text_sha256 in held_hashes:
                raise SystemExit("evaluation_posting_in_training")
            target, reason, rejected = teacher_target(
                record.text,
                str(output["text"]),
                output.get("finish_reason"),  # type: ignore[arg-type]
            )
            rejected_entries += rejected
            if target is None:
                reasons[str(reason)] += 1
                continue
            examples.append(
                {"id": output["id"], "job_id": record.job_id, "prompt": prompt, "target": target}
            )
        summary[subset] = {
            "teacher_outputs": len(outputs),
            "examples": len(examples),
            "excluded": dict(sorted(reasons.items())),
            "rejected_entries_dropped": rejected_entries,
            "sha256": write_private(arguments.output / f"sft-{subset}.jsonl", examples),
        }
    teacher_metadata = arguments.teacher / "metadata.json"
    summary["teacher_metadata_sha256"] = hashlib.sha256(teacher_metadata.read_bytes()).hexdigest()
    descriptor = os.open(
        arguments.output / "manifest.json", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600
    )
    with os.fdopen(descriptor, "w", encoding="utf-8") as output_file:
        output_file.write(json.dumps(summary, indent=2) + "\n")
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
