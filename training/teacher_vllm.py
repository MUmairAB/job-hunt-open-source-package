"""Label distillation prompts with a vLLM teacher on one GPU node.

This runs on the training cluster with model files already downloaded. It writes
raw teacher text only; quote and schema validation run later with the project's
own extraction code. Prompts never include owner labels.
"""

import argparse
import hashlib
import json
import platform
import time
from pathlib import Path
from typing import Any


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    with path.open(encoding="utf-8") as source:
        return [json.loads(line) for line in source if line.strip()]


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
    arguments = parser.parse_args()
    arguments.output_dir.mkdir(parents=True, exist_ok=False)

    import vllm
    from vllm import LLM, SamplingParams

    schema = json.loads(arguments.schema.read_text(encoding="utf-8"))
    # vLLM fills only unset pass options with its defaults, so False here holds.
    compilation = (
        {"pass_config": {"fuse_allreduce_rms": False}} if arguments.no_allreduce_fusion else None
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
    )
    loaded = time.time()
    settings = {
        "temperature": 0.0,
        "max_tokens": arguments.max_tokens,
        "seed": 0,
        "structured_output": "json schema",
    }
    parameters = SamplingParams(
        temperature=0.0, max_tokens=arguments.max_tokens, seed=0, **structured_output(schema)
    )
    runs = []
    for path in arguments.inputs:
        records = read_jsonl(path)[: arguments.limit]
        messages = [[{"role": "user", "content": record["prompt"]}] for record in records]
        begin = time.time()
        outputs = llm.chat(messages, parameters, use_tqdm=False)
        elapsed = time.time() - begin
        lines = []
        for record, output in zip(records, outputs, strict=True):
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
        target = arguments.output_dir / path.name.replace(".jsonl", "-teacher.jsonl")
        target.write_text(
            "".join(json.dumps(line, ensure_ascii=False) + "\n" for line in lines), encoding="utf-8"
        )
        runs.append(
            {
                "input": path.name,
                "input_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                "items": len(lines),
                "elapsed_seconds": elapsed,
                "completion_tokens": sum(line["completion_tokens"] for line in lines),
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
        "sampling": settings,
        "schema_sha256": hashlib.sha256(arguments.schema.read_bytes()).hexdigest(),
        "load_seconds": loaded - started,
        "runs": runs,
    }
    (arguments.output_dir / "metadata.json").write_text(json.dumps(metadata, indent=2))


if __name__ == "__main__":
    main()
