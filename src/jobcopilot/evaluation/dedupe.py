"""Load synthetic dedupe references and score explicit pair predictions."""

from collections.abc import Mapping
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, model_validator

from jobcopilot.evaluation.validation import default_dataset_dir
from jobcopilot.ingest.normalize import company_match_key

Split = Literal["development", "test"]


class DedupeRecord(BaseModel):
    """Describe a synthetic source snapshot without reference labels."""

    model_config = ConfigDict(extra="forbid", strict=True, revalidate_instances="always")
    record_id: str = Field(min_length=1)
    group_id: str = Field(min_length=1)
    company: str = Field(min_length=1)
    title: str = Field(min_length=1)
    location: str = Field(min_length=1)
    url: str
    requisition_id: str | None
    description: str = Field(min_length=1)


class DedupePair(BaseModel):
    """Store an evaluator-only duplicate judgment and its rationale."""

    model_config = ConfigDict(extra="forbid", strict=True, revalidate_instances="always")
    pair_id: str = Field(min_length=1)
    group_id: str = Field(min_length=1)
    split: Split
    left_record_id: str
    right_record_id: str
    duplicate: bool
    scenario: str = Field(min_length=1)
    rationale: str = Field(min_length=1)


class DedupeDataset(BaseModel):
    """Validate pair coverage and prevent connected records crossing splits."""

    model_config = ConfigDict(extra="forbid", strict=True, revalidate_instances="always")
    version: Literal["1.0"]
    provenance: Literal["synthetic"]
    review_status: Literal["NOT_REVIEWED"]
    reviewer_id: None
    records: list[DedupeRecord]
    pairs: list[DedupePair]

    @model_validator(mode="after")
    def validate_integrity(self) -> "DedupeDataset":
        """Reject invalid references, duplicate pairs and split leakage."""
        if len(self.pairs) != 100:
            raise ValueError("Expected 100 labelled pairs")
        records = {record.record_id: record for record in self.records}
        if len(records) != len(self.records):
            raise ValueError("Duplicate record IDs")
        if len({pair.pair_id for pair in self.pairs}) != len(self.pairs):
            raise ValueError("Duplicate pair IDs")
        groups: dict[str, str] = {}
        identities: dict[tuple[str, ...], str] = {}
        pair_keys: set[frozenset[str]] = set()
        used: set[str] = set()
        for pair in self.pairs:
            keys = frozenset((pair.left_record_id, pair.right_record_id))
            if len(keys) != 2 or keys in pair_keys:
                raise ValueError("Repeated or self pair")
            pair_keys.add(keys)
            if groups.setdefault(pair.group_id, pair.split) != pair.split:
                raise ValueError("Group crosses splits")
            for record_id in keys:
                if record_id not in records:
                    raise ValueError("Unknown record reference")
                record = records[record_id]
                if record.group_id != pair.group_id:
                    raise ValueError("Connected record has conflicting group")
                used.add(record_id)
                parsed = urlsplit(record.url)
                if (
                    parsed.scheme != "https"
                    or not (parsed.hostname or "").endswith((".example", ".invalid"))
                    or parsed.username is not None
                    or parsed.password is not None
                    or parsed.port not in (None, 443)
                ):
                    raise ValueError("Expected reserved HTTPS fixture URL")
                fingerprints: list[tuple[str, ...]] = [
                    ("url", record.url.split("?")[0].split("#")[0]),
                    ("description", record.description),
                ]
                if record.requisition_id:
                    fingerprints.append(
                        ("requisition", company_match_key(record.company), record.requisition_id)
                    )
                for fingerprint in fingerprints:
                    if identities.setdefault(fingerprint, pair.split) != pair.split:
                        raise ValueError("Posting identity crosses splits")
        if used != set(records):
            raise ValueError("Unreferenced records")
        if set(groups.values()) != {"development", "test"}:
            raise ValueError("Development and test splits required")
        if {pair.duplicate for pair in self.pairs} != {True, False}:
            raise ValueError("Positive and negative labels required")
        return self


def load_dedupe_dataset(path: Path | None = None) -> DedupeDataset:
    """Load validated references from a source checkout or installed wheel."""
    source = path if path is not None else default_dataset_dir() / "dedupe.json"
    return DedupeDataset.model_validate_json(source.read_text(encoding="utf-8"))


class DedupeScore(BaseModel):
    """Report confusion counts and conservative error-inclusive metrics."""

    total: int
    true_positive: int
    false_positive: int
    true_negative: int
    false_negative: int
    missing_predictions: int
    invalid_predictions: int
    precision: float
    recall: float
    f1: float


def evaluate_dedupe(
    dataset: DedupeDataset,
    predictions: Mapping[str, object],
    split: Split | None = None,
) -> DedupeScore:
    """Score booleans while retaining missing and invalid predictions as errors."""
    dataset = DedupeDataset.model_validate(dataset)
    if split is not None and split not in {"development", "test"}:
        raise ValueError("Unknown split")
    pairs = [pair for pair in dataset.pairs if split is None or pair.split == split]
    if set(predictions) - {pair.pair_id for pair in pairs}:
        raise ValueError("Unknown or out-of-split prediction IDs")
    true_positive = false_positive = true_negative = false_negative = 0
    missing = invalid = 0
    for pair in pairs:
        if pair.pair_id not in predictions:
            missing += 1
            continue
        prediction = predictions[pair.pair_id]
        if type(prediction) is not bool:
            invalid += 1
        elif prediction and pair.duplicate:
            true_positive += 1
        elif prediction:
            false_positive += 1
        elif pair.duplicate:
            false_negative += 1
        else:
            true_negative += 1
    errors = missing + invalid
    precision_denominator = true_positive + false_positive + errors
    recall_denominator = true_positive + false_negative + errors
    precision = true_positive / precision_denominator if precision_denominator else 0.0
    recall = true_positive / recall_denominator if recall_denominator else 0.0
    return DedupeScore(
        total=len(pairs),
        true_positive=true_positive,
        false_positive=false_positive,
        true_negative=true_negative,
        false_negative=false_negative,
        missing_predictions=missing,
        invalid_predictions=invalid,
        precision=precision,
        recall=recall,
        f1=2 * precision * recall / (precision + recall) if precision + recall else 0.0,
    )
