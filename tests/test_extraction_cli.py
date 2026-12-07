"""Exercise extraction storage with fake local generation and real SQLite."""

import json
from contextlib import closing
from pathlib import Path

import pytest
from typer.testing import CliRunner

from jobcopilot.cli import app
from jobcopilot.db import connect_database
from jobcopilot.runtime import Device, DeviceSelection, GenerationRequest, GenerationResult


def prepare(tmp_path: Path) -> Path:
    config = tmp_path / "config.toml"
    config.write_text(
        '[models]\nbackend="ollama"\nmodel="synthetic:small"\nallow_cpu_fallback=true\n',
        encoding="utf-8",
        newline="\n",
    )
    text = tmp_path / "posting.txt"
    text.write_text("Python", encoding="utf-8", newline="\n")
    result = CliRunner().invoke(
        app,
        [
            "import-text",
            str(text),
            "--title",
            "Engineer",
            "--company",
            "Synthetic",
            "--url",
            "https://jobs.example/one",
            "--config",
            str(config),
        ],
    )
    assert result.exit_code == 0, result.output
    return config


@pytest.mark.parametrize("changed", [False, True])
def test_extraction_stores_only_current_source_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, changed: bool
) -> None:
    config = prepare(tmp_path)

    class Generator:
        validated_model_digest = "a" * 64

        def __init__(self, settings: object) -> None:
            pass

        def generate(self, request: GenerationRequest) -> GenerationResult:
            if changed:
                with closing(connect_database(tmp_path / "jobcopilot.sqlite3")) as connection:
                    connection.execute("UPDATE jobs SET description_text = 'SQL' WHERE id = 1")
                    connection.commit()
            return GenerationResult(
                json.dumps(
                    {
                        "must_have_skills": [{"value": "Python", "span": {"quote": "Python"}}],
                    }
                ),
                request.model,
                DeviceSelection(Device.AUTO, None),
            )

    monkeypatch.setattr("jobcopilot.cli.OllamaGenerator", Generator)
    result = CliRunner().invoke(app, ["extract", "1", "--config", str(config)])
    assert result.exit_code == (2 if changed else 0), result.output
    with closing(connect_database(tmp_path / "jobcopilot.sqlite3", read_only=True)) as connection:
        assert connection.execute("SELECT count(*) FROM job_fields").fetchone()[0] == (
            0 if changed else 1
        )
    if not changed:
        report = json.loads(result.stdout)
        assert report["model_digest"] == "a" * 64
        assert report["semantic_review_status"] == "NOT_REVIEWED"
        assert report["extraction"]["must_have_skills"][0]["span"]["end"] == 6


def test_model_failure_is_redacted_and_does_not_store_fields(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = prepare(tmp_path)

    class Generator:
        def __init__(self, settings: object) -> None:
            pass

        def generate(self, request: GenerationRequest) -> GenerationResult:
            raise RuntimeError("PRIVATE SOURCE")

    monkeypatch.setattr("jobcopilot.cli.OllamaGenerator", Generator)
    result = CliRunner().invoke(app, ["extract", "1", "--config", str(config)])
    assert result.exit_code == 2
    assert "PRIVATE" not in result.output
    with closing(connect_database(tmp_path / "jobcopilot.sqlite3", read_only=True)) as connection:
        assert connection.execute("SELECT count(*) FROM job_fields").fetchone()[0] == 0


def test_missing_job_never_constructs_a_generator(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = prepare(tmp_path)

    def reject(settings: object) -> None:
        raise AssertionError("Unexpected model call")

    monkeypatch.setattr("jobcopilot.cli.OllamaGenerator", reject)
    result = CliRunner().invoke(app, ["extract", "999", "--config", str(config)])
    assert result.exit_code == 2


def test_batch_extraction_reports_each_job_and_exits_one_on_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = prepare(tmp_path)
    requests: list[GenerationRequest] = []

    class Generator:
        validated_model_digest = "b" * 64

        def __init__(self, settings: object) -> None:
            pass

        def generate(self, request: GenerationRequest) -> GenerationResult:
            requests.append(request)
            return GenerationResult(
                json.dumps(
                    {"must_have_skills": [{"value": "Python", "span": {"quote": "Python"}}]}
                ),
                request.model,
                DeviceSelection(Device.AUTO, None),
            )

    monkeypatch.setattr("jobcopilot.cli.OllamaGenerator", Generator)
    ids = tmp_path / "ids.txt"
    ids.write_text("999\n", encoding="utf-8", newline="\n")
    result = CliRunner().invoke(
        app, ["extract", "1", "--from-file", str(ids), "--config", str(config)]
    )
    assert result.exit_code == 1
    report = json.loads(result.stdout)
    assert [(item["job_id"], item["status"]) for item in report["results"]] == [
        (1, "stored"),
        (999, "unknown_job"),
    ]
    assert report["model_digest"] == "b" * 64
    assert requests[0].max_output_tokens == 2048
    with closing(connect_database(tmp_path / "jobcopilot.sqlite3", read_only=True)) as connection:
        assert connection.execute("SELECT count(*) FROM job_skills").fetchone()[0] == 1
    duplicate = CliRunner().invoke(app, ["extract", "1", "1", "--config", str(config)])
    assert duplicate.exit_code == 2
