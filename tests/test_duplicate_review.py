"""Check explicit candidate verdicts and proposal persistence with synthetic jobs."""

import json
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from jobcopilot.db import connect_database, database, migrate_database
from jobcopilot.ingest.repository import (
    IngestionError,
    ingest_postings,
    list_duplicate_candidates,
    review_duplicate_candidate,
)
from jobcopilot.sources.models import RawPosting

if TYPE_CHECKING:
    from jobcopilot.ingest.similarity import DescriptionCandidate

NOW = "2026-11-16T12:00:00+00:00"


@pytest.fixture
def connection(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    with closing(connect_database(tmp_path / "synthetic.sqlite3")) as opened:
        migrate_database(opened)
        ingest_postings(opened, [posting(1), posting(2)])
        yield opened


def posting(number: int, company: str = "Synthetic Birch") -> RawPosting:
    return RawPosting(
        source="paste",
        source_id=str(number),
        url=f"https://example.invalid/{number}",
        fetched_at=datetime(2026, 11, 16, tzinfo=UTC),
        company=company,
        title="ML Engineer",
        location="Moncton",
        description_text="Build Python forecasting services.",
        payload_json="{}",
    )


@pytest.mark.parametrize("verdict", ["duplicate", "distinct"])
def test_review_records_verdict_without_merging(
    connection: sqlite3.Connection, verdict: str
) -> None:
    before = {
        name: [tuple(row) for row in connection.execute(f"SELECT * FROM {name}")]
        for name in ("jobs", "job_sources", "raw_postings", "applications", "evidence")
    }
    reviewed = review_duplicate_candidate(connection, 2, 1, verdict, "owner", NOW)
    assert (reviewed.status, reviewed.reviewed_by, reviewed.reviewed_at) == (verdict, "owner", NOW)
    assert list_duplicate_candidates(connection) == []
    assert len(list_duplicate_candidates(connection, verdict)) == 1
    for name, rows in before.items():
        assert [tuple(row) for row in connection.execute(f"SELECT * FROM {name}")] == rows
    retry = review_duplicate_candidate(connection, 1, 2, verdict, "another-reviewer", NOW)
    assert retry == reviewed
    with pytest.raises(IngestionError, match="different review verdict"):
        review_duplicate_candidate(
            connection, 1, 2, "distinct" if verdict == "duplicate" else "duplicate", "owner", NOW
        )
    assert connection.execute("PRAGMA foreign_key_check").fetchall() == []


@pytest.mark.parametrize(
    "left,right,verdict,reviewer,time",
    [
        (1, 999, "duplicate", "owner", NOW),
        (1, 1, "duplicate", "owner", NOW),
        (True, 2, "duplicate", "owner", NOW),
        (1, 2, "pending", "owner", NOW),
        (1, 2, "merge", "owner", NOW),
        (1, 2, "distinct", "", NOW),
        (1, 2, "distinct", "owner\nrecord", NOW),
        (1, 2, "distinct", "owner", "2026-11-16"),
    ],
)
def test_bad_review_inputs_leave_candidate_pending(
    connection: sqlite3.Connection, left: int, right: int, verdict: str, reviewer: str, time: str
) -> None:
    with pytest.raises(IngestionError):
        review_duplicate_candidate(connection, left, right, verdict, reviewer, time)
    assert len(list_duplicate_candidates(connection)) == 1


def test_review_preserves_outer_transaction(connection: sqlite3.Connection) -> None:
    connection.execute("BEGIN")
    review_duplicate_candidate(connection, 1, 2, "distinct", "owner", NOW)
    assert connection.in_transaction
    connection.rollback()
    assert list_duplicate_candidates(connection)[0].status == "pending"


def test_duplicate_review_upgrade_preserves_populated_queue(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    earlier = tmp_path / "migrations"
    earlier.mkdir()
    for path in database.MIGRATIONS_DIRECTORY.glob("*.sql"):
        if int(path.name.split("_", 1)[0]) <= 8:
            (earlier / path.name).write_bytes(path.read_bytes())
    storage = tmp_path / "upgrade.sqlite3"
    with closing(connect_database(storage)) as opened:
        with monkeypatch.context() as patch:
            patch.setattr(database, "MIGRATIONS_DIRECTORY", earlier)
            assert migrate_database(opened) == 8
        ingest_postings(opened, [posting(1), posting(2)])
        before = tuple(opened.execute("SELECT * FROM duplicate_candidates").fetchone())
        migrate_database(opened)
        assert tuple(opened.execute("SELECT * FROM duplicate_candidates").fetchone())[:6] == before
        assert list_duplicate_candidates(opened)[0].reviewed_by is None
        assert (
            review_duplicate_candidate(opened, 1, 2, "distinct", "owner", NOW).status == "distinct"
        )
        assert opened.execute("PRAGMA foreign_key_check").fetchall() == []


def proposal(
    connection: sqlite3.Connection, left: int = 1, right: int = 2
) -> "DescriptionCandidate":
    from jobcopilot.ingest.similarity import DescriptionCandidate, current_similarity_fingerprint

    return DescriptionCandidate(
        job_id=left,
        other_job_id=right,
        left_fingerprint=current_similarity_fingerprint(connection, left),
        right_fingerprint=current_similarity_fingerprint(connection, right),
        score=0.99,
        threshold=0.95,
        model_name="synthetic-embedding",
        model_revision="a" * 64,
        embedding_context=2048,
    )


def test_persist_description_proposal_metadata_and_preserve_verdict(
    connection: sqlite3.Connection,
) -> None:
    from jobcopilot.ingest.repository import persist_description_candidates

    proposed = proposal(connection)
    assert persist_description_candidates(connection, [proposed], NOW) == 0
    pending = list_duplicate_candidates(connection)[0]
    metadata = json.loads(pending.proposal_metadata_json or "{}")
    assert metadata["model_revision"] == "a" * 64
    assert metadata["left_fingerprint"] == proposed.left_fingerprint
    reviewed = review_duplicate_candidate(connection, 1, 2, "distinct", "owner", NOW)
    changed = proposed.model_copy(update={"score": 0.98})
    assert persist_description_candidates(connection, [changed], NOW) == 0
    assert list_duplicate_candidates(connection, "distinct")[0] == reviewed


def test_description_proposal_adds_only_pending_pair(connection: sqlite3.Connection) -> None:
    from jobcopilot.ingest.repository import persist_description_candidates

    connection.execute("DELETE FROM duplicate_candidates")
    connection.commit()
    jobs = [tuple(row) for row in connection.execute("SELECT * FROM jobs")]
    sources = [tuple(row) for row in connection.execute("SELECT * FROM job_sources")]
    proposed = proposal(connection)
    assert persist_description_candidates(connection, [proposed], NOW) == 1
    assert persist_description_candidates(connection, [proposed], NOW) == 0
    queued = list_duplicate_candidates(connection)[0]
    assert queued.reason == "description_similarity_requires_review"
    assert queued.status == "pending" and queued.reviewed_by is None
    assert [tuple(row) for row in connection.execute("SELECT * FROM jobs")] == jobs
    assert [tuple(row) for row in connection.execute("SELECT * FROM job_sources")] == sources


@pytest.mark.parametrize("change", ["description", "source", "company"])
def test_stale_description_proposals_are_refused(
    connection: sqlite3.Connection, change: str
) -> None:
    from jobcopilot.ingest.repository import persist_description_candidates

    proposed = proposal(connection)
    if change == "description":
        connection.execute(
            "UPDATE jobs SET description_text = 'Changed synthetic facts' WHERE id = 2"
        )
    elif change == "source":
        connection.execute("UPDATE raw_postings SET content_hash = ? WHERE id = 2", ("b" * 64,))
    else:
        connection.execute("UPDATE companies SET name = 'Different synthetic identity'")
    with pytest.raises(ValueError):
        persist_description_candidates(connection, [proposed], NOW)
    assert list_duplicate_candidates(connection)[0].proposal_metadata_json is None


def test_description_batch_failure_rolls_back_proposals(connection: sqlite3.Connection) -> None:
    from jobcopilot.ingest.repository import persist_description_candidates

    connection.execute("DELETE FROM duplicate_candidates")
    connection.commit()
    valid = proposal(connection)
    stale = valid.model_copy(update={"right_fingerprint": "b" * 64})
    connection.execute("BEGIN")
    with pytest.raises(ValueError):
        persist_description_candidates(connection, [valid, stale], NOW)
    assert connection.in_transaction
    assert list_duplicate_candidates(connection) == []
    connection.rollback()


def test_description_cross_employer_proposals_are_refused(connection: sqlite3.Connection) -> None:
    from jobcopilot.ingest.repository import persist_description_candidates

    ingest_postings(connection, [posting(3, company="Synthetic Maple")])
    proposed = proposal(connection, 1, 3)
    with pytest.raises(IngestionError, match="identity"):
        persist_description_candidates(connection, [proposed], NOW)
    assert len(list_duplicate_candidates(connection)) == 1


def test_description_provider_identity_conflict_vetoes_similarity(tmp_path: Path) -> None:
    from jobcopilot.ingest.repository import persist_description_candidates

    with closing(connect_database(tmp_path / "identities.sqlite3")) as opened:
        migrate_database(opened)
        first = posting(1).model_copy(update={"source": "greenhouse", "source_id": "req-1"})
        second = posting(2).model_copy(update={"source": "greenhouse", "source_id": "req-2"})
        ingest_postings(opened, [first, second])
        proposed = proposal(opened)
        with pytest.raises(IngestionError, match="identity"):
            persist_description_candidates(opened, [proposed], NOW)
        assert list_duplicate_candidates(opened) == []
