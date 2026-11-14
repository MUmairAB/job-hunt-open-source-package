"""Prepare blind, unlabelled review packets from immutable source snapshots."""

import hashlib
import json
import sqlite3
from collections import defaultdict, deque
from collections.abc import Collection
from dataclasses import dataclass

from pydantic import ValidationError

from jobcopilot.ingest.normalize import canonicalize_url, normalize_company_name
from jobcopilot.sources.models import RawPosting

_FIELDS = (
    "title",
    "seniority",
    "locations",
    "remote_type",
    "visa_sponsorship",
    "years_experience",
    "must_have_skills",
    "nice_to_have_skills",
    "salary",
)
_RUBRIC_VERSION = "extraction-owner-review-v1"


class AnnotationPreparationError(ValueError):
    """Report missing or inconsistent review material without disclosing it."""


@dataclass(frozen=True)
class _Candidate:
    job_id: int
    company_key: str
    company_name: str
    raw_id: int
    posting: RawPosting
    snapshot_content_hash: str


def _pairs(items: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in items:
        if key in result:
            raise AnnotationPreparationError("Snapshot contains ambiguous JSON keys")
        result[key] = value
    return result


def _constant(value: str) -> None:
    raise AnnotationPreparationError("Snapshot contains invalid JSON numbers")


def _snapshot(
    payload_json: str,
    source: str,
    source_id: str,
    url: str,
    fetched_at: str,
    content_hash: str,
) -> RawPosting:
    try:
        snapshot = json.loads(payload_json, object_pairs_hook=_pairs, parse_constant=_constant)
        if (
            not isinstance(snapshot, dict)
            or type(snapshot.get("version")) is not int
            or snapshot["version"] != 1
        ):
            raise ValueError
        posting = RawPosting.model_validate(
            {
                "source": snapshot.get("source"),
                "source_id": snapshot.get("source_id"),
                "url": snapshot.get("url"),
                "fetched_at": snapshot.get("fetched_at"),
                "title": snapshot.get("title"),
                "company": snapshot.get("company"),
                "location": snapshot.get("location"),
                "description_text": snapshot.get("description_text"),
                "payload_json": snapshot.get("original_payload_json"),
            }
        )
        if (
            posting.source != source
            or posting.source_id != source_id
            or posting.url != url
            or snapshot["fetched_at"] != fetched_at
            or posting.content_hash != content_hash
        ):
            raise ValueError
        return posting
    except (ValidationError, ValueError, TypeError, UnicodeError, RecursionError):
        raise AnnotationPreparationError(
            "Stored source snapshot failed provenance validation"
        ) from None


def prepare_extraction_review(
    connection: sqlite3.Connection, count: int = 60, *, job_ids: Collection[int] | None = None
) -> dict[str, object]:
    """Export blank labels with deterministic company-balanced selection.

    Read source facts only. Never query extracted fields, predictions, labels,
    model outputs or scores. Do not write, commit or migrate the caller's DB.
    """
    if type(count) is not int or not 1 <= count <= 1000:
        raise AnnotationPreparationError("Review count must be an integer between 1 and 1000")
    cohort: list[int] | None = None
    if job_ids is not None:
        if (
            not isinstance(job_ids, Collection)
            or isinstance(job_ids, (str, bytes))
            or any(type(value) is not int or not 1 <= value <= 2**63 - 1 for value in job_ids)
            or len(set(job_ids)) != len(job_ids)
        ):
            raise AnnotationPreparationError("Job IDs must be unique positive SQLite integers")
        cohort = sorted(job_ids)
    query = (
        "SELECT j.id, c.normalized_name, c.name, j.description_text, j.url_canonical, "
        "r.id, r.source, r.source_id, r.url, r.fetched_at, r.payload_json, r.content_hash "
        "FROM jobs AS j JOIN companies AS c ON c.id = j.company_id "
        "JOIN job_sources AS s ON s.job_id = j.id "
        "JOIN raw_postings AS r ON r.id = s.raw_posting_id "
    )
    rows = []
    try:
        if cohort is None:
            rows = connection.execute(query).fetchall()
        else:
            # Stay below SQLite's historical parameter limit without reading other jobs.
            for start in range(0, len(cohort), 500):
                batch = cohort[start : start + 500]
                placeholders = ",".join("?" for _ in batch)
                rows.extend(
                    connection.execute(query + f"WHERE j.id IN ({placeholders})", batch).fetchall()
                )
    except sqlite3.Error:
        raise AnnotationPreparationError("Source snapshot tables are unavailable") from None
    # Reverse snapshot order within each job while preserving company/job ordering.
    rows.sort(key=lambda row: (str(row[9]), int(row[5])), reverse=True)
    rows.sort(key=lambda row: (str(row[1]), int(row[0])))
    candidates: dict[int, _Candidate] = {}
    seen_jobs: set[int] = set()
    for row in rows:
        (
            job_id,
            company_key,
            company_name,
            text,
            canonical_url,
            raw_id,
            source,
            source_id,
            url,
            fetched_at,
            payload_json,
            content_hash,
        ) = row
        seen_jobs.add(job_id)
        if job_id in candidates:
            continue
        posting = _snapshot(payload_json, source, source_id, url, fetched_at, content_hash)
        if posting.description_text != text:
            continue
        if (
            not isinstance(company_key, str)
            or not company_key.strip()
            or normalize_company_name(posting.company or "") != company_key
            or posting.url is None
            or canonicalize_url(posting.url) != canonical_url
        ):
            raise AnnotationPreparationError("Current job and source snapshot identities disagree")
        candidates[job_id] = _Candidate(
            job_id, company_key, company_name, raw_id, posting, content_hash
        )
    if cohort is not None and seen_jobs != set(cohort):
        raise AnnotationPreparationError("Requested job IDs must refer to source-backed jobs")
    if seen_jobs != set(candidates):
        raise AnnotationPreparationError("A current job has no matching immutable source snapshot")
    if len(candidates) < count:
        raise AnnotationPreparationError(
            "Insufficient source-backed jobs for the requested review count"
        )
    groups: dict[str, deque[_Candidate]] = defaultdict(deque)
    for candidate in candidates.values():
        groups[candidate.company_key].append(candidate)
    selected: list[_Candidate] = []
    while len(selected) < count:
        for company_key in sorted(groups):
            if groups[company_key]:
                selected.append(groups[company_key].popleft())
                if len(selected) == count:
                    break
    items: list[dict[str, object]] = []
    for candidate in selected:
        posting = candidate.posting
        text_hash = hashlib.sha256(posting.description_text.encode("utf-8")).hexdigest()
        company_hash = hashlib.sha256(candidate.company_key.encode("utf-8")).hexdigest()
        items.append(
            {
                "item_id": f"extraction-job-{candidate.job_id}-snapshot-{candidate.raw_id}",
                "job_id": candidate.job_id,
                "company": candidate.company_name,
                "company_group_id": f"company-sha256:{company_hash}",
                "source_text": posting.description_text,
                "source_text_sha256": text_hash,
                "source_url": posting.url,
                "source": posting.source,
                "source_id": posting.source_id,
                "raw_snapshot_id": candidate.raw_id,
                "raw_snapshot_content_hash": candidate.snapshot_content_hash,
                "snapshot_fetched_at": posting.fetched_at.isoformat(),
                "labels": dict.fromkeys(_FIELDS),
                "field_notes": {},
                "review_status": "NOT_REVIEWED",
                "reviewer_id": None,
                "reviewed_at": None,
                "annotation_provenance": None,
                "split": "UNASSIGNED",
            }
        )
    selection_filter: dict[str, object] = {
        "mode": "explicit_job_ids" if cohort is not None else "all_source_backed_jobs",
        "requested_job_ids": cohort,
        "source_backed_candidate_count": len(candidates),
    }
    identity = json.dumps(
        {"items": items, "selection_filter": selection_filter},
        ensure_ascii=False,
        sort_keys=True,
        allow_nan=False,
    )
    packet_hash = hashlib.sha256(identity.encode("utf-8")).hexdigest()
    return {
        "version": 1,
        "packet_id": f"extraction-review-sha256:{packet_hash}",
        "rubric_version": _RUBRIC_VERSION,
        "status": "DRAFT_NOT_FOR_SCORING",
        "source_material": "stored_source_snapshots",
        "selection": "round_robin_normalized_company_then_job_id",
        "selection_filter": selection_filter,
        "count": count,
        "company_count": len({candidate.company_key for candidate in selected}),
        "split_review_status": "NOT_REVIEWED",
        "split_grouping": "company_group_id; cross-company duplicates require owner review",
        "items": items,
    }
