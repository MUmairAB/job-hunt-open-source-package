"""Persist source snapshots and conservative job identities atomically."""

import json
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, ValidationError

from jobcopilot.ingest.matching import DuplicateDecision, MatchingRecord, decide_duplicate
from jobcopilot.ingest.normalize import (
    canonicalize_url,
    company_match_key,
    normalize_company_name,
    normalize_text,
)
from jobcopilot.sources.identity import employer_requisition_id
from jobcopilot.sources.models import RawPosting

if TYPE_CHECKING:
    from jobcopilot.ingest.similarity import DescriptionCandidate

INGESTION_DEDUPE_VERSION = "ingestion-identity-v1"
CONFLICT_REASONS = frozenset(
    {"company_identity_conflict", "provider_identity_conflict", "employer_requisition_conflict"}
)
CONFLICT_MESSAGES = {
    "company_identity_conflict": "Canonical URL has conflicting company identity",
    "provider_identity_conflict": "Canonical URL has conflicting provider requisition identity",
    "employer_requisition_conflict": "Canonical URL has conflicting employer requisition identity",
}
MATCH_REASONS = {
    "matching_canonical_url": "canonical_url",
    "matching_employer_requisition": "employer_requisition",
}


class IngestionError(ValueError):
    """Reject ambiguous source identity without exposing posting contents."""


class IngestionSummary(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True)

    received: int
    raw_inserted: int
    jobs_created: int
    jobs_updated: int
    unnormalized: int
    identity_merges: int = 0
    duplicate_candidates: int = 0


class JobRecord(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True)

    id: int
    company: str
    title: str
    location: str | None
    url_canonical: str
    description_text: str
    first_seen: str
    last_seen: str
    status: str


def _validate_posting(posting: RawPosting) -> RawPosting:
    """Revalidate even models constructed without Pydantic validation."""
    if not isinstance(posting, RawPosting):
        raise IngestionError("Expected a source posting")
    fields = {
        name: getattr(posting, name) for name in RawPosting.model_fields if hasattr(posting, name)
    }
    try:
        return RawPosting.model_validate(fields, strict=True)
    except (ValidationError, ValueError, TypeError, UnicodeError):
        raise IngestionError("Invalid source posting") from None


def _matching_record(
    company: str,
    title: str,
    location: str | None,
    url: str | None,
    description: str,
    source: str,
    source_id: str,
    original_payload_json: str,
) -> MatchingRecord:
    """Describe one source link with the facts the duplicate matcher compares.

    Pasted text has a content-derived ID, not a provider identity, so it never
    vetoes or confirms a match as one.
    """
    try:
        return MatchingRecord(
            company=company,
            title=title,
            location=location or None,
            url=url or None,
            description=description,
            source=source,
            provider_id=None if source == "paste" else source_id,
            employer_requisition_id=employer_requisition_id(source, original_payload_json),
        )
    except ValueError:
        raise IngestionError("Posting identity facts are invalid") from None


_LINK_QUERY = (
    "SELECT jobs.id, companies.name, jobs.title, jobs.location, jobs.description_text, "
    "raw_postings.source, raw_postings.source_id, raw_postings.url, raw_postings.payload_json "
    "FROM jobs JOIN companies ON companies.id = jobs.company_id "
    "JOIN job_sources ON job_sources.job_id = jobs.id "
    "JOIN raw_postings ON raw_postings.id = job_sources.raw_posting_id "
)


def _link_records(rows: Sequence[Sequence[object]]) -> dict[int, list[MatchingRecord]]:
    """Keep the latest snapshot of each linked source identity per job."""
    latest: dict[tuple[int, str, str], Sequence[object]] = {}
    for row in rows:
        latest[(int(str(row[0])), str(row[5]), str(row[6]))] = row
    records: dict[int, list[MatchingRecord]] = {}
    for (job_id, source, source_id), row in latest.items():
        envelope = json.loads(str(row[8]))
        records.setdefault(job_id, []).append(
            _matching_record(
                str(row[1]),
                str(row[2]),
                None if row[3] is None else str(row[3]),
                str(row[7]),
                str(row[4]),
                source,
                source_id,
                str(envelope.get("original_payload_json", "{}")),
            )
        )
    return records


@dataclass
class _JobIndex:
    """Load each employer's existing jobs once per batch and track new links."""

    connection: sqlite3.Connection

    def __post_init__(self) -> None:
        self.companies: dict[str, list[int]] | None = None
        self.jobs: dict[str, dict[int, list[MatchingRecord]]] = {}

    def company_ids(self, match_key: str) -> list[int]:
        if self.companies is None:
            self.companies = {}
            for company_id, name in self.connection.execute("SELECT id, name FROM companies"):
                self.companies.setdefault(company_match_key(str(name)), []).append(int(company_id))
        return self.companies.get(match_key, [])

    def add_company(self, match_key: str, company_id: int) -> None:
        ids = self.company_ids(match_key)
        if company_id not in ids:
            assert self.companies is not None
            self.companies.setdefault(match_key, []).append(company_id)

    def jobs_for(self, match_key: str) -> dict[int, list[MatchingRecord]]:
        if match_key not in self.jobs:
            company_ids = self.company_ids(match_key)
            rows: list[Sequence[object]] = []
            for start in range(0, len(company_ids), 500):
                batch = company_ids[start : start + 500]
                placeholders = ",".join("?" for _ in batch)
                rows.extend(
                    self.connection.execute(
                        _LINK_QUERY + f"WHERE jobs.company_id IN ({placeholders}) "
                        "ORDER BY raw_postings.fetched_at, raw_postings.id",
                        batch,
                    ).fetchall()
                )
            self.jobs[match_key] = _link_records(rows)
        return self.jobs[match_key]

    def add_link(self, match_key: str, job_id: int, record: MatchingRecord) -> None:
        links = self.jobs_for(match_key).setdefault(job_id, [])
        identity = (record.source, record.provider_id)
        if record.provider_id is not None:
            links[:] = [link for link in links if (link.source, link.provider_id) != identity]
        links.append(record)

    def update_facts(
        self, match_key: str, job_id: int, title: str, location: str | None, description: str
    ) -> None:
        links = self.jobs_for(match_key).get(job_id, [])
        links[:] = [
            replace(link, title=title, location=location or None, description=description)
            for link in links
        ]


def _job_links(connection: sqlite3.Connection, job_id: int) -> list[MatchingRecord]:
    rows = connection.execute(
        _LINK_QUERY + "WHERE jobs.id = ? ORDER BY raw_postings.fetched_at, raw_postings.id",
        (job_id,),
    ).fetchall()
    return _link_records(rows).get(job_id, [])


def _decide(record: MatchingRecord, links: Sequence[MatchingRecord]) -> DuplicateDecision:
    """Combine link decisions: any conflict vetoes, then confirmation, then review."""
    outcomes = [decide_duplicate(record, link) for link in links]
    for outcome in outcomes:
        if outcome.status == "distinct" and outcome.reason in CONFLICT_REASONS:
            return outcome
    for status in ("duplicate", "candidate"):
        for outcome in outcomes:
            if outcome.status == status:
                return outcome
    return DuplicateDecision("distinct", "insufficient_matching_evidence")


def _queue_candidates(
    connection: sqlite3.Connection, job_id: int, reasons: dict[int, str], timestamp: str
) -> int:
    """Record possible duplicates of one job for review; return rows added."""
    added = 0
    for other, reason in sorted(reasons.items()):
        cursor = connection.execute(
            "INSERT OR IGNORE INTO duplicate_candidates "
            "(job_id, other_job_id, reason, method_version, detected_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (min(job_id, other), max(job_id, other), reason, INGESTION_DEDUPE_VERSION, timestamp),
        )
        added += cursor.rowcount
    return added


def _observe(
    connection: sqlite3.Connection,
    job_id: int,
    timestamp: str,
    facts: tuple[str, str | None, str] | None,
) -> tuple[bool, bool]:
    """Advance seen times and, for the job's own URL, keep the latest facts.

    Return whether the job changed and whether its facts changed.
    """
    existing = connection.execute(
        "SELECT first_seen, last_seen, title, location, description_text FROM jobs WHERE id = ?",
        (job_id,),
    ).fetchone()
    first_seen, last_seen = min(existing[0], timestamp), max(existing[1], timestamp)
    previous_facts = (existing[2], existing[3], existing[4])
    chosen = previous_facts
    if facts is not None:
        if timestamp == existing[1] and facts != previous_facts:
            raise IngestionError("Equal-time snapshots contain conflicting job facts")
        if timestamp > existing[1]:
            chosen = facts
    if (first_seen, last_seen) == (existing[0], existing[1]) and chosen == previous_facts:
        return False, False
    if chosen[2] != existing[4]:
        connection.execute("DELETE FROM job_fields WHERE job_id = ?", (job_id,))
        connection.execute("DELETE FROM job_skills WHERE job_id = ?", (job_id,))
    connection.execute(
        "UPDATE jobs SET title = ?, location = ?, description_text = ?, "
        "first_seen = ?, last_seen = ? WHERE id = ?",
        (*chosen, first_seen, last_seen, job_id),
    )
    return True, chosen != previous_facts


def _ingest_one(
    connection: sqlite3.Connection, posting: RawPosting, index: _JobIndex
) -> tuple[int, int, int, int, int, int]:
    timestamp = posting.fetched_at.astimezone(UTC).isoformat()
    # Keep source payload and import context together; neither is overwritten on retry.
    snapshot = {
        "version": 1,
        "original_payload_json": posting.payload_json,
        "source": posting.source,
        "source_id": posting.source_id,
        "url": posting.url,
        "fetched_at": timestamp,
        "title": posting.title,
        "company": posting.company,
        "location": posting.location,
        "description_text": posting.description_text,
    }
    snapshot_json = json.dumps(snapshot, ensure_ascii=False, sort_keys=True, allow_nan=False)
    cursor = connection.execute(
        "INSERT OR IGNORE INTO raw_postings "
        "(source, source_id, url, fetched_at, payload_json, content_hash) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (
            posting.source,
            posting.source_id,
            posting.url or "",
            timestamp,
            snapshot_json,
            posting.content_hash,
        ),
    )
    inserted = cursor.rowcount
    raw = connection.execute(
        "SELECT id FROM raw_postings WHERE source = ? AND source_id = ? AND content_hash = ?",
        (posting.source, posting.source_id, posting.content_hash),
    ).fetchone()
    raw_id = int(raw[0])
    company = normalize_text(posting.company or "")
    title = normalize_text(posting.title or "")
    if not company or not title or posting.url is None:
        # Schema 001 requires a raw URL; empty string denotes URL-free input only.
        return inserted, 0, 0, 1, 0, 0
    url = canonicalize_url(posting.url)
    company_key = normalize_company_name(company)
    match_key = company_match_key(company)
    location = normalize_text(posting.location) if posting.location is not None else None
    facts = (title, location, posting.description_text)
    record = _matching_record(
        company,
        title,
        location,
        posting.url,
        posting.description_text,
        posting.source,
        posting.source_id,
        posting.payload_json,
    )
    created = updated = merged = queued = 0
    linked = connection.execute(
        "SELECT DISTINCT job_sources.job_id, raw_postings.url FROM job_sources "
        "JOIN raw_postings ON raw_postings.id = job_sources.raw_posting_id "
        "WHERE raw_postings.source = ? AND raw_postings.source_id = ?",
        (posting.source, posting.source_id),
    ).fetchall()
    by_url = connection.execute(
        "SELECT id, url_canonical FROM jobs WHERE url_canonical = ?", (url,)
    ).fetchone()
    if linked:
        # A known provider identity keeps its job; its URL must not change.
        if len({int(row[0]) for row in linked}) != 1:
            raise IngestionError("Source identity is linked to several jobs")
        if any(row[1] and canonicalize_url(str(row[1])) != url for row in linked):
            raise IngestionError("Source identity changed its canonical job URL")
        job_id, reason = int(linked[0][0]), "provider_identity"
        own_url, linked_company = connection.execute(
            "SELECT jobs.url_canonical, companies.name FROM jobs "
            "JOIN companies ON companies.id = jobs.company_id WHERE jobs.id = ?",
            (job_id,),
        ).fetchone()
        if company_match_key(str(linked_company)) != match_key:
            raise IngestionError("Source identity has conflicting company identity")
        changed, facts_changed = _observe(
            connection, job_id, timestamp, facts if own_url == url else None
        )
    elif by_url is not None:
        job_id, reason = int(by_url[0]), "canonical_url"
        decision = _decide(record, _job_links(connection, job_id))
        if decision.status == "distinct" and decision.reason in CONFLICT_REASONS:
            raise IngestionError(CONFLICT_MESSAGES[decision.reason])
        changed, facts_changed = _observe(connection, job_id, timestamp, facts)
    else:
        decisions = {
            job_id: _decide(record, links) for job_id, links in index.jobs_for(match_key).items()
        }
        confirmed = sorted(job for job, item in decisions.items() if item.status == "duplicate")
        if len(confirmed) == 1:
            # A confirmed identity on another URL links here without replacing facts.
            job_id = confirmed[0]
            reason = MATCH_REASONS[decisions[job_id].reason]
            merged = 1
            changed, facts_changed = _observe(connection, job_id, timestamp, None)
        else:
            candidates = {
                job: item.reason for job, item in decisions.items() if item.status == "candidate"
            }
            # Several confirmed matches are ambiguous; none is merged automatically.
            candidates.update({job: "ambiguous_identity_match" for job in confirmed})
            connection.execute(
                "INSERT OR IGNORE INTO companies (name, normalized_name) VALUES (?, ?)",
                (company, company_key),
            )
            company_id = int(
                connection.execute(
                    "SELECT id FROM companies WHERE normalized_name = ?", (company_key,)
                ).fetchone()[0]
            )
            index.add_company(match_key, company_id)
            cursor = connection.execute(
                "INSERT INTO jobs (company_id, title, location, url_canonical, "
                "description_text, first_seen, last_seen) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (company_id, title, location, url, posting.description_text, timestamp, timestamp),
            )
            assert cursor.lastrowid is not None
            job_id, reason, created = cursor.lastrowid, "new_job", 1
            changed = facts_changed = False
            queued += _queue_candidates(connection, job_id, candidates, timestamp)
    updated = int(changed)
    if facts_changed:
        index.update_facts(match_key, job_id, *facts)
        # A changed title or location can match a job it did not match before.
        later = {
            other: _decide(record, links)
            for other, links in index.jobs_for(match_key).items()
            if other != job_id
        }
        queued += _queue_candidates(
            connection,
            job_id,
            {
                other: item.reason
                for other, item in later.items()
                if item.status in {"candidate", "duplicate"}
            },
            timestamp,
        )
    connection.execute(
        "INSERT OR IGNORE INTO job_sources (job_id, raw_posting_id, match_reason) VALUES (?, ?, ?)",
        (job_id, raw_id, reason),
    )
    index.add_link(match_key, job_id, record)
    return inserted, created, updated, 0, merged, queued


def ingest_postings(
    connection: sqlite3.Connection, postings: Sequence[RawPosting]
) -> IngestionSummary:
    """Persist a batch atomically without migrating or committing caller work.

    Store a version-1 JSON envelope in raw_postings.payload_json containing the
    exact original_payload_json string and all RawPosting context fields with a
    UTC fetched_at. The original content hash identifies snapshots; retry
    observations never overwrite an existing envelope. Missing title/company/URL
    remains raw only.

    Each posting joins a job by, in order: its already-linked provider identity;
    the same canonical URL, unless the duplicate matcher finds a company,
    provider or requisition conflict, which refuses the batch; or exactly one
    confirmed identity match among the same employer's jobs. Otherwise it
    becomes a new job, and title-and-location matches are queued in
    duplicate_candidates for review, never merged. When a later snapshot
    changes an existing job's facts, matches are checked again and queued the
    same way. No description similarity is used.
    """
    if connection.execute("PRAGMA foreign_keys").fetchone()[0] != 1:
        raise IngestionError("Enable foreign keys before ingestion")
    validated = [_validate_posting(posting) for posting in postings]
    savepoint = f"ingest_{uuid4().hex}"
    connection.execute(f"SAVEPOINT {savepoint}")
    counts = [0, 0, 0, 0, 0, 0]
    index = _JobIndex(connection)
    try:
        for posting in validated:
            for position, count in enumerate(_ingest_one(connection, posting, index)):
                counts[position] += count
        connection.execute(f"RELEASE SAVEPOINT {savepoint}")
    except BaseException:
        connection.execute(f"ROLLBACK TO SAVEPOINT {savepoint}")
        connection.execute(f"RELEASE SAVEPOINT {savepoint}")
        raise
    return IngestionSummary(
        received=len(validated),
        raw_inserted=counts[0],
        jobs_created=counts[1],
        jobs_updated=counts[2],
        unnormalized=counts[3],
        identity_merges=counts[4],
        duplicate_candidates=counts[5],
    )


def search_jobs(
    connection: sqlite3.Connection, query: str = "", limit: int = 50, offset: int = 0
) -> list[JobRecord]:
    """Read literal substrings in job title, company, location and description."""
    if not isinstance(query, str):
        raise ValueError("Search query must be text")
    if type(limit) is not int or not 1 <= limit <= 1000:
        raise ValueError("Search limit must be between 1 and 1000")
    if type(offset) is not int or offset < 0:
        raise ValueError("Search offset must be a nonnegative integer")
    escaped = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    pattern = f"%{escaped}%"
    rows = connection.execute(
        "SELECT jobs.id, companies.name, jobs.title, jobs.location, jobs.url_canonical, "
        "jobs.description_text, jobs.first_seen, jobs.last_seen, jobs.status "
        "FROM jobs JOIN companies ON companies.id = jobs.company_id "
        "WHERE jobs.title LIKE ? ESCAPE '\\' OR companies.name LIKE ? ESCAPE '\\' "
        "OR COALESCE(jobs.location, '') LIKE ? ESCAPE '\\' "
        "OR jobs.description_text LIKE ? ESCAPE '\\' "
        "ORDER BY jobs.last_seen DESC, jobs.id ASC LIMIT ? OFFSET ?",
        (pattern, pattern, pattern, pattern, limit, offset),
    ).fetchall()
    return [
        JobRecord.model_validate(dict(zip(JobRecord.model_fields, row, strict=True)))
        for row in rows
    ]


class DuplicateCandidate(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True)

    job_id: int
    other_job_id: int
    reason: str
    method_version: str
    status: str
    detected_at: str
    reviewed_by: str | None = None
    reviewed_at: str | None = None
    proposal_metadata_json: str | None = None
    job: JobRecord
    other_job: JobRecord


def list_duplicate_candidates(
    connection: sqlite3.Connection, status: str = "pending", limit: int = 50
) -> list[DuplicateCandidate]:
    """Read queued duplicate candidates with both jobs, oldest first."""
    if status not in {"pending", "duplicate", "distinct"}:
        raise ValueError("Unknown duplicate review status")
    if type(limit) is not int or not 1 <= limit <= 1000:
        raise ValueError("Candidate limit must be between 1 and 1000")
    job_columns = (
        "jobs.id, companies.name, jobs.title, jobs.location, jobs.url_canonical, "
        "jobs.description_text, jobs.first_seen, jobs.last_seen, jobs.status"
    )
    rows = connection.execute(
        "SELECT job_id, other_job_id, reason, method_version, status, detected_at, "
        "reviewed_by, reviewed_at, proposal_metadata_json "
        "FROM duplicate_candidates WHERE status = ? "
        "ORDER BY detected_at, job_id, other_job_id LIMIT ?",
        (status, limit),
    ).fetchall()
    candidates = []
    for row in rows:
        pair = []
        for job_id in (row[0], row[1]):
            job = connection.execute(
                f"SELECT {job_columns} FROM jobs "
                "JOIN companies ON companies.id = jobs.company_id WHERE jobs.id = ?",
                (job_id,),
            ).fetchone()
            pair.append(
                JobRecord.model_validate(dict(zip(JobRecord.model_fields, job, strict=True)))
            )
        candidates.append(
            DuplicateCandidate(
                job_id=int(row[0]),
                other_job_id=int(row[1]),
                reason=str(row[2]),
                method_version=str(row[3]),
                status=str(row[4]),
                detected_at=str(row[5]),
                reviewed_by=row[6],
                reviewed_at=row[7],
                proposal_metadata_json=row[8],
                job=pair[0],
                other_job=pair[1],
            )
        )
    return candidates


def _review_time(value: str) -> str:
    """Validate and normalize a timestamp without retaining imported content."""
    if not isinstance(value, str):
        raise IngestionError("Review time must be an ISO timestamp with a timezone")
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        raise IngestionError("Review time must be an ISO timestamp with a timezone") from None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise IngestionError("Review time must be an ISO timestamp with a timezone")
    return parsed.astimezone(UTC).isoformat()


def review_duplicate_candidate(
    connection: sqlite3.Connection,
    job_id: int,
    other_job_id: int,
    verdict: str,
    reviewer_id: str,
    reviewed_at: str,
) -> DuplicateCandidate:
    """Record an explicit verdict on a pending pair without merging or modifying jobs."""
    if any(type(value) is not int or value <= 0 for value in (job_id, other_job_id)):
        raise IngestionError("Candidate job IDs must be positive integers")
    if job_id == other_job_id:
        raise IngestionError("A duplicate candidate must name two different jobs")
    if not isinstance(verdict, str) or verdict not in {"duplicate", "distinct"}:
        raise IngestionError("Review verdict must be duplicate or distinct")
    if (
        not isinstance(reviewer_id, str)
        or not reviewer_id.strip()
        or len(reviewer_id) > 120
        or any(ord(char) < 32 for char in reviewer_id)
    ):
        raise IngestionError("Reviewer ID must be nonempty text of at most 120 characters")
    timestamp = _review_time(reviewed_at)
    pair = (min(job_id, other_job_id), max(job_id, other_job_id))
    savepoint = f"duplicate_review_{uuid4().hex}"
    connection.execute(f"SAVEPOINT {savepoint}")
    try:
        row = connection.execute(
            "SELECT status FROM duplicate_candidates WHERE job_id = ? AND other_job_id = ?",
            pair,
        ).fetchone()
        if row is None:
            raise IngestionError("Unknown duplicate candidate pair")
        if row[0] != "pending" and row[0] != verdict:
            raise IngestionError("Candidate already has a different review verdict")
        if row[0] == "pending":
            connection.execute(
                "UPDATE duplicate_candidates SET status = ?, reviewed_by = ?, reviewed_at = ? "
                "WHERE job_id = ? AND other_job_id = ? AND status = 'pending'",
                (verdict, reviewer_id.strip(), timestamp, *pair),
            )
        # Read the exact pair rather than relying on the bounded queue listing.
        result = _duplicate_candidate(connection, pair)
        connection.execute(f"RELEASE SAVEPOINT {savepoint}")
        return result
    except BaseException:
        connection.execute(f"ROLLBACK TO SAVEPOINT {savepoint}")
        connection.execute(f"RELEASE SAVEPOINT {savepoint}")
        raise


def _duplicate_candidate(
    connection: sqlite3.Connection, pair: tuple[int, int]
) -> DuplicateCandidate:
    """Read a single existing pair and its unchanged job facts."""
    row = connection.execute(
        "SELECT job_id, other_job_id, reason, method_version, status, detected_at, "
        "reviewed_by, reviewed_at, proposal_metadata_json FROM duplicate_candidates "
        "WHERE job_id = ? AND other_job_id = ?",
        pair,
    ).fetchone()
    if row is None:
        raise IngestionError("Unknown duplicate candidate pair")
    jobs = []
    for job_id in pair:
        job = connection.execute(
            "SELECT jobs.id, companies.name, jobs.title, jobs.location, jobs.url_canonical, "
            "jobs.description_text, jobs.first_seen, jobs.last_seen, jobs.status "
            "FROM jobs JOIN companies ON companies.id = jobs.company_id WHERE jobs.id = ?",
            (job_id,),
        ).fetchone()
        jobs.append(JobRecord.model_validate(dict(zip(JobRecord.model_fields, job, strict=True))))
    return DuplicateCandidate(
        job_id=pair[0],
        other_job_id=pair[1],
        reason=str(row[2]),
        method_version=str(row[3]),
        status=str(row[4]),
        detected_at=str(row[5]),
        reviewed_by=row[6],
        reviewed_at=row[7],
        proposal_metadata_json=row[8],
        job=jobs[0],
        other_job=jobs[1],
    )


def persist_description_candidates(
    connection: sqlite3.Connection,
    proposals: Sequence["DescriptionCandidate"],
    detected_at: str,
) -> int:
    """Queue unchanged, identity-compatible proposals; return newly added pairs.

    Existing verdicts and their provenance are retained. An existing pending
    pair may gain refreshed proposal metadata without changing its original
    reason, detection time or method. No jobs or source links are modified.
    """
    from jobcopilot.ingest.similarity import (
        DescriptionCandidate,
        current_similarity_fingerprint,
        load_similarity_records,
    )

    timestamp = _review_time(detected_at)
    if connection.execute("PRAGMA foreign_keys").fetchone()[0] != 1:
        raise IngestionError("Enable foreign keys before persisting duplicate proposals")
    savepoint = f"description_candidates_{uuid4().hex}"
    connection.execute(f"SAVEPOINT {savepoint}")
    added = 0
    try:
        for supplied in proposals:
            if not isinstance(supplied, DescriptionCandidate):
                raise IngestionError("Expected a typed description candidate")
            try:
                proposal = DescriptionCandidate.model_validate(supplied.model_dump(), strict=True)
            except (ValidationError, ValueError, TypeError):
                raise IngestionError("Invalid description candidate") from None
            if proposal.score < proposal.threshold:
                raise IngestionError("Description candidate score is below its threshold")
            pair = (proposal.job_id, proposal.other_job_id)
            for job_id, fingerprint in zip(
                pair, (proposal.left_fingerprint, proposal.right_fingerprint), strict=True
            ):
                if current_similarity_fingerprint(connection, job_id) != fingerprint:
                    raise IngestionError(
                        "Description proposal is stale; scan the current jobs again"
                    )
            left = load_similarity_records(connection, pair[0])
            right = load_similarity_records(connection, pair[1])
            if not left or not right:
                raise IngestionError("Description proposals require stored source identities")
            for left_record in left:
                for right_record in right:
                    decision = decide_duplicate(left_record, right_record)
                    if decision.reason in CONFLICT_REASONS:
                        raise IngestionError("Description proposal conflicts with stored identity")
            metadata = proposal.model_dump_json()
            cursor = connection.execute(
                "INSERT OR IGNORE INTO duplicate_candidates "
                "(job_id, other_job_id, reason, method_version, detected_at, "
                "proposal_metadata_json) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (*pair, proposal.reason, proposal.method_version, timestamp, metadata),
            )
            added += cursor.rowcount
            if cursor.rowcount == 0:
                connection.execute(
                    "UPDATE duplicate_candidates SET proposal_metadata_json = ? "
                    "WHERE job_id = ? AND other_job_id = ? AND status = 'pending'",
                    (metadata, *pair),
                )
        connection.execute(f"RELEASE SAVEPOINT {savepoint}")
    except BaseException:
        connection.execute(f"ROLLBACK TO SAVEPOINT {savepoint}")
        connection.execute(f"RELEASE SAVEPOINT {savepoint}")
        raise
    return added
