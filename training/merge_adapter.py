"""Merge the selected LoRA adapter into the base weights for conversion.

The pinned Ollama release refuses LoRA adapters, so the fine-tuned student is
deployed as merged weights. The merge runs in float32 and is saved in bf16.
Every non-weight file (configuration, tokenizer, chat template) is copied from
the base model, so the merged checkpoint differs from the base only in weights.
"""

import argparse
import hashlib
import json
import shutil
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", type=Path, required=True)
    parser.add_argument("--adapter", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    arguments = parser.parse_args()
    arguments.output_dir.mkdir(parents=True, exist_ok=False)

    import peft
    import torch
    import transformers
    from peft import PeftModel
    from transformers import AutoModelForCausalLM

    base = AutoModelForCausalLM.from_pretrained(arguments.model, dtype=torch.float32)
    merged = PeftModel.from_pretrained(base, arguments.adapter).merge_and_unload()
    merged.to(torch.bfloat16).save_pretrained(arguments.output_dir)
    copied = []
    for path in sorted(arguments.model.iterdir()):
        if path.is_file() and not path.name.endswith((".safetensors", ".safetensors.index.json")):
            shutil.copy2(path, arguments.output_dir / path.name)
            copied.append(path.name)
    adapter_files = sorted(path for path in arguments.adapter.rglob("*") if path.is_file())
    record = {
        "merge_dtype": "float32",
        "saved_dtype": "bfloat16",
        "copied_from_base": copied,
        "adapter_sha256": {
            path.relative_to(arguments.adapter).as_posix(): hashlib.sha256(
                path.read_bytes()
            ).hexdigest()
            for path in adapter_files
        },
        "versions": {
            "torch": torch.__version__,
            "transformers": transformers.__version__,
            "peft": peft.__version__,
        },
    }
    (arguments.output_dir.parent / "merge.json").write_text(json.dumps(record, indent=2) + "\n")


if __name__ == "__main__":
    main()
