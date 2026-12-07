"""Exercise duplicate proposals and explicit verdicts with local synthetic storage."""

import json
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from jobcopilot.cli import app
from jobcopilot.db import connect_database, migrate_database
from jobcopilot.ingest.repository import ingest_postings
from jobcopilot.llm.embeddings import Embedding, EmbeddingModel, OllamaEmbedder
from jobcopilot.sources import import_pasted_text


class LocalFake(OllamaEmbedder):
    def __init__(self) -> None:
        self.model = EmbeddingModel("synthetic", "a" * 64, "nomic-bert", 8192, 2)

    def describe(self) -> EmbeddingModel:
        return self.model

    @property
    def context(self) -> int:
        return 8192

    def embed_all(self, texts: Any, expected_digest: str | None = None) -> list[Embedding]:
        assert expected_digest == self.model.digest
        return [Embedding((1.0, 0.0), 10, False) for _ in texts]


def test_scan_then_review_retains_jobs_and_review_provenance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = tmp_path / "config.toml"
    config.write_text('data_dir = "."\n', encoding="utf-8", newline="\n")
    database = tmp_path / "jobcopilot.sqlite3"
    with closing(connect_database(database)) as connection:
        migrate_database(connection)
        ingest_postings(
            connection,
            [
                import_pasted_text(
                    "Build Python forecasting models.",
                    url=f"https://jobs.example/{index}",
                    title=title,
                    company="Synthetic Forecasting",
                    location="Toronto",
                    fetched_at=datetime(2026, 1, 1, tzinfo=UTC),
                )
                for index, title in enumerate(("Forecast Engineer", "ML Developer"), start=1)
            ],
        )
        connection.commit()
    monkeypatch.setattr("jobcopilot.cli.OllamaEmbedder", lambda *args: LocalFake())
    runner = CliRunner()
    args = [
        "scan-duplicates",
        "--embedding-model",
        "synthetic",
        "--job-id",
        "1",
        "--job-id",
        "2",
        "--config",
        str(config),
    ]
    scan = runner.invoke(app, args)
    assert scan.exit_code == 0, scan.output
    result = json.loads(scan.stdout)
    assert result["proposals"] == result["newly_queued"] == 1
    assert result["threshold_status"] == "UNMEASURED" and not result["jobs_merged"]
    assert "Build Python" not in scan.stdout
    reviewed = runner.invoke(
        app,
        [
            "review-duplicate",
            "2",
            "1",
            "--verdict",
            "distinct",
            "--reviewer-id",
            "reviewer-one",
            "--config",
            str(config),
        ],
    )
    assert reviewed.exit_code == 0, reviewed.output
    assert json.loads(reviewed.stdout)["status"] == "distinct"
    assert runner.invoke(app, args).exit_code == 0
    with closing(connect_database(database, read_only=True)) as connection:
        assert connection.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 2
        assert connection.execute("SELECT COUNT(*) FROM job_sources").fetchone()[0] == 2
        row = connection.execute("SELECT status, reviewed_by FROM duplicate_candidates").fetchone()
        assert tuple(row) == ("distinct", "reviewer-one")


def test_duplicate_commands_do_not_create_missing_storage(tmp_path: Path) -> None:
    config = tmp_path / "config.toml"
    config.write_text('data_dir = "."\n', encoding="utf-8", newline="\n")
    runner = CliRunner()
    for arguments in (
        ["scan-duplicates", "--embedding-model", "synthetic"],
        ["review-duplicate", "1", "2", "--verdict", "duplicate", "--reviewer-id", "owner"],
    ):
        result = runner.invoke(app, [*arguments, "--config", str(config)])
        assert result.exit_code == 2
    assert not (tmp_path / "jobcopilot.sqlite3").exists()
    assert not (tmp_path / "embeddings.sqlite3").exists()


def test_scan_model_failure_does_not_write_candidates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = tmp_path / "config.toml"
    config.write_text('data_dir = "."\n', encoding="utf-8", newline="\n")
    with closing(connect_database(tmp_path / "jobcopilot.sqlite3")) as connection:
        migrate_database(connection)

    def unavailable(*args: Any) -> None:
        raise ValueError("Synthetic private model diagnostic")

    monkeypatch.setattr("jobcopilot.cli.OllamaEmbedder", unavailable)
    result = CliRunner().invoke(
        app,
        ["scan-duplicates", "--embedding-model", "synthetic", "--config", str(config)],
    )
    assert result.exit_code == 2
    assert "Synthetic private model diagnostic" not in result.output
    with closing(connect_database(tmp_path / "jobcopilot.sqlite3", read_only=True)) as connection:
        assert connection.execute("SELECT COUNT(*) FROM duplicate_candidates").fetchone()[0] == 0
