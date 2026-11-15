"""Verify stored evidence is transactional and tied to unchanged source text."""

from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from jobcopilot.db import connect_database, migrate_database
from jobcopilot.extract.repository import persist_extraction
from jobcopilot.extract.schema import validate_extraction
from jobcopilot.ingest.repository import ingest_postings
from jobcopilot.sources import import_pasted_text


def test_repeat_persistence_preserves_one_complete_version(tmp_path: Path) -> None:
    with closing(connect_database(tmp_path / "jobs.sqlite3")) as connection:
        migrate_database(connection)
        posting = import_pasted_text(
            "Python", url="https://jobs.example/one", title="Engineer", company="Synthetic"
        )
        ingest_postings(connection, [posting])
        checked = validate_extraction(
            "Python",
            {
                "must_have_skills": [
                    {
                        "value": "Python",
                        "span": {"start": 0, "end": 6, "quote": "Python"},
                    }
                ]
            },
        )
        for _ in range(2):
            assert persist_extraction(connection, 1, "Python", checked, "model:revision") == 1
        rows = connection.execute(
            "SELECT span_start, span_end, extractor_version FROM job_fields"
        ).fetchall()
        assert [tuple(row) for row in rows] == [(0, 6, "model:revision")]
        assert not connection.in_transaction


def test_changed_source_invalidates_fields_and_refuses_stale_generation(tmp_path: Path) -> None:
    with closing(connect_database(tmp_path / "jobs.sqlite3")) as connection:
        migrate_database(connection)
        now = datetime(2026, 1, 1, tzinfo=UTC)
        posting = import_pasted_text(
            "Python",
            url="https://jobs.example/one",
            title="Engineer",
            company="Synthetic",
            fetched_at=now,
        )
        ingest_postings(connection, [posting])
        checked = validate_extraction(
            "Python",
            {
                "title": {
                    "value": "Python",
                    "span": {"start": 0, "end": 6, "quote": "Python"},
                }
            },
        )
        persist_extraction(connection, 1, "Python", checked, "v1")
        skill_id = connection.execute(
            "SELECT id FROM skills WHERE canonical_name = 'Python'"
        ).fetchone()[0]
        connection.execute(
            "INSERT INTO job_skills (job_id, skill_id, level, span_start, span_end, "
            "extractor_version) VALUES (1, ?, 'must', 0, 6, 'v1')",
            (skill_id,),
        )
        connection.commit()
        newer = import_pasted_text(
            "SQL",
            url=posting.url,
            title=posting.title,
            company=posting.company,
            fetched_at=now + timedelta(days=1),
        )
        ingest_postings(connection, [newer])
        assert connection.execute("SELECT count(*) FROM job_fields").fetchone()[0] == 0
        assert connection.execute("SELECT count(*) FROM job_skills").fetchone()[0] == 0
        with pytest.raises(ValueError, match="changed"):
            persist_extraction(connection, 1, "Python", checked, "v1")
        assert not connection.in_transaction


def test_persistence_does_not_commit_callers_transaction(tmp_path: Path) -> None:
    with closing(connect_database(tmp_path / "jobs.sqlite3")) as connection:
        migrate_database(connection)
        posting = import_pasted_text(
            "Python", url="https://jobs.example/one", title="Engineer", company="Synthetic"
        )
        ingest_postings(connection, [posting])
        checked = validate_extraction(
            "Python",
            {
                "title": {
                    "value": "Python",
                    "span": {"start": 0, "end": 6, "quote": "Python"},
                }
            },
        )
        connection.execute("BEGIN")
        persist_extraction(connection, 1, "Python", checked, "v1")
        assert connection.in_transaction
        connection.rollback()
        assert connection.execute("SELECT count(*) FROM job_fields").fetchone()[0] == 0


def test_existing_only_connection_cannot_create_storage(tmp_path: Path) -> None:
    path = tmp_path / "missing.sqlite3"
    import sqlite3

    with pytest.raises(sqlite3.OperationalError):
        connect_database(path, must_exist=True)
    assert not path.exists()
