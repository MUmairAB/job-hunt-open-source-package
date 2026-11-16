"""Manage SQLite connections and atomic schema upgrades."""

import sqlite3
from pathlib import Path

MIGRATIONS_DIRECTORY = Path(__file__).with_name("migrations")


def connect_database(
    path: Path, *, read_only: bool = False, must_exist: bool = False
) -> sqlite3.Connection:
    """Open a database with foreign keys and named rows; the caller closes it."""
    connection = (
        sqlite3.connect(
            path.resolve().as_uri() + ("?mode=ro" if read_only else "?mode=rw"), uri=True
        )
        if read_only or must_exist
        else sqlite3.connect(path)
    )
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


def get_database_version(connection: sqlite3.Connection) -> int:
    """Return the current SQLite schema version, or zero before initialization."""
    return int(connection.execute("PRAGMA user_version").fetchone()[0])


def _load_migrations() -> list[tuple[int, str]]:
    """Load a nonempty, consecutive sequence of packaged SQL migrations."""
    migrations = [
        (int(path.name.split("_", 1)[0]), path.read_text(encoding="utf-8"))
        for path in sorted(MIGRATIONS_DIRECTORY.glob("[0-9]*_*.sql"))
    ]
    if not migrations:
        raise ValueError("No database migrations are available; check the installation")
    if [version for version, _ in migrations] != list(range(1, len(migrations) + 1)):
        raise ValueError("Migration versions must be consecutive and start at one")
    return migrations


def latest_schema_version() -> int:
    """Return the schema version that the packaged migrations produce."""
    return len(_load_migrations())


def _execute_migration(connection: sqlite3.Connection, script: str) -> None:
    """Execute SQL statements without committing the surrounding transaction."""
    statement = ""
    for character in script:
        statement += character
        if character == ";" and sqlite3.complete_statement(statement):
            connection.execute(statement)
            statement = ""
    if statement.strip():
        connection.execute(statement)


def migrate_database(connection: sqlite3.Connection) -> int:
    """Apply pending migrations atomically and return the resulting schema version."""
    if connection.in_transaction:
        raise ValueError("Finish the active transaction before migrating")
    if connection.execute("PRAGMA foreign_keys").fetchone()[0] != 1:
        raise ValueError("Enable foreign keys before migrating")
    migrations = _load_migrations()
    try:
        connection.execute("BEGIN IMMEDIATE")
        connection.execute("PRAGMA defer_foreign_keys = ON")
        current_version = get_database_version(connection)
        if current_version > len(migrations):
            raise ValueError("Database schema is newer than the available migrations")
        for version, script in migrations:
            if version > current_version:
                _execute_migration(connection, script)
                connection.execute(f"PRAGMA user_version = {version}")
        if connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
            raise sqlite3.IntegrityError("Migration left invalid foreign key references")
        # Rebuilding a parent table can leave deferred DROP counters after its
        # replacement restores every reference. Validate the final database above
        # under the same write lock before clearing those counters for commit.
        connection.execute("PRAGMA defer_foreign_keys = OFF")
        connection.commit()
    except BaseException:
        connection.rollback()
        raise
    return get_database_version(connection)
