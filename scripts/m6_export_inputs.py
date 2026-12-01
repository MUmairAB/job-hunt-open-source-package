"""Write private teacher inputs: pool prompts and evaluation prompts without labels."""

import argparse
import hashlib
import json
import os
from pathlib import Path

from jobcopilot.evaluation.distillation import build_pool, load_held_out, render_extraction_prompt
from jobcopilot.extract.extractor import PROMPT_VERSION, generation_schema

ROOT = Path(__file__).resolve().parents[1]


def write_bytes(path: Path, data: bytes) -> str:
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "wb") as output:
        output.write(data)
    return hashlib.sha256(data).hexdigest()


def write_private(path: Path, lines: list[dict[str, object]]) -> str:
    return write_bytes(
        path, "".join(json.dumps(line, ensure_ascii=False) + "\n" for line in lines).encode()
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, required=True)
    parser.add_argument("--packet", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    arguments = parser.parse_args()
    arguments.output.mkdir(mode=0o700, parents=True, exist_ok=False)
    held = load_held_out(arguments.packet)
    records, manifest = build_pool(arguments.database, held)
    files: dict[str, str] = {}
    for subset in ("train", "validation"):
        files[f"{subset}.jsonl"] = write_private(
            arguments.output / f"{subset}.jsonl",
            [
                {
                    "id": f"JOB-{record.job_id}",
                    "job_id": record.job_id,
                    "text_sha256": record.text_sha256,
                    "prompt": render_extraction_prompt(record.text),
                }
                for record in records
                if record.subset == subset
            ],
        )
    files["evaluation.jsonl"] = write_private(
        arguments.output / "evaluation.jsonl",
        [
            {
                "id": f"EVAL-{posting.job_id}",
                "job_id": posting.job_id,
                "split": posting.split,
                "text_sha256": posting.text_sha256,
                "prompt": render_extraction_prompt(posting.text),
            }
            for posting in held
        ],
    )
    schema = json.dumps(generation_schema(), ensure_ascii=False) + "\n"
    files["schema.json"] = write_bytes(arguments.output / "schema.json", schema.encode())
    extractor = ROOT / "src/jobcopilot/extract/extractor.py"
    summary = manifest | {
        "prompt_version": PROMPT_VERSION,
        "extractor_sha256": hashlib.sha256(extractor.read_bytes()).hexdigest(),
        "files_sha256": files,
        "evaluation_postings": len(held),
        "labels_exported": False,
    }
    write_bytes(arguments.output / "manifest.json", json.dumps(summary, indent=2).encode())
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
