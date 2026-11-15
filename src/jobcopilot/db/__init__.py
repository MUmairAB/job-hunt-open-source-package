"""Persist local application records with versioned SQLite migrations."""

from jobcopilot.db.database import (
    connect_database,
    get_database_version,
    latest_schema_version,
    migrate_database,
)

__all__ = [
    "connect_database",
    "get_database_version",
    "latest_schema_version",
    "migrate_database",
]
