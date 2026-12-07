"""Exercise local application preparation without browser or submission effects."""

import json
import os
import sqlite3
import stat

import pytest
from typer.testing import CliRunner

from jobcopilot.apply.manual import prepare_manual_packet, write_manual_packet
from jobcopilot.cli import app
from jobcopilot.config import Settings
from jobcopilot.db import connect_database, migrate_database
from jobcopilot.runtime import Device, DeviceSelection, GenerationResult
from jobcopilot.workspace import Workspace


class SyntheticGenerator:
    validated_model_digest = "a" * 64

    def generate(self, request):
        return GenerationResult(
            '{"evidence_ids":["EV-001"]}',
            request.model,
            DeviceSelection(Device.CPU, Device.CPU, Device.CPU),
        )


@pytest.fixture
def settings(tmp_path):
    root = tmp_path / "private"
    root.mkdir()
    settings = Settings(
        data_dir=root,
        models={"backend": "ollama", "model": "synthetic:7b", "allow_cpu_fallback": True},
    )
    with connect_database(settings.database_path) as connection:
        migrate_database(connection)
        connection.execute(
            "INSERT INTO companies(id,name,normalized_name) VALUES(1,'Synthetic','synthetic')"
        )
        connection.execute(
            "INSERT INTO jobs(id,company_id,title,url_canonical,description_text,first_seen,"
            "last_seen) VALUES(1,1,'ML Engineer','https://boards.greenhouse.io/synthetic/jobs/1',"
            "'Python role','2026-01-01','2026-01-01')"
        )
        connection.execute(
            "INSERT INTO evidence(id,source,text,context,review_status) VALUES("
            "'EV-001','note','Built a Python model.','Synthetic classroom exercise.','confirmed')"
        )
    return settings


def test_preparation_never_calls_model_browser_or_changes_application_history(
    settings, monkeypatch
):
    def forbidden(*args, **kwargs):
        raise AssertionError("Manual preparation must not perform this action")

    monkeypatch.setattr(Workspace, "_generator", forbidden)
    monkeypatch.setattr("jobcopilot.apply.browser.create_saved_fixture_session", forbidden)
    settings.application.mode = "auto"
    packet = prepare_manual_packet(settings, 1)
    assert packet.mode == "manual"
    assert not packet.browser_opened and packet.submission_attempts == 0
    assert packet.documents == ()
    assert packet.missing_documents == ("cover_letter", "cv_bullet")
    assert packet.owner_review_required
    with connect_database(settings.database_path) as connection:
        for table in ("applications", "application_events", "submissions", "application_attempts"):
            assert connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0


def test_current_draft_preserves_complete_context_and_sources(settings):
    workspace = Workspace(settings, generator_factory=SyntheticGenerator)
    result = workspace.draft(1, "cv_bullet")
    packet = prepare_manual_packet(settings, 1)
    assert len(packet.documents) == 1
    document = packet.documents[0]
    assert document.draft_id == result["id"]
    assert document.text == "Synthetic classroom exercise.\nBuilt a Python model."
    assert document.evidence_ids == ("EV-001",)
    assert document.owner_review_required
    assert document.question == "" and document.answer_bank_ids == ()
    assert packet.missing_documents == ("cover_letter",)
    assert json.loads(packet.to_json())["documents"][0]["evidence_ids"] == ["EV-001"]


def test_distinct_legal_answers_keep_question_and_approval_source(settings):
    approved = {
        "Are you authorized to work in Canada?": "Yes",
        "Will you require employer sponsorship?": "No",
    }
    with connect_database(settings.database_path) as connection:
        for question, answer in approved.items():
            connection.execute("INSERT INTO answer_bank VALUES(?,?,1,1)", (question, answer))
    workspace = Workspace(settings, generator_factory=SyntheticGenerator)
    for question in approved:
        workspace.draft(1, "short_answer", question)
    first_question = next(iter(approved))
    newest = workspace.draft(1, "short_answer", first_question)
    packet = prepare_manual_packet(settings, 1)
    assert len(packet.documents) == 2
    assert {document.question: document.text for document in packet.documents} == approved
    assert all(document.answer_bank_ids for document in packet.documents)
    assert (
        next(doc for doc in packet.documents if doc.question == first_question).draft_id
        == newest["id"]
    )
    with connect_database(settings.database_path) as connection:
        connection.execute(
            "UPDATE answer_bank SET approved_by_user=0 WHERE question_pattern=?", (first_question,)
        )
    remaining = prepare_manual_packet(settings, 1).documents
    assert [document.question for document in remaining] == [list(approved)[1]]


@pytest.mark.skipif(os.name == "nt", reason="POSIX permission modes are not Windows ACLs")
def test_new_packet_and_directories_are_owner_only_with_standard_umask(settings):
    packet = prepare_manual_packet(settings, 1)
    destination = settings.data_dir / "packets" / "application" / "packet.json"
    original_umask = os.umask(0o022)
    try:
        write_manual_packet(packet, destination, settings.data_dir)
    finally:
        os.umask(original_umask)
    assert stat.S_IMODE(destination.stat().st_mode) == 0o600
    assert stat.S_IMODE(destination.parent.stat().st_mode) == 0o700
    assert stat.S_IMODE(destination.parent.parent.stat().st_mode) == 0o700


@pytest.mark.parametrize(
    "change",
    [
        "UPDATE evidence SET review_status='withdrawn'",
        "UPDATE evidence SET context='Changed qualification.'",
        "UPDATE evidence SET text='Changed fact.'",
        "UPDATE jobs SET description_text='Changed posting.'",
    ],
)
def test_changed_sources_exclude_previously_saved_draft(settings, change):
    Workspace(settings, generator_factory=SyntheticGenerator).draft(1, "cv_bullet")
    with connect_database(settings.database_path) as connection:
        connection.execute(change)
    assert prepare_manual_packet(settings, 1).documents == ()


def test_sources_changed_during_preparation_fail_closed(settings, monkeypatch):
    original = Workspace.drafts

    def changing_drafts(workspace):
        records = original(workspace)
        with connect_database(settings.database_path) as connection:
            connection.execute("UPDATE evidence SET review_status='withdrawn'")
        return records

    monkeypatch.setattr(Workspace, "drafts", changing_drafts)
    with pytest.raises(ValueError, match="Sources changed"):
        prepare_manual_packet(settings, 1)


@pytest.mark.parametrize(
    "url",
    [
        "https://www.linkedin.com/jobs/view/1",
        "https://ca.indeed.com/viewjob?jk=1",
        "https://jobs.linkedin.com/1",
        "http://example.invalid/jobs/1",
    ],
)
def test_prohibited_destinations_refuse_local_apply_packet(settings, url):
    with connect_database(settings.database_path) as connection:
        connection.execute("UPDATE jobs SET url_canonical=?", (url,))
    with pytest.raises(ValueError, match="destination"):
        prepare_manual_packet(settings, 1)


def test_packet_output_stays_private_and_never_overwrites(settings, tmp_path):
    packet = prepare_manual_packet(settings, 1)
    path = settings.data_dir / "applications" / "packet.json"
    assert write_manual_packet(packet, path, settings.data_dir) == path
    assert json.loads(path.read_text(encoding="utf-8"))["mode"] == "manual"
    with pytest.raises(FileExistsError):
        write_manual_packet(packet, path, settings.data_dir)
    with pytest.raises(ValueError, match="private"):
        write_manual_packet(packet, tmp_path / "public.json", settings.data_dir)
    (settings.data_dir / "escape").symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(ValueError, match="private"):
        write_manual_packet(
            packet, settings.data_dir / "escape" / "escaped.json", settings.data_dir
        )


def test_missing_database_is_not_created(tmp_path):
    settings = Settings(data_dir=tmp_path / "missing")
    with pytest.raises(sqlite3.OperationalError) as failure:
        prepare_manual_packet(settings, 1)
    assert "database" in str(failure.value).lower()
    assert not settings.database_path.exists()


def test_apply_cli_is_explicitly_manual_and_requires_new_private_output(settings):
    config = settings.data_dir / "config.toml"
    config.write_text('[application]\nmode="auto"\n', encoding="utf-8", newline="\n")
    result = CliRunner().invoke(app, ["apply", "1", "--config", str(config)])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["mode"] == "manual"
    destination = settings.data_dir / "packet.json"
    args = ["apply", "1", "--config", str(config), "--output", str(destination)]
    assert CliRunner().invoke(app, args).exit_code == 0
    assert CliRunner().invoke(app, args).exit_code == 2
    assert CliRunner().invoke(app, [*args, "--mode", "auto"]).exit_code == 2
