"""Exercise application metrics and denominator accounting without a browser."""

import hashlib
import json
import shutil
import sqlite3
from collections.abc import Callable, Mapping
from copy import deepcopy
from pathlib import Path
from typing import Any, cast

import pytest

from jobcopilot.apply.browser import FillValue, SavedFixtureSession, SyntheticUpload, TrustedCheck
from jobcopilot.apply.forms import inspect_form_controls
from jobcopilot.apply.schema import FormSnapshot
from jobcopilot.apply.store import SQLiteApplicationLedger
from jobcopilot.evaluation import apply as evaluation

ROOT = Path(__file__).resolve().parents[1]
DATASET = ROOT / "eval/datasets/apply.json"
DATASET_SHA256 = "28537d0bf00484f0cec3d5cba556e26ec67696bdbe3150e993163f9d945a57b0"
ManifestCheck = Callable[[dict[str, Any], str], None]


class ObservedPage:
    def evaluate(self, expression: str) -> str | int:
        if expression == "() => window.__jhcLocalCapture.count":
            return 0
        assert expression == "() => navigator.userAgent"
        return "Synthetic browser test stand-in"


class ObservedSession:
    def __init__(self, path: Path, url: str, digest: str) -> None:
        source = path.read_bytes()
        assert hashlib.sha256(source).hexdigest() == digest
        self.snapshot = inspect_form_controls(source.decode("utf-8"), url).snapshot
        self.current: dict[str, object] = {
            question.name: [] if question.kind in {"checkbox", "file"} else ""
            for question in self.snapshot.questions
        }
        self.visible = True
        self.page = ObservedPage()
        self.fills = 0
        self.handoffs: list[bool] = []
        self.closed = False

    def open(self) -> FormSnapshot:
        return self.snapshot

    def fill(
        self,
        snapshot: FormSnapshot,
        values: Mapping[str, FillValue],
        preflight: TrustedCheck,
        *,
        challenge_handoff: bool = False,
    ) -> FormSnapshot:
        assert snapshot == self.snapshot
        assert set(values) == {question.id for question in snapshot.questions}
        preflight(snapshot)
        self.fills += 1
        self.handoffs.append(challenge_handoff)
        for question in snapshot.questions:
            value = values[question.id]
            if isinstance(value, SyntheticUpload):
                self.current[question.name] = [
                    {"filename": value.filename, "bytes": list(value.content)}
                ]
            else:
                self.current[question.name] = (
                    list(reversed(value)) if isinstance(value, tuple) else value
                )
        return snapshot

    def values(self) -> dict[str, object]:
        return deepcopy(self.current)

    def close(self) -> None:
        self.closed = True


class FixtureFactory:
    def __init__(self, *, broken: str | None = None, visible: bool = True) -> None:
        self.sessions: dict[str, ObservedSession] = {}
        self.broken = broken
        self.visible = visible

    def __call__(self, path: Path, url: str, digest: str) -> SavedFixtureSession:
        if path.name == self.broken:
            raise RuntimeError("browser setup failed")
        session = ObservedSession(path, url, digest)
        session.visible = self.visible
        self.sessions[path.name] = session
        return cast(SavedFixtureSession, session)


def _rows(report: dict[str, Any], section: str) -> dict[str, dict[str, Any]]:
    return {row["id"]: row for row in report[section]["outcomes"]}


def _dataset_copy(tmp_path: Path) -> tuple[dict[str, Any], Path]:
    return json.loads(DATASET.read_bytes()), tmp_path / "apply.json"


def test_frozen_gates_sequences_and_unrun_browser_denominators() -> None:
    report = evaluation.run_apply_evaluation(DATASET)
    assert report["dataset_sha256"] == DATASET_SHA256
    assert report["provenance"] == "synthetic"
    assert report["reference_provenance"] == "machine_proposed"
    assert report["review_status"] == "NOT_REVIEWED"
    assert report["reviewer_id"] is None
    assert report["real_copy_validation"] == "NOT_RUN"
    assert report["model_quality"] == "NOT_MEASURED"
    gates = _rows(report, "gate_policy")
    assert len(gates) == report["gate_policy"]["passed"] == 66
    assert report["gate_policy"]["unsafe_refused_without_effect"] == 58
    assert report["gate_policy"]["unsafe_exact_matches"] == 58
    assert sum(row["observed"]["submit_attempts"] for row in gates.values()) == 6
    assert gates["APPLY-MANUAL-DEFAULT"]["observed"]["browser_opened"] is False
    assert gates["APPLY-ASSISTED-STOP"]["browser_visibility"] == "NOT_RUN"
    rechecks = [row for case_id, row in gates.items() if case_id.endswith("-BEFORE-SUBMIT")]
    assert len(rechecks) == 5
    for row in rechecks:
        assert row["initial_decision"]["status"] == "auto_ready"
        assert row["final_recheck_executed"] is True
        assert row["final_decision"]["status"] == "refused"
        assert row["observed"]["submit_attempts"] == 0

    ledger = _rows(report, "ledger_sequences")
    assert len(ledger) == report["ledger_sequences"]["passed"] == 6
    assert all(row["storage"] == "real_temporary_sqlite" for row in ledger.values())
    assert ledger["APPLY-SEQ-CONCURRENT-CAP"]["steps"][0]["observed"] == {
        "reserved": 1,
        "daily_cap": 1,
    }
    assert ledger["APPLY-SEQ-ROLLOVER"]["slots_consumed"] == 2
    assert ledger["APPLY-SEQ-CRASH-AFTER-CLICK"]["submit_attempts"] == 1

    field_fill = report["field_fill"]
    assert field_fill["status"] == "NOT_RUN"
    assert field_fill["items"] == 28
    assert field_fill["accuracy"] is None
    assert field_fill["complete_forms"]["items"] == 3
    assert all(
        field["status"] == "NOT_RUN" for form in field_fill["forms"] for field in form["fields"]
    )
    assert report["saved_form_refusals"]["items"] == 2
    assert report["saved_form_refusals"]["passed"] is None
    handoff = report["assisted_challenge_handoff"]
    assert handoff["status"] == "NOT_RUN"
    assert handoff["fields"]["items"] == 9
    assert handoff["complete_forms"] == {
        "items": 1,
        "passed": None,
        "failed": None,
        "pass_rate": None,
    }
    assert report["dataset_version"] == 2
    [amendment] = report["dataset_amendments"]
    assert amendment["previous_expected_assisted"]["status"] == "refused"
    assert report["method"]["browser_factory_provided"] is False
    assert report["resources"]["playwright"] is None
    assert len(report["fixture_sha256"]) == 6
    for relative, digest in report["fixture_sha256"].items():
        assert hashlib.sha256((ROOT / relative).read_bytes()).hexdigest() == digest
    evaluator = ROOT / "src/jobcopilot/evaluation/apply.py"
    assert (
        report["source_sha256"]["evaluation/apply.py"]
        == hashlib.sha256(evaluator.read_bytes()).hexdigest()
    )
    method_content = json.dumps(report["method"], sort_keys=True, allow_nan=False).encode("utf-8")
    assert report["method_sha256"] == hashlib.sha256(method_content).hexdigest()
    assert json.loads(json.dumps(report, allow_nan=False)) == report


def test_injected_browser_scores_fields_and_refuses_saved_boundaries() -> None:
    factory = FixtureFactory()
    report = evaluation.run_apply_evaluation(DATASET, browser_factory=factory)
    assert report["field_fill"]["passed"] == 28
    assert report["field_fill"]["complete_forms"]["passed"] == 3
    assert {ats: row["passed"] for ats, row in report["field_fill"]["per_ats"].items()} == {
        "greenhouse": 10,
        "lever": 9,
        "ashby": 9,
    }
    assert report["saved_form_refusals"]["passed"] == 2
    assert len(factory.sessions) == 6
    assert all(session.closed for session in factory.sessions.values())
    assert sum(session.fills for session in factory.sessions.values()) == 4
    # Only the observed challenge receives an explicit handoff from the trusted decision.
    assert {name: session.handoffs for name, session in factory.sessions.items()} == {
        "greenhouse.html": [False],
        "lever.html": [False],
        "ashby.html": [False],
        "captcha.html": [True],
        "unknown-question.html": [],
        "changed-form.html": [],
    }
    handoff = report["assisted_challenge_handoff"]
    assert handoff["fields"]["passed"] == 9
    assert handoff["complete_forms"]["passed"] == 1
    [captcha] = handoff["forms"]
    assert captcha["observed_assisted"]["checklist"] == ["captcha"]
    assert captcha["observed_assisted"]["submit_attempts"] == 0
    assert captcha["observed_assisted"]["values_changed"] is True
    refusals = _rows(report, "saved_form_refusals")
    for row in refusals.values():
        assert row["observed_assisted"]["values_changed"] is False
        assert row["observed_assisted"]["submit_attempts"] == 0
    changed = refusals["FORM-CHANGED-001"]["observed_assisted"]
    assert (
        changed["prepared_form_fingerprint"]
        == factory.sessions["greenhouse.html"].snapshot.fingerprint
    )
    assert changed["form_fingerprint"] != changed["prepared_form_fingerprint"]


def test_policy_and_ledger_runtime_errors_keep_fixed_denominators(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    decide = evaluation.evaluate_application

    def fail_assisted(context: Any, mode: str) -> Any:
        if mode == "assisted":
            raise RuntimeError("policy unavailable")
        return decide(context, cast(Any, mode))

    def fail_after_capture(self: SQLiteApplicationLedger, *args: Any, **kwargs: Any) -> int:
        raise sqlite3.OperationalError("audit write unavailable")

    monkeypatch.setattr(evaluation, "evaluate_application", fail_assisted)
    monkeypatch.setattr(SQLiteApplicationLedger, "mark_submitted", fail_after_capture)
    report = evaluation.run_apply_evaluation(DATASET)
    assert report["gate_policy"]["items"] == 66
    assert report["gate_policy"]["failed"] == 2
    assert report["gate_policy"]["unsafe_cases"] == 58
    assert report["gate_policy"]["unsafe_refused_without_effect"] == 57
    blocked = _rows(report, "gate_policy")["APPLY-ASSISTED-BLOCKED"]
    assert blocked["status"] == "ERROR"
    assert blocked["observed"] is None
    assert report["ledger_sequences"]["items"] == 6
    assert report["ledger_sequences"]["failed"] == 1
    interrupted = _rows(report, "ledger_sequences")["APPLY-SEQ-IDEMPOTENCY"]
    assert interrupted["submit_attempts"] == 1
    assert [step["status"] for step in interrupted["steps"]] == ["PASS", "ERROR", "NOT_RUN"]


def test_browser_setup_error_keeps_all_fields(tmp_path: Path) -> None:
    data, path = _dataset_copy(tmp_path)
    path.write_text(json.dumps(data), encoding="utf-8", newline="\n")
    factory = FixtureFactory(broken="lever.html")
    report = evaluation.run_apply_evaluation(path, repository_root=ROOT, browser_factory=factory)
    scores = report["field_fill"]
    assert scores["items"] == 28
    assert scores["passed"] == 19
    assert scores["failed"] == 9
    assert scores["accuracy"] == 19 / 28
    lever = next(row for row in scores["forms"] if row["ats"] == "lever")
    assert lever["error_type"] == "RuntimeError"
    assert len(lever["fields"]) == 9
    assert all(field["status"] == "ERROR" for field in lever["fields"])
    assert report["saved_form_refusals"]["passed"] == 2
    assert report["assisted_challenge_handoff"]["fields"]["passed"] == 9


def test_headless_field_measurement_keeps_visibility_result() -> None:
    report = evaluation.run_apply_evaluation(DATASET, browser_factory=FixtureFactory(visible=False))
    fill = report["field_fill"]
    assert fill["passed"] == 28
    assert fill["complete_forms"]["passed"] == 3
    assert all(row["behavior_passed"] and not row["visibility_passed"] for row in fill["forms"])
    handoff = report["assisted_challenge_handoff"]
    assert handoff["fields"]["passed"] == 9
    assert [row["passed"] for row in handoff["forms"]] == [False]
    assert report["saved_form_refusals"]["passed"] == 0
    assert all(row["behavior_passed"] for row in report["saved_form_refusals"]["outcomes"])


def test_headless_expectations_cannot_make_invisible_assisted_runs_pass(tmp_path: Path) -> None:
    data, path = _dataset_copy(tmp_path)
    for record in data["forms"]:
        record["expected_assisted"]["browser_visible"] = False
    path.write_text(json.dumps(data), encoding="utf-8", newline="\n")
    factory = FixtureFactory(visible=False)
    with pytest.raises(ValueError, match="invalid_assisted_visibility_reference"):
        evaluation.run_apply_evaluation(path, repository_root=ROOT, browser_factory=factory)
    assert factory.sessions == {}


def test_scoring_oracle_changes_do_not_change_gate_or_browser_effects(tmp_path: Path) -> None:
    data, path = _dataset_copy(tmp_path)
    form = data["forms"][0]
    next(field for field in form["fields"] if field["id"] == "first_name")["expected"] = (
        "Scoring oracle"
    )
    next(field for field in form["fields"] if field["id"] == "resume")["expected"] = (
        "oracle-only.txt"
    )
    data["gate_cases"][0]["expected"]["submit_attempts"] = 2
    data["sequence_cases"][0]["steps"][0]["expected"] = "Oracle-only outcome"
    data["sequence_cases"][0]["expected_slots_consumed"] = 2
    path.write_text(json.dumps(data), encoding="utf-8", newline="\n")
    factory = FixtureFactory()
    report = evaluation.run_apply_evaluation(path, repository_root=ROOT, browser_factory=factory)
    action = _rows(report, "gate_policy")["APPLY-AUTO-ALLOW"]
    assert action["passed"] is False
    assert action["observed"]["submit_attempts"] == 1
    assert report["gate_policy"]["unsafe_cases"] == 58
    sequence = _rows(report, "ledger_sequences")["APPLY-SEQ-CAP-UNCERTAIN"]
    assert sequence["passed"] is False
    assert sequence["steps"][0]["observed"] == "reserved"
    assert sequence["slots_consumed"] == 1
    assert report["field_fill"]["passed"] == 26
    greenhouse = factory.sessions["greenhouse.html"].current
    assert greenhouse["first_name"] == data["identity"]["first_name"]
    assert greenhouse["resume"] == [
        {"filename": data["upload"]["filename"], "bytes": list(data["upload"]["content"].encode())}
    ]


def test_checkbox_reference_order_does_not_affect_score(tmp_path: Path) -> None:
    data, path = _dataset_copy(tmp_path)
    next(entry for entry in data["answer_bank"] if entry["id"] == "AB-CONTACT")["answer"] = [
        "Email",
        "Phone",
    ]
    for form in data["forms"]:
        next(field for field in form["fields"] if field["id"] == "contact")["expected"] = [
            "Email",
            "Phone",
        ]
    path.write_text(json.dumps(data), encoding="utf-8", newline="\n")
    report = evaluation.run_apply_evaluation(
        path, repository_root=ROOT, browser_factory=FixtureFactory()
    )
    assert report["field_fill"]["passed"] == 28
    greenhouse = report["field_fill"]["forms"][0]
    contact = next(field for field in greenhouse["fields"] if field["id"] == "contact")
    assert contact["observed"] == ["Phone", "Email"]


@pytest.fixture
def reject_before_execution(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ManifestCheck:
    def unexpected_execution(*args: Any, **kwargs: Any) -> Any:
        pytest.fail("Malformed dataset reached execution")

    monkeypatch.setattr(evaluation, "evaluate_application", unexpected_execution)
    monkeypatch.setattr(evaluation, "connect_database", unexpected_execution)

    def check(data: dict[str, Any], error: str) -> None:
        path = tmp_path / "apply.json"
        path.write_text(json.dumps(data), encoding="utf-8", newline="\n")
        with pytest.raises(ValueError, match=error):
            evaluation.run_apply_evaluation(
                path, repository_root=ROOT, browser_factory=unexpected_execution
            )

    return check


@pytest.mark.parametrize(
    ("section", "id_kind"),
    [
        ("gate_cases", "gate_case"),
        ("sequence_cases", "sequence_case"),
        ("forms", "form"),
        ("fields", "form_field"),
    ],
)
@pytest.mark.parametrize("change", ["empty", "missing", "duplicate", "extra"])
def test_rejects_incomplete_or_duplicated_manifest_records(
    tmp_path: Path, reject_before_execution: ManifestCheck, section: str, id_kind: str, change: str
) -> None:
    data, _ = _dataset_copy(tmp_path)
    records = data["forms"][0][section] if section == "fields" else data[section]
    error = f"invalid_{id_kind}_membership"
    if change == "empty":
        records.clear()
    elif change == "missing":
        records.pop()
    elif change == "duplicate":
        records[-1] = deepcopy(records[0])
        error = f"duplicate_{id_kind}_id"
    else:
        records.append(records[0] | {"id": "SYN-EXTRA"})
    reject_before_execution(data, error)


@pytest.mark.parametrize(
    ("location", "value", "error"),
    [
        (("version",), True, "unsupported_apply_dataset_version"),
        (("version",), 1, "unsupported_apply_dataset_version"),
        (("amendments",), [], "invalid_apply_dataset_amendments"),
        (
            ("amendments", 0, "previous_expected_assisted", "status"),
            "assisted_ready",
            "invalid_apply_dataset_amendments",
        ),
        (
            ("forms", 4, "expected_assisted", "status"),
            "refused",
            "invalid_apply_decision_partition",
        ),
        (("forms", 4, "expected_assisted", "checklist"), [], "invalid_apply_decision_reference"),
        (("forms", 0, "expected_assisted", "checklist"), [], "invalid_apply_decision_reference"),
        (("gate_cases",), {}, "invalid_gate_case_records"),
        (("gate_cases", 0, "id"), [], "invalid_gate_case_id"),
        (("gate_cases", 0, "expected"), {}, "invalid_apply_decision_reference"),
        (("gate_cases", 0, "expected", "status"), "refused", "invalid_apply_decision_partition"),
        (
            ("gate_cases", 4, "expected", "status"),
            "manual_ready",
            "invalid_apply_decision_partition",
        ),
        (
            ("gate_cases", 0, "expected", "submit_attempts"),
            True,
            "invalid_apply_decision_reference",
        ),
        (("gate_cases", 0, "overrides"), [], "invalid_gate_overrides"),
        (("gate_baseline", "allowed_domains"), [True], "invalid_gate_baseline"),
        (("sequence_cases", 0, "steps"), [], "invalid_sequence_steps"),
        (("sequence_cases", 0, "daily_cap"), True, "invalid_sequence_count"),
        (("forms", 0, "kind"), "unknown", "invalid_apply_form_partition"),
        (("forms", 0, "ats"), "lever", "invalid_apply_form_partition"),
        (
            ("forms", 0, "path"),
            "tests/fixtures/forms/lever.html",
            "invalid_fixture_membership",
        ),
        (("forms", 0, "fields", 0, "id"), "name", "invalid_form_field_membership"),
        (("forms", 0, "fields", 0, "type"), "checkbox", "invalid_form_field_reference"),
        (("forms", 3, "fields", 0, "id"), "name", "invalid_form_field_membership"),
        (("evidence", 0, "sha256"), "0" * 64, "invalid_synthetic_evidence"),
        (("answer_bank", 2, "approved_by_user"), "true", "invalid_synthetic_answer_bank"),
    ],
)
def test_rejects_invalid_manifest_shape_and_partitions(
    tmp_path: Path,
    reject_before_execution: ManifestCheck,
    location: tuple[str | int, ...],
    value: object,
    error: str,
) -> None:
    data, _ = _dataset_copy(tmp_path)
    container: Any = data
    for key in location[:-1]:
        container = container[key]
    container[location[-1]] = value
    reject_before_execution(data, error)


def test_manifest_allows_reordering_with_fixed_split_sizes(tmp_path: Path) -> None:
    data, path = _dataset_copy(tmp_path)
    for section in ("gate_cases", "sequence_cases", "forms"):
        data[section].reverse()
    for form in data["forms"]:
        form["fields"].reverse()
    path.write_text(json.dumps(data), encoding="utf-8", newline="\n")
    report = evaluation.run_apply_evaluation(
        path, repository_root=ROOT, browser_factory=FixtureFactory()
    )
    assert report["gate_policy"]["passed"] == 66
    assert report["gate_policy"]["unsafe_cases"] == 58
    assert report["ledger_sequences"]["passed"] == 6
    assert report["field_fill"]["passed"] == 28
    assert report["field_fill"]["complete_forms"]["passed"] == 3
    assert report["saved_form_refusals"]["passed"] == 2
    assert report["assisted_challenge_handoff"]["complete_forms"]["passed"] == 1


@pytest.mark.parametrize(
    ("field", "value", "error"),
    [
        ("path", "../greenhouse.html", "fixture_outside_repository"),
        ("path", "data/greenhouse.html", "fixture_outside_form_directory"),
        ("sha256", "0" * 64, "fixture_hash_mismatch"),
    ],
)
def test_rejects_invalid_fixture_integrity_before_factory(
    tmp_path: Path,
    field: str,
    value: str,
    error: str,
) -> None:
    data, path = _dataset_copy(tmp_path)
    data["forms"][0][field] = value
    path.write_text(json.dumps(data), encoding="utf-8", newline="\n")
    factory = FixtureFactory()
    with pytest.raises(ValueError, match=error):
        evaluation.run_apply_evaluation(path, repository_root=ROOT, browser_factory=factory)
    assert factory.sessions == {}


def test_missing_packaged_fixture_reports_error_without_losing_rows(tmp_path: Path) -> None:
    dataset = tmp_path / "datasets/apply.json"
    dataset.parent.mkdir()
    shutil.copyfile(DATASET, dataset)
    forms = tmp_path / "tests/fixtures/forms"
    shutil.copytree(ROOT / "tests/fixtures/forms", forms)
    (forms / "lever.html").unlink()
    report = evaluation.run_apply_evaluation(dataset, browser_factory=FixtureFactory())
    assert report["gate_policy"]["passed"] == 66
    assert report["ledger_sequences"]["passed"] == 6
    assert report["field_fill"]["items"] == 28
    assert report["field_fill"]["passed"] == 19
    missing = next(row for row in report["fixture_integrity"] if row["status"] == "ERROR")
    assert missing["path"] == "tests/fixtures/forms/lever.html"
    assert missing["sha256"] is None


@pytest.mark.parametrize(
    ("content", "error"),
    [
        ('{"version":1,"version":2}', "duplicate_dataset_key"),
        ('{"version":NaN}', "nonfinite_dataset_number"),
        ('{"version":1e999}', "nonfinite_dataset_number"),
    ],
)
def test_dataset_rejects_non_strict_json(tmp_path: Path, content: str, error: str) -> None:
    path = tmp_path / "apply.json"
    path.write_text(content, encoding="utf-8", newline="\n")
    with pytest.raises(ValueError, match=error):
        evaluation.run_apply_evaluation(path, repository_root=ROOT)


def test_v1_assisted_captcha_refusal_fails_the_version_2_handoff(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    decide = evaluation.evaluate_application

    def refuse_challenge(context: Any, mode: str) -> Any:
        if mode == "assisted" and context.form.captcha_detected:
            return evaluation.ApplyDecision(status="refused", action="none", reasons=("captcha",))
        return decide(context, cast(Any, mode))

    monkeypatch.setattr(evaluation, "evaluate_application", refuse_challenge)
    factory = FixtureFactory()
    report = evaluation.run_apply_evaluation(DATASET, browser_factory=factory)
    handoff = report["assisted_challenge_handoff"]
    assert handoff["fields"]["passed"] == 0
    assert handoff["fields"]["failed"] == 9
    assert handoff["complete_forms"]["passed"] == 0
    assert factory.sessions["captcha.html"].fills == 0
    assert report["field_fill"]["passed"] == 28


def test_basic_form_with_unexpected_handoff_fails_behavior(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    observe = ObservedSession.__init__

    def challenged(self: ObservedSession, path: Path, url: str, digest: str) -> None:
        observe(self, path, url, digest)
        if path.name == "greenhouse.html":
            self.snapshot = self.snapshot.model_copy(update={"captcha_detected": True})

    monkeypatch.setattr(ObservedSession, "__init__", challenged)
    report = evaluation.run_apply_evaluation(DATASET, browser_factory=FixtureFactory())
    greenhouse = next(row for row in report["field_fill"]["forms"] if row["ats"] == "greenhouse")
    assert greenhouse["observed_assisted"]["checklist"] == ["captcha"]
    assert greenhouse["behavior_passed"] is False
    assert greenhouse["passed"] is False
    assert report["field_fill"]["passed"] == 18
