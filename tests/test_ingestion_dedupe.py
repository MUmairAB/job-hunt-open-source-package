"""Exercise the duplicate decisions made by runtime ingestion with synthetic postings."""

import json
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from jobcopilot.db import connect_database, database, migrate_database
from jobcopilot.ingest import IngestionError, ingest_postings
from jobcopilot.ingest.lifecycle import record_board_collection
from jobcopilot.sources.models import RawPosting

START = datetime(2026, 1, 1, tzinfo=UTC)

LATEST_SCHEMA = len(list(database.MIGRATIONS_DIRECTORY.glob("[0-9]*_*.sql")))


@pytest.fixture
def connection(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    with closing(connect_database(tmp_path / "synthetic.sqlite3")) as opened:
        migrate_database(opened)
        yield opened


def posting(
    source: str = "greenhouse",
    identifier: str = "1",
    *,
    board: str = "synthetic",
    url: str | None = None,
    company: str = "Synthetic Labs",
    title: str = "ML Engineer",
    location: str | None = "Toronto",
    requisition: str | None = None,
    seconds: int = 0,
    description: str = "Python",
) -> RawPosting:
    payload: dict[str, Any] = {"id": identifier}
    if requisition is not None:
        payload["requisition_id"] = requisition
    return RawPosting(
        source=source,  # type: ignore[arg-type]
        source_id=json.dumps([board, identifier]),
        url=url or f"https://jobs.example/{source}/{identifier}",
        fetched_at=START + timedelta(seconds=seconds),
        title=title,
        company=company,
        location=location,
        description_text=description,
        payload_json=json.dumps(payload),
    )


def counts(summary: Any) -> tuple[int, int, int]:
    return summary.jobs_created, summary.identity_merges, summary.duplicate_candidates


def jobs(connection: sqlite3.Connection) -> list[tuple[Any, ...]]:
    return [
        tuple(row)
        for row in connection.execute("SELECT id, title, description_text FROM jobs ORDER BY id")
    ]


def links(connection: sqlite3.Connection) -> list[tuple[Any, ...]]:
    return [
        tuple(row)
        for row in connection.execute(
            "SELECT job_sources.job_id, raw_postings.source, job_sources.match_reason "
            "FROM job_sources JOIN raw_postings ON raw_postings.id = job_sources.raw_posting_id "
            "ORDER BY raw_postings.id"
        )
    ]


def candidates(connection: sqlite3.Connection) -> list[tuple[Any, ...]]:
    return [
        tuple(row)
        for row in connection.execute(
            "SELECT job_id, other_job_id, reason, method_version, status "
            "FROM duplicate_candidates ORDER BY job_id, other_job_id"
        )
    ]


@pytest.fixture
def requisitions_from_every_source(monkeypatch: pytest.MonkeyPatch) -> None:
    """Simulate a future second source that also supplies employer requisitions."""

    def read(source: str, original_payload_json: str) -> str | None:
        value = json.loads(original_payload_json).get("requisition_id")
        return value if isinstance(value, str) else None

    monkeypatch.setattr("jobcopilot.ingest.repository.employer_requisition_id", read)


def test_new_jobs_and_repeated_provider_identity_record_their_reasons(
    connection: sqlite3.Connection,
) -> None:
    ingest_postings(connection, [posting()])
    summary = ingest_postings(connection, [posting(seconds=60, description="Python and SQL")])
    assert (summary.jobs_created, summary.jobs_updated, summary.identity_merges) == (0, 1, 0)
    assert jobs(connection) == [(1, "ML Engineer", "Python and SQL")]
    assert links(connection) == [
        (1, "greenhouse", "new_job"),
        (1, "greenhouse", "provider_identity"),
    ]


def test_same_url_with_a_legal_form_variant_joins_the_existing_job(
    connection: sqlite3.Connection,
) -> None:
    url = "https://careers.example/roles/42"
    ingest_postings(connection, [posting(url=url)])
    summary = ingest_postings(
        connection, [posting("lever", url=url, company="SYNTHETIC LABS, Inc.", seconds=1)]
    )
    assert summary.jobs_created == 0
    assert links(connection)[-1] == (1, "lever", "canonical_url")
    assert connection.execute("SELECT count(*) FROM companies").fetchone()[0] == 1


def test_cross_source_title_and_location_match_is_queued_not_merged(
    connection: sqlite3.Connection,
) -> None:
    ingest_postings(connection, [posting()])
    summary = ingest_postings(connection, [posting("lever", seconds=1)])
    assert counts(summary) == (1, 0, 1)
    assert candidates(connection) == [
        (1, 2, "matching_title_and_location", "ingestion-identity-v1", "pending")
    ]
    assert ingest_postings(connection, [posting("lever", seconds=2)]).duplicate_candidates == 0


@pytest.mark.parametrize(
    "other",
    [
        posting("greenhouse", "2"),
        posting("lever", company="Other Labs"),
        posting("lever", title="Data Engineer"),
        posting("lever", location="Montréal"),
        posting("lever", location=None),
    ],
)
def test_distinct_or_insufficient_evidence_creates_no_candidate(
    connection: sqlite3.Connection, other: RawPosting
) -> None:
    summary = ingest_postings(connection, [posting(), other])
    assert (summary.jobs_created, summary.duplicate_candidates) == (2, 0)


def test_greenhouse_requisitions_alone_never_merge_two_provider_posts(
    connection: sqlite3.Connection,
) -> None:
    summary = ingest_postings(
        connection,
        [posting(requisition="REQ-1042"), posting(identifier="2", requisition="REQ-1042")],
    )
    assert counts(summary) == (2, 0, 0)


@pytest.mark.usefixtures("requisitions_from_every_source")
def test_matching_requisition_from_another_source_links_without_replacing_facts(
    connection: sqlite3.Connection,
) -> None:
    ingest_postings(connection, [posting(requisition="REQ-1042")])
    later = posting(
        "lever",
        requisition="REQ-1042",
        title="Machine Learning Engineer",
        description="Different text",
        seconds=3600,
    )
    summary = ingest_postings(connection, [later])
    assert (summary.jobs_created, summary.identity_merges, summary.jobs_updated) == (0, 1, 1)
    assert jobs(connection) == [(1, "ML Engineer", "Python")]
    assert links(connection)[-1] == (1, "lever", "employer_requisition")
    last_seen = connection.execute("SELECT last_seen FROM jobs").fetchone()[0]
    assert last_seen == later.fetched_at.isoformat()
    # The merged identity keeps its job on the next read despite its own URL.
    repeat = ingest_postings(connection, [posting("lever", requisition="REQ-1042", seconds=7200)])
    assert (repeat.jobs_created, repeat.identity_merges) == (0, 0)
    assert jobs(connection) == [(1, "ML Engineer", "Python")]


@pytest.mark.usefixtures("requisitions_from_every_source")
def test_requisition_conflict_on_the_same_url_refuses_the_batch(
    connection: sqlite3.Connection,
) -> None:
    url = "https://careers.example/roles/42"
    ingest_postings(connection, [posting(url=url, requisition="REQ-1042")])
    with pytest.raises(IngestionError, match="requisition"):
        ingest_postings(connection, [posting("lever", url=url, requisition="REQ-2001")])
    assert connection.execute("SELECT count(*) FROM raw_postings").fetchone()[0] == 1


@pytest.mark.usefixtures("requisitions_from_every_source")
def test_several_confirmed_matches_are_queued_as_ambiguous(
    connection: sqlite3.Connection,
) -> None:
    ingest_postings(
        connection,
        [
            posting(requisition="REQ-1042", location="Toronto"),
            posting(identifier="2", requisition="REQ-1042", location="Vancouver"),
        ],
    )
    summary = ingest_postings(
        connection, [posting("lever", requisition="REQ-1042", location="Calgary")]
    )
    assert counts(summary) == (1, 0, 2)
    assert {row[2] for row in candidates(connection)} == {"ambiguous_identity_match"}


def test_known_identity_reporting_another_employer_is_refused(
    connection: sqlite3.Connection,
) -> None:
    ingest_postings(connection, [posting()])
    with pytest.raises(IngestionError, match="company"):
        ingest_postings(connection, [posting(company="Unrelated Company", seconds=1)])
    assert ingest_postings(connection, [posting(company="Synthetic Labs Ltd", seconds=2)])


@pytest.mark.usefixtures("requisitions_from_every_source")
def test_merged_job_is_tracked_separately_by_each_board(connection: sqlite3.Connection) -> None:
    first = posting(requisition="REQ-1042")
    record_board_collection(connection, "greenhouse", "synthetic", [first], observed_at=START)
    second = posting("lever", requisition="REQ-1042", seconds=1)
    summary = record_board_collection(
        connection, "lever", "synthetic", [second], observed_at=second.fetched_at
    )
    assert summary.identity_merges == 1
    states = connection.execute(
        "SELECT source, missed_fetches, status FROM job_board_states ORDER BY source"
    ).fetchall()
    assert [tuple(row) for row in states] == [("greenhouse", 0, "open"), ("lever", 0, "open")]


def test_upgrade_to_duplicate_review_keeps_existing_links(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    earlier = tmp_path / "migrations"
    earlier.mkdir()
    for name in ("001_initial.sql", "002_job_lifecycle.sql", "003_job_board_states.sql"):
        (earlier / name).write_text(
            (database.MIGRATIONS_DIRECTORY / name).read_text(encoding="utf-8"),
            encoding="utf-8",
            newline="\n",
        )
    path = tmp_path / "upgrade.sqlite3"
    with monkeypatch.context() as patch:
        patch.setattr(database, "MIGRATIONS_DIRECTORY", earlier)
        with closing(connect_database(path)) as opened:
            assert migrate_database(opened) == 3
            opened.execute("INSERT INTO companies (name, normalized_name) VALUES ('A', 'a')")
            opened.execute(
                "INSERT INTO raw_postings (source, source_id, url, fetched_at, payload_json, "
                "content_hash) VALUES (?, ?, ?, ?, ?, ?)",
                (
                    "greenhouse",
                    json.dumps(["b", "1"]),
                    "https://jobs.example/1",
                    "2026-01-01T00:00:00+00:00",
                    json.dumps({"original_payload_json": "{}"}),
                    "h",
                ),
            )
            opened.execute(
                "INSERT INTO jobs (company_id, title, url_canonical, description_text, "
                "first_seen, last_seen) VALUES (1, 'T', 'https://jobs.example/1', 'D', "
                "'2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00')"
            )
            opened.execute("INSERT INTO job_sources VALUES (1, 1)")
            opened.commit()
    with closing(connect_database(path)) as opened:
        assert migrate_database(opened) == LATEST_SCHEMA
        assert tuple(opened.execute("SELECT * FROM job_sources").fetchone()) == (1, 1, None)
        assert opened.execute("SELECT count(*) FROM duplicate_candidates").fetchone()[0] == 0
        with pytest.raises(sqlite3.IntegrityError):
            opened.execute(
                "INSERT INTO duplicate_candidates "
                "(job_id, other_job_id, reason, method_version, status, detected_at) "
                "VALUES (2, 1, 'r', 'v', 'pending', 'now')"
            )
        with pytest.raises(sqlite3.IntegrityError):
            opened.execute("UPDATE job_sources SET match_reason = 'guess'")


def test_duplicates_command_lists_queued_pairs_read_only(tmp_path: Path) -> None:
    from typer.testing import CliRunner

    from jobcopilot.cli import app

    config = tmp_path / "config.toml"
    config.write_text('data_dir = "."\n', encoding="utf-8", newline="\n")
    with closing(connect_database(tmp_path / "jobcopilot.sqlite3")) as opened:
        migrate_database(opened)
        ingest_postings(opened, [posting(), posting("lever", seconds=1)])
        opened.commit()
    before = (tmp_path / "jobcopilot.sqlite3").read_bytes()
    runner = CliRunner()
    result = runner.invoke(app, ["duplicates", "--config", str(config)])
    assert result.exit_code == 0, result.output
    listed = json.loads(result.stdout)
    assert [(item["job_id"], item["other_job_id"], item["reason"]) for item in listed] == [
        (1, 2, "matching_title_and_location")
    ]
    assert listed[0]["other_job"]["url_canonical"] == "https://jobs.example/lever/1"
    assert (tmp_path / "jobcopilot.sqlite3").read_bytes() == before
    result = runner.invoke(app, ["duplicates", "--status", "maybe", "--config", str(config)])
    assert result.exit_code == 2
    empty = tmp_path / "empty"
    empty.mkdir()
    (empty / "config.toml").write_text('data_dir = "."\n', encoding="utf-8", newline="\n")
    result = runner.invoke(app, ["duplicates", "--config", str(empty / "config.toml")])
    assert result.exit_code == 2
    assert not (empty / "jobcopilot.sqlite3").exists()


@pytest.mark.parametrize("command", [["duplicates"], ["skills", "list"]])
def test_review_commands_ask_for_an_upgrade_on_older_storage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: list[str]
) -> None:
    from typer.testing import CliRunner

    from jobcopilot.cli import app

    earlier = tmp_path / "migrations"
    earlier.mkdir()
    initial = database.MIGRATIONS_DIRECTORY / "001_initial.sql"
    (earlier / initial.name).write_text(
        initial.read_text(encoding="utf-8"), encoding="utf-8", newline="\n"
    )
    storage = tmp_path / "jobcopilot.sqlite3"
    with monkeypatch.context() as patch:
        patch.setattr(database, "MIGRATIONS_DIRECTORY", earlier)
        with closing(connect_database(storage)) as opened:
            assert migrate_database(opened) == 1
    config = tmp_path / "config.toml"
    config.write_text('data_dir = "."\n', encoding="utf-8", newline="\n")
    before = storage.read_bytes()
    runner = CliRunner()
    result = runner.invoke(app, [*command, "--config", str(config)])
    assert result.exit_code == 2
    assert "older schema" in result.output and "jhc init" in result.output
    assert storage.read_bytes() == before
    assert runner.invoke(app, ["init", "--config", str(config)]).exit_code == 0
    result = runner.invoke(app, [*command, "--config", str(config)])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout) == []


def test_retitled_job_is_checked_again_for_candidates(connection: sqlite3.Connection) -> None:
    ingest_postings(connection, [posting("lever", title="ML Engineer")])
    summary = ingest_postings(
        connection, [posting("greenhouse", title="Machine Learning Engineer", seconds=1)]
    )
    assert counts(summary) == (1, 0, 0)
    retitled = ingest_postings(connection, [posting("greenhouse", title="ML Engineer", seconds=60)])
    assert (retitled.jobs_updated, retitled.duplicate_candidates) == (1, 1)
    assert candidates(connection) == [
        (1, 2, "matching_title_and_location", "ingestion-identity-v1", "pending")
    ]
    unchanged = ingest_postings(
        connection, [posting("greenhouse", title="ML Engineer", seconds=120)]
    )
    assert unchanged.duplicate_candidates == 0
