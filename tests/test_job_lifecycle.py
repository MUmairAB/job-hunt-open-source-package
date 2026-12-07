"""Verify missed-fetch closing and reopening with synthetic board reads."""

import json
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from jobcopilot.config import Settings
from jobcopilot.db import connect_database, database, migrate_database
from jobcopilot.ingest import IngestionError, ingest_postings
from jobcopilot.ingest.lifecycle import record_board_collection
from jobcopilot.sources.directory import BoardDirectory, collect_directory
from jobcopilot.sources.models import RawPosting
from jobcopilot.sources.transport import SourceResponse

START = datetime(2026, 1, 1, tzinfo=UTC)

LATEST_SCHEMA = len(list(database.MIGRATIONS_DIRECTORY.glob("[0-9]*_*.sql")))


@pytest.fixture
def connection(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    with closing(connect_database(tmp_path / "synthetic.sqlite3")) as opened:
        migrate_database(opened)
        yield opened


def posting(identifier: str, observed_at: datetime, board: str = "example") -> RawPosting:
    return RawPosting(
        source="greenhouse",
        source_id=json.dumps([board, identifier]),
        url=f"https://jobs.example/{board}/{identifier}",
        fetched_at=observed_at,
        title="ML Engineer",
        company="Synthetic Company" if board == "example" else "Other Company",
        location="Toronto",
        description_text="Python",
        payload_json=json.dumps({"id": identifier}),
    )


def legacy_ingest(connection: sqlite3.Connection, postings: list[RawPosting]) -> None:
    """Write rows as pre-004 ingestion did: exact canonical URL identity only."""
    from jobcopilot.ingest.normalize import canonicalize_url, normalize_company_name

    for item in postings:
        assert item.company and item.title and item.url
        timestamp = item.fetched_at.astimezone(UTC).isoformat()
        envelope = json.dumps({"version": 1, "original_payload_json": item.payload_json})
        raw_id = connection.execute(
            "INSERT INTO raw_postings (source, source_id, url, fetched_at, payload_json, "
            "content_hash) VALUES (?, ?, ?, ?, ?, ?)",
            (item.source, item.source_id, item.url, timestamp, envelope, item.content_hash),
        ).lastrowid
        connection.execute(
            "INSERT OR IGNORE INTO companies (name, normalized_name) VALUES (?, ?)",
            (item.company, normalize_company_name(item.company)),
        )
        company_id = connection.execute(
            "SELECT id FROM companies WHERE normalized_name = ?",
            (normalize_company_name(item.company),),
        ).fetchone()[0]
        url = canonicalize_url(item.url)
        connection.execute(
            "INSERT OR IGNORE INTO jobs (company_id, title, location, url_canonical, "
            "description_text, first_seen, last_seen) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                company_id,
                item.title,
                item.location,
                url,
                item.description_text,
                timestamp,
                timestamp,
            ),
        )
        job_id = connection.execute(
            "SELECT id FROM jobs WHERE url_canonical = ?", (url,)
        ).fetchone()[0]
        connection.execute("INSERT INTO job_sources VALUES (?, ?)", (job_id, raw_id))


def read(
    connection: sqlite3.Connection, day: int, identifiers: list[str], threshold: int = 3
) -> Any:
    observed_at = START + timedelta(days=day)
    return record_board_collection(
        connection,
        "greenhouse",
        "example",
        [posting(identifier, observed_at) for identifier in identifiers],
        observed_at=observed_at,
        close_after_missed_fetches=threshold,
    )


def state(connection: sqlite3.Connection, identifier: str) -> tuple[str, int, str | None]:
    row = connection.execute(
        "SELECT status, missed_fetches, closed_at FROM jobs WHERE url_canonical = ?",
        (f"https://jobs.example/example/{identifier}",),
    ).fetchone()
    return row[0], row[1], row[2]


def test_job_closes_after_consecutive_misses_and_reopens_when_listed(
    connection: sqlite3.Connection,
) -> None:
    read(connection, 0, ["kept", "dropped"])
    read(connection, 1, ["kept"])
    summary = read(connection, 2, ["kept"])
    assert (summary.jobs_seen, summary.jobs_missed, summary.jobs_closed) == (1, 1, 0)
    assert state(connection, "dropped") == ("open", 2, None)
    summary = read(connection, 3, ["kept"])
    assert summary.jobs_closed == 1
    assert state(connection, "dropped") == (
        "closed",
        3,
        (START + timedelta(days=3)).isoformat(timespec="microseconds"),
    )
    assert state(connection, "kept") == ("open", 0, None)
    assert read(connection, 4, ["kept"]).jobs_closed == 0
    assert state(connection, "dropped")[:2] == ("closed", 4)
    summary = read(connection, 5, ["kept", "dropped"])
    assert summary.jobs_reopened == 1
    assert state(connection, "dropped") == ("open", 0, None)
    assert not connection.in_transaction


def test_listing_again_before_threshold_resets_count(connection: sqlite3.Connection) -> None:
    read(connection, 0, ["one"])
    read(connection, 1, [])
    read(connection, 2, [])
    read(connection, 3, ["one"])
    read(connection, 4, [])
    read(connection, 5, [])
    assert state(connection, "one") == ("open", 2, None)


def test_empty_complete_read_counts_as_a_miss(connection: sqlite3.Connection) -> None:
    read(connection, 0, ["one"])
    summary = read(connection, 1, [], threshold=1)
    assert (summary.received, summary.jobs_missed, summary.jobs_closed) == (0, 1, 1)
    assert state(connection, "one")[0] == "closed"


def test_replayed_or_older_read_is_refused_without_changes(
    connection: sqlite3.Connection,
) -> None:
    read(connection, 0, ["one"])
    read(connection, 2, [])
    for day in (2, 1):
        with pytest.raises(IngestionError, match="newer"):
            read(connection, day, ["new"])
    assert state(connection, "one") == ("open", 1, None)
    assert connection.execute("SELECT count(*) FROM raw_postings").fetchone()[0] == 1
    assert connection.execute("SELECT count(*) FROM board_observations").fetchone()[0] == 2


def test_other_boards_and_pasted_jobs_are_untouched(connection: sqlite3.Connection) -> None:
    other = START - timedelta(days=1)
    ingest_postings(connection, [posting("foreign", other, board="other")])
    pasted = RawPosting(
        source="paste",
        source_id="pasted-text",
        url="https://jobs.example/pasted",
        fetched_at=other,
        title="ML Engineer",
        company="Synthetic Company",
        description_text="Python",
        payload_json="{}",
    )
    ingest_postings(connection, [pasted])
    read(connection, 0, [], threshold=1)
    statuses = connection.execute("SELECT status, missed_fetches FROM jobs").fetchall()
    assert [tuple(row) for row in statuses] == [("open", 0), ("open", 0)]


@pytest.mark.parametrize(
    "change",
    [
        {"source": "lever"},
        {"board": "other"},
        {"fetched_at": START + timedelta(seconds=1)},
    ],
)
def test_postings_must_belong_to_the_observed_board(
    connection: sqlite3.Connection, change: dict[str, Any]
) -> None:
    board = change.get("board", "example")
    item = posting("one", change.get("fetched_at", START), board=board)
    if "source" in change:
        item = item.model_copy(update={"source": change["source"]})
    with pytest.raises(IngestionError, match="belong"):
        record_board_collection(connection, "greenhouse", "example", [item], observed_at=START)
    assert connection.execute("SELECT count(*) FROM raw_postings").fetchone()[0] == 0
    assert connection.execute("SELECT count(*) FROM board_observations").fetchone()[0] == 0


@pytest.mark.parametrize(
    "arguments",
    [
        {"source": "paste"},
        {"board_token": "../bad"},
        {"close_after_missed_fetches": 0},
        {"close_after_missed_fetches": True},
        {"observed_at": datetime(2026, 1, 1)},
    ],
)
def test_invalid_observation_arguments_fail_before_writes(
    connection: sqlite3.Connection, arguments: dict[str, Any]
) -> None:
    values: dict[str, Any] = {
        "source": "greenhouse",
        "board_token": "example",
        "observed_at": START,
        "close_after_missed_fetches": 3,
    } | arguments
    with pytest.raises(IngestionError):
        record_board_collection(
            connection,
            values.pop("source"),
            values.pop("board_token"),
            [],
            **values,
        )
    assert connection.execute("SELECT count(*) FROM board_observations").fetchone()[0] == 0


def test_failed_directory_read_never_counts_as_a_miss(connection: sqlite3.Connection) -> None:
    read(connection, 0, ["one"])

    class FailedTransport:
        def get(self, url: str) -> SourceResponse:
            return SourceResponse(body=b"not JSON", final_url=url)

    directory = BoardDirectory.model_validate_json(
        json.dumps(
            {
                "schema_version": 1,
                "boards": [
                    {
                        "company": "Synthetic Company",
                        "source": "greenhouse",
                        "board_token": "example",
                        "reference_url": "https://job-boards.greenhouse.io/example",
                        "checked_date": "2026-01-01",
                        "canada_relevance_evidence_url": "https://job-boards.greenhouse.io/example",
                        "verification_status": "verified_board_reference",
                    }
                ],
            }
        )
    )
    for day in range(1, 5):
        outcomes = collect_directory(
            connection,
            directory,
            FailedTransport(),
            close_after_missed_fetches=1,
            now=lambda day=day: START + timedelta(days=day),
        )
        assert outcomes[0]["status"] == "FAILED"
    assert state(connection, "one") == ("open", 0, None)


def test_upgrade_preserves_existing_jobs_as_open(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    initial = tmp_path / "migrations"
    initial.mkdir()
    (initial / "001_initial.sql").write_text(
        (database.MIGRATIONS_DIRECTORY / "001_initial.sql").read_text(encoding="utf-8"),
        encoding="utf-8",
        newline="\n",
    )
    path = tmp_path / "upgrade.sqlite3"
    with monkeypatch.context() as patch:
        patch.setattr(database, "MIGRATIONS_DIRECTORY", initial)
        with closing(connect_database(path)) as connection:
            assert migrate_database(connection) == 1
            legacy_ingest(connection, [posting("one", START)])
            connection.commit()
    with closing(connect_database(path)) as connection:
        assert migrate_database(connection) == LATEST_SCHEMA
        assert state(connection, "one") == ("open", 0, None)
        assert connection.execute("SELECT count(*) FROM job_sources").fetchone()[0] == 1
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute("UPDATE jobs SET missed_fetches = -1")


def test_upgrade_from_job_level_counts_backfills_board_states(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    earlier = tmp_path / "migrations"
    earlier.mkdir()
    for name in ("001_initial.sql", "002_job_lifecycle.sql"):
        (earlier / name).write_text(
            (database.MIGRATIONS_DIRECTORY / name).read_text(encoding="utf-8"),
            encoding="utf-8",
            newline="\n",
        )
    path = tmp_path / "upgrade.sqlite3"
    with monkeypatch.context() as patch:
        patch.setattr(database, "MIGRATIONS_DIRECTORY", earlier)
        with closing(connect_database(path)) as connection:
            assert migrate_database(connection) == 2
            legacy_ingest(connection, [posting("one", START)])
            connection.execute("UPDATE jobs SET missed_fetches = 2")
            connection.commit()
    with closing(connect_database(path)) as connection:
        assert migrate_database(connection) == LATEST_SCHEMA
        rows = connection.execute("SELECT * FROM job_board_states").fetchall()
        assert [tuple(row) for row in rows] == [(1, "greenhouse", "example", 2, "open")]
        summary = read(connection, 1, [])
        assert summary.jobs_closed == 1


def merged_job_postings(day: int, boards: tuple[str, ...]) -> dict[str, list[RawPosting]]:
    url = "https://jobs.example/shared-role"
    postings: dict[str, list[RawPosting]] = {"greenhouse": [], "lever": []}
    for source in boards:
        observed = board_time(day, source)
        postings[source].append(
            RawPosting(
                source=source,  # type: ignore[arg-type]
                source_id=json.dumps([source + "board", "role"]),
                url=url,
                fetched_at=observed,
                title="ML Engineer",
                company="Synthetic Company",
                description_text="Python",
                payload_json="{}",
            )
        )
    return postings


def board_time(day: int, source: str) -> datetime:
    return START + timedelta(days=day, seconds=1 if source == "lever" else 0)


def read_both(connection: sqlite3.Connection, day: int, listed: tuple[str, ...]) -> None:
    postings = merged_job_postings(day, listed)
    for source in ("greenhouse", "lever"):
        record_board_collection(
            connection,
            source,
            source + "board",
            postings[source],
            observed_at=board_time(day, source),
            close_after_missed_fetches=3,
        )


def test_misses_from_different_boards_do_not_add_up(connection: sqlite3.Connection) -> None:
    read_both(connection, 0, ("greenhouse", "lever"))
    assert connection.execute("SELECT count(*) FROM jobs").fetchone()[0] == 1
    read_both(connection, 1, ())
    # Greenhouse now has two consecutive misses and Lever one: three in total.
    record_board_collection(
        connection,
        "greenhouse",
        "greenhouseboard",
        [],
        observed_at=board_time(2, "greenhouse"),
        close_after_missed_fetches=3,
    )
    status, missed = connection.execute("SELECT status, missed_fetches FROM jobs").fetchone()
    assert (status, missed) == ("open", 1)


def test_job_stays_open_while_another_board_lists_it(connection: sqlite3.Connection) -> None:
    read_both(connection, 0, ("greenhouse", "lever"))
    for day in range(1, 6):
        read_both(connection, day, ("lever",))
    states = dict(
        connection.execute("SELECT source, status FROM job_board_states ORDER BY source").fetchall()
    )
    assert states == {"greenhouse": "closed", "lever": "open"}
    assert connection.execute("SELECT status FROM jobs").fetchone()[0] == "open"
    for day in range(6, 9):
        read_both(connection, day, ())
    assert connection.execute("SELECT status FROM jobs").fetchone()[0] == "closed"
    read_both(connection, 9, ("greenhouse",))
    assert connection.execute("SELECT status FROM jobs").fetchone()[0] == "open"


def test_configured_threshold_is_bounded() -> None:
    assert Settings().sources.close_after_missed_fetches == 3
    for value in (0, 101):
        with pytest.raises(ValidationError):
            Settings.model_validate({"sources": {"close_after_missed_fetches": value}})


def test_token_tracked_for_one_lever_region_is_refused_for_the_other(
    connection: sqlite3.Connection,
) -> None:
    record_board_collection(connection, "lever", "shared", [], observed_at=START, region="global")
    with pytest.raises(IngestionError, match="another region"):
        record_board_collection(
            connection, "lever", "shared", [], observed_at=START + timedelta(days=1), region="eu"
        )
    with pytest.raises(IngestionError, match="region"):
        record_board_collection(connection, "ashby", "x", [], observed_at=START, region="eu")


def test_directory_rejects_one_lever_token_in_two_regions() -> None:
    def entry(region: str, host: str) -> dict[str, str]:
        return {
            "company": f"Company {region}",
            "source": "lever",
            "board_token": "shared",
            "region": region,
            "reference_url": f"https://{host}/shared",
            "checked_date": "2026-01-01",
            "canada_relevance_evidence_url": f"https://{host}/shared",
            "verification_status": "verified_board_reference",
        }

    boards = [entry("global", "jobs.lever.co"), entry("eu", "jobs.eu.lever.co")]
    with pytest.raises(ValidationError, match="unique"):
        BoardDirectory.model_validate_json(json.dumps({"schema_version": 1, "boards": boards}))


def test_failed_savepoint_rollback_does_not_leave_later_boards_uncommitted(
    connection: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    def leave_transaction_open(*arguments: Any, **keywords: Any) -> Any:
        connection.execute("INSERT INTO companies (name, normalized_name) VALUES ('x', 'x')")
        raise sqlite3.OperationalError("synthetic double failure")

    monkeypatch.setattr(
        "jobcopilot.sources.directory.record_board_collection", leave_transaction_open
    )

    class EmptyTransport:
        def get(self, url: str) -> SourceResponse:
            return SourceResponse(body=b"[]", final_url=url)

    directory = BoardDirectory.model_validate_json(
        json.dumps(
            {
                "schema_version": 1,
                "boards": [
                    {
                        "company": "Synthetic Company",
                        "source": "lever",
                        "board_token": "example",
                        "reference_url": "https://jobs.lever.co/example",
                        "checked_date": "2026-01-01",
                        "canada_relevance_evidence_url": "https://jobs.lever.co/example",
                        "verification_status": "verified_board_reference",
                    }
                ],
            }
        )
    )
    outcomes = collect_directory(connection, directory, EmptyTransport())
    assert outcomes[0]["status"] == "FAILED"
    assert not connection.in_transaction
    assert connection.execute("SELECT count(*) FROM companies").fetchone()[0] == 0


def test_collection_refuses_an_open_caller_transaction(connection: sqlite3.Connection) -> None:
    class NoTransport:
        def get(self, url: str) -> SourceResponse:
            raise AssertionError("Unexpected request")

    directory = BoardDirectory.model_validate_json(
        json.dumps(
            {
                "schema_version": 1,
                "boards": [
                    {
                        "company": "Synthetic Company",
                        "source": "lever",
                        "board_token": "example",
                        "reference_url": "https://jobs.lever.co/example",
                        "checked_date": "2026-01-01",
                        "canada_relevance_evidence_url": "https://jobs.lever.co/example",
                        "verification_status": "verified_board_reference",
                    }
                ],
            }
        )
    )
    connection.execute("INSERT INTO companies (name, normalized_name) VALUES ('kept', 'kept')")
    with pytest.raises(ValueError, match="transaction"):
        collect_directory(connection, directory, NoTransport())
    assert connection.in_transaction
    connection.commit()
    assert connection.execute("SELECT count(*) FROM companies").fetchone()[0] == 1


def test_upgrade_does_not_copy_a_shared_counter_to_every_board(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    earlier = tmp_path / "migrations"
    earlier.mkdir()
    for name in ("001_initial.sql", "002_job_lifecycle.sql"):
        (earlier / name).write_text(
            (database.MIGRATIONS_DIRECTORY / name).read_text(encoding="utf-8"),
            encoding="utf-8",
            newline="\n",
        )
    path = tmp_path / "upgrade.sqlite3"
    with monkeypatch.context() as patch:
        patch.setattr(database, "MIGRATIONS_DIRECTORY", earlier)
        with closing(connect_database(path)) as connection:
            assert migrate_database(connection) == 2
            postings = merged_job_postings(0, ("greenhouse", "lever"))
            legacy_ingest(connection, postings["greenhouse"] + postings["lever"])
            legacy_ingest(connection, [posting("single", START)])
            # State left by the old shared counter: one miss from each board.
            connection.execute(
                "UPDATE jobs SET missed_fetches = 2, status = 'closed', closed_at = 'x' "
                "WHERE url_canonical = 'https://jobs.example/shared-role'"
            )
            connection.execute(
                "UPDATE jobs SET missed_fetches = 2 WHERE url_canonical LIKE '%/single'"
            )
            connection.commit()
    with closing(connect_database(path)) as connection:
        assert migrate_database(connection) == LATEST_SCHEMA
        merged = connection.execute(
            "SELECT status, missed_fetches, closed_at FROM jobs "
            "WHERE url_canonical = 'https://jobs.example/shared-role'"
        ).fetchone()
        assert tuple(merged) == ("open", 0, None)
        states = connection.execute(
            "SELECT source, board_token, missed_fetches, status FROM job_board_states "
            "ORDER BY source, board_token"
        ).fetchall()
        assert [tuple(row) for row in states] == [
            ("greenhouse", "example", 2, "open"),
            ("greenhouse", "greenhouseboard", 0, "open"),
            ("lever", "leverboard", 0, "open"),
        ]
        for day in (1, 2):
            read_both(connection, day, ())
        status = connection.execute(
            "SELECT status FROM jobs WHERE url_canonical = 'https://jobs.example/shared-role'"
        ).fetchone()[0]
        assert status == "open"
        read_both(connection, 3, ())
        status = connection.execute(
            "SELECT status FROM jobs WHERE url_canonical = 'https://jobs.example/shared-role'"
        ).fetchone()[0]
        assert status == "closed"
