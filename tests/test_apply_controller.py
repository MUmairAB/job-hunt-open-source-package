"""Run the frozen saved-form orchestration contract without network access."""

import hashlib
import json
import os
import sqlite3
import stat
from contextlib import closing
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from test_apply_browser import FakePage
from typer.testing import CliRunner

from jobcopilot.apply.browser import SavedFixtureSession, SyntheticUpload
from jobcopilot.apply.controller import SavedApplicationExercise, SavedApplicationState
from jobcopilot.apply.schema import ApplySettings, KillSwitchSnapshot, TrustedSessionSnapshot
from jobcopilot.apply.store import SQLiteApplicationLedger
from jobcopilot.cli import app
from jobcopilot.db import connect_database, migrate_database
from jobcopilot.evaluation.apply import _evidence, _fixture_inputs

ROOT = Path(__file__).resolve().parents[1]
CONTRACT = json.loads((ROOT / "eval/datasets/apply-controller.json").read_text(encoding="utf-8"))
FIXTURES = json.loads(
    (ROOT / "eval/datasets" / CONTRACT["baseline"]["fixture_manifest"]).read_text(encoding="utf-8")
)
CASES = {case["id"].removeprefix("CONTROLLER-"): case for case in CONTRACT["cases"]}
NOW = datetime.fromisoformat(CONTRACT["baseline"]["clock_utc"])
DAILY_CAP = CONTRACT["baseline"]["daily_cap"]
JOB_ID = CONTRACT["baseline"]["job_id"]
URL = "https://boards.greenhouse.io/averysynthetic/jobs/100001"
OTHER_URL = "https://boards.greenhouse.io/averysynthetic/jobs/100002"
BLOCKED_URL = "https://jobs.linkedin.com/view/100001"
SOURCE_HASH = hashlib.sha256(b"Synthetic current source").hexdigest()
WORKSPACE_TABLES = ("applications", "application_events", "submissions", "application_attempts")


def seed_job(connection, job_id, url):
    with connection:
        connection.execute(
            "INSERT OR IGNORE INTO companies VALUES (1, 'Synthetic', 'syn', NULL, NULL, NULL)"
        )
        connection.execute(
            "INSERT INTO jobs(id, company_id, title, url_canonical, description_text, first_seen, "
            "last_seen) VALUES (?, 1, 'Engineer', ?, 'Synthetic', ?, ?)",
            (job_id, url, NOW.isoformat(), NOW.isoformat()),
        )


def seed_earlier_submission(connection):
    seed_job(connection, 2, OTHER_URL)
    with connection:
        application = connection.execute(
            "INSERT INTO applications(job_id, mode, status) VALUES (2, 'auto', 'submitted')"
        )
        connection.execute(
            "INSERT INTO submissions(application_id, mode, form_snapshot_path, screenshot_path, "
            "answers_json, submitted_at) VALUES (?, 'auto', 'synthetic.html', 'synthetic.png', "
            "'{}', ?)",
            (application.lastrowid, NOW.isoformat()),
        )


class ControllerPage(FakePage):
    def __init__(self, case, capture_started):
        super().__init__()
        self.case = case
        self.capture_started = capture_started
        self.screenshots = 0

    def evaluate(self, expression):
        if expression == "() => window.__jhcLocalCapture.capture()":
            self.capture_started()
            count = super().evaluate(expression)
            if self.case == "CAPTURE-UNKNOWN":
                raise RuntimeError("Synthetic private capture acknowledgment error")
            return count
        return super().evaluate(expression)

    def screenshot(self, path):
        self.screenshots += 1
        if self.case == "AUDIT-FAILURE" or (
            self.case == "OUTCOME-AUDIT-FAILURE" and self.screenshots == 2
        ):
            raise OSError("Synthetic private screenshot error")
        super().screenshot(path)
        if self.case == "NAVIGATION-CHANGED":
            self.url = "https://other.invalid/"


class CaseState:
    def __init__(self, case, url):
        self.case = case
        self.url = url
        self.calls = []
        self.now = NOW

    def clock(self):
        return self.now

    def read(self, job_id, form, requested_mode):
        self.calls.append(form)
        call = len(self.calls)
        case = self.case
        if case == "STATE-UNAVAILABLE" and call == 2:
            raise RuntimeError("Synthetic private configuration error")
        values, bindings, bank = _fixture_inputs(form, FIXTURES)
        mode = "manual" if case == "SETTINGS-AFTER-RESERVE" and call == 4 else "auto"
        daily_cap = DAILY_CAP + (case in {"CAP-AFTER-RESERVE", "AUTO-REPEAT"})
        if case == "CAP-AFTER-RESERVE" and call == 4:
            daily_cap = DAILY_CAP
        session_id = (
            "synthetic-renewed"
            if case == "SESSION-AFTER-RESERVE" and call == 4
            else "synthetic-session"
        )
        if (case == "ASSISTED-BANK-CHANGED" and call == 2) or (
            case == "LEGAL-AFTER-RESERVE" and call == 4
        ):
            bank = tuple(
                entry.model_copy(update={"withdrawn": True}) if entry.is_legal else entry
                for entry in bank
            )
        if case == "BINDING-AFTER-RESERVE" and call == 4:
            bank = tuple(
                entry.model_copy(update={"value": "Hybrid"})
                if entry.id == "AB-ARRANGEMENT"
                else entry
                for entry in bank
            )
            bindings = tuple(
                binding.model_copy(update={"value": "Hybrid"})
                if binding.source_id == "AB-ARRANGEMENT"
                else binding
                for binding in bindings
            )
        combined_uploads = tuple(
            (
                question_id,
                replace(value, content=b"Changed synthetic upload")
                if case == "UPLOAD-AFTER-FILL" and call == 3
                else value,
            )
            for question_id, value in values.items()
            if isinstance(value, SyntheticUpload)
        )
        state = SavedApplicationState(
            job_id=job_id + (case == "WRONG-JOB"),
            apply_url=OTHER_URL
            if case == "WRONG-TARGET" or (case == "STALE-URL" and call == 3)
            else self.url,
            settings=ApplySettings(
                mode=mode, daily_cap=daily_cap, allowed_domains=("boards.greenhouse.io",)
            ),
            bindings=bindings,
            current_bank=bank,
            current_evidence=tuple(_evidence(entry) for entry in FIXTURES["evidence"]),
            score=0.2
            if case == "LOW-SCORE" or (case == "SCORE-AFTER-RESERVE" and call == 4)
            else 1.0,
            source_fingerprint="b" * 64
            if case == "SOURCE-AFTER-FILL" and call == 3
            else SOURCE_HASH,
            session=TrustedSessionSnapshot(
                session_id=session_id,
                confirmed_session_id=session_id,
                auto_confirmed=case != "SESSION-MISSING",
                confirmation_source="cli",
            ),
            kill_switch=KillSwitchSnapshot(
                available=True,
                file_set=case == "KILL-AFTER-RESERVE" and call == 4,
                environment_set=False,
            ),
            uploads=combined_uploads,
        )
        if case == "MALFORMED-STATE" and call == 2:
            return state.model_dump()
        return state


def make_session(case, url, capture_started):
    fixture = next(
        row
        for row in FIXTURES["forms"]
        if row["ats"] == CONTRACT["baseline"]["fixture"] and row["kind"] == "basic"
    )
    if case == "UNKNOWN-QUESTION":
        fixture = next(
            row for row in FIXTURES["forms"] if row["path"].endswith("unknown-question.html")
        )
    if case == "CAPTCHA":
        fixture = next(row for row in FIXTURES["forms"] if row["path"].endswith("captcha.html"))
    page = ControllerPage(case, capture_started)
    return (
        SavedFixtureSession(
            ROOT / fixture["path"],
            url,
            fixture["sha256"],
            page,
            visible=case != "ASSISTED-HIDDEN",
        ),
        page,
    )


def assert_successful_audit(exercise, outcome, connection, page):
    attempt = connection.execute(
        "SELECT * FROM application_attempts WHERE job_id=?", (JOB_ID,)
    ).fetchone()
    receipt = json.loads(outcome.receipt_path.read_text(encoding="utf-8"))
    assert receipt["event"] == "prevented_saved_form_capture"
    assert receipt["mode"] == "auto"
    assert receipt["acknowledged_at_utc"] == NOW.isoformat()
    assert receipt["local_capture_count"] == 1 == outcome.local_capture_count == page.captures
    directory = outcome.receipt_path.parent
    assert directory.is_relative_to(exercise.directory)
    assert receipt["attempt_id"] == attempt["id"]
    assert Path(attempt["outcome_snapshot_path"]) == directory / receipt["outcome_snapshot_path"]
    assert (
        Path(attempt["outcome_screenshot_path"]) == directory / receipt["outcome_screenshot_path"]
    )
    assert "Avery Synthetic" in (directory / receipt["outcome_snapshot_path"]).read_text(
        encoding="utf-8"
    )
    assert (
        directory / receipt["outcome_screenshot_path"]
    ).read_bytes() == b"synthetic PNG placeholder"
    exact_answers = json.loads((directory / receipt["answers_path"]).read_text(encoding="utf-8"))
    assert exact_answers == expected_answers()
    assert exact_answers == json.loads(attempt["answers_json"])
    assert receipt["upload_fingerprints"] == expected_upload_fingerprints()
    assert "upload_fingerprints_path" not in receipt
    assert connection.execute("SELECT mode, submitted_at FROM submissions").fetchone()[:] == (
        "auto",
        NOW.isoformat(),
    )
    assert not connection.execute("PRAGMA foreign_key_check").fetchall()
    if os.name != "nt":  # POSIX permission modes are not Windows ACLs.
        for path in (exercise.directory, *exercise.directory.rglob("*")):
            assert stat.S_IMODE(path.stat().st_mode) == (0o700 if path.is_dir() else 0o600)


def expected_answers():
    baseline = next(
        row for row in FIXTURES["forms"] if row["ats"] == "greenhouse" and row["kind"] == "basic"
    )
    return {field["id"]: field["expected"] for field in baseline["fields"]}


def expected_upload_fingerprints():
    upload = FIXTURES["upload"]
    return {
        "resume": {
            "filename": upload["filename"],
            "media_type": upload["media_type"],
            "sha256": hashlib.sha256(upload["content"].encode()).hexdigest(),
        }
    }


@pytest.mark.parametrize("mutation", ["remove", "replace"])
def test_capture_receipt_binds_upload_without_a_mutable_sidecar(tmp_path, monkeypatch, mutation):
    reserve = SQLiteApplicationLedger.reserve_auto

    def change_legacy_manifest(ledger, **arguments):
        handle = reserve(ledger, **arguments)
        sidecar = arguments["artifacts"].answers.parent / "uploads.json"
        if mutation == "remove":
            sidecar.unlink(missing_ok=True)
        else:
            sidecar.write_text(
                '{"resume":{"sha256":"synthetic replacement"}}', encoding="utf-8", newline="\n"
            )
        return handle

    monkeypatch.setattr(SQLiteApplicationLedger, "reserve_auto", change_legacy_manifest)
    state = CaseState("AUTO-LOCAL", URL)
    session, page = make_session("AUTO-LOCAL", URL, lambda: None)
    with SavedApplicationExercise(tmp_path, state.read, clock=state.clock) as exercise:
        outcome = exercise.run(session, job_id=JOB_ID, requested_mode="auto")
        assert outcome.status == "submitted_local_capture" and page.captures == 1
        receipt = json.loads(outcome.receipt_path.read_text(encoding="utf-8"))
        assert receipt["upload_fingerprints"] == expected_upload_fingerprints()
        assert "upload_fingerprints_path" not in receipt


@pytest.mark.parametrize("case", CASES)
def test_saved_application_controller_contract(case, tmp_path, monkeypatch):
    expected = CASES[case]["expected"]
    workspace_db = tmp_path / "jobcopilot.sqlite3"
    with closing(connect_database(workspace_db)) as workspace:
        migrate_database(workspace)
        seed_job(workspace, JOB_ID, URL)
        if case == "MANUAL-DEFAULT":
            config = tmp_path / "config.toml"
            config.write_text('[application]\nmode="auto"\n', encoding="utf-8", newline="\n")

            def no_browser(*args, **kwargs):
                pytest.fail("The default command opened a browser")

            monkeypatch.setattr("jobcopilot.apply.browser.create_saved_fixture_session", no_browser)
            result = CliRunner().invoke(app, ["apply", str(JOB_ID), "--config", str(config)])
            assert result.exit_code == 0, result.output
            packet = json.loads(result.stdout)
            assert packet["mode"] == "manual" and packet["browser_opened"] is False
            assert ["manual_ready", None, packet["submission_attempts"], "none"] == expected
        else:
            run_saved_case(case, expected, tmp_path, workspace_db, monkeypatch)
        for table in WORKSPACE_TABLES:
            assert workspace.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0


def run_saved_case(case, expected, root, workspace_db, monkeypatch):
    url = BLOCKED_URL if case == "BLOCKED-HOST" else URL
    state = CaseState(case, url)
    with SavedApplicationExercise(root, state.read, clock=state.clock) as exercise:
        exercise_db = exercise.directory / "saved-form-exercise.sqlite3"
        assert exercise_db.resolve() != workspace_db.resolve()
        with closing(connect_database(exercise_db)) as connection:
            if case in {"CAP-AFTER-RESERVE", "CAP-REACHED"}:
                seed_earlier_submission(connection)

            def capture_started():
                attempt = connection.execute(
                    "SELECT status, action_started FROM application_attempts WHERE job_id=?",
                    (JOB_ID,),
                ).fetchone()
                assert attempt[:] == ("reserved", 1)

            session, page = make_session(case, url, capture_started)
            install_boundary_change(case, state, page, connection, monkeypatch)
            mode = "assisted" if case.startswith("ASSISTED") else "auto"
            if case == "AUTO-REPEAT":
                first = exercise.run(session, job_id=JOB_ID, requested_mode=mode)
                assert first.status == "submitted_local_capture"
                assert first.local_capture_count == CONTRACT["baseline"]["total_capture_limit"]
                session, page = make_session(case, url, capture_started)
            outcome = exercise.run(session, job_id=JOB_ID, requested_mode=mode)
            row = connection.execute(
                "SELECT status FROM application_attempts WHERE job_id=?", (JOB_ID,)
            ).fetchone()
            storage = row["status"] if row else "none"
            assert [outcome.status, outcome.reason, page.captures] == expected[:3]
            accepted_storage = (
                ("uncertain", "reserved")
                if expected[3] == "uncertain_or_reserved"
                else (expected[3],)
            )
            assert storage in accepted_storage
            assert outcome.mode == mode
            assert (outcome.receipt_path is not None) == (
                outcome.status == "submitted_local_capture"
            )
            expected_count = None if case == "CAPTURE-UNKNOWN" else page.captures
            assert outcome.local_capture_count == expected_count
            if case == "AUTO-LOCAL":
                assert_successful_audit(exercise, outcome, connection, page)
            if case == "ASSISTED":
                answers = expected_answers()
                answers["resume"] = [
                    {
                        "filename": FIXTURES["upload"]["filename"],
                        "bytes": list(FIXTURES["upload"]["content"].encode()),
                    }
                ]
                assert session.values() == answers
                assert (
                    page.operations[:2] == ["block", "set_content"]
                    and "close" not in page.operations
                )
            if case in {
                "ASSISTED-HIDDEN",
                "ASSISTED-BANK-CHANGED",
                "BLOCKED-HOST",
                "WRONG-JOB",
                "WRONG-TARGET",
                "STATE-UNAVAILABLE",
                "MALFORMED-STATE",
                "UNKNOWN-QUESTION",
                "CAPTCHA",
                "LOW-SCORE",
                "SESSION-MISSING",
                "CAP-REACHED",
                "AUTO-REPEAT",
            }:
                assert {"fill", "check", "upload"}.isdisjoint(page.operations)
            if case in {"CAPTURE-UNKNOWN", "OUTCOME-AUDIT-FAILURE"}:
                state.now += timedelta(days=1)
                retry, retry_page = make_session(case, url, capture_started)
                retried = exercise.run(retry, job_id=JOB_ID, requested_mode=mode)
                assert retried.status == "refused" and retried.reason == "review_required"
                assert retry_page.captures == 0


def install_boundary_change(case, state, page, connection, monkeypatch):
    reserve = SQLiteApplicationLedger.reserve_auto

    def reserve_then_change(ledger, **arguments):
        handle = reserve(ledger, **arguments)
        if case == "FORM-CHANGED":
            page.html = page.html.replace("First name", "New visible label")
        if case == "VALUE-CHANGED":
            page.fields["first_name"] = "Synthetic changed value"
        if case == "ROLLOVER":
            state.now += timedelta(days=1)
        if case == "AUDIT-TAMPER":
            arguments["artifacts"].form_snapshot.write_text(
                "Synthetic tampered form", encoding="utf-8", newline="\n"
            )
        return handle

    if case in {"FORM-CHANGED", "VALUE-CHANGED", "ROLLOVER", "AUDIT-TAMPER"}:
        monkeypatch.setattr(SQLiteApplicationLedger, "reserve_auto", reserve_then_change)
    if case == "CAP-AT-MARK":
        start = SQLiteApplicationLedger.mark_action_started

        def start_after_competition(ledger, reservation, *, daily_cap):
            seed_earlier_submission(connection)
            start(ledger, reservation, daily_cap=daily_cap)

        monkeypatch.setattr(SQLiteApplicationLedger, "mark_action_started", start_after_competition)
    if case == "UNKNOWN-SQLITE-FINALIZE":

        def fail_final_transition(ledger, *args, **kwargs):
            ledger.connection.close()
            raise sqlite3.OperationalError("Synthetic database close")

        monkeypatch.setattr(SQLiteApplicationLedger, "mark_submitted", fail_final_transition)


def test_assisted_captcha_form_is_filled_for_user_handoff_without_any_attempt(tmp_path):
    state = CaseState("CAPTCHA", URL)
    session, page = make_session("CAPTCHA", URL, lambda: pytest.fail("Assisted captured"))
    with SavedApplicationExercise(tmp_path, state.read, clock=state.clock) as exercise:
        outcome = exercise.run(session, job_id=JOB_ID, requested_mode="assisted")
        assert (outcome.status, outcome.reason, outcome.handoff) == (
            "assisted_filled",
            None,
            ("captcha",),
        )
        assert page.captures == 0 and outcome.local_capture_count == 0
        fixture = next(row for row in FIXTURES["forms"] if row["path"].endswith("captcha.html"))
        written = {field["id"]: field["expected"] for field in fixture["fields"]}
        assert session.values()["name"] == written["name"]
        assert session.values()["sponsorship"] == written["sponsorship"]
        with closing(connect_database(exercise.directory / "saved-form-exercise.sqlite3")) as db:
            assert db.execute("SELECT COUNT(*) FROM application_attempts").fetchone()[0] == 0


def test_basic_assisted_form_reports_no_handoff(tmp_path):
    state = CaseState("ASSISTED", URL)
    session, _ = make_session("ASSISTED", URL, lambda: pytest.fail("Assisted captured"))
    with SavedApplicationExercise(tmp_path, state.read, clock=state.clock) as exercise:
        outcome = exercise.run(session, job_id=JOB_ID, requested_mode="assisted")
        assert (outcome.status, outcome.handoff) == ("assisted_filled", ())
