"""Check the evaluation suite, its summaries and the jhc eval command offline."""

import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from jobcopilot.cli import app
from jobcopilot.evaluation.suite import (
    load_saved_reports,
    render_markdown,
    report_name,
    run_offline_evaluations,
    summarize_reports,
)

SYNTHETIC_EXTRACTION: dict[str, Any] = {
    "provenance": "synthetic",
    "split": "development",
    "model": "synthetic:7b",
    "prompt_version": "unique-quotes-v7",
    "metrics": {
        "items": 20,
        "failed_items": 1,
        "skill_f1": 0.9,
        "skill_precision": 1.0,
        "skill_recall": 0.8,
        "categorical_exact_match": {"seniority": {"correct": 19, "total": 20}},
    },
    "latency_seconds": {"median": 15.2},
}


def test_offline_evaluations_score_test_pairs_only_on_request() -> None:
    development = run_offline_evaluations()
    assert sorted(development) == [
        "dedupe-development.json",
        "dedupe-ingestion-development.json",
        "dedupe-matching-development.json",
    ]
    both = run_offline_evaluations(include_test=True)
    assert {"dedupe-ingestion-test.json", "dedupe-matching-test.json"} <= set(both)


def test_summary_covers_saved_reports_by_model_and_version() -> None:
    saved = load_saved_reports(Path(__file__).resolve().parents[1] / "eval" / "reports")
    rows = summarize_reports(saved)
    assert not [row for row in rows if row.area == "other"]
    extraction = {(row.method, row.version, row.split) for row in rows if row.area == "extraction"}
    assert ("qwen2.5:14b-instruct-q4_K_M", "unique-quotes-v7", "test (36)") in extraction
    assert ("qwen2.5:7b-instruct-q4_K_M", "unique-quotes-v3", "development (20)") in extraction
    assert all(row.source.startswith("saved report") for row in rows)


def test_summary_marks_computed_unknown_and_malformed_reports() -> None:
    rows = summarize_reports(
        {
            "extraction-synthetic-a.json": SYNTHETIC_EXTRACTION,
            "mystery.json": {"value": 1},
            "dedupe-matching-development.json": {"metrics": "broken"},
        },
        computed=frozenset({"extraction-synthetic-a.json"}),
    )
    statuses = {row.evaluation: (row.status, row.source) for row in rows}
    assert statuses["synthetic postings"][1].startswith("computed now")
    assert statuses["mystery.json"][0] == "unrecognized report"
    assert statuses["dedupe-matching-development.json"][0] == "report shape not recognized"
    extraction = next(row for row in rows if row.evaluation == "synthetic postings")
    assert extraction.result == (
        "skill F1 0.90 (P 1.00, R 0.80); seniority 19/20; 1 failed; median 15 s"
    )


def test_markdown_escapes_cell_separators() -> None:
    rows = summarize_reports({"bad|name.json": {}})
    assert "bad\\|name.json" in render_markdown(rows)


def test_saved_report_loading_skips_summaries_and_rejects_malformed_json(
    tmp_path: Path,
) -> None:
    (tmp_path / "summary.json").write_text("[]", encoding="utf-8")
    (tmp_path / "a.json").write_text('{"value": 1}', encoding="utf-8")
    assert load_saved_reports(tmp_path) == {"a.json": {"value": 1}}
    (tmp_path / "b.json").write_text("[1]", encoding="utf-8")
    with pytest.raises(ValueError, match="b.json"):
        load_saved_reports(tmp_path)
    (tmp_path / "b.json").write_text("{not json", encoding="utf-8")
    with pytest.raises(ValueError, match="b.json"):
        load_saved_reports(tmp_path)


def test_report_names_identify_model_and_prompt_version() -> None:
    assert (
        report_name("qwen2.5:14b-instruct-q4_K_M", "unique-quotes-v7")
        == "extraction-synthetic-qwen2.5-14b-instruct-q4-k-m-unique-quotes-v7.json"
    )


def test_eval_prints_without_writing_by_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    result = CliRunner().invoke(app, ["eval"])
    assert result.exit_code == 0, result.output
    report = json.loads(result.stdout)
    assert report["dedupe_quality_status"] == "MEASURED_SYNTHETIC"
    assert report["model_quality_status"] == "NOT_RUN"
    assert report["evaluated_splits"] == ["development"]
    assert report["written"] == []
    assert {row["split"] for row in report["summary"]} == {"development"}
    assert list(tmp_path.iterdir()) == []


def test_eval_writes_results_and_summaries_to_a_reports_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reports = tmp_path / "reports"
    reports.mkdir()
    (reports / "extraction-synthetic-old.json").write_text(
        json.dumps(SYNTHETIC_EXTRACTION), encoding="utf-8"
    )
    monkeypatch.setattr(
        "jobcopilot.cli.build_synthetic_report",
        lambda models, progress: SYNTHETIC_EXTRACTION | {"model": "synthetic:14b"},
    )
    config = tmp_path / "config.toml"
    config.write_text('[models]\nbackend = "ollama"\nmodel = "synthetic:14b"\n', encoding="utf-8")
    result = CliRunner().invoke(
        app,
        [
            "eval",
            "--reports-dir",
            str(reports),
            "--include-test",
            "--live",
            "--config",
            str(config),
        ],
    )
    assert result.exit_code == 0, result.output
    report = json.loads(result.stdout)
    assert report["model_quality_status"] == "MEASURED_SYNTHETIC"
    assert "summary.md" in report["written"] and "summary.json" in report["written"]
    assert "dedupe-ingestion-test.json" in report["written"]
    live_name = "extraction-synthetic-synthetic-14b-unique-quotes-v7.json"
    assert live_name in report["written"]
    summary = (reports / "summary.md").read_text(encoding="utf-8")
    assert "synthetic:14b" in summary and "synthetic:7b" in summary
    assert "saved report (extraction-synthetic-old.json)" in summary
    assert len(json.loads((reports / "summary.json").read_text(encoding="utf-8"))) >= 10


def test_live_eval_without_a_configured_model_fails_cleanly(tmp_path: Path) -> None:
    config = tmp_path / "config.toml"
    config.write_text("", encoding="utf-8")
    result = CliRunner().invoke(app, ["eval", "--live", "--config", str(config)])
    assert result.exit_code == 2
    assert "Cannot run evaluations" in result.output
