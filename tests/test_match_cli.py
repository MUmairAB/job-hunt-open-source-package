"""Check the match, gaps and referral draft commands on the fictional persona."""

import json
import sqlite3
from contextlib import closing
from pathlib import Path

from typer.testing import CliRunner

from jobcopilot.cli import app
from jobcopilot.db import connect_database
from jobcopilot.evaluation.persona_evidence import PERSONA_ROOT

TARGET = (PERSONA_ROOT / "target.toml").read_text(encoding="utf-8")


def _persona(tmp_path: Path) -> tuple[CliRunner, Path]:
    config = tmp_path / "config.toml"
    config.write_text('data_dir = "."\n\n' + TARGET, encoding="utf-8", newline="\n")
    runner = CliRunner()
    imported = runner.invoke(
        app,
        [
            "profile",
            "import",
            "--cv",
            str(PERSONA_ROOT / "cv.md"),
            "--linkedin",
            str(PERSONA_ROOT / "linkedin"),
            "--config",
            str(config),
        ],
    )
    assert imported.exit_code == 0, imported.output
    listed = json.loads(runner.invoke(app, ["evidence", "list", "--config", str(config)]).stdout)
    confirmed = runner.invoke(
        app, ["evidence", "confirm", *[item["id"] for item in listed], "--config", str(config)]
    )
    assert confirmed.exit_code == 0, confirmed.output
    with closing(connect_database(tmp_path / "jobcopilot.sqlite3")) as connection:
        connection.executemany(
            "INSERT INTO companies (id, name, normalized_name) VALUES (?, ?, ?)",
            [(1, "Cohere", "cohere"), (2, "Elsewhere", "elsewhere")],
        )
        connection.executemany(
            "INSERT INTO jobs (id, company_id, title, location, url_canonical, "
            "description_text, first_seen, last_seen) "
            "VALUES (?, ?, ?, ?, ?, ?, '2026-11-15', '2026-11-15')",
            [
                (
                    1,
                    1,
                    "Machine Learning Engineer",
                    "Toronto, ON",
                    "https://jobs.example/1",
                    "Build fraud models with Python, PyTorch and SQL. Kubernetes is a plus.",
                ),
                (
                    2,
                    2,
                    "Account Executive",
                    "Remote - US",
                    "https://jobs.example/2",
                    "Sell software to enterprises.",
                ),
            ],
        )
        connection.commit()
    return runner, config


def test_match_ranks_and_explains_without_an_embedding_model(tmp_path: Path) -> None:
    runner, config = _persona(tmp_path)
    result = runner.invoke(app, ["match", "--config", str(config)])
    assert result.exit_code == 0, result.output
    output = json.loads(result.stdout)
    assert output["jobs_ranked"] == 2 and output["extractor_version"] is None
    assert any("No embedding model" in note for note in output["notes"])
    first, second = output["results"]
    assert first["job_id"] == 1 and first["passed_filters"]
    assert {item["skill"] for item in first["matched"]} >= {"Python", "PyTorch", "SQL"}
    assert all(item["evidence_ids"] for item in first["matched"])
    assert not second["passed_filters"]
    assert any(flag.startswith("Outside your locations") for flag in second["red_flags"])


def test_gaps_use_top_matches_when_nothing_is_labelled(tmp_path: Path) -> None:
    runner, config = _persona(tmp_path)
    result = runner.invoke(app, ["gaps", "--config", str(config)])
    assert result.exit_code == 0, result.output
    output = json.loads(result.stdout)
    assert output["basis"].startswith("top 1 matches")
    assert [gap["skill"] for gap in output["gaps"]] == ["Kubernetes"]
    with closing(sqlite3.connect(tmp_path / "jobcopilot.sqlite3")) as connection:
        connection.execute(
            "INSERT INTO user_labels (job_id, label, created_at) VALUES (2, 'interested', 'now')"
        )
        connection.commit()
    labelled = json.loads(runner.invoke(app, ["gaps", "--config", str(config)]).stdout)
    assert labelled["basis"] == "1 jobs marked interested" and labelled["gaps"] == []


def test_referral_draft_cites_evidence_and_sends_nothing(tmp_path: Path) -> None:
    runner, config = _persona(tmp_path)
    result = runner.invoke(app, ["referrals", "draft", "1", "1", "--config", str(config)])
    assert result.exit_code == 0, result.output
    assert result.stdout.startswith("Hi Jordan,")
    assert "Machine Learning Engineer role at Cohere" in result.stdout
    assert "Evidence EV-" in result.stdout
    assert "Nothing is sent" in result.stdout
    wrong = runner.invoke(app, ["referrals", "draft", "1", "40", "--config", str(config)])
    assert wrong.exit_code == 2 and "does not match Cohere" in wrong.output
