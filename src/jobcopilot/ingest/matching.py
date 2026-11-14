"""Propose conservative duplicate decisions without loading models or references."""

import math
from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import Literal

from jobcopilot.ingest.normalize import (
    canonicalize_url,
    company_match_key,
    normalize_company_name,
    normalize_text,
)

MatchingStatus = Literal["duplicate", "candidate", "distinct"]
MAX_EMBEDDING_DIMENSIONS = 65_536


@dataclass(frozen=True)
class MatchingRecord:
    """Supply posting facts and optional identities for duplicate review.

    Provider IDs must include board identity when a provider uses board-local IDs.
    Employer requisitions are employer-issued identities, not aggregator IDs.
    None represents missing location, URL or identity evidence.
    """

    company: str
    title: str
    location: str | None
    url: str | None
    description: str
    source: str | None = None
    provider_id: str | None = None
    employer_requisition_id: str | None = None

    def __post_init__(self) -> None:
        """Reject malformed facts before applying identity rules."""
        for value in (self.company, self.title, self.description):
            if not isinstance(value, str) or not value.strip():
                raise ValueError("Posting facts must be nonempty text")
        for optional_value in (
            self.location,
            self.source,
            self.provider_id,
            self.employer_requisition_id,
        ):
            if optional_value is not None and (
                not isinstance(optional_value, str) or not optional_value.strip()
            ):
                raise ValueError("Optional posting facts must be nonempty text or None")
        if self.provider_id is not None and self.source is None:
            raise ValueError("Provider identity requires its source namespace")
        if self.url is not None:
            if not isinstance(self.url, str):
                raise ValueError("Posting URL must be text or None")
            canonicalize_url(self.url)


@dataclass(frozen=True)
class DuplicateDecision:
    """Keep confirmed identities separate from candidates needing review."""

    status: MatchingStatus
    reason: str
    similarity: float | None = None


def _unit_vector(vector: Sequence[float]) -> tuple[float, ...]:
    """Validate and normalize finite numeric vectors without overflow."""
    if isinstance(vector, (str, bytes)) or not 1 <= len(vector) <= MAX_EMBEDDING_DIMENSIONS:
        raise ValueError("Embedding dimension is outside the supported range")
    values: list[float] = []
    for value in vector:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError("Embedding values must be finite numbers")
        try:
            number = float(value)
        except OverflowError:
            raise ValueError("Embedding value is outside the supported range") from None
        if not math.isfinite(number):
            raise ValueError("Embedding values must be finite numbers")
        values.append(number)
    scale = max(abs(value) for value in values)
    if scale == 0:
        raise ValueError("Embedding must have a nonzero norm")
    scaled = [value / scale for value in values]
    norm = math.hypot(*scaled)
    return tuple(value / norm for value in scaled)


def _similarity(left: Sequence[float] | None, right: Sequence[float] | None) -> float | None:
    """Require paired compatible vectors and compute bounded cosine similarity."""
    if left is None and right is None:
        return None
    if left is None or right is None:
        raise ValueError("Provide embeddings for both records or neither")
    if len(left) != len(right):
        raise ValueError("Embedding dimensions must match")
    left_unit, right_unit = _unit_vector(left), _unit_vector(right)
    score = math.fsum(a * b for a, b in zip(left_unit, right_unit, strict=True))
    return min(1.0, max(-1.0, score))


def decide_duplicate(
    left: MatchingRecord,
    right: MatchingRecord,
    *,
    left_embedding: Sequence[float] | None = None,
    right_embedding: Sequence[float] | None = None,
    similarity_threshold: float = 0.95,
) -> DuplicateDecision:
    """Confirm identity matches or queue text/similarity matches for review.

    The default similarity threshold is an unmeasured policy, not a tuned quality
    claim. Supplied vectors must describe the respective unchanged descriptions
    under the same embedding model and revision; this function cannot verify that
    provenance. Employer names compare without punctuation, accents or trailing
    legal-form words. Similarity alone never confirms a duplicate. Missing vectors do
    not trigger model calls. No repository merge or persistence occurs here.
    """
    if not isinstance(left, MatchingRecord) or not isinstance(right, MatchingRecord):
        raise ValueError("Expected posting identity records")
    # Recheck domain facts even if a caller bypassed frozen attribute assignment.
    left, right = replace(left), replace(right)
    if (
        isinstance(similarity_threshold, bool)
        or not isinstance(similarity_threshold, (int, float))
        or not math.isfinite(similarity_threshold)
        or not 0 <= similarity_threshold <= 1
    ):
        raise ValueError("Similarity threshold must be finite and between 0 and 1")
    similarity = _similarity(left_embedding, right_embedding)
    if company_match_key(left.company) != company_match_key(right.company):
        return DuplicateDecision("distinct", "company_identity_conflict", similarity)
    if (
        left.source is not None
        and left.source == right.source
        and left.provider_id is not None
        and right.provider_id is not None
        and left.provider_id != right.provider_id
    ):
        return DuplicateDecision("distinct", "provider_identity_conflict", similarity)
    same_url = (
        left.url is not None
        and right.url is not None
        and canonicalize_url(left.url) == canonicalize_url(right.url)
    )
    if left.employer_requisition_id is not None and right.employer_requisition_id is not None:
        if left.employer_requisition_id != right.employer_requisition_id:
            return DuplicateDecision("distinct", "employer_requisition_conflict", similarity)
        if normalize_company_name(left.company) == normalize_company_name(right.company):
            return DuplicateDecision("duplicate", "matching_employer_requisition", similarity)
        if not same_url:
            # Legal-form variants may be affiliated entities reusing short requisition IDs.
            return DuplicateDecision(
                "candidate", "matching_requisition_with_employer_name_variant", similarity
            )
    if same_url:
        return DuplicateDecision("duplicate", "matching_canonical_url", similarity)
    title_matches = normalize_text(left.title).casefold() == normalize_text(right.title).casefold()
    location_matches = (
        left.location is not None
        and right.location is not None
        and normalize_text(left.location).casefold() == normalize_text(right.location).casefold()
    )
    if title_matches and location_matches:
        reason = (
            "matching_title_location_and_similar_description"
            if similarity is not None and similarity >= similarity_threshold
            else "matching_title_and_location"
        )
        return DuplicateDecision("candidate", reason, similarity)
    if similarity is not None and similarity >= similarity_threshold:
        return DuplicateDecision(
            "candidate", "similar_description_requires_identity_review", similarity
        )
    return DuplicateDecision("distinct", "insufficient_matching_evidence", similarity)
