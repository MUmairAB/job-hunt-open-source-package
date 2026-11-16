"""Scan bounded stored-job pairs for optional local description review proposals."""

import hashlib
import json
import math
import re
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass
from itertools import combinations
from typing import Literal, Self
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, model_validator

from jobcopilot.ingest.matching import MatchingRecord, decide_duplicate
from jobcopilot.ingest.normalize import company_match_key
from jobcopilot.llm.embeddings import Embedding, EmbeddingModel, OllamaEmbedder
from jobcopilot.match.similarity import EmbeddingCache
from jobcopilot.sources.identity import employer_requisition_id

METHOD_VERSION: Literal["description-cosine-candidates-v1"] = "description-cosine-candidates-v1"
CONFLICT_REASONS = frozenset(
    {"company_identity_conflict", "provider_identity_conflict", "employer_requisition_conflict"}
)
MAX_DESCRIPTION_BYTES = 199_000
MAX_SOURCE_LINKS = 256


class SimilarityScanError(ValueError):
    """Report failed scan boundaries without exposing imported text or model errors."""


class DescriptionCandidate(BaseModel):
    """Record an unconfirmed pair with source and model provenance."""

    model_config = ConfigDict(
        extra="forbid", frozen=True, strict=True, revalidate_instances="always"
    )
    job_id: int = Field(gt=0)
    other_job_id: int = Field(gt=0)
    left_fingerprint: str = Field(pattern=r"^[a-f0-9]{64}$")
    right_fingerprint: str = Field(pattern=r"^[a-f0-9]{64}$")
    score: float = Field(ge=0, le=1, allow_inf_nan=False)
    threshold: float = Field(ge=0, le=1, allow_inf_nan=False)
    model_name: str = Field(min_length=1, max_length=256)
    model_revision: str = Field(pattern=r"^[a-f0-9]{64}$")
    embedding_context: int = Field(ge=128, le=131_072)
    method_version: Literal["description-cosine-candidates-v1"] = METHOD_VERSION
    reason: Literal["description_similarity_requires_review"] = (
        "description_similarity_requires_review"
    )

    @model_validator(mode="after")
    def check_pair(self) -> Self:
        """Require an ordered pair whose score meets its stated threshold."""
        if self.job_id >= self.other_job_id or self.score < self.threshold:
            raise ValueError("Invalid description proposal pair or score")
        if not self.model_name.strip():
            raise ValueError("A model name is required")
        return self


@dataclass(frozen=True)
class DescriptionScan:
    proposals: tuple[DescriptionCandidate, ...]
    jobs_scanned: int
    pairs_considered: int
    pairs_vetoed: int
    pairs_scored: int
    model_name: str | None
    model_revision: str | None
    embedding_context: int | None
    threshold: float
    threshold_status: str = "UNMEASURED"
    method_version: str = METHOD_VERSION


@dataclass(frozen=True)
class _Snapshot:
    job_id: int
    company: str
    description: str
    fingerprint: str
    records: tuple[MatchingRecord, ...]


def _snapshot(connection: sqlite3.Connection, job_id: int) -> _Snapshot:
    row = connection.execute(
        "SELECT companies.name, jobs.title, jobs.location, jobs.url_canonical, "
        "jobs.description_text, jobs.status FROM jobs "
        "JOIN companies ON companies.id = jobs.company_id WHERE jobs.id = ?",
        (job_id,),
    ).fetchone()
    if row is None:
        raise SimilarityScanError("A selected job is missing")
    links = connection.execute(
        "SELECT source, source_id, content_hash, payload_json FROM ("
        "SELECT r.source, r.source_id, r.content_hash, r.payload_json, "
        "ROW_NUMBER() OVER (PARTITION BY r.source, r.source_id "
        "ORDER BY r.fetched_at DESC, r.id DESC) AS position "
        "FROM raw_postings r JOIN job_sources s ON s.raw_posting_id = r.id "
        "WHERE s.job_id = ?) WHERE position = 1 ORDER BY source, source_id LIMIT ?",
        (job_id, MAX_SOURCE_LINKS + 1),
    ).fetchall()
    if not links or len(links) > MAX_SOURCE_LINKS:
        raise SimilarityScanError("Selected jobs require bounded source provenance")
    records = []
    try:
        if len(row[4].encode("utf-8")) > MAX_DESCRIPTION_BYTES:
            raise ValueError("Oversized description")
        identities = []
        for source, source_id, content_hash, payload_json in links:
            envelope = json.loads(payload_json)
            original = envelope["original_payload_json"]
            if not isinstance(original, str) or not isinstance(json.loads(original), dict):
                raise ValueError("Invalid source provenance")
            records.append(
                MatchingRecord(
                    company=row[0],
                    title=row[1],
                    location=row[2] or None,
                    url=row[3],
                    description=row[4],
                    source=source,
                    provider_id=None if source == "paste" else source_id,
                    employer_requisition_id=employer_requisition_id(source, original),
                )
            )
            identities.append(
                [
                    source,
                    source_id,
                    content_hash,
                    hashlib.sha256(payload_json.encode("utf-8")).hexdigest(),
                ]
            )
        content = {"job_id": job_id, "facts": list(row), "source_snapshots": identities}
        fingerprint = hashlib.sha256(
            json.dumps(
                content,
                ensure_ascii=False,
                sort_keys=True,
                allow_nan=False,
            ).encode("utf-8")
        ).hexdigest()
    except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
        raise SimilarityScanError("Invalid stored job facts or source provenance") from None
    return _Snapshot(job_id, row[0], row[4], fingerprint, tuple(records))


def current_similarity_fingerprint(connection: sqlite3.Connection, job_id: int) -> str:
    """Hash current job facts and its latest per-source snapshots for stale checks."""
    if type(job_id) is not int or job_id <= 0:
        raise SimilarityScanError("Invalid job identity")
    return _snapshot(connection, job_id).fingerprint


def load_similarity_records(
    connection: sqlite3.Connection, job_id: int
) -> tuple[MatchingRecord, ...]:
    """Read all current source identities for persistence-time conflict vetoes."""
    if type(job_id) is not int or job_id <= 0:
        raise SimilarityScanError("Invalid job identity")
    return _snapshot(connection, job_id).records


def _describe(embedder: OllamaEmbedder) -> tuple[EmbeddingModel, int]:
    try:
        model = embedder.describe()
        context = embedder.context
        if (
            not isinstance(model, EmbeddingModel)
            or not isinstance(model.name, str)
            or not model.name.strip()
            or len(model.name) > 256
            or not isinstance(model.family, str)
            or type(model.context_length) is not int
            or not 128 <= model.context_length <= 131_072
            or not isinstance(model.digest, str)
            or re.fullmatch(r"[a-f0-9]{64}", model.digest) is None
            or type(model.dimensions) is not int
            or not 1 <= model.dimensions <= 65_536
            or type(context) is not int
            or not 128 <= context <= 131_072
        ):
            raise ValueError("Invalid model metadata")
        return model, context
    except Exception:
        # Adapter errors can contain private input or daemon diagnostics.
        raise SimilarityScanError("Local embedding model validation failed") from None


def scan_description_candidates(
    connection: sqlite3.Connection,
    embedder: OllamaEmbedder,
    cache: EmbeddingCache,
    *,
    job_ids: Sequence[int] | None = None,
    max_jobs: int = 500,
    max_pairs: int = 10_000,
    threshold: float = 0.95,
) -> DescriptionScan:
    """Return only review proposals after a complete bounded, revision-pinned scan.

    No candidates are persisted and no jobs are merged. The caller must explicitly
    opt in before constructing a local adapter and persist only after fresh source
    checks. Cache writes may survive a failed run. An existing caller transaction
    remains its responsibility; persistence must check a fresh committed snapshot.
    """
    if type(max_jobs) is not int or not 1 <= max_jobs <= 5000:
        raise SimilarityScanError("Job limit must be between 1 and 5000")
    if type(max_pairs) is not int or not 1 <= max_pairs <= 100_000:
        raise SimilarityScanError("Pair limit must be between 1 and 100000")
    if (
        isinstance(threshold, bool)
        or not isinstance(threshold, (int, float))
        or not 0 <= threshold <= 1
        or not math.isfinite(threshold)
    ):
        raise SimilarityScanError("Threshold must be finite and between 0 and 1")
    selected: list[int] | None = None
    if job_ids is not None:
        if len(job_ids) == 0 or len(job_ids) > max_jobs:
            raise SimilarityScanError("Selection must be nonempty and within the job limit")
        if any(type(job_id) is not int or job_id <= 0 for job_id in job_ids):
            raise SimilarityScanError("Invalid selected job identities")
        selected = sorted(set(job_ids))
        if len(selected) != len(job_ids):
            raise SimilarityScanError("Selected job identities must be unique")
    savepoint = f"similarity_{uuid4().hex}"
    connection.execute(f"SAVEPOINT {savepoint}")
    try:
        if selected is None:
            selected = [
                int(row[0])
                for row in connection.execute(
                    "SELECT id FROM jobs ORDER BY id LIMIT ?", (max_jobs + 1,)
                )
            ]
        if len(selected) > max_jobs:
            raise SimilarityScanError("Stored job selection exceeds the job limit")
        snapshots = tuple(_snapshot(connection, job_id) for job_id in selected)
    finally:
        connection.execute(f"RELEASE SAVEPOINT {savepoint}")
    groups: dict[str, list[_Snapshot]] = {}
    for snapshot in snapshots:
        groups.setdefault(company_match_key(snapshot.company), []).append(snapshot)
    pair_count = sum(len(group) * (len(group) - 1) // 2 for group in groups.values())
    if pair_count > max_pairs:
        raise SimilarityScanError("Employer-blocked selection exceeds the pair limit")
    pairs = []
    vetoed = 0
    for group in groups.values():
        for left, right in combinations(group, 2):
            if any(
                decide_duplicate(a, b).reason in CONFLICT_REASONS
                for a in left.records
                for b in right.records
            ):
                vetoed += 1
            else:
                pairs.append((left, right))
    if not pairs:
        return DescriptionScan(
            (), len(snapshots), pair_count, vetoed, 0, None, None, None, float(threshold)
        )
    model, context = _describe(embedder)
    prefixes = {"nomic-bert": "search_document: ", "qwen3": ""}
    if model.family not in prefixes:
        raise SimilarityScanError("Unsupported description embedding model family")
    needed = {item.job_id: item for pair in pairs for item in pair}
    ordered = sorted(needed)
    texts = [prefixes[model.family] + needed[job_id].description for job_id in ordered]
    try:
        embeddings = cache.embed(embedder, texts, expected_digest=model.digest)
        if len(embeddings) != len(ordered):
            raise ValueError("Embedding count mismatch")
        for embedding in embeddings:
            if (
                not isinstance(embedding, Embedding)
                or type(embedding.truncated) is not bool
                or embedding.truncated
                or type(embedding.tokens) is not int
                or embedding.tokens < 0
                or len(embedding.vector) != model.dimensions
            ):
                raise ValueError("Invalid or truncated embedding")
            # The matcher validates finite, nonzero numeric vectors, including cache hits.
            decide_duplicate(
                snapshots[0].records[0],
                snapshots[0].records[0],
                left_embedding=embedding.vector,
                right_embedding=embedding.vector,
            )
    except Exception:
        raise SimilarityScanError("Local description embedding failed") from None
    if _describe(embedder) != (model, context):
        raise SimilarityScanError("Embedding model changed during the scan")
    vectors = dict(zip(ordered, embeddings, strict=True))
    proposals = []
    for left, right in pairs:
        decision = decide_duplicate(
            left.records[0],
            right.records[0],
            left_embedding=vectors[left.job_id].vector,
            right_embedding=vectors[right.job_id].vector,
            similarity_threshold=threshold,
        )
        if decision.similarity is not None and decision.similarity >= threshold:
            proposals.append(
                DescriptionCandidate(
                    job_id=left.job_id,
                    other_job_id=right.job_id,
                    left_fingerprint=left.fingerprint,
                    right_fingerprint=right.fingerprint,
                    score=decision.similarity,
                    threshold=float(threshold),
                    model_name=model.name,
                    model_revision=model.digest,
                    embedding_context=context,
                )
            )
    if any(
        current_similarity_fingerprint(connection, item.job_id) != item.fingerprint
        for item in snapshots
    ):
        raise SimilarityScanError("Stored source changed during the scan")
    return DescriptionScan(
        tuple(proposals),
        len(snapshots),
        pair_count,
        vetoed,
        len(pairs),
        model.name,
        model.digest,
        context,
        float(threshold),
    )
