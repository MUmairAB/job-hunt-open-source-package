"""Check durable synthetic Auto intent, cap and crash recovery contracts."""

import hashlib
import json
import sqlite3
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from threading import Barrier

import pytest

from jobcopilot.apply.store import (
    AuditArtifacts,
    LedgerRefusal,
    SQLiteApplicationLedger,
    canonical_target_identity,
)
from jobcopilot.db import connect_database, migrate_database
from jobcopilot.db import database as database_module
from jobcopilot.tracker.mbox import MailMessage
from jobcopilot.tracker.store import import_messages

TARGET = "https://boards.greenhouse.io/averysynthetic/jobs/100001"
GREENHOUSE_ALIAS = "https://job-boards.greenhouse.io/averysynthetic/jobs/100001"
SOURCE_HASH = hashlib.sha256(b"Synthetic source").hexdigest()
DATASET = Path(__file__).resolve().parents[1] / "eval/datasets/apply.json"
NOW = datetime(2026, 11, 17, 12, tzinfo=UTC)


class Clock:
    def __init__(self):
        self.now = NOW

    def __call__(self):
        return self.now


def populate(connection):
    connection.execute("INSERT INTO companies(id,name,normalized_name) VALUES(1,'Synthetic','syn')")
    connection.executemany(
        "INSERT INTO jobs(id,company_id,title,url_canonical,description_text,first_seen,last_seen) "
        "VALUES(?,1,'Engineer',?,'Synthetic','2026-01-01','2026-01-01')",
        [(identifier, f"https://example.invalid/{identifier}") for identifier in range(1, 20)],
    )
    connection.commit()


@pytest.fixture
def setup(tmp_path):
    path = tmp_path / "synthetic.sqlite3"
    connection = connect_database(path)
    migrate_database(connection)
    populate(connection)
    clock = Clock()
    ledger = SQLiteApplicationLedger(connection, private_root=tmp_path, clock=clock)
    form = tmp_path / "form.html"
    screenshot = tmp_path / "screenshot.png"
    answers = tmp_path / "answers.json"
    form.write_text("<form>Synthetic</form>", encoding="utf-8", newline="\n")
    screenshot.write_bytes(b"Synthetic screenshot")
    answers.write_text(
        json.dumps({"name": "Avery Synthetic", "contact": ["Email"]}),
        encoding="utf-8",
        newline="\n",
    )
    artifacts = AuditArtifacts(form, screenshot, answers)
    yield path, connection, clock, ledger, artifacts
    connection.close()


def reserve(ledger, artifacts, job_id=1, **kwargs):
    arguments = dict(
        job_id=job_id,
        target_url=TARGET if job_id == 1 else TARGET + f"/{job_id}",
        answers={"name": "Avery Synthetic", "contact": ["Email"]},
        source_hash=SOURCE_HASH,
        session_id="synthetic-session",
        artifacts=artifacts,
        daily_cap=5,
    )
    arguments.update(kwargs)
    return ledger.reserve_auto(**arguments)


def seed_legacy(connection, amount, now=NOW):
    for index in range(amount):
        cursor = connection.execute(
            "INSERT INTO applications(job_id,mode,status) VALUES(?, 'auto', 'submitted')",
            (10 + index,),
        )
        connection.execute(
            "INSERT INTO submissions(application_id,mode,form_snapshot_path,screenshot_path,"
            "answers_json,submitted_at) VALUES(?,'auto','synthetic.html','synthetic.png','{}',?)",
            (cursor.lastrowid, now.isoformat()),
        )
    connection.commit()


def import_receipt(connection, *, advance_status=False):
    connection.execute("UPDATE jobs SET title='Platform Engineer' WHERE id=1")
    connection.commit()
    receipt = MailMessage(
        message_id="synthetic-ack",
        thread_key="synthetic-application-mail",
        sender_name="Synthetic Recruiting",
        sender_address="recruiting@synthetic.example",
        subject="Application received: Platform Engineer",
        date=(NOW - timedelta(days=1)).isoformat(),
        body_text="Thanks for applying for the Platform Engineer role.",
    )
    assert import_messages(connection, [receipt], NOW.isoformat()).linked_to_jobs == 1
    if advance_status:
        interview = replace(
            receipt,
            message_id="synthetic-interview",
            subject="Platform Engineer interview",
            date=NOW.isoformat(),
            body_text="We would like to schedule an interview.",
        )
        assert import_messages(connection, [interview], NOW.isoformat()).labels == {"interview": 1}


@pytest.mark.parametrize(
    "case", json.loads(DATASET.read_text(encoding="utf-8"))["sequence_cases"], ids=lambda c: c["id"]
)
def test_frozen_operation_sequences(setup, case):
    """Execute every frozen sequence against real temporary SQLite connections."""
    path, connection, clock, ledger, artifacts = setup
    seed_legacy(connection, case["initial_attempts_today"])
    reservations = {}
    total_actions = 0
    for step in case["steps"]:
        operation = step["operation"]
        if operation == "concurrent_reserve":
            barrier = Barrier(2)

            def compete(job_id, barrier=barrier):
                other = connect_database(path)
                try:
                    other_ledger = SQLiteApplicationLedger(
                        other, private_root=path.parent, clock=clock
                    )
                    barrier.wait(timeout=5)
                    try:
                        reserve(other_ledger, artifacts, job_id)
                        return "reserved"
                    except LedgerRefusal as error:
                        return error.reason
                finally:
                    other.close()

            with ThreadPoolExecutor(max_workers=2) as executor:
                assert Counter(executor.map(compete, (1, 2))) == step["expected_counts"]
            continue
        key = step.get("key")
        job_id = 2 if key == "SYN-APP-002" else 1
        if operation in ("reserve", "retry"):
            try:
                reservations[key] = reserve(ledger, artifacts, job_id)
                outcome = "reserved"
            except LedgerRefusal as error:
                outcome = error.reason
        elif operation in ("crash_after_intent", "restart_store"):
            ledger = SQLiteApplicationLedger(connection, private_root=path.parent, clock=clock)
            ledger.recover_stale_reservations(before=clock.now)
            outcome = "uncertain"
        elif operation in ("local_capture", "local_capture_then_crash"):
            handle = reservations[key]
            ledger.mark_action_started(handle, daily_cap=5)
            total_actions += 1
            if operation == "local_capture_then_crash":
                ledger = SQLiteApplicationLedger(connection, private_root=path.parent, clock=clock)
                ledger.recover_stale_reservations(before=clock.now)
                outcome = "uncertain"
            else:
                ledger.mark_submitted(
                    handle,
                    outcome_snapshot=artifacts.form_snapshot,
                    outcome_screenshot=artifacts.screenshot,
                )
                outcome = "submitted_local_capture"
        elif operation == "advance_day":
            clock.now += timedelta(days=1)
            outcome = "new_budget_day"
        else:
            pytest.fail(f"Unhandled frozen operation {operation}")
        assert outcome == step["expected"]
    assert total_actions == case["expected_total_submit_attempts"]
    assert (
        connection.execute("SELECT COUNT(*) FROM application_attempts").fetchone()[0]
        == case["expected_slots_consumed"]
    )
    assert connection.execute("PRAGMA foreign_key_check").fetchall() == []


def test_positive_outcome_preserves_exact_audits_and_counts_once(setup):
    _, connection, _, ledger, artifacts = setup
    handle = reserve(ledger, artifacts)
    assert connection.execute("SELECT COUNT(*) FROM submissions").fetchone()[0] == 0
    assert connection.execute("SELECT applied_at FROM applications").fetchone()[0] is None
    ledger.mark_action_started(handle, daily_cap=5)
    submission_id = ledger.mark_submitted(
        handle, outcome_snapshot=artifacts.form_snapshot, outcome_screenshot=artifacts.screenshot
    )
    row = connection.execute("SELECT * FROM application_attempts").fetchone()
    assert row["submission_id"] == submission_id
    assert row["form_hash"] == hashlib.sha256(artifacts.form_snapshot.read_bytes()).hexdigest()
    assert row["answers_hash"] == hashlib.sha256(artifacts.answers.read_bytes()).hexdigest()
    assert json.loads(row["answers_json"]) == {"name": "Avery Synthetic", "contact": ["Email"]}
    assert row["outcome_snapshot_path"] == str(artifacts.form_snapshot.resolve())
    assert ledger.read_snapshot(2, TARGET).attempts_today == 1
    assert ledger.read_snapshot(1, TARGET).existing_status == "submitted"
    assert connection.execute("SELECT type FROM application_events").fetchone()[0] == "submitted"
    with pytest.raises(LedgerRefusal, match="review_required"):
        ledger.mark_submitted(
            handle,
            outcome_snapshot=artifacts.form_snapshot,
            outcome_screenshot=artifacts.screenshot,
        )


def test_abort_only_before_action_and_handles_cannot_be_reconstructed(setup):
    path, connection, _, ledger, artifacts = setup
    handle = reserve(ledger, artifacts)
    with pytest.raises(LedgerRefusal, match="invalid_reservation"):
        ledger.abort_before_action(replace(handle))
    other = SQLiteApplicationLedger(connection, private_root=path.parent)
    with pytest.raises(LedgerRefusal, match="invalid_reservation"):
        other.abort_before_action(handle)
    ledger.abort_before_action(handle)
    assert ledger.read_snapshot(1, TARGET).attempts_today == 0
    second = reserve(ledger, artifacts)
    assert second.idempotency_key == handle.idempotency_key
    ledger.mark_action_started(second, daily_cap=5)
    with pytest.raises(LedgerRefusal, match="review_required"):
        ledger.abort_before_action(second)
    ledger.mark_uncertain(second)
    assert ledger.read_snapshot(1, TARGET).retry_blocked


def test_query_form_answer_session_and_host_changes_cannot_bypass_uncertainty(setup):
    _, _, clock, ledger, artifacts = setup
    original = reserve(ledger, artifacts)
    ledger.mark_uncertain(original)
    clock.now += timedelta(days=1)
    artifacts.form_snapshot.write_text(
        "<form>Changed cosmetic fields</form>", encoding="utf-8", newline="\n"
    )
    with pytest.raises(LedgerRefusal, match="review_required"):
        reserve(ledger, artifacts, target_url=TARGET + "?tracking=new#fragment", session_id="other")
    with pytest.raises(LedgerRefusal, match="review_required"):
        reserve(ledger, artifacts, target_url=TARGET.replace("boards.", "job-boards."))
    assert ledger.read_snapshot(1, TARGET).attempts_today == 0


@pytest.mark.parametrize("cap", [True, 0, -1, 5.0, "5", None])
def test_cap_type_is_strict(setup, cap):
    _, connection, _, ledger, artifacts = setup
    with pytest.raises(LedgerRefusal, match="invalid_daily_cap"):
        reserve(ledger, artifacts, daily_cap=cap)
    assert connection.execute("SELECT COUNT(*) FROM application_attempts").fetchone()[0] == 0


@pytest.mark.parametrize("timestamp", ["bad", "2026-11-17T12:00:00", "2027-01-01T00:00:00+00:00"])
def test_invalid_legacy_dates_fail_closed(setup, timestamp):
    _, connection, _, ledger, artifacts = setup
    seed_legacy(connection, 1)
    connection.execute("UPDATE submissions SET submitted_at=?", (timestamp,))
    connection.commit()
    assert not ledger.read_snapshot(1, TARGET).available
    with pytest.raises(LedgerRefusal, match="ledger_unavailable"):
        reserve(ledger, artifacts)


def test_daily_budget_normalizes_aware_time_to_utc(setup):
    _, connection, clock, ledger, _ = setup
    seed_legacy(connection, 1, datetime(2026, 11, 16, 23, 30, tzinfo=timezone(timedelta(hours=-4))))
    assert ledger.read_snapshot(1, TARGET).attempts_today == 1
    clock.now = datetime(2026, 11, 18, 1, tzinfo=timezone(timedelta(hours=4)))
    assert ledger.read_snapshot(1, TARGET).attempts_today == 1
    clock.now = datetime(2026, 11, 17, 12)
    with pytest.raises(LedgerRefusal, match="invalid_clock"):
        ledger.read_snapshot(1, TARGET)


def test_missing_external_or_mismatched_audit_files_refuse(setup, tmp_path):
    _, connection, _, ledger, artifacts = setup
    artifacts.answers.write_text('{"name":"Different answer"}', encoding="utf-8", newline="\n")
    with pytest.raises(LedgerRefusal, match="invalid_answers_artifact"):
        reserve(ledger, artifacts)
    missing = replace(artifacts, form_snapshot=tmp_path / "missing")
    with pytest.raises(LedgerRefusal, match="invalid_audit_artifact"):
        reserve(ledger, missing)
    outside_ledger = SQLiteApplicationLedger(connection, private_root=tmp_path / "separate")
    with pytest.raises(LedgerRefusal, match="invalid_audit_artifact"):
        reserve(outside_ledger, artifacts)
    assert connection.execute("SELECT COUNT(*) FROM applications").fetchone()[0] == 0


def test_legacy_same_job_submitted_blocks_new_attempt(setup):
    _, connection, _, ledger, artifacts = setup
    seed_legacy(connection, 1)
    connection.execute("UPDATE applications SET job_id=1")
    connection.commit()
    with pytest.raises(LedgerRefusal, match="already_submitted"):
        reserve(ledger, artifacts)


def test_explicit_application_id_preserves_other_tracked_applications(setup):
    _, connection, _, ledger, artifacts = setup
    connection.executemany(
        "INSERT INTO applications(id,job_id,mode,status) VALUES(?,?,'manual','received')",
        [(21, 1), (22, 1), (23, 2)],
    )
    connection.commit()
    with pytest.raises(LedgerRefusal, match="invalid_application"):
        reserve(ledger, artifacts, application_id=23)
    handle = reserve(ledger, artifacts, application_id=22)
    assert handle.application_id == 22
    assert (
        connection.execute("SELECT status FROM applications WHERE id=21").fetchone()[0]
        == "received"
    )


def test_upgrade_populated_version_ten_preserves_all_references(tmp_path, monkeypatch):
    migration_root = tmp_path / "migrations"
    migration_root.mkdir()
    packaged = database_module.MIGRATIONS_DIRECTORY
    for source in sorted(packaged.glob("*.sql"))[:10]:
        (migration_root / source.name).write_text(
            source.read_text(encoding="utf-8"), encoding="utf-8", newline="\n"
        )
    monkeypatch.setattr(database_module, "MIGRATIONS_DIRECTORY", migration_root)
    connection = connect_database(tmp_path / "upgrade.sqlite3")
    try:
        assert migrate_database(connection) == 10
        populate(connection)
        connection.execute(
            "INSERT INTO applications(id,job_id,mode,status) VALUES(21,1,'manual','received')"
        )
        connection.execute(
            "INSERT INTO application_events(id,application_id,type,occurred_at) "
            "VALUES(31,21,'received','2026-11-17T10:00:00+00:00')"
        )
        connection.execute(
            "INSERT INTO submissions(id,application_id,mode,form_snapshot_path,screenshot_path,"
            "answers_json,submitted_at) VALUES(41,21,'manual','form.html','shot.png','{}','now')"
        )
        connection.commit()
        original = {
            table: [tuple(row) for row in connection.execute(f"SELECT * FROM {table}")]
            for table in ("applications", "application_events", "submissions")
        }
        migration = packaged / "011_application_attempts.sql"
        (migration_root / migration.name).write_text(
            migration.read_text(encoding="utf-8"), encoding="utf-8", newline="\n"
        )
        assert migrate_database(connection) == 11
        for table, rows in original.items():
            assert [tuple(row) for row in connection.execute(f"SELECT * FROM {table}")] == rows
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
    finally:
        connection.close()


@pytest.mark.parametrize(
    "url",
    [
        "http://example.invalid/a",
        "https://u:p@example.invalid/a",
        "https://example.invalid:444/a",
        "https://example.invalid/a/%2f/b",
        "https://example.invalid/%2e%2e/a",
        "https://example.invalid/a\\b",
    ],
)
def test_target_identity_rejects_ambiguous_urls(url):
    with pytest.raises(LedgerRefusal, match="invalid_target"):
        canonical_target_identity(url)


def test_target_identity_ignores_cosmetic_query_and_trailing_slash():
    assert canonical_target_identity(TARGET + "/?tracking=a#b") == TARGET


@pytest.mark.parametrize("phase", ["before_action", "after_action"])
def test_artifact_changes_cannot_be_submitted(setup, phase):
    _, connection, _, ledger, artifacts = setup
    handle = reserve(ledger, artifacts)
    if phase == "after_action":
        ledger.mark_action_started(handle, daily_cap=5)
    artifacts.form_snapshot.write_text(
        "<form>Replaced after reservation</form>", encoding="utf-8", newline="\n"
    )
    with pytest.raises(LedgerRefusal, match="audit_artifact_changed"):
        if phase == "before_action":
            ledger.mark_action_started(handle, daily_cap=5)
        else:
            ledger.mark_submitted(
                handle,
                outcome_snapshot=artifacts.form_snapshot,
                outcome_screenshot=artifacts.screenshot,
            )
    assert connection.execute("SELECT COUNT(*) FROM submissions").fetchone()[0] == 0
    assert ledger.read_snapshot(1, TARGET).retry_blocked


def test_cannot_start_unreserved_or_previous_day_action(setup):
    _, _, clock, ledger, artifacts = setup
    handle = reserve(ledger, artifacts)
    with pytest.raises(LedgerRefusal, match="action_not_started"):
        ledger.mark_submitted(
            handle,
            outcome_snapshot=artifacts.form_snapshot,
            outcome_screenshot=artifacts.screenshot,
        )
    clock.now += timedelta(days=1)
    with pytest.raises(LedgerRefusal, match="reservation_expired"):
        ledger.mark_action_started(handle, daily_cap=5)
    ledger.abort_before_action(handle)
    assert reserve(ledger, artifacts).reserved_at == clock.now


def test_clock_backwards_and_cross_midnight_confirmation(setup):
    _, _, clock, ledger, artifacts = setup
    clock.now = NOW.replace(hour=23, minute=59)
    handle = reserve(ledger, artifacts)
    clock.now -= timedelta(minutes=1)
    with pytest.raises(LedgerRefusal, match="invalid_clock"):
        ledger.mark_action_started(handle, daily_cap=5)
    clock.now += timedelta(minutes=1)
    ledger.mark_action_started(handle, daily_cap=5)
    clock.now += timedelta(minutes=2)
    ledger.mark_submitted(
        handle, outcome_snapshot=artifacts.form_snapshot, outcome_screenshot=artifacts.screenshot
    )
    assert ledger.read_snapshot(2, TARGET).attempts_today == 1


@pytest.mark.parametrize("artifact_name", ["form_snapshot", "screenshot", "answers"])
def test_oversize_artifacts_are_bounded(setup, artifact_name):
    _, _, _, ledger, artifacts = setup
    artifact = getattr(artifacts, artifact_name)
    with artifact.open("wb") as output:
        output.truncate(10 * 1024 * 1024 + 1)
    with pytest.raises(LedgerRefusal, match="invalid_audit_artifact"):
        reserve(ledger, artifacts)


def test_symlink_artifact_escape_is_rejected(setup, tmp_path):
    _, connection, clock, _, artifacts = setup
    private = tmp_path / "private"
    private.mkdir()
    link = private / "linked-form.html"
    link.symlink_to(artifacts.form_snapshot)
    ledger = SQLiteApplicationLedger(connection, private_root=private, clock=clock)
    with pytest.raises(LedgerRefusal, match="invalid_audit_artifact"):
        reserve(ledger, replace(artifacts, form_snapshot=link))


def test_unknown_ledger_state_and_application_mismatch_fail_closed(setup):
    _, connection, _, ledger, artifacts = setup
    handle = reserve(ledger, artifacts)
    connection.execute("PRAGMA ignore_check_constraints = ON")
    connection.execute("UPDATE application_attempts SET status='unknown'")
    connection.commit()
    assert not ledger.read_snapshot(2, TARGET).available
    connection.execute(
        "UPDATE application_attempts SET status='reserved', application_id=?",
        (handle.application_id,),
    )
    connection.execute("UPDATE applications SET job_id=2 WHERE id=?", (handle.application_id,))
    connection.commit()
    assert not ledger.read_snapshot(2, TARGET).available


def test_transaction_failure_rolls_back_submission_event(setup):
    _, connection, _, ledger, artifacts = setup
    handle = reserve(ledger, artifacts)
    ledger.mark_action_started(handle, daily_cap=5)
    connection.execute(
        "CREATE TRIGGER refuse_event BEFORE INSERT ON application_events "
        "BEGIN SELECT RAISE(ABORT, 'synthetic failure'); END"
    )
    connection.commit()
    with pytest.raises(sqlite3.IntegrityError, match="synthetic failure"):
        ledger.mark_submitted(
            handle,
            outcome_snapshot=artifacts.form_snapshot,
            outcome_screenshot=artifacts.screenshot,
        )
    assert connection.execute("SELECT COUNT(*) FROM submissions").fetchone()[0] == 0
    assert connection.execute("SELECT status FROM application_attempts").fetchone()[0] == "reserved"
    ledger.mark_uncertain(handle)
    assert ledger.read_snapshot(1, TARGET).existing_status == "uncertain"


@pytest.mark.parametrize("mode", ["manual", "assisted"])
def test_previously_logged_submission_blocks_auto_without_consuming_auto_cap(setup, mode):
    _, connection, _, ledger, artifacts = setup
    seed_legacy(connection, 1)
    connection.execute("UPDATE applications SET job_id=1")
    connection.execute("UPDATE submissions SET mode=?", (mode,))
    connection.commit()
    snapshot = ledger.read_snapshot(1, TARGET)
    assert snapshot.attempts_today == 0
    assert snapshot.existing_status == "submitted"
    with pytest.raises(LedgerRefusal, match="already_submitted"):
        reserve(ledger, artifacts)


@pytest.mark.parametrize("advance_status", [False, True])
def test_tracker_import_blocks_auto_without_consuming_auto_cap(setup, advance_status):
    _, connection, _, ledger, artifacts = setup
    import_receipt(connection, advance_status=advance_status)
    application = connection.execute(
        "SELECT job_id, status, applied_at FROM applications"
    ).fetchone()
    assert application["job_id"] == 1
    assert application["status"] == ("interview" if advance_status else "received")
    assert application["applied_at"] is not None
    assert connection.execute("SELECT COUNT(*) FROM submissions").fetchone()[0] == 0
    observed = ledger.read_snapshot(1, TARGET)
    assert observed.retry_blocked and observed.existing_status == "submitted"
    assert observed.attempts_today == 0
    with pytest.raises(LedgerRefusal, match="already_submitted"):
        reserve(ledger, artifacts)


def test_tracker_event_history_blocks_when_applied_at_is_missing(setup):
    _, connection, _, ledger, artifacts = setup
    import_receipt(connection, advance_status=True)
    connection.execute("UPDATE applications SET applied_at=NULL")
    connection.commit()
    with pytest.raises(LedgerRefusal, match="already_submitted"):
        reserve(ledger, artifacts)


def test_tracker_import_after_reservation_blocks_owned_read_and_atomic_start(setup):
    path, connection, _, ledger, artifacts = setup
    handle = reserve(ledger, artifacts)
    assert not ledger.read_snapshot_for_reservation(handle).retry_blocked
    other = connect_database(path)
    try:
        import_receipt(other)
    finally:
        other.close()
    assert connection.execute("SELECT COUNT(*) FROM applications").fetchone()[0] == 1
    with pytest.raises(LedgerRefusal, match="review_required"):
        ledger.read_snapshot_for_reservation(handle)
    with pytest.raises(LedgerRefusal, match="review_required"):
        ledger.mark_action_started(handle, daily_cap=5)
    assert connection.execute("SELECT action_started FROM application_attempts").fetchone()[0] == 0
    ledger.abort_before_action(handle)
    assert ledger.read_snapshot(1, TARGET).attempts_today == 0


def test_budget_clock_is_observed_after_write_lock_acquisition(setup):
    _, connection, clock, ledger, artifacts = setup
    midnight = datetime(2026, 11, 18, tzinfo=UTC)
    seed_legacy(connection, 5, midnight)
    clock.now = midnight - timedelta(seconds=1)

    def cross_midnight(statement):
        if statement == "BEGIN IMMEDIATE":
            clock.now = midnight

    connection.set_trace_callback(cross_midnight)
    try:
        with pytest.raises(LedgerRefusal, match="daily_cap"):
            reserve(ledger, artifacts)
    finally:
        connection.set_trace_callback(None)
    assert connection.execute("SELECT COUNT(*) FROM application_attempts").fetchone()[0] == 0


def test_reserved_recheck_allows_only_own_last_budget_slot(setup):
    _, connection, _, ledger, artifacts = setup
    seed_legacy(connection, 4)
    handle = reserve(ledger, artifacts)
    assert ledger.read_snapshot(1, TARGET).attempts_today == 5
    adjusted = ledger.read_snapshot_for_reservation(handle)
    assert adjusted.available
    assert adjusted.attempts_today == 4
    assert not adjusted.retry_blocked
    assert adjusted.existing_status is None
    assert adjusted.job_id == 1
    assert adjusted.target_identity == TARGET
    # A second trusted connection with a different cap cannot hide its own slot.
    reserve(ledger, artifacts, job_id=2, daily_cap=6)
    assert ledger.read_snapshot_for_reservation(handle).attempts_today == 5
    assert ledger.read_snapshot(3, TARGET).attempts_today == 6


@pytest.mark.parametrize(
    "state",
    [
        "forged",
        "restarted",
        "aborted",
        "uncertain",
        "submitted",
        "action_started",
        "next_day",
        "clock_backwards",
        "artifact_changed",
    ],
)
def test_reserved_recheck_rejects_invalid_or_unprepared_handles(setup, state):
    path, connection, clock, ledger, artifacts = setup
    handle = reserve(ledger, artifacts)
    if state == "forged":
        handle = replace(handle)
    elif state == "restarted":
        ledger = SQLiteApplicationLedger(connection, private_root=path.parent, clock=clock)
    elif state == "aborted":
        ledger.abort_before_action(handle)
    elif state == "uncertain":
        ledger.mark_uncertain(handle)
    elif state in ("action_started", "submitted"):
        ledger.mark_action_started(handle, daily_cap=5)
        if state == "submitted":
            ledger.mark_submitted(
                handle,
                outcome_snapshot=artifacts.form_snapshot,
                outcome_screenshot=artifacts.screenshot,
            )
    elif state == "next_day":
        clock.now += timedelta(days=1)
    elif state == "clock_backwards":
        clock.now -= timedelta(seconds=1)
    elif state == "artifact_changed":
        artifacts.answers.write_text('{"name":"Changed"}', encoding="utf-8", newline="\n")
    with pytest.raises(LedgerRefusal):
        ledger.read_snapshot_for_reservation(handle)


@pytest.mark.parametrize(
    "field,value",
    [
        ("session_id", "different-session"),
        ("target_identity", TARGET + "/changed"),
        ("source_hash", "b" * 64),
    ],
)
def test_reserved_recheck_binds_exact_issued_intent_context(setup, field, value):
    _, connection, _, ledger, artifacts = setup
    handle = reserve(ledger, artifacts)
    connection.execute(f"UPDATE application_attempts SET {field}=?", (value,))
    connection.commit()
    with pytest.raises(LedgerRefusal, match="invalid_reservation"):
        ledger.read_snapshot_for_reservation(handle)


@pytest.mark.parametrize("mode", ["manual", "assisted", "auto"])
def test_reserved_recheck_refuses_new_logged_submission_for_same_job(setup, mode):
    _, connection, _, ledger, artifacts = setup
    handle = reserve(ledger, artifacts)
    seed_legacy(connection, 1)
    connection.execute("UPDATE applications SET job_id=1 WHERE job_id=10")
    connection.execute("UPDATE submissions SET mode=?", (mode,))
    connection.commit()
    with pytest.raises(LedgerRefusal, match="review_required"):
        ledger.read_snapshot_for_reservation(handle)


@pytest.mark.parametrize("duplicate", ["job", "greenhouse_alias"])
def test_reserved_recheck_refuses_competing_intent(setup, duplicate):
    _, connection, _, ledger, artifacts = setup
    handle = reserve(ledger, artifacts)
    distinct_target = TARGET + "/other"
    competitor = reserve(ledger, artifacts, job_id=2, target_url=distinct_target)
    same_job = duplicate == "job"
    job_id, target = (1, distinct_target) if same_job else (2, GREENHOUSE_ALIAS)
    key = hashlib.sha256(json.dumps([job_id, target], separators=(",", ":")).encode()).hexdigest()
    # A missing defensive index must not disable the transaction's duplicate check.
    if same_job:
        connection.execute("DROP INDEX application_attempts_active_job")
    else:
        connection.execute("DROP INDEX application_attempts_active_target")
    connection.execute(
        "UPDATE applications SET job_id=? WHERE id=?", (job_id, competitor.application_id)
    )
    connection.execute(
        "UPDATE application_attempts SET job_id=?,target_identity=?,retry_identity=?,"
        "idempotency_key=? WHERE id=?",
        (job_id, target, target, key, competitor.attempt_id),
    )
    connection.commit()
    with pytest.raises(LedgerRefusal, match="review_required"):
        ledger.read_snapshot_for_reservation(handle)
    with pytest.raises(LedgerRefusal, match="review_required"):
        ledger.mark_action_started(handle, daily_cap=5)


@pytest.mark.parametrize("target", [TARGET, GREENHOUSE_ALIAS])
@pytest.mark.parametrize("status", ["reserved", "uncertain", "submitted"])
@pytest.mark.parametrize("next_day", [False, True])
def test_same_canonical_target_blocks_different_job_ids_across_outcomes_and_days(
    setup, status, next_day, target
):
    _, _, clock, ledger, artifacts = setup
    handle = reserve(ledger, artifacts)
    if status == "uncertain":
        ledger.mark_uncertain(handle)
    elif status == "submitted":
        ledger.mark_action_started(handle, daily_cap=5)
        ledger.mark_submitted(
            handle,
            outcome_snapshot=artifacts.form_snapshot,
            outcome_screenshot=artifacts.screenshot,
        )
    if next_day:
        clock.now += timedelta(days=1)
    observed = ledger.read_snapshot(2, target + "?cosmetic=new#fragment")
    assert observed.target_identity == target
    assert observed.retry_blocked
    assert observed.existing_status == status
    reason = "already_submitted" if status == "submitted" else "review_required"
    with pytest.raises(LedgerRefusal, match=reason):
        reserve(ledger, artifacts, job_id=2, target_url=target + "?other=tracking")


@pytest.mark.parametrize("target", [TARGET, GREENHOUSE_ALIAS])
def test_concurrent_distinct_jobs_cannot_reserve_same_target(setup, target):
    path, connection, clock, _, artifacts = setup
    barrier = Barrier(2)

    def compete(job_id):
        other = connect_database(path)
        try:
            ledger = SQLiteApplicationLedger(other, private_root=path.parent, clock=clock)
            barrier.wait(timeout=5)
            try:
                reserve(
                    ledger, artifacts, job_id=job_id, target_url=TARGET if job_id == 1 else target
                )
                return "reserved"
            except LedgerRefusal as error:
                return error.reason
        finally:
            other.close()

    with ThreadPoolExecutor(max_workers=2) as executor:
        assert Counter(executor.map(compete, (1, 2))) == {"reserved": 1, "review_required": 1}
    assert connection.execute("SELECT COUNT(*) FROM application_attempts").fetchone()[0] == 1


@pytest.mark.parametrize("duplicate", ["job", "retry_target"])
def test_sql_unique_constraints_protect_active_job_and_target(setup, duplicate):
    _, connection, _, ledger, artifacts = setup
    reserve(ledger, artifacts)
    second = reserve(ledger, artifacts, job_id=2)
    field, value = ("job_id", 1) if duplicate == "job" else ("retry_identity", GREENHOUSE_ALIAS)
    with pytest.raises(sqlite3.IntegrityError, match="UNIQUE constraint failed"):
        connection.execute(
            f"UPDATE application_attempts SET {field}=? WHERE id=?", (value, second.attempt_id)
        )
    connection.rollback()


@pytest.mark.parametrize("insert_after_reservation", [False, True])
def test_legacy_logged_submission_matches_greenhouse_alias(setup, insert_after_reservation):
    _, connection, _, ledger, artifacts = setup
    if insert_after_reservation:
        handle = reserve(ledger, artifacts, target_url=GREENHOUSE_ALIAS)
    seed_legacy(connection, 1)
    connection.execute("UPDATE jobs SET url_canonical=? WHERE id=10", (TARGET,))
    connection.execute("UPDATE submissions SET mode='manual'")
    connection.commit()
    if insert_after_reservation:
        with pytest.raises(LedgerRefusal, match="review_required"):
            ledger.mark_action_started(handle, daily_cap=5)
    else:
        assert ledger.read_snapshot(1, GREENHOUSE_ALIAS).attempts_today == 0
        with pytest.raises(LedgerRefusal, match="already_submitted"):
            reserve(ledger, artifacts, target_url=GREENHOUSE_ALIAS)


@pytest.mark.parametrize(
    "first,second",
    [
        (TARGET, GREENHOUSE_ALIAS.replace("averysynthetic", "other")),
        (TARGET, GREENHOUSE_ALIAS.replace("100001", "100002")),
        (
            "https://jobs.lever.co/averysynthetic/3e76c4fe-2f37-4cd9-b425-084f470b00b2/apply",
            "https://jobs.eu.lever.co/averysynthetic/3e76c4fe-2f37-4cd9-b425-084f470b00b2/apply",
        ),
    ],
)
def test_retry_identity_does_not_merge_distinct_or_unverified_provider_targets(
    setup, first, second
):
    _, _, _, ledger, artifacts = setup
    reserve(ledger, artifacts, target_url=first)
    reserve(ledger, artifacts, job_id=2, target_url=second)


@pytest.mark.parametrize("mode", ["manual", "assisted", "auto"])
def test_action_start_atomically_rechecks_new_same_job_submission_after_owned_read(setup, mode):
    path, connection, clock, ledger, artifacts = setup
    handle = reserve(ledger, artifacts)
    assert not ledger.read_snapshot_for_reservation(handle).retry_blocked
    other = connect_database(path)
    try:
        seed_legacy(other, 1, clock.now)
        other.execute("UPDATE applications SET job_id=1 WHERE job_id=10")
        other.execute("UPDATE submissions SET mode=?", (mode,))
        other.commit()
    finally:
        other.close()
    with pytest.raises(LedgerRefusal, match="review_required"):
        ledger.mark_action_started(handle, daily_cap=5)
    assert connection.execute("SELECT action_started FROM application_attempts").fetchone()[0] == 0


def test_action_start_atomically_rechecks_current_cap_after_owned_read(setup):
    path, connection, clock, ledger, artifacts = setup
    handle = reserve(ledger, artifacts)
    assert ledger.read_snapshot_for_reservation(handle).attempts_today == 0
    other = connect_database(path)
    try:
        seed_legacy(other, 5, clock.now)
    finally:
        other.close()
    with pytest.raises(LedgerRefusal, match="daily_cap"):
        ledger.mark_action_started(handle, daily_cap=5)
    assert connection.execute("SELECT action_started FROM application_attempts").fetchone()[0] == 0


@pytest.mark.parametrize(
    "clock_change,reason",
    [(timedelta(microseconds=1), "reservation_expired"), (timedelta(seconds=-1), "invalid_clock")],
)
def test_action_start_rejects_clock_change_during_final_checks(
    setup, monkeypatch, clock_change, reason
):
    _, connection, clock, ledger, artifacts = setup
    midnight = datetime(2026, 11, 18, tzinfo=UTC)
    clock.now = midnight - timedelta(seconds=2)
    handle = reserve(ledger, artifacts, daily_cap=1)
    clock.now = midnight - timedelta(microseconds=1)
    assert ledger.read_snapshot_for_reservation(handle).attempts_today == 0
    check_artifacts = ledger._check_artifacts

    def change_clock_after_check(row):
        check_artifacts(row)
        clock.now += clock_change

    monkeypatch.setattr(ledger, "_check_artifacts", change_clock_after_check)
    with pytest.raises(LedgerRefusal, match=reason):
        ledger.mark_action_started(handle, daily_cap=1)
    stored_attempt = connection.execute(
        "SELECT action_started, updated_at FROM application_attempts"
    ).fetchone()
    assert tuple(stored_attempt) == (0, handle.reserved_at.isoformat())


def test_action_start_persists_resampled_time_after_checks(setup, monkeypatch):
    _, connection, clock, ledger, artifacts = setup
    handle = reserve(ledger, artifacts)
    check_artifacts = ledger._check_artifacts

    def advance_clock_after_check(row):
        check_artifacts(row)
        clock.now += timedelta(seconds=1)

    monkeypatch.setattr(ledger, "_check_artifacts", advance_clock_after_check)
    ledger.mark_action_started(handle, daily_cap=5)
    assert (
        connection.execute("SELECT updated_at FROM application_attempts").fetchone()[0]
        == (handle.reserved_at + timedelta(seconds=1)).isoformat()
    )


@pytest.mark.parametrize("outcome", ["pending", "uncertain", "recovered", "submitted"])
def test_started_action_holds_cap_across_midnight(setup, outcome):
    _, _, clock, ledger, artifacts = setup
    midnight = datetime(2026, 11, 18, tzinfo=UTC)
    clock.now = midnight - timedelta(microseconds=1)
    handle = reserve(ledger, artifacts, daily_cap=1)
    ledger.mark_action_started(handle, daily_cap=1)
    clock.now = midnight
    if outcome == "uncertain":
        ledger.mark_uncertain(handle)
    elif outcome == "recovered":
        assert ledger.recover_stale_reservations(before=midnight) == 1
    elif outcome == "submitted":
        ledger.mark_submitted(
            handle,
            outcome_snapshot=artifacts.form_snapshot,
            outcome_screenshot=artifacts.screenshot,
        )
    assert ledger.read_snapshot(2, TARGET + "/2").attempts_today == 1
    with pytest.raises(LedgerRefusal, match="daily_cap"):
        reserve(ledger, artifacts, job_id=2, daily_cap=1)
    if outcome != "pending":
        clock.now += timedelta(days=1)
        second = reserve(ledger, artifacts, job_id=2, daily_cap=1)
        ledger.mark_action_started(second, daily_cap=1)


@pytest.mark.parametrize("cap", [True, 0, -1, 5.0, "5", None])
def test_action_start_current_cap_requires_strict_positive_integer(setup, cap):
    _, connection, _, ledger, artifacts = setup
    handle = reserve(ledger, artifacts)
    with pytest.raises(LedgerRefusal, match="invalid_daily_cap"):
        ledger.mark_action_started(handle, daily_cap=cap)
    assert connection.execute("SELECT action_started FROM application_attempts").fetchone()[0] == 0


def test_action_start_allows_exact_own_last_slot_and_abort_releases_target_for_other_job(setup):
    _, connection, _, ledger, artifacts = setup
    seed_legacy(connection, 4)
    handle = reserve(ledger, artifacts)
    ledger.abort_before_action(handle)
    second = reserve(ledger, artifacts, job_id=2, target_url=TARGET)
    ledger.mark_action_started(second, daily_cap=5)
    assert (
        connection.execute(
            "SELECT action_started FROM application_attempts WHERE id=?", (second.attempt_id,)
        ).fetchone()[0]
        == 1
    )


def test_budget_can_join_a_caller_owned_read_only_snapshot(setup):
    path, connection, clock, ledger, artifacts = setup
    reserve(ledger, artifacts)
    before = path.read_bytes()
    with connect_database(path, read_only=True, must_exist=True) as reader:
        reader.execute("PRAGMA query_only=ON")
        reader.execute("BEGIN")
        # This read establishes the same snapshot as the caller's job/evidence reads.
        reader.execute("SELECT COUNT(*) FROM jobs").fetchone()
        budget = SQLiteApplicationLedger(reader, private_root=path.parent, clock=clock)
        observed = budget.read_transaction_snapshot(1, TARGET)
        assert observed.available and observed.attempts_today == 1
        assert observed.retry_blocked and observed.existing_status == "reserved"
        assert reader.in_transaction and reader.total_changes == 0
        with pytest.raises(sqlite3.OperationalError):
            reader.execute("UPDATE jobs SET title='changed'")
        reader.rollback()
    assert path.read_bytes() == before
    assert connection.execute("SELECT COUNT(*) FROM application_attempts").fetchone()[0] == 1


@pytest.mark.parametrize("query_only,transaction", [(False, False), (False, True), (True, False)])
def test_transaction_observation_requires_an_active_read_only_snapshot(
    setup, query_only, transaction
):
    path, _, clock, _, _ = setup
    with connect_database(path, read_only=True, must_exist=True) as reader:
        if query_only:
            reader.execute("PRAGMA query_only=ON")
        if transaction:
            reader.execute("BEGIN")
        budget = SQLiteApplicationLedger(reader, private_root=path.parent, clock=clock)
        observed = budget.read_transaction_snapshot(1, TARGET)
        assert not observed.available and observed.retry_blocked
        assert observed.reason == "ledger_unavailable"
        assert reader.in_transaction is transaction


def test_transaction_observation_preserves_an_unavailable_snapshot(setup):
    path, connection, clock, _, _ = setup
    connection.execute("DROP TABLE application_attempts")
    connection.commit()
    with connect_database(path, read_only=True, must_exist=True) as reader:
        reader.execute("PRAGMA query_only=ON")
        reader.execute("BEGIN")
        budget = SQLiteApplicationLedger(reader, private_root=path.parent, clock=clock)
        observed = budget.read_transaction_snapshot(1, TARGET)
        assert not observed.available and observed.attempts_today is None
        assert observed.reason == "ledger_unavailable"
        assert reader.in_transaction
