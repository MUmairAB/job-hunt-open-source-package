"""Build leakage-audited distillation inputs from collected public postings.

Only posting text, company names and split membership are read from the owner
packet. Owner labels never enter the pool, the prompts or the teacher inputs.
"""

import hashlib
import json
import re
import sqlite3
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from jobcopilot.extract.extractor import (
    EXTRACTION_INSTRUCTIONS,
    MAX_DESCRIPTION_CHARACTERS,
    UNTRUSTED_SOURCE_MARKER,
    _reject_constant,
    _resolve_spans,
    _unique_object,
    generation_schema,
)
from jobcopilot.extract.schema import Extraction, validate_extraction
from jobcopilot.ingest.normalize import company_match_key

POOL_VERSION = "distillation-pool-v1"
SHINGLE_WORDS = 5
NEAR_DUPLICATE_JACCARD = 0.5
MIN_DESCRIPTION_CHARACTERS = 200
VALIDATION_PER_THOUSAND = 50
Split = Literal["development", "test"]


@dataclass(frozen=True)
class HeldOutPosting:
    """Carry what exclusion needs from one evaluation item, never its labels."""

    job_id: int
    company: str
    split: Split
    text: str
    text_sha256: str


@dataclass(frozen=True)
class PoolRecord:
    """Keep one training posting with its source identity."""

    job_id: int
    company: str
    title: str
    text: str
    text_sha256: str
    subset: Literal["train", "validation"]


def render_extraction_prompt(description: str) -> str:
    """Return the exact prompt that local extraction sends for one description."""
    return (
        EXTRACTION_INSTRUCTIONS
        + "\nOUTPUT SCHEMA (trusted):\n"
        + json.dumps(generation_schema(), ensure_ascii=False)
        + UNTRUSTED_SOURCE_MARKER
        + json.dumps({"trust": "untrusted", "description": description}, ensure_ascii=False)
    )


def load_held_out(packet_path: Path) -> tuple[HeldOutPosting, ...]:
    """Read posting text and split from an approved packet, verifying each text hash."""
    packet = json.loads(packet_path.read_text(encoding="utf-8"))
    if packet.get("split_review_status") != "APPROVED":
        raise ValueError("held_out_split_not_approved")
    postings = []
    for item in packet["items"]:
        text = item["source_text"]
        if hashlib.sha256(text.encode("utf-8")).hexdigest() != item["source_text_sha256"]:
            raise ValueError("held_out_text_hash_mismatch")
        if item["split"] not in {"development", "test"}:
            raise ValueError("held_out_split_unknown")
        postings.append(
            HeldOutPosting(
                int(item["job_id"]),
                item["company"],
                item["split"],
                text,
                item["source_text_sha256"],
            )
        )
    if len({posting.job_id for posting in postings}) != len(postings):
        raise ValueError("held_out_duplicate_job")
    return tuple(postings)


def _normalized(text: str) -> str:
    return " ".join(re.findall(r"\w+", text.casefold()))


def _shingles(text: str) -> frozenset[str]:
    words = _normalized(text).split()
    return frozenset(
        " ".join(words[index : index + SHINGLE_WORDS])
        for index in range(max(1, len(words) - SHINGLE_WORDS + 1))
    )


def _jaccard(left: frozenset[str], right: frozenset[str]) -> float:
    return len(left & right) / len(left | right) if left and right else 0.0


def _subset(job_id: int) -> Literal["train", "validation"]:
    digest = hashlib.sha256(f"{POOL_VERSION}:{job_id}".encode()).digest()
    return (
        "validation"
        if int.from_bytes(digest[:4], "big") % 1000 < VALIDATION_PER_THOUSAND
        else "train"
    )


def build_pool(
    database: Path, held_out: Iterable[HeldOutPosting]
) -> tuple[tuple[PoolRecord, ...], dict[str, object]]:
    """Select training postings and count every exclusion by its first matching reason."""
    held = tuple(held_out)
    held_ids = {posting.job_id for posting in held}
    test_companies = {
        company_match_key(posting.company) for posting in held if posting.split == "test"
    }
    held_texts = {
        hashlib.sha256(_normalized(posting.text).encode()).hexdigest() for posting in held
    }
    held_shingles = [_shingles(posting.text) for posting in held]
    held_titles: set[tuple[str, str]] = set()
    connection = sqlite3.connect(f"file:{database}?mode=ro", uri=True)
    try:
        for posting in held:
            row = connection.execute(
                "SELECT title FROM jobs WHERE id = ?", (posting.job_id,)
            ).fetchone()
            if row is None:
                raise ValueError("held_out_job_missing")
            held_titles.add((company_match_key(posting.company), _normalized(row[0])))
        rows = connection.execute(
            "SELECT j.id, j.title, j.description_text, c.name FROM jobs j "
            "JOIN companies c ON c.id = j.company_id ORDER BY j.id"
        ).fetchall()
    finally:
        connection.close()
    exclusions: Counter[str] = Counter()
    records = []
    for job_id, title, text, company in rows:
        key = company_match_key(company)
        if job_id in held_ids:
            reason = "held_out_job"
        elif key in test_companies:
            reason = "test_company"
        elif not text or not MIN_DESCRIPTION_CHARACTERS <= len(text) <= MAX_DESCRIPTION_CHARACTERS:
            reason = "description_length"
        elif hashlib.sha256(_normalized(text).encode()).hexdigest() in held_texts:
            reason = "duplicate_text"
        elif (key, _normalized(title)) in held_titles:
            reason = "same_company_title"
        elif any(
            _jaccard(shingles, item) >= NEAR_DUPLICATE_JACCARD
            for shingles in (_shingles(text),)
            for item in held_shingles
        ):
            reason = "near_duplicate_text"
        else:
            records.append(
                PoolRecord(
                    job_id,
                    company,
                    title,
                    text,
                    hashlib.sha256(text.encode("utf-8")).hexdigest(),
                    _subset(job_id),
                )
            )
            continue
        exclusions[reason] += 1
    pool_ids = json.dumps([record.job_id for record in records]).encode()
    manifest: dict[str, object] = {
        "pool_version": POOL_VERSION,
        "source_postings": len(rows),
        "held_out_postings": len(held),
        "held_out_job_ids_sha256": hashlib.sha256(
            json.dumps(sorted(held_ids)).encode()
        ).hexdigest(),
        "excluded": dict(sorted(exclusions.items())),
        "pool_postings": len(records),
        "train_postings": sum(record.subset == "train" for record in records),
        "validation_postings": sum(record.subset == "validation" for record in records),
        "pool_companies": len({company_match_key(record.company) for record in records}),
        "pool_job_ids_sha256": hashlib.sha256(pool_ids).hexdigest(),
        "rules": {
            "test_companies": "every posting from a test-split company",
            "near_duplicate_jaccard": NEAR_DUPLICATE_JACCARD,
            "shingle_words": SHINGLE_WORDS,
            "validation_per_thousand": VALIDATION_PER_THOUSAND,
        },
    }
    return tuple(records), manifest


def generation_target(extraction: Extraction) -> str:
    """Serialize a validated extraction in the quote-only form the model must produce."""

    def quotes_only(value: object) -> object:
        if isinstance(value, dict):
            return {
                key: (
                    {"quote": item["quote"]}
                    if key == "span" and isinstance(item, dict)
                    else quotes_only(item)
                )
                for key, item in value.items()
            }
        if isinstance(value, list):
            return [quotes_only(item) for item in value]
        return value

    return json.dumps(quotes_only(extraction.model_dump(mode="json")), ensure_ascii=False)


def parse_generation(description: str, text: str, rejected: list[str] | None = None) -> Extraction:
    """Validate raw model text exactly as live extraction does."""
    output = json.loads(text, object_pairs_hook=_unique_object, parse_constant=_reject_constant)
    return validate_extraction(description, _resolve_spans(description, output, rejected))


def teacher_target(
    description: str, text: str, finish_reason: str | None
) -> tuple[str | None, str | None, int]:
    """Return a training target, or the reason a teacher output is excluded."""
    if finish_reason != "stop":
        return None, "unfinished_output", 0
    rejected: list[str] = []
    try:
        extraction = parse_generation(description, text, rejected)
    except (ValueError, TypeError, RecursionError):
        return None, "invalid_output", 0
    target = generation_target(extraction)
    # The target must reproduce the same validated extraction through live parsing.
    if parse_generation(description, target) != extraction:
        return None, "target_round_trip", len(rejected)
    return target, None, len(rejected)
