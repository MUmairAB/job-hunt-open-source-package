"""Exercise import, guarded-fetch orchestration and read-only local search."""

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from jobcopilot.cli import app
from jobcopilot.sources.transport import (
    SourceResponse,
    SourceTransportError,
    TransportPolicy,
    board_policy,
)


def configuration(tmp_path: Path) -> Path:
    path = tmp_path / "config.toml"
    path.write_text("", encoding="utf-8", newline="\n")
    return path


def test_pasted_posting_import_is_idempotent_and_searchable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def reject_transport() -> None:
        raise AssertionError("Import must not construct a transport")

    monkeypatch.setattr("jobcopilot.cli.SourceTransport", reject_transport)
    config = configuration(tmp_path)
    path = tmp_path / "posting.txt"
    path.write_text("Python at Montréal 🤖", encoding="utf-8", newline="\n")
    command = [
        "import-text",
        str(path),
        "--company",
        "Synthetic Company",
        "--title",
        "ML Engineer",
        "--url",
        "https://www.linkedin.com/jobs/view/synthetic",
        "--config",
        str(config),
    ]
    runner = CliRunner()
    first = runner.invoke(app, command)
    assert first.exit_code == 0, first.output
    assert json.loads(first.stdout)["jobs_created"] == 1
    second = runner.invoke(app, command)
    assert second.exit_code == 0, second.output
    assert json.loads(second.stdout)["raw_inserted"] == 0
    result = runner.invoke(app, ["search", "Python", "--config", str(config)])
    assert result.exit_code == 0, result.output
    records = json.loads(result.stdout)
    assert len(records) == 1 and records[0]["company"] == "Synthetic Company"
    assert records[0]["description_text"] == "Python at Montréal 🤖"


def test_url_free_paste_remains_raw_without_invented_facts(tmp_path: Path) -> None:
    config = configuration(tmp_path)
    path = tmp_path / "posting.txt"
    path.write_text("Python required", encoding="utf-8", newline="\n")
    result = CliRunner().invoke(app, ["import-text", str(path), "--config", str(config)])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["unnormalized"] == 1
    result = CliRunner().invoke(app, ["search", "--config", str(config)])
    assert json.loads(result.stdout) == []


def test_search_does_not_create_missing_storage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    result = CliRunner().invoke(app, ["search"])
    assert result.exit_code == 2
    assert not (tmp_path / "data").exists()


def test_fetch_failure_does_not_create_storage_or_echo_response(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    policies: list[TransportPolicy | None] = []

    class FailedTransport:
        def __init__(self, policy: TransportPolicy | None = None) -> None:
            self.policy = policy
            policies.append(policy)

        def get(self, url: str) -> SourceResponse:
            raise SourceTransportError("Synthetic failure")

    monkeypatch.setattr("jobcopilot.cli.SourceTransport", FailedTransport)
    result = CliRunner().invoke(
        app,
        [
            "fetch",
            "--source",
            "lever",
            "--board",
            "example",
            "--company",
            "Synthetic",
            "--config",
            str(configuration(tmp_path)),
        ],
    )
    assert result.exit_code == 2
    assert "Synthetic failure" not in result.output
    assert not (tmp_path / "jobcopilot.sqlite3").exists()


def test_fetch_and_search_use_real_storage_with_a_fake_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    policies: list[TransportPolicy | None] = []

    class FakeTransport:
        def __init__(self, policy: TransportPolicy | None = None) -> None:
            self.policy = policy
            policies.append(policy)

        def get(self, url: str) -> SourceResponse:
            body = json.dumps(
                [
                    {
                        "id": "one",
                        "text": "ML Engineer",
                        "description": "<p>Python</p>",
                        "hostedUrl": "https://jobs.lever.co/example/one",
                    }
                ]
            ).encode()
            return SourceResponse(body=body, final_url=url, status=200)

    monkeypatch.setattr("jobcopilot.cli.SourceTransport", FakeTransport)
    config = configuration(tmp_path)
    runner = CliRunner()
    command = [
        "fetch",
        "--source",
        "lever",
        "--board",
        "example",
        "--company",
        "Synthetic",
        "--config",
        str(config),
    ]
    assert runner.invoke(app, command).exit_code == 0
    # A whole board arrives in one response, so fetches use the board limits.
    assert policies == [board_policy()]
    result = runner.invoke(app, ["search", "ML", "--config", str(config)])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)[0]["description_text"] == "Python"


@pytest.mark.parametrize("content", [b"\xff", b"", b"x" * 2_000_001])
def test_bad_text_input_fails_before_initializing_database(tmp_path: Path, content: bytes) -> None:
    config = configuration(tmp_path)
    path = tmp_path / "posting.txt"
    path.write_bytes(content)
    result = CliRunner().invoke(app, ["import-text", str(path), "--config", str(config)])
    assert result.exit_code == 2
    assert not (tmp_path / "jobcopilot.sqlite3").exists()


def test_directory_command_reports_partial_failure_with_successes_retained(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from test_board_directory import board

    policies: list[TransportPolicy | None] = []

    class FakeTransport:
        def __init__(self, policy: TransportPolicy | None = None) -> None:
            self.policy = policy
            policies.append(policy)

        def get(self, url: str) -> SourceResponse:
            if "/broken?" in url:
                raise SourceTransportError("PRIVATE FAILURE")
            return SourceResponse(
                body=json.dumps(
                    [
                        {
                            "id": "one",
                            "text": "ML Engineer",
                            "description": "Python",
                            "hostedUrl": "https://jobs.lever.co/listed/one",
                        }
                    ]
                ).encode(),
                final_url=url,
            )

    monkeypatch.setattr("jobcopilot.cli.SourceTransport", FakeTransport)
    directory = tmp_path / "boards.json"
    directory.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "boards": [board("Listed", "listed"), board("Broken", "broken")],
            }
        ),
        encoding="utf-8",
        newline="\n",
    )
    config = configuration(tmp_path)
    runner = CliRunner()
    result = runner.invoke(
        app, ["fetch-directory", "--boards", str(directory), "--config", str(config)]
    )
    assert result.exit_code == 1, result.output
    assert json.loads(result.stdout)["failed_boards"] == 1
    assert "PRIVATE FAILURE" not in result.output
    assert policies == [board_policy()]
    result = runner.invoke(app, ["search", "--config", str(config)])
    assert len(json.loads(result.stdout)) == 1
