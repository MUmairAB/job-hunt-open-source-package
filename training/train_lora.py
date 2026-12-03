"""Fine-tune a LoRA adapter on validated teacher targets with fixed settings.

This runs on the training cluster. The only selection is the epoch with the
lower loss on the pool's validation subset; no owner data is read.
"""

import argparse
import hashlib
import json
import platform
from pathlib import Path
from typing import Any


def read_examples(path: Path) -> list[dict[str, Any]]:
    with path.open(encoding="utf-8") as source:
        return [json.loads(line) for line in source if line.strip()]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", type=Path, required=True)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--train", type=Path, required=True)
    parser.add_argument("--validation", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--max-length", type=int, default=12288)
    arguments = parser.parse_args()
    arguments.output_dir.mkdir(parents=True, exist_ok=False)

    import peft
    import torch
    import transformers
    import trl
    from datasets import Dataset
    from peft import LoraConfig
    from transformers import AutoTokenizer
    from trl import SFTConfig, SFTTrainer

    tokenizer = AutoTokenizer.from_pretrained(arguments.model)
    excluded: dict[str, int] = {}
    datasets: dict[str, Dataset] = {}
    for name, path in (("train", arguments.train), ("validation", arguments.validation)):
        rows = []
        for example in read_examples(path):
            prompt = [{"role": "user", "content": example["prompt"]}]
            completion = [{"role": "assistant", "content": example["target"]}]
            length = len(tokenizer.apply_chat_template(prompt + completion, tokenize=True))
            if length > arguments.max_length:
                excluded[name] = excluded.get(name, 0) + 1
                continue
            rows.append({"prompt": prompt, "completion": completion})
        datasets[name] = Dataset.from_list(rows)

    config = SFTConfig(
        output_dir=str(arguments.output_dir / "checkpoints"),
        num_train_epochs=2,
        learning_rate=1e-4,
        lr_scheduler_type="cosine",
        # Transformers 5 reads a value below 1 as a fraction of all steps.
        warmup_steps=0.03,
        per_device_train_batch_size=1,
        per_device_eval_batch_size=1,
        gradient_accumulation_steps=16,
        gradient_checkpointing=True,
        bf16=True,
        max_length=arguments.max_length,
        completion_only_loss=True,
        packing=False,
        eval_strategy="epoch",
        save_strategy="epoch",
        load_best_model_at_end=True,
        metric_for_best_model="eval_loss",
        greater_is_better=False,
        logging_steps=10,
        seed=20261201,
        data_seed=20261201,
        report_to="none",
    )
    lora = LoraConfig(
        r=16, lora_alpha=32, lora_dropout=0.05, target_modules="all-linear", task_type="CAUSAL_LM"
    )
    trainer = SFTTrainer(
        model=str(arguments.model),
        args=config,
        train_dataset=datasets["train"],
        eval_dataset=datasets["validation"],
        processing_class=tokenizer,
        peft_config=lora,
    )
    trainer.train()
    selected = arguments.output_dir / "selected-adapter"
    trainer.model.save_pretrained(selected)
    files = sorted(path for path in selected.rglob("*") if path.is_file())
    metadata = {
        "base_model_revision": arguments.revision,
        "train_sha256": hashlib.sha256(arguments.train.read_bytes()).hexdigest(),
        "validation_sha256": hashlib.sha256(arguments.validation.read_bytes()).hexdigest(),
        "examples": {name: len(dataset) for name, dataset in datasets.items()},
        "excluded_over_length": excluded,
        "best_checkpoint": trainer.state.best_model_checkpoint,
        "best_eval_loss": trainer.state.best_metric,
        "log_history": trainer.state.log_history,
        "settings": config.to_dict() | {"lora": lora.to_dict()},
        "adapter_sha256": {
            path.relative_to(selected).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in files
        },
        "versions": {
            "python": platform.python_version(),
            "torch": torch.__version__,
            "transformers": transformers.__version__,
            "peft": peft.__version__,
            "trl": trl.__version__,
        },
    }
    (arguments.output_dir / "metadata.json").write_text(
        json.dumps(metadata, indent=2, default=str), encoding="utf-8"
    )


if __name__ == "__main__":
    main()
