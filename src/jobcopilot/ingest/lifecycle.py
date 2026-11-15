"""Open and close stored jobs from complete public board reads."""

import json
import re
import sqlite3
from collections.abc import Sequence
from datetime import UTC, datetime
from uuid import uuid4

from pydantic import BaseModel, ConfigDict

from jobcopilot.ingest.repository import IngestionError, _validate_posting, ingest_postings
from jobcopilot.sources.models import RawPosting

DEFAULT_CLOSE_AFTER_MISSED_FETCHES = 3
BOARD_SOURCES = frozenset({"greenhouse", "lever", "ashby"})
BOARD_TOKEN_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,199}")


class BoardCollectionSummary(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True)

    received: int
    raw_inserted: int
    jobs_created: int
    jobs_updated: int
    unnormalized: int
    identity_merges: int
    duplicate_candidates: int
    jobs_seen: int
    jobs_missed: int
    jobs_closed: int
    jobs_reopened: int


def _board_token(source_id: str) -> str | None:
    """Return the board part of a board-qualified provider identity."""
    try:
        value = json.loads(source_id)
    except json.JSONDecodeError:
        return None
    if isinstance(value, list) and len(value) == 2:
        board, provider_id = value
        if isinstance(board, str) and isinstance(provider_id, str):
            return board
    return None


def record_board_collection(
    connection: sqlite3.Connection,
    source: str,
    board_token: str,
    postings: Sequence[RawPosting],
    *,
    observed_at: datetime,
    region: str = "global",
    close_after_missed_fetches: int = DEFAULT_CLOSE_AFTER_MISSED_FETCHES,
) -> BoardCollectionSummary:
    """Store one complete board read and update missed-fetch counts atomically.

    Pass only the full result of a successful board read. An empty sequence
    means the board listed no postings and counts as a miss for its stored jobs.
    Misses are counted per job and board; a job closes only when every board it
    came from has missed it the configured number of consecutive times, and
    jobs.missed_fetches holds the smallest per-board count.
    Failed or partial reads must not reach this function, so they never count.
    A job listed again reopens and its count resets. Each board read must be
    strictly newer than the previous recorded read of that board; replayed or
    out-of-order reads are refused. Provider identities do not record the Lever
    region, so a token tracked under one region is refused for the other rather
    than letting either read count misses against the other's jobs.
    """
    if source not in BOARD_SOURCES:
        raise IngestionError("Lifecycle tracking requires a public ATS board")
    if not isinstance(board_token, str) or not BOARD_TOKEN_PATTERN.fullmatch(board_token):
        raise IngestionError("Invalid board token")
    if region not in {"global", "eu"} or (region == "eu" and source != "lever"):
        raise IngestionError("Invalid board region")
    if type(close_after_missed_fetches) is not int or not 1 <= close_after_missed_fetches <= 100:
        raise IngestionError("Missed-fetch threshold must be between 1 and 100")
    if not isinstance(observed_at, datetime) or observed_at.utcoffset() is None:
        raise IngestionError("Board observation time must include a timezone")
    validated = [_validate_posting(posting) for posting in postings]
    seen_source_ids: set[str] = set()
    for posting in validated:
        if (
            posting.source != source
            or _board_token(posting.source_id) != board_token
            or posting.fetched_at != observed_at
        ):
            raise IngestionError("Posting does not belong to this board observation")
        seen_source_ids.add(posting.source_id)
    timestamp = observed_at.astimezone(UTC).isoformat(timespec="microseconds")
    if connection.execute("PRAGMA foreign_keys").fetchone()[0] != 1:
        raise IngestionError("Enable foreign keys before ingestion")
    savepoint = f"board_{uuid4().hex}"
    connection.execute(f"SAVEPOINT {savepoint}")
    try:
        previous = connection.execute(
            "SELECT MAX(observed_at) FROM board_observations WHERE source = ? AND board_token = ?",
            (source, board_token),
        ).fetchone()[0]
        if previous is not None and timestamp <= previous:
            raise IngestionError("Board read is not newer than its previous recorded read")
        regions = connection.execute(
            "SELECT DISTINCT region FROM board_observations WHERE source = ? AND board_token = ?",
            (source, board_token),
        ).fetchall()
        if any(row[0] != region for row in regions):
            raise IngestionError("Board token is already tracked for another region")
        ingestion = ingest_postings(connection, validated)
        connection.execute(
            "INSERT INTO board_observations "
            "(source, board_token, region, observed_at, posting_count) VALUES (?, ?, ?, ?, ?)",
            (source, board_token, region, timestamp, len(validated)),
        )
        rows = connection.execute(
            "SELECT job_sources.job_id, raw_postings.source_id FROM job_sources "
            "JOIN raw_postings ON raw_postings.id = job_sources.raw_posting_id "
            "WHERE raw_postings.source = ?",
            (source,),
        ).fetchall()
        board_jobs: set[int] = set()
        seen_jobs: set[int] = set()
        for job_id, source_id in rows:
            if _board_token(source_id) != board_token:
                continue
            board_jobs.add(int(job_id))
            if source_id in seen_source_ids:
                seen_jobs.add(int(job_id))
        closed = reopened = 0
        for job_id in sorted(board_jobs):
            # Each board keeps its own consecutive-miss count for the job.
            state = connection.execute(
                "SELECT missed_fetches FROM job_board_states "
                "WHERE job_id = ? AND source = ? AND board_token = ?",
                (job_id, source, board_token),
            ).fetchone()
            missed = 0 if job_id in seen_jobs else (int(state[0]) if state else 0) + 1
            board_status = "closed" if missed >= close_after_missed_fetches else "open"
            connection.execute(
                "INSERT INTO job_board_states "
                "(job_id, source, board_token, missed_fetches, status) VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT (job_id, source, board_token) DO UPDATE SET "
                "missed_fetches = excluded.missed_fetches, status = excluded.status",
                (job_id, source, board_token, missed, board_status),
            )
            # A job stays open while any of its boards still lists it.
            any_open, fewest_misses = connection.execute(
                "SELECT MAX(status = 'open'), MIN(missed_fetches) FROM job_board_states "
                "WHERE job_id = ?",
                (job_id,),
            ).fetchone()
            previous = connection.execute(
                "SELECT status FROM jobs WHERE id = ?", (job_id,)
            ).fetchone()[0]
            status = "open" if any_open else "closed"
            if previous == "open" and status == "closed":
                closed += 1
                connection.execute(
                    "UPDATE jobs SET status = 'closed', missed_fetches = ?, closed_at = ? "
                    "WHERE id = ?",
                    (fewest_misses, timestamp, job_id),
                )
            elif status == "open":
                if previous != "open":
                    reopened += 1
                connection.execute(
                    "UPDATE jobs SET status = 'open', missed_fetches = ?, closed_at = NULL "
                    "WHERE id = ?",
                    (fewest_misses, job_id),
                )
            else:
                connection.execute(
                    "UPDATE jobs SET missed_fetches = ? WHERE id = ?", (fewest_misses, job_id)
                )
        connection.execute(f"RELEASE SAVEPOINT {savepoint}")
    except BaseException:
        connection.execute(f"ROLLBACK TO SAVEPOINT {savepoint}")
        connection.execute(f"RELEASE SAVEPOINT {savepoint}")
        raise
    return BoardCollectionSummary(
        received=ingestion.received,
        raw_inserted=ingestion.raw_inserted,
        jobs_created=ingestion.jobs_created,
        jobs_updated=ingestion.jobs_updated,
        unnormalized=ingestion.unnormalized,
        identity_merges=ingestion.identity_merges,
        duplicate_candidates=ingestion.duplicate_candidates,
        jobs_seen=len(seen_jobs),
        jobs_missed=len(board_jobs) - len(seen_jobs),
        jobs_closed=closed,
        jobs_reopened=reopened,
    )
