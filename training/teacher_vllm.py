"""Label distillation prompts with a vLLM teacher on one GPU node.

This runs on the training cluster with model files already downloaded. It writes
raw teacher text only; quote and schema validation run later with the project's
own extraction code. Prompts never include owner labels.

Outputs are appended one chunk at a time. If a job stops at its time limit, the
finished chunks stay, and a later job with the same arguments continues after
them. Metadata is written only when every input is complete.
"""

import argparse
import hashlib
import json
import os
import platform
import time
from collections import Counter
from pathlib import Path
from typing import Any


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    with path.open(encoding="utf-8") as source:
        return [json.loads(line) for line in source if line.strip()]


def finished_lines(target: Path) -> list[dict[str, Any]]:
    """Return the records already written, dropping a last line cut off mid-write."""
    if not target.exists():
        return []
    data = target.read_bytes()
    complete = data[: data.rfind(b"\n") + 1]
    if len(complete) != len(data):
        target.write_bytes(complete)
    return [json.loads(line) for line in complete.decode("utf-8").splitlines() if line.strip()]


def append_jsonl(path: Path, lines: list[dict[str, Any]]) -> None:
    with path.open("a", encoding="utf-8") as output:
        output.write("".join(json.dumps(line, ensure_ascii=False) + "\n" for line in lines))
        output.flush()
        os.fsync(output.fileno())


def structured_output(schema: dict[str, Any]) -> dict[str, Any]:
    """Request schema-constrained decoding with the installed vLLM interface."""
    from vllm import sampling_params

    if hasattr(sampling_params, "StructuredOutputsParams"):
        return {"structured_outputs": sampling_params.StructuredOutputsParams(json=schema)}
    return {"guided_decoding": sampling_params.GuidedDecodingParams(json=schema)}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", type=Path, required=True)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--schema", type=Path, required=True)
    parser.add_argument("--inputs", type=Path, nargs="+", required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--tensor-parallel-size", type=int, default=4)
    parser.add_argument("--max-model-len", type=int, default=16384)
    parser.add_argument("--max-tokens", type=int, default=2048)
    parser.add_argument("--chunk-size", type=int, default=256)
    parser.add_argument("--limit", type=int)
    parser.add_argument(
        "--nccl-all-reduce",
        action="store_true",
        help="Use NCCL instead of vLLM's custom all-reduce kernel across GPUs",
    )
    parser.add_argument(
        "--no-allreduce-fusion",
        action="store_true",
        help="Skip the compiled FlashInfer kernel that fuses all-reduce with RMSNorm",
    )
    parser.add_argument(
        "--compact-json",
        action="store_true",
        help="Allow no whitespace outside JSON strings in constrained output",
    )
    arguments = parser.parse_args()
    if (arguments.output_dir / "metadata.json").exists():
        raise SystemExit("teacher_outputs_complete")
    arguments.output_dir.mkdir(parents=True, exist_ok=True)
    progress = arguments.output_dir / "progress.jsonl"
    job = os.environ.get("SLURM_JOB_ID")

    import vllm
    from vllm import LLM, SamplingParams

    schema = json.loads(arguments.schema.read_text(encoding="utf-8"))
    # vLLM fills only unset pass options with its defaults, so False here holds.
    compilation = (
        {"pass_config": {"fuse_allreduce_rms": False}} if arguments.no_allreduce_fusion else None
    )
    # The grammar backend reads this engine setting, not the per-request one. vLLM
    # accepts it only with a named backend; "auto" already picks xgrammar for this
    # schema.
    structured = (
        {"backend": "xgrammar", "disable_any_whitespace": True} if arguments.compact_json else None
    )
    started = time.time()
    llm = LLM(
        model=str(arguments.model),
        tensor_parallel_size=arguments.tensor_parallel_size,
        max_model_len=arguments.max_model_len,
        seed=0,
        trust_remote_code=False,
        disable_custom_all_reduce=arguments.nccl_all_reduce,
        compilation_config=compilation,
        structured_outputs_config=structured,
        disable_log_stats=False,
    )
    append_jsonl(progress, [{"event": "loaded", "job": job, "load_seconds": time.time() - started}])
    settings = {
        "temperature": 0.0,
        "max_tokens": arguments.max_tokens,
        "seed": 0,
        "structured_output": "json schema",
        "whitespace_outside_strings": not arguments.compact_json,
    }
    parameters = SamplingParams(
        temperature=0.0, max_tokens=arguments.max_tokens, seed=0, **structured_output(schema)
    )
    for path in arguments.inputs:
        records = read_jsonl(path)[: arguments.limit]
        target = arguments.output_dir / path.name.replace(".jsonl", "-teacher.jsonl")
        done = finished_lines(target)
        if [line["id"] for line in done] != [record["id"] for record in records[: len(done)]]:
            raise SystemExit(f"resume_mismatch:{target.name}")
        for start in range(len(done), len(records), arguments.chunk_size):
            chunk = records[start : start + arguments.chunk_size]
            messages = [[{"role": "user", "content": record["prompt"]}] for record in chunk]
            begin = time.time()
            outputs = llm.chat(messages, parameters, use_tqdm=False)
            elapsed = time.time() - begin
            lines = []
            for record, output in zip(chunk, outputs, strict=True):
                completion = output.outputs[0]
                lines.append(
                    {
                        "id": record["id"],
                        "job_id": record["job_id"],
                        "text_sha256": record["text_sha256"],
                        "prompt_sha256": hashlib.sha256(record["prompt"].encode()).hexdigest(),
                        "text": completion.text,
                        "finish_reason": completion.finish_reason,
                        "prompt_tokens": len(output.prompt_token_ids or ()),
                        "completion_tokens": len(completion.token_ids or ()),
                    }
                )
            append_jsonl(target, lines)
            event = {
                "event": "chunk",
                "job": job,
                "input": path.name,
                "start": start,
                "items": len(lines),
                "elapsed_seconds": elapsed,
                "prompt_tokens": sum(line["prompt_tokens"] for line in lines),
                "completion_tokens": sum(line["completion_tokens"] for line in lines),
                "finish_reasons": dict(Counter(line["finish_reason"] for line in lines)),
            }
            append_jsonl(progress, [event])
            print(json.dumps(event), flush=True)

    events = read_jsonl(progress)
    runs = []
    for path in arguments.inputs:
        target = arguments.output_dir / path.name.replace(".jsonl", "-teacher.jsonl")
        lines = finished_lines(target)
        chunks = [event for event in events if event.get("input") == path.name]
        runs.append(
            {
                "input": path.name,
                "input_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                "items": len(lines),
                # Only chunks whose progress record was written are timed.
                "timed_chunks": len(chunks),
                "elapsed_seconds": sum(event["elapsed_seconds"] for event in chunks),
                "completion_tokens": sum(line["completion_tokens"] for line in lines),
                "finish_reasons": dict(Counter(line["finish_reason"] for line in lines)),
                "output": target.name,
                "output_sha256": hashlib.sha256(target.read_bytes()).hexdigest(),
            }
        )
    metadata = {
        "model_path": arguments.model.name,
        "model_revision": arguments.revision,
        "vllm": vllm.__version__,
        "python": platform.python_version(),
        "tensor_parallel_size": arguments.tensor_parallel_size,
        "nccl_all_reduce": arguments.nccl_all_reduce,
        "allreduce_rms_fusion": not arguments.no_allreduce_fusion,
        "max_model_len": arguments.max_model_len,
        "chunk_size": arguments.chunk_size,
        "sampling": settings,
        "schema_sha256": hashlib.sha256(arguments.schema.read_bytes()).hexdigest(),
        "jobs": sorted({event["job"] for event in events if event.get("job")}),
        "load_seconds": [event["load_seconds"] for event in events if event["event"] == "loaded"],
        "runs": runs,
    }
    (arguments.output_dir / "metadata.json").write_text(json.dumps(metadata, indent=2))


if __name__ == "__main__":
    main()
