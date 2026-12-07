"""Check the local unresolved-email view without reading a mailbox."""

import json
from contextlib import closing
from pathlib import Path

from typer.testing import CliRunner

from jobcopilot.cli import app
from jobcopilot.db import connect_database, migrate_database


def test_unresolved_email_view_is_read_only_and_omits_bodies(tmp_path: Path) -> None:
    config = tmp_path / "config.toml"
    config.write_text('data_dir = "."\n', encoding="utf-8", newline="\n")
    database = tmp_path / "jobcopilot.sqlite3"
    with closing(connect_database(database)) as connection:
        migrate_database(connection)
        connection.execute(
            'INSERT INTO emails (message_id, "from", subject, date, body_text, class) '
            "VALUES ('ambiguous', 'recruiter@example.invalid', 'Application update', "
            "'2026-11-15T12:00:00+00:00', 'Synthetic confidential body', 'rejection')"
        )
        connection.commit()
    before = database.read_bytes()
    result = CliRunner().invoke(app, ["track", "unresolved", "--config", str(config)])
    assert result.exit_code == 0, result.output
    messages = json.loads(result.stdout)
    assert len(messages) == 1 and messages[0]["message_id"] == "ambiguous"
    assert "Synthetic confidential body" not in result.stdout
    assert "body_text" not in messages[0] and "from" not in messages[0]
    assert database.read_bytes() == before


def test_unresolved_email_view_does_not_create_storage(tmp_path: Path) -> None:
    config = tmp_path / "config.toml"
    config.write_text('data_dir = "."\n', encoding="utf-8", newline="\n")
    result = CliRunner().invoke(app, ["track", "unresolved", "--config", str(config)])
    assert result.exit_code == 2
    assert not (tmp_path / "jobcopilot.sqlite3").exists()
