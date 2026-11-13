"""Verify transactional ingestion and literal local search with synthetic postings."""

import json
import sqlite3
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from jobcopilot.db.database import connect_database, migrate_database
from jobcopilot.ingest import IngestionError, ingest_postings, search_jobs
from jobcopilot.ingest.normalize import canonicalize_url
from jobcopilot.sources.models import RawPosting

NOW = datetime(2026, 1, 2, tzinfo=UTC)


@pytest.fixture
def database(tmp_path: Path) -> Any:
    connection = connect_database(tmp_path / "synthetic.sqlite")
    migrate_database(connection)
    yield connection
    connection.close()


def posting(**changes: Any) -> RawPosting:
    values: dict[str, Any] = {
        "source": "greenhouse",
        "source_id": '["example", "1"]',
        "url": "https://jobs.example/role?requisition=1&utm_source=test",
        "fetched_at": NOW,
        "title": "  ML   Engineer ",
        "company": "  Synthetic  Company ",
        "location": " Montréal  ",
        "description_text": "Python and SQL",
        "payload_json": '{"id": 1}',
    }
    return RawPosting(**(values | changes))


def test_idempotent_ingestion_preserves_snapshot_and_normalizes(
    database: sqlite3.Connection,
) -> None:
    first = ingest_postings(database, [posting()])
    assert (first.raw_inserted, first.jobs_created, first.unnormalized) == (1, 1, 0)
    second = ingest_postings(database, [posting()])
    assert (second.raw_inserted, second.jobs_created, second.jobs_updated) == (0, 0, 0)
    records = search_jobs(database)
    assert len(records) == 1
    assert records[0].company == "Synthetic Company"
    assert records[0].title == "ML Engineer"
    assert records[0].location == "Montréal"
    assert records[0].url_canonical == "https://jobs.example/role?requisition=1"
    raw = database.execute("SELECT url, payload_json FROM raw_postings").fetchone()
    assert raw[0] == posting().url
    snapshot = json.loads(raw[1])
    assert snapshot["version"] == 1
    assert snapshot["original_payload_json"] == posting().payload_json
    assert snapshot["title"] == posting().title
    assert database.execute("SELECT count(*) FROM job_sources").fetchone()[0] == 1
    assert not database.in_transaction


def test_changed_and_older_snapshots_preserve_latest_facts(database: sqlite3.Connection) -> None:
    ingest_postings(database, [posting()])
    ingest_postings(
        database, [posting(fetched_at=NOW + timedelta(days=1), title="Senior Engineer")]
    )
    ingest_postings(database, [posting(fetched_at=NOW - timedelta(days=1), title="Old Engineer")])
    record = search_jobs(database)[0]
    assert record.title == "Senior Engineer"
    assert record.first_seen == (NOW - timedelta(days=1)).isoformat()
    assert record.last_seen == (NOW + timedelta(days=1)).isoformat()
    assert database.execute("SELECT count(*) FROM raw_postings").fetchone()[0] == 3
    assert database.execute("SELECT count(*) FROM job_sources").fetchone()[0] == 3


def test_repeated_content_advances_observation_time(database: sqlite3.Connection) -> None:
    ingest_postings(database, [posting()])
    summary = ingest_postings(database, [posting(fetched_at=NOW + timedelta(days=1))])
    assert summary.raw_inserted == 0 and summary.jobs_updated == 1
    assert search_jobs(database)[0].last_seen == (NOW + timedelta(days=1)).isoformat()


def test_timestamps_are_compared_in_utc(database: sqlite3.Connection) -> None:
    ingest_postings(database, [posting()])
    same_time = NOW.astimezone(timezone(timedelta(hours=-4)))
    assert ingest_postings(database, [posting(fetched_at=same_time)]).jobs_updated == 0


def test_multi_source_exact_url_links_one_job(database: sqlite3.Connection) -> None:
    ingest_postings(database, [posting()])
    summary = ingest_postings(database, [posting(source="lever", source_id="lever-1")])
    assert summary.jobs_created == 0 and summary.raw_inserted == 1
    assert len(search_jobs(database)) == 1
    assert database.execute("SELECT count(*) FROM job_sources").fetchone()[0] == 2


@pytest.mark.parametrize(
    "changes",
    [
        {"source_id": "other-requisition"},
        {"company": "Different Company"},
        {"url": "https://jobs.example/different"},
        {"title": "Conflicting title"},
    ],
)
def test_conflicts_roll_back_whole_batch(
    database: sqlite3.Connection, changes: dict[str, Any]
) -> None:
    ingest_postings(database, [posting()])
    new_job = posting(source_id="2", url="https://jobs.example/other")
    with pytest.raises(IngestionError):
        ingest_postings(database, [new_job, posting(**changes)])
    assert len(search_jobs(database)) == 1
    assert database.execute("SELECT count(*) FROM raw_postings").fetchone()[0] == 1


def test_distinct_requisitions_with_same_text_remain_separate(database: sqlite3.Connection) -> None:
    ingest_postings(
        database,
        [posting(), posting(source_id="2", url="https://jobs.example/role?requisition=2")],
    )
    assert len(search_jobs(database)) == 2


@pytest.mark.parametrize("changes", [{"company": None}, {"title": None}, {"url": None}])
def test_incomplete_postings_are_retained_raw_only(
    database: sqlite3.Connection, changes: dict[str, Any]
) -> None:
    summary = ingest_postings(database, [posting(**changes)])
    assert summary.unnormalized == 1 and summary.raw_inserted == 1
    assert search_jobs(database) == []
    row = database.execute("SELECT url FROM raw_postings").fetchone()
    assert row[0] == (changes.get("url", posting().url) or "")


def test_outer_transaction_is_preserved(database: sqlite3.Connection) -> None:
    database.execute("BEGIN")
    database.execute("INSERT INTO companies (name, normalized_name) VALUES ('Owner work', 'owner')")
    ingest_postings(database, [posting()])
    assert database.in_transaction
    database.rollback()
    assert search_jobs(database) == []
    assert database.execute("SELECT count(*) FROM companies").fetchone()[0] == 0


def test_failed_batch_preserves_outer_work(database: sqlite3.Connection) -> None:
    ingest_postings(database, [posting()])
    database.execute("BEGIN")
    database.execute("INSERT INTO companies (name, normalized_name) VALUES ('Owner work', 'owner')")
    with pytest.raises(IngestionError):
        ingest_postings(database, [posting(source_id="conflict")])
    assert database.in_transaction
    assert database.execute("SELECT count(*) FROM companies").fetchone()[0] == 2
    database.rollback()


def test_invalid_constructed_posting_is_revalidated(database: sqlite3.Connection) -> None:
    malformed = RawPosting.model_construct(**(posting().model_dump() | {"description_text": ""}))
    with pytest.raises(IngestionError):
        ingest_postings(database, [posting(), malformed])
    assert database.execute("SELECT count(*) FROM raw_postings").fetchone()[0] == 0


def test_missing_schema_is_not_implicitly_migrated() -> None:
    connection = sqlite3.connect(":memory:")
    connection.execute("PRAGMA foreign_keys = ON")
    try:
        with pytest.raises(sqlite3.OperationalError):
            ingest_postings(connection, [posting()])
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 0
        assert not connection.in_transaction
    finally:
        connection.close()


def test_search_is_literal_parameterized_and_read_only(database: sqlite3.Connection) -> None:
    ingest_postings(database, [posting(description_text="100% Python_under_score \\ path")])
    before = database.total_changes
    assert len(search_jobs(database, "%")) == 1
    assert len(search_jobs(database, "_")) == 1
    assert len(search_jobs(database, "\\")) == 1
    assert len(search_jobs(database, "Montréal")) == 1
    assert search_jobs(database, "' OR 1=1 --") == []
    assert search_jobs(database, "other_") == []
    assert database.total_changes == before
    assert not database.in_transaction


def test_search_pagination_and_validation(database: sqlite3.Connection) -> None:
    ingest_postings(database, [posting(), posting(source_id="2", url="https://jobs.example/2")])
    assert search_jobs(database, limit=1)[0].id != search_jobs(database, limit=1, offset=1)[0].id
    for kwargs in ({"limit": True}, {"limit": 0}, {"offset": -1}, {"offset": True}):
        with pytest.raises(ValueError):
            search_jobs(database, **kwargs)


def test_canonical_url_removes_only_known_tracking() -> None:
    assert (
        canonicalize_url(
            "https://JOBS.EXAMPLE:443/role?req=12&utm_source=test&custom=1&req=13#position"
        )
        == "https://jobs.example/role?req=12&custom=1&req=13#position"
    )
    assert canonicalize_url("https://jobs.example/a/") != canonicalize_url("https://jobs.example/a")
    with pytest.raises(ValueError):
        canonicalize_url("http://jobs.example/a")


def test_raw_envelopes_retain_historical_import_context(database: sqlite3.Connection) -> None:
    first = posting(source="paste", payload_json='{"text": "Original pasted text"}')
    later = posting(
        source="paste",
        fetched_at=NOW + timedelta(days=1),
        title="Updated title",
        location="Toronto",
        description_text="Updated pasted description",
        company="Synthetic Company",
        payload_json='{"text": "Original pasted text"}',
    )
    ingest_postings(database, [first, later])
    rows = database.execute(
        "SELECT payload_json, content_hash FROM raw_postings ORDER BY fetched_at"
    ).fetchall()
    assert len(rows) == 2
    for row, original in zip(rows, (first, later), strict=True):
        snapshot = json.loads(row[0])
        for field in (
            "source",
            "source_id",
            "url",
            "title",
            "company",
            "location",
            "description_text",
        ):
            assert snapshot[field] == getattr(original, field)
        assert snapshot["fetched_at"] == original.fetched_at.astimezone(UTC).isoformat()
        assert snapshot["original_payload_json"] == original.payload_json
        assert row[1] == original.content_hash
    ingest_postings(
        database, [posting(**(later.model_dump() | {"fetched_at": NOW + timedelta(days=2)}))]
    )
    assert (
        database.execute(
            "SELECT payload_json, content_hash FROM raw_postings ORDER BY fetched_at"
        ).fetchall()
        == rows
    )


@pytest.mark.parametrize(
    "query",
    [
        "req=%FF",
        "req=%FE",
        "req=a+b",
        "req=a%20b",
        "signature=ABC%2f%2B&req=2&req=1",
        "req=1&&req=2&",
        "bad%FFkey=1",
        "bad%ZZkey=2",
        "req",
        "req=",
    ],
)
def test_canonical_url_preserves_raw_requisition_query(query: str) -> None:
    url = f"https://jobs.example/role?{query}"
    assert canonicalize_url(url) == url


def test_canonical_url_does_not_collapse_distinct_query_encodings() -> None:
    for first, second in (("%FF", "%FE"), ("a+b", "a%20b"), ("%2f", "%2F")):
        assert canonicalize_url(f"https://jobs.example/role?req={first}") != canonicalize_url(
            f"https://jobs.example/role?req={second}"
        )
    assert (
        canonicalize_url("https://jobs.example/role?signature=A%2fb&%75tm_source=test&req=2&req=1")
        == "https://jobs.example/role?signature=A%2fb&req=2&req=1"
    )


def test_distinct_non_utf8_requisitions_are_not_merged(database: sqlite3.Connection) -> None:
    ingest_postings(
        database,
        [
            posting(url="https://jobs.example/role?req=%FF"),
            posting(source_id="2", url="https://jobs.example/role?req=%FE"),
        ],
    )
    assert len(search_jobs(database)) == 2
