"""Read current synthetic workspace facts without granting model-written permissions."""

import hashlib
import json
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from test_apply_browser import FakePage

from jobcopilot.apply.answer_bank import LocalAnswerBank
from jobcopilot.apply.browser import SavedFixtureSession
from jobcopilot.apply.controller import SavedApplicationExercise
from jobcopilot.apply.schema import FormQuestion, FormSnapshot, TrustedSessionSnapshot
from jobcopilot.apply.state import ApplicationStateError, ApplicationStateReader, ReviewedUpload
from jobcopilot.config import Settings
from jobcopilot.db import connect_database, latest_schema_version, migrate_database
from jobcopilot.extract.normalization import ensure_seed_skills
from jobcopilot.ingest import ingest_postings
from jobcopilot.sources.boards import parse_greenhouse

NOW = datetime(2026, 11, 27, 18, tzinfo=UTC)
URL = "https://boards.greenhouse.io/synthetic/jobs/100001"
LEGAL = "Will you require employer sponsorship?"


def exercise_session(tmp_path):
    source = (
        '<form><label for="name">Full name</label><input id="name" name="name" required>'
        f'<label for="legal">{LEGAL}</label><select id="legal" name="legal" required>'
        '<option value="">Choose</option><option value="Yes">Yes</option>'
        '<option value="No">No</option></select>'
        '<label for="summary">Describe one relevant project.</label>'
        '<textarea id="summary" name="summary" required></textarea>'
        '<fieldset data-question-id="contact"><legend>Preferred contact methods</legend>'
        '<label for="contact-email"><input id="contact-email" name="contact" '
        'type="checkbox" value="Email">Email</label></fieldset>'
        '<label for="resume">Resume</label><input id="resume" name="resume" '
        'type="file" required></form>'
    )
    path = tmp_path / "saved-form.html"
    path.write_text(source, encoding="utf-8", newline="\n")
    page = FakePage()
    return SavedFixtureSession(path, URL, hashlib.sha256(source.encode()).hexdigest(), page), page


def exhaust_auto_budget(settings):
    with connect_database(settings.database_path) as connection:
        connection.execute(
            "INSERT INTO jobs(id,company_id,title,url_canonical,description_text,first_seen,"
            "last_seen) VALUES (2,1,'Other','https://boards.greenhouse.io/synthetic/jobs/2',"
            "'Other','2026-01-01','2026-01-01')"
        )
        cursor = connection.execute(
            "INSERT INTO applications(job_id,mode,status) VALUES (2,'auto','submitted')"
        )
        connection.execute(
            "INSERT INTO submissions(application_id,mode,form_snapshot_path,screenshot_path,"
            "answers_json,submitted_at) VALUES (?,'auto','synthetic.html','synthetic.png','{}',?)",
            (cursor.lastrowid, NOW.isoformat()),
        )


def add_bank(settings, question, answer, *, legal=False, approved=True):
    bank = LocalAnswerBank(settings)
    record = bank.save(question, answer, is_legal=legal)
    if approved:
        assert isinstance(record.fingerprint, str)
        bank.approve(question, fingerprint=record.fingerprint)
    else:
        bank.withdraw(question)


@pytest.fixture
def setup(tmp_path):
    root = tmp_path / "private"
    root.mkdir()
    settings = Settings(
        data_dir=root,
        target={"roles": ["Junior ML Engineer"], "relocate": True},
        match={"coverage_weight": 0.0, "role_weight": 1.0},
        application={"mode": "auto", "daily_cap": 1, "allowed_domains": ["boards.greenhouse.io"]},
    )
    payload = {
        "id": 100001,
        "absolute_url": URL,
        "title": "Junior ML Engineer",
        "content": "<p>Python role.</p>",
        "location": {"name": "Toronto, Canada"},
    }
    posting = parse_greenhouse({"jobs": [payload]}, "synthetic", "Synthetic", NOW)[0]
    with connect_database(settings.database_path) as connection:
        migrate_database(connection)
        ensure_seed_skills(connection)
        ingest_postings(connection, [posting])
        connection.execute(
            "INSERT INTO evidence(id,source,text,context,review_status) VALUES "
            "('EV-001','note','Built a Python classifier.',"
            "'Synthetic classroom project.','confirmed')"
        )
    add_bank(settings, "Full name", "Avery Synthetic")
    add_bank(settings, LEGAL, "No", legal=True)
    add_bank(settings, "Preferred contact methods", ("Email",))
    add_bank(settings, "Resume", "synthetic.txt")
    questions = (
        FormQuestion(id="name", name="name", label="Full name", kind="text", required=True),
        FormQuestion(
            id="legal",
            name="legal",
            label=LEGAL,
            kind="select",
            options=("Yes", "No"),
            required=True,
        ),
        FormQuestion(
            id="summary",
            name="summary",
            label="Describe one relevant project.",
            kind="textarea",
            required=True,
        ),
        FormQuestion(
            id="contact",
            name="contact",
            label="Preferred contact methods",
            kind="checkbox",
            options=("Email", "Phone"),
            required=False,
        ),
        FormQuestion(id="resume", name="resume", label="Resume", kind="file", required=True),
    )
    form = FormSnapshot(
        url=URL, action_url=URL, questions=questions, fingerprint="a" * 64, captcha_detected=False
    )
    upload = root / "synthetic.txt"
    upload.write_bytes(b"Synthetic reviewed upload")
    session = TrustedSessionSnapshot(
        session_id="local-test",
        confirmed_session_id="local-test",
        auto_confirmed=True,
        confirmation_source="cli",
    )
    environment = {}
    reader = ApplicationStateReader(
        lambda: settings,
        lambda: session,
        evidence_choices={"summary": "EV-001"},
        environment=environment,
        uploads={"resume": ReviewedUpload(upload, hashlib.sha256(upload.read_bytes()).hexdigest())},
        clock=lambda: NOW,
    )
    return settings, form, reader, environment, posting


def test_exact_approved_bank(setup):
    _, form, reader, _, _ = setup
    state = reader(1, form, "auto")
    entry = next(entry for entry in state.current_bank if entry.question == "Full name")
    assert entry.approved_by_user and entry.value == "Avery Synthetic"
    assert (
        next(binding for binding in state.bindings if binding.question_id == "name").source_id
        == entry.id
    )


def test_unapproved_bank_stays_unapproved(setup):
    settings, form, reader, _, _ = setup
    add_bank(settings, LEGAL, "No", legal=True, approved=False)
    entry = next(entry for entry in reader(1, form, "auto").current_bank if entry.question == LEGAL)
    assert entry.approved_by_user is False


def test_nonlegal_bank_flag_is_not_promoted(setup):
    settings, form, reader, _, _ = setup
    add_bank(settings, LEGAL, "No", legal=False)
    assert (
        next(
            entry for entry in reader(1, form, "auto").current_bank if entry.question == LEGAL
        ).is_legal
        is False
    )


def test_pattern_and_reworded_questions_do_not_bind(setup):
    settings, form, reader, _, _ = setup
    with connect_database(settings.database_path) as connection:
        connection.execute("DELETE FROM answer_bank WHERE question_pattern=?", (LEGAL,))
    add_bank(settings, "Will you require%", "No", legal=True)
    assert all(binding.question_id != "legal" for binding in reader(1, form, "auto").bindings)


def test_checkbox_keeps_exact_approved_list(setup):
    _, form, reader, _, _ = setup
    binding = next(
        item for item in reader(1, form, "auto").bindings if item.question_id == "contact"
    )
    assert binding.value == ("Email",)


def test_selected_evidence_keeps_complete_context(setup):
    _, form, reader, _, _ = setup
    binding = next(
        item for item in reader(1, form, "auto").bindings if item.question_id == "summary"
    )
    assert binding.value == "Synthetic classroom project.\nBuilt a Python classifier."
    assert binding.source == "evidence" and binding.source_id == "EV-001"


def test_withdrawn_evidence_is_not_offered(setup):
    settings, form, reader, _, _ = setup
    with connect_database(settings.database_path) as connection:
        connection.execute("UPDATE evidence SET review_status='withdrawn'")
    state = reader(1, form, "auto")
    assert all(item.question_id != "summary" for item in state.bindings)
    assert state.current_evidence[0].review_status == "withdrawn"


def test_changed_source_has_a_new_fingerprint(setup):
    settings, form, reader, _, _ = setup
    before = reader(1, form, "auto").source_fingerprint
    with connect_database(settings.database_path) as connection:
        connection.execute("UPDATE evidence SET context='Updated synthetic qualification.'")
    assert reader(1, form, "auto").source_fingerprint != before


def test_newer_raw_provider_snapshot_invalidates_preparation(setup):
    settings, form, reader, _, posting = setup
    before = reader(1, form, "auto").source_fingerprint
    revised = posting.model_copy(
        update={
            "fetched_at": NOW + timedelta(seconds=1),
            "payload_json": json.dumps(posting.payload | {"audit_revision": 2}),
        }
    )
    with connect_database(settings.database_path) as connection:
        ingest_postings(connection, [revised])
    assert reader(1, form, "auto").source_fingerprint != before


def test_target_comes_from_linked_provider_snapshot(setup):
    _, form, reader, _, _ = setup
    assert reader(1, form, "auto").apply_url == URL


def test_missing_provenance_does_not_use_a_canonical_url_fallback(setup):
    settings, form, reader, _, _ = setup
    with connect_database(settings.database_path) as connection:
        connection.execute("DELETE FROM job_sources")
    with pytest.raises(ValueError, match="apply_target_unavailable"):
        reader(1, form, "auto")


def test_score_and_hard_filters_are_recomputed(setup):
    settings, form, reader, _, _ = setup
    assert reader(1, form, "auto").score == 1.0
    settings.target.roles = ["Chef"]
    assert reader(1, form, "auto").score == 0.0
    settings.target.roles = ["Junior ML Engineer"]
    settings.target.work_countries = ["Australia"]
    assert reader(1, form, "auto").score is None


def test_existing_tracker_receipt_vetoes_duplicate(setup):
    settings, form, reader, _, _ = setup
    with connect_database(settings.database_path) as connection:
        connection.execute(
            "INSERT INTO applications(job_id,mode,status,applied_at) "
            "VALUES (1,'manual','received',?)",
            (NOW.isoformat(),),
        )
    assert reader(1, form, "auto").veto == "review_required"


def test_workspace_auto_budget_can_veto_but_does_not_block_assisted(setup):
    settings, form, reader, _, _ = setup
    with connect_database(settings.database_path) as connection:
        connection.execute(
            "INSERT INTO jobs(id,company_id,title,url_canonical,description_text,first_seen,"
            "last_seen) VALUES (2,1,'Other','https://boards.greenhouse.io/synthetic/jobs/2',"
            "'Other','2026-01-01','2026-01-01')"
        )
        cursor = connection.execute(
            "INSERT INTO applications(job_id,mode,status) VALUES (2,'auto','submitted')"
        )
        connection.execute(
            "INSERT INTO submissions(application_id,mode,form_snapshot_path,screenshot_path,"
            "answers_json,submitted_at) VALUES (?,'auto','synthetic.html','synthetic.png','{}',?)",
            (cursor.lastrowid, NOW.isoformat()),
        )
    assert reader(1, form, "auto").veto == "daily_cap"
    assert reader(1, form, "assisted").veto is None


def test_kill_environment_presence_is_sufficient(setup):
    _, form, reader, environment, _ = setup
    environment["JHC_KILL_SWITCH"] = ""
    assert reader(1, form, "auto").kill_switch.environment_set is True


def test_any_kill_file_entry_stops_automation(setup):
    settings, form, reader, _, _ = setup
    (settings.data_dir / "STOP_APPLICATIONS").symlink_to("nonexistent")
    assert reader(1, form, "auto").kill_switch.file_set is True


def test_unavailable_kill_state_is_not_cleared(setup, monkeypatch):
    _, form, reader, _, _ = setup
    original = Path.lstat

    def unavailable(path, *args, **kwargs):
        if path.name == "STOP_APPLICATIONS":
            raise PermissionError("Synthetic private filesystem error")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "lstat", unavailable)
    assert reader(1, form, "auto").kill_switch.available is False


def test_reviewed_upload_bytes_and_filename_are_preserved(setup):
    _, form, reader, _, _ = setup
    assert reader(1, form, "auto").uploads[0][0] == "resume"
    upload = reader(1, form, "auto").uploads[0][1]
    assert upload.filename == "synthetic.txt" and upload.content == b"Synthetic reviewed upload"


def test_same_filename_different_upload_bytes_refuses(setup):
    settings, form, reader, _, _ = setup
    (settings.data_dir / "synthetic.txt").write_bytes(b"Different synthetic upload")
    with pytest.raises(ApplicationStateError, match="upload_changed"):
        reader(1, form, "auto")


def test_upload_symlink_escape_is_refused(setup, tmp_path):
    settings, form, reader, _, _ = setup
    outside = tmp_path / "outside.txt"
    outside.write_bytes(b"Synthetic reviewed upload")
    (settings.data_dir / "synthetic.txt").unlink()
    (settings.data_dir / "synthetic.txt").symlink_to(outside)
    with pytest.raises(ApplicationStateError, match="upload_unavailable"):
        reader(1, form, "auto")


def test_upload_symlink_inside_private_root_is_also_refused(setup):
    settings, form, reader, _, _ = setup
    original = settings.data_dir / "synthetic.txt"
    target = settings.data_dir / "reviewed.txt"
    original.rename(target)
    original.symlink_to(target)
    with pytest.raises(ApplicationStateError, match="upload_unavailable"):
        reader(1, form, "auto")


def test_current_configuration_and_session_are_loaded_again(setup):
    settings, form, reader, _, _ = setup
    settings.application.mode = "manual"
    reader.session_reader = lambda: TrustedSessionSnapshot(session_id="new-session")
    state = reader(1, form, "auto")
    assert state.settings.mode == "manual"
    assert state.session.session_id == "new-session" and not state.session.auto_confirmed


def test_workspace_rows_and_bytes_remain_unchanged(setup):
    settings, form, reader, _, _ = setup
    before = settings.database_path.read_bytes()
    reader(1, form, "auto")
    with pytest.raises(ValueError):
        reader(999, form, "auto")
    assert settings.database_path.read_bytes() == before


def test_missing_storage_is_never_created(tmp_path):
    settings = Settings(data_dir=tmp_path / "missing")
    reader = ApplicationStateReader(
        lambda: settings,
        lambda: TrustedSessionSnapshot(session_id="local"),
    )
    with pytest.raises(sqlite3.OperationalError):
        reader(
            1, FormSnapshot(url=URL, action_url=URL, questions=(), fingerprint="a" * 64), "assisted"
        )
    assert not settings.data_dir.exists()


@pytest.mark.parametrize("offset", [-1, 1])
def test_schema_mismatch_is_not_migrated(setup, offset):
    settings, form, reader, _, _ = setup
    version = latest_schema_version() + offset
    with connect_database(settings.database_path) as connection:
        connection.execute(f"PRAGMA user_version={version}")
    with pytest.raises(ApplicationStateError, match="schema_unavailable"):
        reader(1, form, "auto")
    with connect_database(settings.database_path) as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == version


def test_hard_filter_cannot_be_bypassed_by_zero_score_threshold(setup, tmp_path):
    settings, _, reader, _, _ = setup
    settings.application.score_threshold = 0.0
    settings.target.work_countries = ["Australia"]
    session, page = exercise_session(tmp_path)
    with SavedApplicationExercise(
        settings.data_dir / "exercises", reader, clock=lambda: NOW
    ) as exercise:
        outcome = exercise.run(session, job_id=1, requested_mode="auto")
    assert outcome.status == "refused" and outcome.reason == "score"
    assert page.captures == 0 and "fill" not in page.operations


def test_actual_auto_run_enforces_workspace_cap_after_assisted_observation(setup, tmp_path):
    settings, form, reader, _, _ = setup
    exhaust_auto_budget(settings)
    assert reader(1, form, "assisted").veto is None
    session, page = exercise_session(tmp_path)
    with SavedApplicationExercise(
        settings.data_dir / "exercises", reader, clock=lambda: NOW
    ) as exercise:
        outcome = exercise.run(session, job_id=1, requested_mode="auto")
    assert outcome.status == "refused" and outcome.reason == "daily_cap"
    assert page.captures == 0 and "fill" not in page.operations


def test_missing_switch_directory_with_separate_database_is_unavailable(setup):
    settings, form, reader, _, _ = setup
    settings.data_dir = settings.data_dir / "not-created"
    reader.uploads = {}
    state = reader(1, form, "auto")
    assert state.kill_switch.available is False
    assert not settings.data_dir.exists()


def test_unrelated_evidence_does_not_overflow_per_form_snapshot(setup):
    settings, form, reader, _, _ = setup
    with connect_database(settings.database_path) as connection:
        connection.executemany(
            "INSERT INTO evidence(id,source,text,review_status) VALUES (?,'note',?,'pending')",
            [(f"EV-{index}", "Unrelated synthetic fact") for index in range(1000, 1500)],
        )
    assert [fact.id for fact in reader(1, form, "auto").current_evidence] == ["EV-001"]
    reader.evidence_choices = {}
    assert reader(1, form, "auto").current_evidence == ()
