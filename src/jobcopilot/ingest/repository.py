"""Persist source snapshots and exact-URL job identities atomically."""

import json
import sqlite3
from collections.abc import Sequence
from datetime import UTC
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, ValidationError

from jobcopilot.ingest.normalize import canonicalize_url, normalize_company_name, normalize_text
from jobcopilot.sources.models import RawPosting


class IngestionError(ValueError):
    """Reject ambiguous source identity without exposing posting contents."""


class IngestionSummary(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True)

    received: int
    raw_inserted: int
    jobs_created: int
    jobs_updated: int
    unnormalized: int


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


def _ingest_one(connection: sqlite3.Connection, posting: RawPosting) -> tuple[int, int, int, int]:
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
        return inserted, 0, 0, 1
    url = canonicalize_url(posting.url)
    company_key = normalize_company_name(company)
    location = normalize_text(posting.location) if posting.location is not None else None
    prior = connection.execute(
        "SELECT DISTINCT jobs.url_canonical FROM jobs "
        "JOIN job_sources ON job_sources.job_id = jobs.id "
        "JOIN raw_postings ON raw_postings.id = job_sources.raw_posting_id "
        "WHERE raw_postings.source = ? AND raw_postings.source_id = ?",
        (posting.source, posting.source_id),
    ).fetchall()
    if any(row[0] != url for row in prior):
        raise IngestionError("Source identity changed its canonical job URL")
    existing = connection.execute(
        "SELECT jobs.id, companies.normalized_name, jobs.first_seen, jobs.last_seen, "
        "jobs.title, jobs.location, jobs.description_text FROM jobs "
        "JOIN companies ON companies.id = jobs.company_id WHERE jobs.url_canonical = ?",
        (url,),
    ).fetchone()
    created = updated = 0
    if existing is not None:
        job_id = int(existing[0])
        if existing[1] != company_key:
            raise IngestionError("Canonical URL has conflicting company identity")
        identities = connection.execute(
            "SELECT DISTINCT raw_postings.source_id FROM raw_postings "
            "JOIN job_sources ON job_sources.raw_posting_id = raw_postings.id "
            "WHERE job_sources.job_id = ? AND raw_postings.source = ?",
            (job_id, posting.source),
        ).fetchall()
        if any(row[0] != posting.source_id for row in identities):
            raise IngestionError("Canonical URL has conflicting provider requisition identity")
        first_seen, last_seen = min(existing[2], timestamp), max(existing[3], timestamp)
        latest = timestamp > existing[3]
        facts = (title, location, posting.description_text)
        previous_facts = (existing[4], existing[5], existing[6])
        if timestamp == existing[3] and facts != previous_facts:
            raise IngestionError("Equal-time snapshots contain conflicting job facts")
        chosen = facts if latest else previous_facts
        if (first_seen, last_seen) != (existing[2], existing[3]) or chosen != previous_facts:
            if chosen[2] != existing[6]:
                connection.execute("DELETE FROM job_fields WHERE job_id = ?", (job_id,))
                connection.execute("DELETE FROM job_skills WHERE job_id = ?", (job_id,))
            connection.execute(
                "UPDATE jobs SET title = ?, location = ?, description_text = ?, "
                "first_seen = ?, last_seen = ? WHERE id = ?",
                (*chosen, first_seen, last_seen, job_id),
            )
            updated = 1
    else:
        connection.execute(
            "INSERT OR IGNORE INTO companies (name, normalized_name) VALUES (?, ?)",
            (company, company_key),
        )
        company_id = connection.execute(
            "SELECT id FROM companies WHERE normalized_name = ?", (company_key,)
        ).fetchone()[0]
        cursor = connection.execute(
            "INSERT INTO jobs (company_id, title, location, url_canonical, description_text, "
            "first_seen, last_seen) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (company_id, title, location, url, posting.description_text, timestamp, timestamp),
        )
        assert cursor.lastrowid is not None
        job_id = cursor.lastrowid
        created = 1
    connection.execute(
        "INSERT OR IGNORE INTO job_sources (job_id, raw_posting_id) VALUES (?, ?)",
        (job_id, raw_id),
    )
    return inserted, created, updated, 0


def ingest_postings(
    connection: sqlite3.Connection, postings: Sequence[RawPosting]
) -> IngestionSummary:
    """Persist a batch atomically without migrating or committing caller work.

    Store a version-1 JSON envelope in raw_postings.payload_json containing the
    exact original_payload_json string and all
    RawPosting context fields with a UTC fetched_at. The original content hash
    identifies snapshots; retry observations never overwrite an existing envelope.
    Retain every distinct content snapshot. Missing title/company/URL remains raw
    only. Exact canonical URL is the sole dedupe rule; no text similarity is used.
    """
    if connection.execute("PRAGMA foreign_keys").fetchone()[0] != 1:
        raise IngestionError("Enable foreign keys before ingestion")
    validated = [_validate_posting(posting) for posting in postings]
    savepoint = f"ingest_{uuid4().hex}"
    connection.execute(f"SAVEPOINT {savepoint}")
    counts = [0, 0, 0, 0]
    try:
        for posting in validated:
            for index, count in enumerate(_ingest_one(connection, posting)):
                counts[index] += count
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
