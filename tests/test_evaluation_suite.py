"""Check the evaluation suite, its summaries and the jhc eval command offline."""

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from jobcopilot.cli import app
from jobcopilot.evaluation.suite import (
    PACKAGE_ROOT,
    implementation_changed,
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

SYNTHETIC_AGENT: dict[str, Any] = {
    "report_version": "1.0",
    "method": "bounded-record-selection",
    "model": "synthetic:7b",
    "prompt_version": "bounded-records-v1",
    "split": "development",
    "provenance": "synthetic",
    "review_status": "not_human_reviewed",
    "items": 30,
    "correct": 23,
    "pass_rate": 23 / 30,
    "answer_correct": 25,
    "tools_correct": 24,
    "failed_executions": 2,
    "latency_seconds": {"median": 1.25, "total": 45.0},
}

SYNTHETIC_VOICE: dict[str, Any] = {
    "schema_version": "1.0",
    "report_type": "voice-report-v1",
    "split": "test",
    "items": 15,
    "failures": 0,
    "word_errors": 21,
    "reference_words": 89,
    "wer": 21 / 89,
    "key_terms_matched": 3,
    "key_terms_total": 8,
    "key_term_recall": 3 / 8,
    "human_review": "NOT_REVIEWED",
    "task_parity": None,
    "latency_seconds": {"median": 0.42},
    "peak_memory": {"max": 301_023_232, "units": "bytes", "included": "recognizer child only"},
    "simultaneous_llm_speech_peak_memory_bytes": None,
    "model": {"name": "synthetic-base.en", "sha256": "1" * 64},
    "recognizer": {"name": "whisper.cpp", "version": "1.9.5"},
    "synthesis": {"name": "eSpeak NG", "voice": "en-us"},
    "hardware": {"observed_device": "cpu"},
}

SYNTHETIC_DRAFTS: dict[str, Any] = {
    "report_version": "1.0",
    "prompt_revision": "draft-select-complete-facts-v1",
    "split": "development",
    "provenance": "synthetic",
    "references": "machine_proposed",
    "owner_review": "NOT_REVIEWED",
    "model": "synthetic:7b",
    "items": 20,
    "ready_for_review": 20,
    "owner_reviewed": 0,
    "unsupported_claims": None,
}


def test_offline_evaluations_score_test_pairs_only_on_request() -> None:
    development = run_offline_evaluations()
    assert sorted(development) == [
        "dedupe-development.json",
        "dedupe-ingestion-development.json",
        "dedupe-matching-development.json",
        "persona-evidence.json",
        "referral-matching.json",
        "tracker-rules-development.json",
    ]
    assert development["persona-evidence.json"]["status"] == "PASS"
    both = run_offline_evaluations(include_test=True)
    assert {
        "dedupe-ingestion-test.json",
        "dedupe-matching-test.json",
        "tracker-rules-test.json",
    } <= set(both)


def owner_review_report() -> dict[str, Any]:
    return {
        "report_version": "1.0",
        "provenance": "synthetic",
        "review_provenance": "human_reviewed",
        "owner_review": "REVIEWED",
        "items": 20,
        "owner_reviewed": 20,
        "unsupported_claims": 0,
        "reviewer_count": 1,
        "reviewed_packet_sha256": "a" * 64,
        "review_event_sha256": "b" * 64,
        "reviewed_drafts_sha256": "c" * 64,
        "split": "development",
        "model": "synthetic:7b",
    }


def test_completed_owner_review_stays_distinct_from_unreviewed_generation() -> None:
    row = summarize_reports({"drafts-owner-review-v1.json": owner_review_report()})[0]
    assert row.area == "drafts"
    assert row.result == "20/20 reviewed; 0 unsupported claims reported"
    assert "one reviewer" in row.status and "no general" in row.status


@pytest.mark.parametrize(
    "field,value",
    [
        ("review_provenance", "machine_proposed"),
        ("owner_review", "NOT_REVIEWED"),
        ("owner_reviewed", 0),
        ("owner_reviewed", 20.0),
        ("unsupported_claims", None),
        ("unsupported_claims", False),
        ("unsupported_claims", -1),
        ("reviewer_count", True),
        ("reviewed_packet_sha256", ""),
        ("review_event_sha256", None),
        ("reviewed_drafts_sha256", "missing"),
    ],
)
def test_owner_review_summary_rejects_incomplete_provenance(field: str, value: Any) -> None:
    report = owner_review_report()
    report[field] = value
    row = summarize_reports({"drafts-owner-review-v1.json": report})[0]
    assert row.area == "other" and row.status == "report shape not recognized"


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


def _distillation_system(kind: str, f1: float, model: str | None = None) -> dict[str, Any]:
    system: dict[str, Any] = {
        "kind": kind,
        "items": 4,
        "failed_items": 1,
        "skill_f1": f1,
        "skill_precision": 0.5,
        "skill_recall": 0.75,
        "categorical_correct": {"seniority": 3, "remote_type": 4},
    }
    if model is not None:
        system |= {"model": model, "latency_seconds": {"median": 20.4}}
    return system


def test_distillation_summary_keeps_both_paired_differences_and_split_status() -> None:
    split = {
        "items": 4,
        "systems": {
            "base": _distillation_system("student", 0.4, "synthetic:4b"),
            "tuned": _distillation_system("student", 0.6, "synthetic-tuned:4b"),
            "teacher": _distillation_system("teacher", 0.5),
        },
        "paired_bootstrap": [
            {"first": "base", "second": "tuned", "difference": 0.2, "interval_95": [0.05, 0.3]},
            {"first": "teacher", "second": "tuned", "difference": 0.1, "interval_95": [-0.1, 0.2]},
        ],
    }
    report = {
        "report_version": "1.0",
        "provenance": "owner_labelled_job_postings",
        "protocol_version": "distillation-v1",
        "teacher": {"model": "synthetic-teacher"},
        "test": split,
        "development": split | {"paired_bootstrap": []},
    }
    rows = {
        (row.split, row.method): row for row in summarize_reports({"distillation-v1.json": report})
    }
    tuned = rows[("test (4)", "tuned: synthetic-tuned:4b")]
    assert tuned.result == (
        "skill F1 0.60 (P 0.50, R 0.75); seniority 3/4, remote 4/4; 1 failed; median 20 s"
    )
    assert tuned.status == (
        "held out; scored once after the method was frozen"
        "; F1 minus base +0.20 [+0.05, +0.30]; F1 minus teacher +0.10 [-0.10, +0.20]"
    )
    teacher = rows[("development (4)", "teacher: synthetic-teacher")]
    assert teacher.result.endswith("1 failed")
    assert teacher.status == "in-company check; training shares these companies"
    assert len(rows) == 6
    unknown = summarize_reports({"distillation-v1.json": report | {"report_version": "2.0"}})
    assert [row.status for row in unknown] == ["report shape not recognized"]


def test_markdown_escapes_cell_separators_and_records_generation() -> None:
    rows = summarize_reports({"bad|name.json": {}})
    text = render_markdown(rows, "2026-11-15", "0.1.0")
    assert "bad\\|name.json" in text
    assert "on 2026-11-15 (UTC) with package version 0.1.0" in text


def test_saved_reports_are_flagged_when_recorded_code_changed() -> None:
    def current(relative: str) -> str:
        return hashlib.sha256((PACKAGE_ROOT / relative).read_bytes()).hexdigest()

    fresh = {"implementation_sha256": {"matching.py": current("ingest/matching.py")}}
    old = {"implementation_sha256": {"matching.py": "0" * 64}}
    assert not implementation_changed("dedupe-matching-development.json", fresh)
    assert implementation_changed("dedupe-matching-development.json", old)
    assert implementation_changed(
        "extraction-synthetic-a.json", {"implementation_sha256": "0" * 64}
    )
    smoke = {"implementation_sha256": {"src/jobcopilot/llm/ollama.py": current("llm/ollama.py")}}
    assert not implementation_changed("model-smoke.json", smoke)
    assert not implementation_changed("mystery.json", {"implementation_sha256": {"x.py": "0"}})
    assert implementation_changed(
        "tracker-rules-test.json", {"implementation_sha256": {"tracker/link.py": "0" * 64}}
    )
    assert not implementation_changed(
        "tracker-rules-test.json",
        {"implementation_sha256": {"tracker/link.py": current("tracker/link.py")}},
    )
    saved = {
        "dedupe-matching-development.json": run_offline_evaluations()[
            "dedupe-matching-development.json"
        ]
        | old
    }
    rows = summarize_reports(saved)
    assert all("implementation changed since this report" in row.source for row in rows)
    rows = summarize_reports(saved, computed=frozenset(saved))
    assert not any("implementation changed" in row.source for row in rows)


def test_agent_report_keeps_quality_and_execution_denominators_distinct() -> None:
    row = summarize_reports({"agent-development-v1.json": SYNTHETIC_AGENT})[0]
    assert row.area == "agent"
    assert row.split == "development (30)"
    assert row.method == "local synthetic:7b, bounded-record-selection"
    assert row.version == "1.0; bounded-records-v1"
    assert row.result == (
        "pass rate 0.77 (23/30); answers 25/30; tools 24/30; 2/30 execution failures; median 1.25 s"
    )
    assert row.status == (
        "actual local model execution; synthetic questions; not human-reviewed; development result"
    )
    assert row.source == "saved report (agent-development-v1.json)"


@pytest.mark.parametrize(
    "relative", ["agent/__init__.py", "agent/loop.py", "attestation.py", "evaluation/agent.py"]
)
def test_agent_report_detects_each_package_relative_source_change(relative: str) -> None:
    name = "agent-development-v1.json"
    digest = hashlib.sha256((PACKAGE_ROOT / relative).read_bytes()).hexdigest()
    fresh = SYNTHETIC_AGENT | {"implementation_sha256": {relative: digest}}
    assert not implementation_changed(name, fresh)
    assert "implementation changed" not in summarize_reports({name: fresh})[0].source
    stale = SYNTHETIC_AGENT | {"implementation_sha256": {relative: "0" * 64}}
    assert implementation_changed(name, stale)
    assert "implementation changed since this report" in summarize_reports({name: stale})[0].source
    assert (
        "implementation changed"
        not in summarize_reports({name: stale}, frozenset({name}))[0].source
    )


@pytest.mark.parametrize(
    "report",
    [
        {},
        SYNTHETIC_AGENT | {"report_version": "unknown"},
        SYNTHETIC_AGENT | {"provenance": "unrecorded"},
        SYNTHETIC_AGENT | {"latency_seconds": None},
    ],
)
def test_agent_malformed_or_unknown_report_remains_unrecognized(report: dict[str, Any]) -> None:
    row = summarize_reports({"agent-development-v1.json": report})[0]
    assert row.area == "other"
    assert row.status == "report shape not recognized"


def test_agent_source_mapping_does_not_recognize_arbitrary_paths() -> None:
    assert not implementation_changed(
        "agent-development-v1.json",
        {"implementation_sha256": {"agent/../config.py": "0" * 64, "unknown.py": "0" * 64}},
    )


def test_voice_report_preserves_quality_denominators_and_measurement_limits() -> None:
    row = summarize_reports({"voice-cpu-test-v1.json": SYNTHETIC_VOICE})[0]
    assert row.area == "voice"
    assert row.split == "test (15)"
    assert row.method == "local whisper.cpp 1.9.5, synthetic-base.en (cpu)"
    assert row.version == "schema 1.0; model 111111111111"
    assert row.result == (
        "WER 0.24 (21 edits/89 words); key-term recall 0.38 (3/8); "
        "0/15 failed; median transcription 0.42 s"
    )
    assert row.status == (
        "eSpeak NG en-us synthetic TTS; no microphone audio; not human-reviewed; "
        "reviewed-transcript task parity pending; memory scope: recognizer child only; "
        "simultaneous speech/LLM peak memory not measured"
    )
    assert row.source == "saved report (voice-cpu-test-v1.json)"


def test_voice_report_does_not_fill_unmeasured_metrics_with_zero() -> None:
    report = SYNTHETIC_VOICE | {
        "key_terms_matched": 0,
        "key_terms_total": 0,
        "key_term_recall": None,
        "latency_seconds": None,
        "peak_memory": None,
    }
    row = summarize_reports({"voice-cpu-test-v1.json": report})[0]
    assert row.area == "voice"
    assert "key-term recall unmeasured" in row.result
    assert "median" not in row.result
    assert "memory scope" not in row.status
    assert "task parity pending" in row.status


@pytest.mark.parametrize(
    "relative",
    ["voice/service.py", "voice/adapters.py", "evaluation/voice.py", "runtime/__init__.py"],
)
def test_voice_report_source_drift_flags_the_saved_summary(relative: str) -> None:
    name = "voice-cpu-test-v1.json"
    digest = hashlib.sha256((PACKAGE_ROOT / relative).read_bytes()).hexdigest()
    fresh = SYNTHETIC_VOICE | {"implementation_sha256": {f"src/jobcopilot/{relative}": digest}}
    assert not implementation_changed(name, fresh)
    assert "implementation changed" not in summarize_reports({name: fresh})[0].source
    stale = SYNTHETIC_VOICE | {"implementation_sha256": {f"src/jobcopilot/{relative}": "0" * 64}}
    assert implementation_changed(name, stale)
    assert "implementation changed since this report" in summarize_reports({name: stale})[0].source


@pytest.mark.parametrize(
    "report",
    [
        {},
        SYNTHETIC_VOICE | {"schema_version": "unknown"},
        SYNTHETIC_VOICE | {"report_type": "unknown"},
        SYNTHETIC_VOICE | {"model": "unstructured"},
    ],
)
def test_voice_malformed_or_unknown_report_remains_unrecognized(report: dict[str, Any]) -> None:
    row = summarize_reports({"voice-cpu-test-v1.json": report})[0]
    assert row.area == "other"
    assert row.status == "report shape not recognized"


def test_draft_summary_distinguishes_preparation_from_owner_claim_review() -> None:
    row = summarize_reports({"drafts-development-v1.json": SYNTHETIC_DRAFTS})[0]
    assert row.area == "drafts"
    assert row.split == "development (20)"
    assert row.method == "local synthetic:7b; conservative complete-facts rendering"
    assert row.version == "1.0; draft-select-complete-facts-v1"
    assert row.result == (
        "20/20 ready for review; 0/20 owner-reviewed; unsupported claims NOT_MEASURED"
    )
    assert row.status == (
        "synthetic requests; machine-proposed references; owner review NOT_REVIEWED; "
        "no free-prose quality measurement"
    )


def test_draft_null_claim_count_does_not_establish_completed_owner_review() -> None:
    report = SYNTHETIC_DRAFTS | {"owner_reviewed": 20}
    row = summarize_reports({"drafts-development-v1.json": report})[0]
    assert row.area == "other"
    assert row.status == "report shape not recognized"
    assert "unsupported claims 0" not in row.result


@pytest.mark.parametrize(
    "extra",
    [
        {"unsupported_claims": 0},
        {"unsupported_claims": 0, "owner_reviewed": 20},
        {"unsupported_claims": 0, "owner_reviewed": 20, "owner_review": "REVIEWED"},
        {"report_version": "unknown"},
        {"references": "unrecorded"},
    ],
)
def test_draft_summary_refuses_unverified_or_unknown_claim_review(extra: dict[str, Any]) -> None:
    row = summarize_reports({"drafts-development-v1.json": SYNTHETIC_DRAFTS | extra})[0]
    assert row.area == "other"
    assert row.status == "report shape not recognized"
    assert "unsupported claims 0" not in row.result


def test_draft_source_drift_marks_saved_preparation_results() -> None:
    name = "drafts-development-v1.json"
    relative = "draft/writer.py"
    digest = hashlib.sha256((PACKAGE_ROOT / relative).read_bytes()).hexdigest()
    fresh = SYNTHETIC_DRAFTS | {"implementation_sha256": {f"src/jobcopilot/{relative}": digest}}
    assert "implementation changed" not in summarize_reports({name: fresh})[0].source
    stale = SYNTHETIC_DRAFTS | {"implementation_sha256": {f"src/jobcopilot/{relative}": "0" * 64}}
    assert "implementation changed since this report" in summarize_reports({name: stale})[0].source


def test_saved_report_loading_skips_summaries_and_rejects_malformed_json(
    tmp_path: Path,
) -> None:
    (tmp_path / "summary.json").write_text("[]", encoding="utf-8", newline="\n")
    (tmp_path / "a.json").write_text('{"value": 1}', encoding="utf-8", newline="\n")
    assert load_saved_reports(tmp_path) == {"a.json": {"value": 1}}
    (tmp_path / "b.json").write_text("[1]", encoding="utf-8", newline="\n")
    with pytest.raises(ValueError, match="b.json"):
        load_saved_reports(tmp_path)
    (tmp_path / "b.json").write_text("{not json", encoding="utf-8", newline="\n")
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
    dedupe_splits = {row["split"] for row in report["summary"] if row["area"] == "dedupe"}
    assert dedupe_splits == {"development"}
    assert any(row["area"] == "profile" for row in report["summary"])
    assert list(tmp_path.iterdir()) == []


def test_eval_writes_results_and_summaries_to_a_reports_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reports = tmp_path / "reports"
    reports.mkdir()
    (reports / "extraction-synthetic-old.json").write_text(
        json.dumps(SYNTHETIC_EXTRACTION), encoding="utf-8", newline="\n"
    )
    monkeypatch.setattr(
        "jobcopilot.cli.build_synthetic_report",
        lambda models, progress: SYNTHETIC_EXTRACTION | {"model": "synthetic:14b"},
    )
    config = tmp_path / "config.toml"
    config.write_text(
        '[models]\nbackend = "ollama"\nmodel = "synthetic:14b"\n', encoding="utf-8", newline="\n"
    )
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
    written_summary = json.loads((reports / "summary.json").read_text(encoding="utf-8"))
    assert written_summary["generated_on"] == report["generated_on"]
    assert written_summary["package_version"]
    assert len(written_summary["rows"]) >= 10


def test_live_eval_without_a_configured_model_fails_cleanly(tmp_path: Path) -> None:
    config = tmp_path / "config.toml"
    config.write_text("", encoding="utf-8", newline="\n")
    result = CliRunner().invoke(app, ["eval", "--live", "--config", str(config)])
    assert result.exit_code == 2
    assert "Cannot run evaluations" in result.output


def test_ranking_reports_give_matcher_and_baseline_rows() -> None:
    scores = {"ndcg@10": 0.5, "average_precision": 0.4, "precision@10": 0.3}
    report: dict[str, Any] = {
        "split": "development",
        "report_version": "1.0",
        "labels": {"items": 75, "interested": 12},
        "selected": {
            "embedding_model": "synthetic-embed",
            "weights": {"coverage": 1.0, "profile": 0.5, "role": 0.0},
        },
        "methods": {"method": scores, "keyword_only": scores, "embedding_only": scores},
    }
    rows = summarize_reports({"ranking-persona-development.json": report})
    by_evaluation = {row.evaluation: row for row in rows}
    assert set(by_evaluation) == {
        "persona postings, matcher",
        "persona postings, keyword-only baseline",
        "persona postings, embedding-only baseline",
    }
    matcher = by_evaluation["persona postings, matcher"]
    assert matcher.method == "filters + coverage/profile/role 1/0.5/0, synthetic-embed"
    assert matcher.result == "NDCG@10 0.50; AP 0.40; P@10 0.30"
    assert matcher.split == "development (75; 12 interested)"
    test_report = dict(report, split="test", frozen=report["selected"])
    del test_report["selected"]
    held_out = summarize_reports({"ranking-persona-test.json": test_report})
    assert all("held out and scored once" in row.status for row in held_out)
    test_report["labels"] = dict(
        report["labels"], provenance="machine_proposed_for_fictional_persona"
    )
    machine_rows = summarize_reports({"ranking-persona-test.json": test_report})
    assert all(
        "machine-proposed" in row.status and "no human review" in row.status for row in machine_rows
    )
    assert not any("owner labels" in row.status for row in machine_rows)


def test_lever_assisted_report_summarizes_each_case_with_request_evidence() -> None:
    from jobcopilot.evaluation.suite import summarize_reports

    report = json.loads(
        (
            Path(__file__).resolve().parents[1] / "eval/reports/apply-lever-assisted-v1.json"
        ).read_text(encoding="utf-8")
    )
    rows = {
        row.evaluation: row for row in summarize_reports({"apply-lever-assisted-v1.json": report})
    }
    real = rows["saved Lever Assisted fill (real copy)"]
    assert real.result == (
        "20/20 fields (14/14 non-blank); 0 submission attempts; Auto refused for captcha; "
        "23 page requests, 0 finished"
    )
    assert rows["saved Lever plan refusal"].result.startswith("refused: mixed_group")
    assert "not human-reviewed" in real.status
