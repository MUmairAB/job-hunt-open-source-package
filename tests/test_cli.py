"""Check the installed command-line entry points."""

import json
from contextlib import closing
from pathlib import Path

import pytest
from typer.testing import CliRunner

from jobcopilot import __version__
from jobcopilot.cli import app
from jobcopilot.db import connect_database, get_database_version, latest_schema_version


def test_version() -> None:
    """Report the package version without model dependencies."""
    result = CliRunner().invoke(app, ["version"])
    assert result.exit_code == 0
    assert result.stdout.strip() == __version__


def test_help() -> None:
    """Expose readable help without accessing external services."""
    result = CliRunner().invoke(app, ["--help"])
    assert result.exit_code == 0
    assert "Local job-search tools" in result.stdout


def test_inspection_commands_do_not_create_data(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Inspect defaults without touching storage or claiming GPU validation."""
    monkeypatch.chdir(tmp_path)
    runner = CliRunner()
    assert runner.invoke(app, ["config-check"]).exit_code == 0
    result = runner.invoke(app, ["doctor"])
    assert result.exit_code == 0
    status = json.loads(result.stdout)
    assert status["application_mode"] == "manual"
    assert status["hardware_status"] == "NOT_PROBED"
    assert status["observed_device"] is None
    assert status["model_inference_status"] == "NOT_CONFIGURED"
    assert not (tmp_path / "data").exists()


@pytest.mark.parametrize(
    "models,expected",
    [
        ('backend = "ollama"\n', "NOT_CONFIGURED"),
        ('backend = "ollama"\nmodel = "synthetic:tag"\n', "NOT_PROBED"),
        ('backend = "mlx"\nmodel = "synthetic-model"\n', "NOT_IMPLEMENTED"),
    ],
)
def test_doctor_reports_inference_status_without_contacting_models(
    tmp_path: Path, models: str, expected: str
) -> None:
    """Distinguish missing configuration from an unprobed or unimplemented backend."""
    configuration = tmp_path / "config.toml"
    configuration.write_text(f"[models]\n{models}", encoding="utf-8", newline="\n")
    result = CliRunner().invoke(app, ["doctor", "--config", str(configuration)])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["model_inference_status"] == expected


def test_initialize_configured_database_preserves_existing_evidence(tmp_path: Path) -> None:
    """Initialize the selected path and preserve data on the next invocation."""
    configuration = tmp_path / "config.toml"
    configuration.write_text('data_dir = "private"\n', encoding="utf-8", newline="\n")
    command = ["init", "--config", str(configuration)]
    runner = CliRunner()
    result = runner.invoke(app, command)
    assert result.exit_code == 0, result.output
    database_path = tmp_path / "private" / "jobcopilot.sqlite3"
    with closing(connect_database(database_path)) as connection:
        assert get_database_version(connection) == latest_schema_version()
        connection.execute(
            "INSERT INTO evidence (id, source, text) VALUES (?, ?, ?)",
            ("EV-001", "note", "Synthetic example"),
        )
        connection.commit()
    assert runner.invoke(app, command).exit_code == 0
    with closing(connect_database(database_path)) as connection:
        assert connection.execute("SELECT text FROM evidence").fetchone()[0] == "Synthetic example"


def test_configuration_errors_do_not_echo_private_values(tmp_path: Path) -> None:
    """Reject invalid settings without displaying credentials or tracebacks."""
    path = tmp_path / "config.toml"
    path.write_text(
        '[models]\nendpoint = "https://private-value@remote.invalid"\n',
        encoding="utf-8",
        newline="\n",
    )
    result = CliRunner().invoke(app, ["config-check", "--config", str(path)])
    assert result.exit_code == 2
    assert "private-value" not in result.output
    assert "Traceback" not in result.output
    assert "Cannot load configuration" in result.output


def test_initialize_refuses_newer_schema_without_changes(tmp_path: Path) -> None:
    """Leave an unsupported schema intact and report a clean CLI error."""
    path = tmp_path / "config.toml"
    path.write_text("", encoding="utf-8", newline="\n")
    database_path = tmp_path / "jobcopilot.sqlite3"
    with closing(connect_database(database_path)) as connection:
        connection.execute("PRAGMA user_version = 999")
    result = CliRunner().invoke(app, ["init", "--config", str(path)])
    assert result.exit_code == 2
    with closing(connect_database(database_path)) as connection:
        assert get_database_version(connection) == 999


def test_evaluation_reports_only_fixture_validation() -> None:
    """Expose fixture counts without reporting unmeasured model accuracy."""
    result = CliRunner().invoke(app, ["eval"])
    assert result.exit_code == 0, result.output
    report = json.loads(result.stdout)
    assert report["validation_status"] == "PASS"
    assert report["model_quality_status"] == "NOT_RUN"
    assert report["agent_questions"] == 30
    assert report["extraction_postings"] == 20


def test_evaluation_reports_missing_fixtures(tmp_path: Path) -> None:
    """Return failure when an explicitly chosen dataset is unavailable."""
    result = CliRunner().invoke(app, ["eval", "--dataset-dir", str(tmp_path)])
    assert result.exit_code == 2
    assert "Evaluation fixtures are invalid" in result.output
