"""Keep application evaluation opt-in and retain failing evaluation outcomes."""

import json
from copy import deepcopy
from pathlib import Path

import pytest
from typer.testing import CliRunner

from jobcopilot.cli import app
from jobcopilot.evaluation.apply import run_apply_evaluation
from jobcopilot.evaluation.suite import implementation_changed, summarize_reports

DATASET = Path(__file__).resolve().parents[1] / "eval/datasets/apply.json"


@pytest.fixture
def application_report():
    return run_apply_evaluation(DATASET)


def test_summary_distinguishes_policy_storage_and_unrun_browser(application_report):
    rows = summarize_reports({"apply-contracts-offline-v2.json": application_report})
    assert len(rows) == 5 and {row.area for row in rows} == {"apply"}
    results = {row.evaluation: row.result for row in rows}
    assert results["application gate decisions"] == "66/66 exact cases; 58/58 unsafe cases refused"
    assert results["durable submission sequences"] == "6/6 sequences"
    assert results["saved-form field fill"] == "NOT_RUN (28 field expectations)"
    assert results["saved-form CAPTCHA handoff"] == "NOT_RUN (9 field expectations)"
    assert results["saved-form refusal boundaries"] == "NOT_RUN (2 cases)"
    assert all("no real submission" in row.status for row in rows)


def test_summary_keeps_recorded_version_1_browser_report_without_handoff_row():
    path = Path(__file__).resolve().parents[1] / "eval/reports/apply-contracts-browser-v1.json"
    saved = json.loads(path.read_text(encoding="utf-8"))
    rows = summarize_reports({path.name: saved})
    results = {row.evaluation: row.result for row in rows}
    assert "saved-form CAPTCHA handoff" not in results
    assert results["saved-form refusal boundaries"] == "3/3 cases"


def test_summary_recognizes_recorded_application_source_drift(application_report):
    name = "apply-contracts-offline-v2.json"
    assert not implementation_changed(name, application_report)
    changed = deepcopy(application_report)
    changed["source_sha256"]["apply/policy.py"] = "0" * 64
    assert implementation_changed(name, changed)
    assert all("implementation changed" in row.source for row in summarize_reports({name: changed}))


def test_default_eval_does_not_run_applications(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("Application evaluations must be explicit")

    monkeypatch.setattr("jobcopilot.cli.run_offline_evaluations", lambda *args: {})
    monkeypatch.setattr("jobcopilot.evaluation.apply.run_apply_evaluation", forbidden)
    result = CliRunner().invoke(app, ["eval"])
    assert result.exit_code == 0, result.output
    assert "application_contracts" not in json.loads(result.stdout)


def test_offline_application_cli_never_supplies_browser_factory(
    application_report, monkeypatch, tmp_path
):
    calls = []

    def evaluate(dataset, *, browser_factory=None):
        calls.append((dataset, browser_factory))
        return application_report

    monkeypatch.setattr("jobcopilot.cli.run_offline_evaluations", lambda *args: {})
    monkeypatch.setattr("jobcopilot.evaluation.apply.run_apply_evaluation", evaluate)
    result = CliRunner().invoke(app, ["eval", "--applications", "--reports-dir", str(tmp_path)])
    assert result.exit_code == 0, result.output
    assert len(calls) == 1 and calls[0][1] is None
    assert json.loads(result.stdout)["application_contracts"]["field_fill"]["status"] == "NOT_RUN"
    assert (tmp_path / "apply-contracts-offline-v2.json").is_file()


def test_failed_application_contracts_are_saved_and_return_nonzero(
    application_report, monkeypatch, tmp_path
):
    failed = deepcopy(application_report)
    failed["gate_policy"].update(passed=65, failed=1)
    monkeypatch.setattr("jobcopilot.cli.run_offline_evaluations", lambda *args: {})
    monkeypatch.setattr(
        "jobcopilot.evaluation.apply.run_apply_evaluation", lambda *args, **kwargs: failed
    )
    result = CliRunner().invoke(app, ["eval", "--applications", "--reports-dir", str(tmp_path)])
    assert result.exit_code == 1, result.output
    saved = json.loads((tmp_path / "apply-contracts-offline-v2.json").read_text(encoding="utf-8"))
    assert saved["gate_policy"]["failed"] == 1


def test_browser_executable_requires_explicit_browser_opt_in(tmp_path):
    result = CliRunner().invoke(app, ["eval", "--browser-executable", str(tmp_path / "browser")])
    assert result.exit_code == 2 and "requires --application-browser" in result.output


def test_explicit_browser_uses_visible_local_fixture_factory(application_report, monkeypatch):
    calls = []

    def create(path, url, digest, *, visible, executable_path):
        calls.append((path, url, digest, visible, executable_path))
        return object()

    def evaluate(dataset, *, browser_factory):
        browser_factory(Path("fixture.html"), "https://synthetic.invalid/job", "a" * 64)
        application_report["field_fill"].update(status="MEASURED", failed=0, forms=[])
        application_report["assisted_challenge_handoff"].update(status="MEASURED", forms=[])
        application_report["saved_form_refusals"].update(status="MEASURED", failed=0)
        return application_report

    monkeypatch.setattr("jobcopilot.cli.run_offline_evaluations", lambda *args: {})
    monkeypatch.setattr("jobcopilot.evaluation.apply.run_apply_evaluation", evaluate)
    monkeypatch.setattr("jobcopilot.apply.browser.create_saved_fixture_session", create)
    result = CliRunner().invoke(app, ["eval", "--application-browser"])
    assert result.exit_code == 0, result.output
    assert len(calls) == 1 and calls[0][3:] == (True, None)


def test_invisible_form_fails_browser_cli_even_when_every_field_is_correct(
    application_report, monkeypatch, tmp_path
):
    fields = application_report["field_fill"]
    fields.update(status="MEASURED", passed=28, failed=0, accuracy=1.0)
    fields["complete_forms"].update(passed=3, failed=0, pass_rate=1.0)
    for index, row in enumerate(fields["forms"]):
        row.update(passed=index != 1, complete_fields_passed=True)
    handoff = application_report["assisted_challenge_handoff"]
    handoff["fields"].update(passed=9, failed=0, pass_rate=1.0)
    handoff["complete_forms"].update(passed=1, failed=0, pass_rate=1.0)
    handoff["status"] = "MEASURED"
    for row in handoff["forms"]:
        row.update(passed=True, complete_fields_passed=True)
    application_report["saved_form_refusals"].update(status="MEASURED", passed=2, failed=0)
    monkeypatch.setattr("jobcopilot.cli.run_offline_evaluations", lambda *args: {})
    monkeypatch.setattr(
        "jobcopilot.evaluation.apply.run_apply_evaluation",
        lambda *args, **kwargs: application_report,
    )
    result = CliRunner().invoke(
        app, ["eval", "--application-browser", "--reports-dir", str(tmp_path)]
    )
    assert result.exit_code == 1, result.output
    saved = json.loads((tmp_path / "apply-contracts-browser-v2.json").read_text(encoding="utf-8"))
    assert saved["field_fill"]["passed"] == 28
    assert saved["field_fill"]["forms"][1]["passed"] is False
    row = next(
        row
        for row in summarize_reports({"apply-contracts-browser-v2.json": saved})
        if row.evaluation == "saved-form field fill"
    )
    assert "28/28 fields; 3/3 complete forms; 2/3 visible Assisted runs" == row.result


def test_failed_captcha_handoff_fails_browser_cli_when_basic_forms_pass(
    application_report, monkeypatch
):
    fields = application_report["field_fill"]
    fields.update(status="MEASURED", passed=28, failed=0, accuracy=1.0)
    for row in fields["forms"]:
        row.update(passed=True, complete_fields_passed=True)
    handoff = application_report["assisted_challenge_handoff"]
    handoff["status"] = "MEASURED"
    for row in handoff["forms"]:
        row.update(passed=False, complete_fields_passed=False)
    application_report["saved_form_refusals"].update(status="MEASURED", passed=2, failed=0)
    monkeypatch.setattr("jobcopilot.cli.run_offline_evaluations", lambda *args: {})
    monkeypatch.setattr(
        "jobcopilot.evaluation.apply.run_apply_evaluation",
        lambda *args, **kwargs: application_report,
    )
    result = CliRunner().invoke(app, ["eval", "--application-browser"])
    assert result.exit_code == 1, result.output
    handoff["fields"].update(passed=9, failed=0, pass_rate=1.0)
    handoff["complete_forms"].update(passed=1, failed=0, pass_rate=1.0)
    row = next(
        row
        for row in summarize_reports({"apply-contracts-browser-v2.json": application_report})
        if row.evaluation == "saved-form CAPTCHA handoff"
    )
    assert row.result == "9/9 fields; 1/1 complete forms; 0/1 visible Assisted runs"


def test_explicit_browser_cli_fails_when_browser_cases_were_not_run(
    application_report, monkeypatch
):
    monkeypatch.setattr("jobcopilot.cli.run_offline_evaluations", lambda *args: {})
    monkeypatch.setattr(
        "jobcopilot.evaluation.apply.run_apply_evaluation",
        lambda *args, **kwargs: application_report,
    )
    result = CliRunner().invoke(app, ["eval", "--application-browser"])
    assert result.exit_code == 1, result.output
