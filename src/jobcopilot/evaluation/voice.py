"""Score fixed speech references without exposing them to recognition adapters."""

import json
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from jobcopilot.evaluation.validation import default_dataset_dir


def tokens(text: str) -> list[str]:
    """Normalize case and punctuation consistently for all recognizers."""
    return re.findall(r"[^\W_]+", text.casefold(), flags=re.UNICODE)


def word_errors(reference: list[str], prediction: list[str]) -> int:
    """Count word insertions, deletions and substitutions by edit distance."""
    previous = list(range(len(prediction) + 1))
    for row, expected in enumerate(reference, 1):
        current = [row]
        for column, actual in enumerate(prediction, 1):
            current.append(
                min(
                    current[-1] + 1,
                    previous[column] + 1,
                    previous[column - 1] + (actual != expected),
                )
            )
        previous = current
    return previous[-1]


def load_voice_dataset(path: Path | None = None) -> dict[str, Any]:
    """Load the frozen synthetic command references and validate grouped splits."""
    data: dict[str, Any] = json.loads(
        (path or default_dataset_dir() / "voice.json").read_text(encoding="utf-8")
    )
    groups: dict[str, set[str]] = {}
    ids = set()
    for item in data["items"]:
        if item["id"] in ids or item["split"] not in ("development", "test"):
            raise ValueError("Voice IDs must be unique and splits known")
        ids.add(item["id"])
        groups.setdefault(item["group"], set()).add(item["split"])
        if not tokens(item["reference_text"]):
            raise ValueError("Reference text must contain words")
    if len(ids) != 30 or any(len(splits) != 1 for splits in groups.values()):
        raise ValueError("Require 30 commands with disjoint family groups")
    return data


def score_transcripts(
    predictions: Mapping[str, str | None], *, split: str, path: Path | None = None
) -> dict[str, object]:
    """Count missing predictions as failures and deletions; retain all denominators."""
    if split not in ("development", "test"):
        raise ValueError("Select development or test")
    items = [item for item in load_voice_dataset(path)["items"] if item["split"] == split]
    errors = words = matched_terms = term_count = failures = 0
    for item in items:
        prediction = predictions.get(item["id"])
        failures += not bool(prediction and prediction.strip())
        actual = tokens(prediction or "")
        expected = tokens(item["reference_text"])
        words += len(expected)
        errors += word_errors(expected, actual)
        for term in item["key_terms"]:
            term_tokens = tokens(term)
            term_count += 1
            matched_terms += any(
                actual[index : index + len(term_tokens)] == term_tokens
                for index in range(len(actual) - len(term_tokens) + 1)
            )
    return {
        "schema_version": "1.0",
        "split": split,
        "items": len(items),
        "failures": failures,
        "word_errors": errors,
        "reference_words": words,
        "wer": errors / words,
        "key_terms_matched": matched_terms,
        "key_terms_total": term_count,
        "key_term_recall": matched_terms / term_count if term_count else None,
        "task_parity": None,
        "latency_seconds": None,
        "peak_memory": None,
        "human_review": "NOT_REVIEWED",
        "scope": "Synthetic transcript scoring; no hardware or task-parity measurement",
    }
