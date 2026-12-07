"""Exercise private assistant commands without models, servers or speech engines."""

import json
import sqlite3
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock

import pytest
from pydantic import ValidationError
from typer.testing import CliRunner

from jobcopilot.cli import app
from jobcopilot.config import VoiceSettings, load_settings
from jobcopilot.db import connect_database, get_database_version, latest_schema_version
from jobcopilot.db.database import MIGRATIONS_DIRECTORY, _execute_migration
from jobcopilot.runtime import Device


@pytest.fixture
def configuration(tmp_path: Path) -> Path:
    """Select a temporary private root without creating storage."""
    path = tmp_path / "config.toml"
    path.write_text('data_dir = "private"\n', encoding="utf-8", newline="\n")
    return path


@pytest.fixture
def workspace_stub(monkeypatch: pytest.MonkeyPatch) -> Mock:
    """Replace the model-facing boundary while retaining CLI validation."""
    workspace = Mock()
    monkeypatch.setattr("jobcopilot.workspace.Workspace", Mock(return_value=workspace))
    return workspace


@pytest.mark.parametrize(
    "status,exit_code", [("answered", 0), ("refused", 0), ("error", 1), ("exhausted", 1)]
)
def test_ask_reports_structured_answer_and_failure_status(
    configuration: Path, workspace_stub: Mock, status: str, exit_code: int
) -> None:
    """Preserve checked references and distinguish failed runs for scripts."""
    payload = {"status": status, "text": "Montréal roles", "references": ["J1", "EV-001"]}
    workspace_stub.ask.return_value = payload
    result = CliRunner().invoke(app, ["ask", "Which roles fit?", "--config", str(configuration)])
    assert result.exit_code == exit_code, result.output
    assert json.loads(result.stdout) == payload
    assert "Montréal" in result.stdout
    workspace_stub.ask.assert_called_once_with("Which roles fit?")


@pytest.mark.parametrize(
    "status,exit_code", [("ready_for_review", 0), ("refused", 1), ("error", 1)]
)
def test_draft_forwards_request_and_preserves_review_requirement(
    configuration: Path, workspace_stub: Mock, status: str, exit_code: int
) -> None:
    """Expose a reviewable result and fail refused or unsuccessful preparation."""
    payload = {"status": status, "owner_review_required": True, "text": "Built a Python tool."}
    workspace_stub.draft.return_value = payload
    result = CliRunner().invoke(
        app,
        [
            "draft",
            "7",
            "--kind",
            "short_answer",
            "--question",
            "Describe your Python experience.",
            "--config",
            str(configuration),
        ],
    )
    assert result.exit_code == exit_code, result.output
    assert json.loads(result.stdout) == payload
    workspace_stub.draft.assert_called_once_with(
        7, "short_answer", "Describe your Python experience."
    )


def test_draft_uses_default_kind_and_rejects_nonpositive_job(
    configuration: Path, workspace_stub: Mock
) -> None:
    workspace_stub.draft.return_value = {"status": "ready_for_review"}
    runner = CliRunner()
    assert runner.invoke(app, ["draft", "1", "--config", str(configuration)]).exit_code == 0
    workspace_stub.draft.assert_called_once_with(1, "cover_letter", "")
    workspace_stub.reset_mock()
    result = runner.invoke(app, ["draft", "0", "--config", str(configuration)])
    assert result.exit_code == 2
    workspace_stub.draft.assert_not_called()


@pytest.mark.parametrize("command", [["ask", "Question"], ["draft", "1"], ["digest"]])
@pytest.mark.parametrize("error_type", [OSError, ValueError, sqlite3.DatabaseError])
def test_workspace_errors_do_not_echo_private_details(
    configuration: Path, workspace_stub: Mock, command: list[str], error_type: type[Exception]
) -> None:
    """Return a clean usage failure while keeping backend diagnostics private."""
    operation = "ask" if command[0] == "ask" else command[0]
    getattr(workspace_stub, operation).side_effect = error_type("private synthetic diagnostic")
    result = CliRunner().invoke(app, [*command, "--config", str(configuration)])
    assert result.exit_code == 2, result.output
    assert "private synthetic diagnostic" not in result.output
    assert "Traceback" not in result.output
    assert "Cannot" in result.output


@pytest.mark.parametrize("command", [["ask", "Question"], ["draft", "1"], ["digest"]])
def test_missing_storage_is_not_created_by_assistant_commands(
    configuration: Path, command: list[str]
) -> None:
    """Require initialization instead of creating an empty private database."""
    result = CliRunner().invoke(app, [*command, "--config", str(configuration)])
    assert result.exit_code == 2, result.output
    assert not (configuration.parent / "private").exists()


def test_digest_stdout_does_not_write_files(configuration: Path, workspace_stub: Mock) -> None:
    workspace_stub.digest.return_value = "# Daily digest\n\nMontréal roles\n"
    result = CliRunner().invoke(app, ["digest", "--config", str(configuration)])
    assert result.exit_code == 0, result.output
    assert result.stdout.rstrip("\n") == workspace_stub.digest.return_value.rstrip("\n")
    assert not (configuration.parent / "private").exists()


def test_digest_writes_new_private_markdown(configuration: Path, workspace_stub: Mock) -> None:
    workspace_stub.digest.return_value = "# Daily digest\n\nMontréal roles\n"
    output = configuration.parent / "private" / "digests" / "today.md"
    result = CliRunner().invoke(
        app, ["digest", "--output", str(output), "--config", str(configuration)]
    )
    assert result.exit_code == 0, result.output
    assert output.read_text(encoding="utf-8") == workspace_stub.digest.return_value
    assert "Montréal" not in result.stdout


@pytest.mark.parametrize("destination", ["outside", "parent_escape", "symlink_escape"])
def test_digest_refuses_outputs_outside_private_root(
    configuration: Path, workspace_stub: Mock, destination: str
) -> None:
    """Resolve traversal and symlink targets before writing generated private text."""
    workspace_stub.digest.return_value = "Synthetic private digest"
    root = configuration.parent / "private"
    outside = configuration.parent / "outside"
    if destination == "outside":
        output = outside / "today.md"
    elif destination == "parent_escape":
        output = root / ".." / "outside" / "today.md"
    else:
        root.mkdir()
        outside.mkdir()
        (root / "linked").symlink_to(outside, target_is_directory=True)
        output = root / "linked" / "today.md"
    result = CliRunner().invoke(
        app, ["digest", "--output", str(output), "--config", str(configuration)]
    )
    assert result.exit_code == 2, result.output
    assert not (outside / "today.md").exists()
    assert "Synthetic private digest" not in result.output


def test_digest_refuses_overwrite(configuration: Path, workspace_stub: Mock) -> None:
    workspace_stub.digest.return_value = "Replacement"
    output = configuration.parent / "private" / "today.md"
    output.parent.mkdir()
    output.write_text("Existing digest", encoding="utf-8", newline="\n")
    result = CliRunner().invoke(
        app, ["digest", "--output", str(output), "--config", str(configuration)]
    )
    assert result.exit_code == 2, result.output
    assert output.read_text(encoding="utf-8") == "Existing digest"


@pytest.fixture
def server_run(monkeypatch: pytest.MonkeyPatch) -> Mock:
    """Keep server startup observable without binding any socket."""
    run = Mock()
    monkeypatch.setattr("uvicorn.run", run)
    return run


@pytest.mark.parametrize("port", [8765, 9123])
def test_serve_binds_loopback_without_creating_missing_database(
    configuration: Path, server_run: Mock, port: int
) -> None:
    """Disable access logs and forwarded-host trust on the local interface."""
    arguments = ["serve", "--config", str(configuration)]
    if port != 8765:
        arguments.extend(["--port", str(port)])
    result = CliRunner().invoke(app, arguments)
    assert result.exit_code == 0, result.output
    assert f"http://127.0.0.1:{port}" in result.stdout
    server_run.assert_called_once()
    assert server_run.call_args.kwargs == {
        "host": "127.0.0.1",
        "port": port,
        "access_log": False,
        "server_header": False,
        "proxy_headers": False,
        "log_level": "warning",
    }
    assert len(server_run.call_args.args) == 1
    assert not (configuration.parent / "private").exists()


@pytest.mark.parametrize(
    "arguments", [["--port", "1023"], ["--port", "65536"], ["--host", "0.0.0.0"]]
)
def test_serve_rejects_invalid_port_or_public_host(
    configuration: Path, server_run: Mock, arguments: list[str]
) -> None:
    result = CliRunner().invoke(app, ["serve", *arguments, "--config", str(configuration)])
    assert result.exit_code == 2
    server_run.assert_not_called()
    assert not (configuration.parent / "private").exists()


def test_serve_upgrades_populated_database_before_creating_interface(
    configuration: Path, server_run: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Make historical assistant records readable without discarding their identity."""
    settings = load_settings(configuration)
    settings.data_dir.mkdir()
    with closing(connect_database(settings.database_path)) as connection:
        for migration in sorted(MIGRATIONS_DIRECTORY.glob("*.sql"))[:9]:
            _execute_migration(connection, migration.read_text(encoding="utf-8"))
        connection.execute("PRAGMA user_version=9")
        connection.execute("INSERT INTO agent_runs VALUES('old','Synthetic question',1)")
        connection.execute(
            "INSERT INTO tool_calls(run_id,tool,args_json) VALUES('old','get_job','{}')"
        )
        connection.commit()

    application = object()

    def create_application(workspace: object) -> object:
        with closing(connect_database(settings.database_path, read_only=True)) as connection:
            assert get_database_version(connection) == latest_schema_version()
            assert tuple(
                connection.execute("SELECT run_id,question,status FROM agent_runs").fetchone()
            ) == (
                "old",
                "Synthetic question",
                "legacy",
            )
            assert connection.execute("SELECT run_id FROM tool_calls").fetchone()[0] == "old"
            assert connection.execute("PRAGMA foreign_key_check").fetchone() is None
        return application

    monkeypatch.setattr("jobcopilot.ui.app.create_app", create_application)
    result = CliRunner().invoke(app, ["serve", "--config", str(configuration)])
    assert result.exit_code == 0, result.output
    assert server_run.call_args.args == (application,)


def test_serve_refuses_newer_schema_without_starting_server(
    configuration: Path, server_run: Mock
) -> None:
    settings = load_settings(configuration)
    settings.data_dir.mkdir()
    with closing(connect_database(settings.database_path)) as connection:
        connection.execute("PRAGMA user_version=999")
    result = CliRunner().invoke(app, ["serve", "--config", str(configuration)])
    assert result.exit_code == 2, result.output
    server_run.assert_not_called()
    with closing(connect_database(settings.database_path, read_only=True)) as connection:
        assert get_database_version(connection) == 999


@pytest.mark.parametrize("error_type", [OSError, ValueError, sqlite3.DatabaseError])
def test_serve_factory_failure_keeps_diagnostics_private(
    configuration: Path,
    server_run: Mock,
    monkeypatch: pytest.MonkeyPatch,
    error_type: type[Exception],
) -> None:
    monkeypatch.setattr(
        "jobcopilot.ui.app.create_app", Mock(side_effect=error_type("private synthetic diagnostic"))
    )
    result = CliRunner().invoke(app, ["serve", "--config", str(configuration)])
    assert result.exit_code == 2
    assert "private synthetic diagnostic" not in result.output
    assert "Traceback" not in result.output
    server_run.assert_not_called()


def test_voice_configuration_resolves_local_paths_without_loading_engines(
    configuration: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    configuration.write_text(
        'data_dir = "private"\n[voice]\nenabled = true\ndevice = "cpu"\n'
        'transcription_model_path = "models/synthetic.bin"\n'
        'transcription_executable = "tools/whisper-cli"\n'
        'synthesis_executable = "tools/espeak-ng"\n',
        encoding="utf-8",
        newline="\n",
    )
    other = configuration.parent / "other"
    other.mkdir()
    monkeypatch.chdir(other)
    voice = load_settings(configuration).voice
    assert voice.transcription_model_path == configuration.parent / "models/synthetic.bin"
    assert voice.transcription_executable == configuration.parent / "tools/whisper-cli"
    assert voice.synthesis_executable == configuration.parent / "tools/espeak-ng"
    assert voice.device == Device.CPU
    assert voice.retain_audio is False
    assert not (configuration.parent / "models").exists()
    assert not (configuration.parent / "tools").exists()
    assert not (configuration.parent / "private").exists()


@pytest.mark.parametrize(
    "field,value",
    [
        ("retain_audio", True),
        ("language", "fr"),
        ("device", "remote"),
        ("endpoint", "https://speech.invalid"),
        ("max_recording_seconds", 61),
        ("processing_timeout_seconds", 0),
        ("processing_timeout_seconds", 601),
    ],
)
def test_voice_configuration_refuses_retention_remote_fields_and_unbounded_work(
    field: str, value: object
) -> None:
    with pytest.raises(ValidationError):
        VoiceSettings.model_validate({field: value})


@pytest.mark.parametrize("device", list(Device))
def test_voice_device_request_is_configuration_without_runtime_probe(device: Device) -> None:
    """Retain an explicit device policy without claiming it is available."""
    voice = VoiceSettings(device=device)
    assert voice.device == device
    assert not voice.allow_cpu_fallback
    assert not voice.enabled
    assert not voice.spoken_replies
