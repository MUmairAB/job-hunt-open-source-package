"""Verify schema initialization and non-destructive transactional upgrades."""

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from jobcopilot.db import connect_database, database, get_database_version, migrate_database


def test_initialize_and_repeat_migrations(tmp_path: Path) -> None:
    """Initialize every table and preserve records on repeated migration."""
    with closing(connect_database(tmp_path / "synthetic.sqlite3")) as connection:
        assert isinstance(connection.execute("SELECT 1").fetchone(), sqlite3.Row)
        assert get_database_version(connection) == 0
        assert migrate_database(connection) == 7
        connection.execute(
            "INSERT INTO evidence (id, source, text) VALUES (?, ?, ?)",
            ("EV-001", "note", "Built a synthetic example."),
        )
        connection.commit()
        assert migrate_database(connection) == 7
        assert connection.execute("SELECT id FROM evidence").fetchone()[0] == "EV-001"
        tables = {
            row[0]
            for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        }
        assert tables == {
            "companies",
            "raw_postings",
            "jobs",
            "job_sources",
            "job_fields",
            "skills",
            "skill_aliases",
            "job_skills",
            "evidence",
            "evidence_skills",
            "connections",
            "user_labels",
            "applications",
            "application_events",
            "emails",
            "drafts",
            "draft_sentences",
            "answer_bank",
            "submissions",
            "agent_runs",
            "tool_calls",
            "board_observations",
            "job_board_states",
            "duplicate_candidates",
        }
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
        indexes = {row[1] for row in connection.execute("PRAGMA index_list(job_skills)")}
        assert "job_skills_skill" in indexes


def test_foreign_keys_and_checks(tmp_path: Path) -> None:
    """Reject broken references and invalid constrained values."""
    with closing(connect_database(tmp_path / "synthetic.sqlite3")) as connection:
        migrate_database(connection)
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute("INSERT INTO evidence_skills VALUES ('EV-404', 404)")
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(
                "INSERT INTO evidence (id, source, text) VALUES ('EV-invalid', 'note', 'Synthetic')"
            )
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute("INSERT INTO answer_bank VALUES ('example', 'answer', 2, 0)")


def test_upgrade_populated_schema_preserves_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Preserve linked evidence through upgrades and roll back failed changes."""
    migration_directory = tmp_path / "migrations"
    migration_directory.mkdir()
    initial_schema = (database.MIGRATIONS_DIRECTORY / "001_initial.sql").read_text()
    (migration_directory / "001_initial.sql").write_text(initial_schema)
    monkeypatch.setattr(database, "MIGRATIONS_DIRECTORY", migration_directory)
    with closing(connect_database(tmp_path / "synthetic.sqlite3")) as connection:
        migrate_database(connection)
        connection.execute("INSERT INTO evidence (id, source, text) VALUES ('EV-001', 'note', 'A')")
        connection.execute("INSERT INTO skills VALUES (1, 'Python', 'language')")
        connection.execute("INSERT INTO evidence_skills VALUES ('EV-001', 1)")
        connection.commit()
        (migration_directory / "002_evidence_review.sql").write_text(
            "ALTER TABLE evidence ADD COLUMN reviewed INTEGER NOT NULL DEFAULT 0 "
            "CHECK (reviewed IN (0, 1));"
        )
        assert migrate_database(connection) == 2
        assert tuple(connection.execute("SELECT * FROM evidence_skills").fetchone()) == (
            "EV-001",
            1,
        )
        assert connection.execute("SELECT reviewed FROM evidence").fetchone()[0] == 0
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
        (migration_directory / "003_broken.sql").write_text(
            "ALTER TABLE evidence ADD COLUMN temporary_value TEXT;"
            "UPDATE evidence SET text = 'changed';"
            "INSERT INTO missing_table VALUES (1);"
        )
        with pytest.raises(sqlite3.OperationalError):
            migrate_database(connection)
        assert get_database_version(connection) == 2
        assert tuple(connection.execute("SELECT id, text FROM evidence").fetchone()) == (
            "EV-001",
            "A",
        )
        assert "temporary_value" not in {
            row[1] for row in connection.execute("PRAGMA table_info(evidence)")
        }


def test_refuse_newer_schema_and_active_transaction(tmp_path: Path) -> None:
    """Reject unsafe migration states without changing their transactions."""
    with closing(connect_database(tmp_path / "synthetic.sqlite3")) as connection:
        connection.execute("PRAGMA user_version = 999")
        with pytest.raises(ValueError, match="newer"):
            migrate_database(connection)
        assert get_database_version(connection) == 999
        connection.execute("BEGIN")
        with pytest.raises(ValueError, match="active transaction"):
            migrate_database(connection)
        assert connection.in_transaction
        connection.rollback()


def test_failed_initial_migration_is_atomic(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Roll back schema creation when the initial migration fails."""
    migration_directory = tmp_path / "migrations"
    migration_directory.mkdir()
    (migration_directory / "001_broken.sql").write_text(
        "CREATE TABLE example (id INTEGER PRIMARY KEY); INSERT INTO missing VALUES (1);"
    )
    monkeypatch.setattr(database, "MIGRATIONS_DIRECTORY", migration_directory)
    with closing(connect_database(tmp_path / "synthetic.sqlite3")) as connection:
        with pytest.raises(sqlite3.OperationalError):
            migrate_database(connection)
        assert get_database_version(connection) == 0
        assert connection.execute("SELECT name FROM sqlite_master").fetchall() == []


@pytest.mark.parametrize("directory_exists", [False, True])
def test_refuse_missing_migrations(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, directory_exists: bool
) -> None:
    """Reject absent migration assets without creating a partial schema."""
    migration_directory = tmp_path / "migrations"
    if directory_exists:
        migration_directory.mkdir()
    monkeypatch.setattr(database, "MIGRATIONS_DIRECTORY", migration_directory)
    with closing(connect_database(tmp_path / "synthetic.sqlite3")) as connection:
        with pytest.raises(ValueError, match="No database migrations are available"):
            migrate_database(connection)
        assert get_database_version(connection) == 0
        assert connection.execute("SELECT name FROM sqlite_master").fetchall() == []
        assert not connection.in_transaction
