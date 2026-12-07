"""Check local workspace persistence and evidence changes with synthetic records."""

import json
import sqlite3
from threading import Event

import pytest

from jobcopilot.agent import SQLiteToolContext, ToolRegistry
from jobcopilot.apply.answer_bank import LocalAnswerBank
from jobcopilot.config import Settings
from jobcopilot.db import connect_database, migrate_database
from jobcopilot.db.database import MIGRATIONS_DIRECTORY, _execute_migration
from jobcopilot.runtime import Device, DeviceSelection, GenerationResult
from jobcopilot.workspace import Workspace


class Generator:
    validated_model_digest = "a" * 64

    def __init__(self, responses=None, callback=None):
        self.responses = iter(responses or ['{"evidence_ids":["EV-001"]}'])
        self.callback = callback

    def generate(self, request):
        if self.callback:
            self.callback()
        return GenerationResult(
            next(self.responses), request.model, DeviceSelection(Device.AUTO, None)
        )


@pytest.fixture
def workspace(tmp_path):
    path = tmp_path / "synthetic.sqlite3"
    with connect_database(path) as connection:
        migrate_database(connection)
        connection.execute(
            "INSERT INTO companies(id,name,normalized_name) VALUES(1,'Example','example')"
        )
        connection.execute(
            "INSERT INTO jobs(id,company_id,title,url_canonical,description_text,first_seen,"
            "last_seen) VALUES(1,1,'ML Engineer','https://example.test/job','Python role',"
            "'2026-01-01','2026-01-01')"
        )
        connection.execute(
            "INSERT INTO evidence(id,source,text,context,review_status) VALUES("
            "'EV-001','note','Built a Python model.','Synthetic project.','confirmed')"
        )
    settings = Settings(
        data_dir=tmp_path,
        database_path=path,
        models={"backend": "ollama", "model": "fake", "allow_cpu_fallback": True},
    )
    return Workspace(settings, generator_factory=Generator)


def test_missing_database_is_never_created(tmp_path):
    workspace = Workspace(Settings(data_dir=tmp_path))
    for operation in [
        lambda: workspace.jobs("", 10),
        lambda: workspace.ask("jobs"),
        lambda: workspace.draft(1, "cv_bullet"),
    ]:
        with pytest.raises(sqlite3.OperationalError):
            operation()
    assert not workspace.settings.database_path.exists()


def test_draft_snapshot_and_source_staleness(workspace):
    result = workspace.draft(1, "cv_bullet")
    assert result["status"] == "ready_for_review"
    assert result["owner_review_required"] is True
    assert not workspace.drafts()[0]["stale_source"]
    with connect_database(workspace.settings.database_path) as connection:
        row = connection.execute("SELECT citations_json FROM draft_sentences").fetchone()
        assert json.loads(row[0])[0]["text"] == "Built a Python model."
        connection.execute("UPDATE evidence SET review_status='withdrawn'")
    historical = workspace.drafts()[0]
    assert historical["stale_source"]
    assert historical["sentences"][0]["citations"][0]["text"] == "Built a Python model."


def test_application_packet_reads_current_drafts_without_inference(workspace):
    with connect_database(workspace.settings.database_path) as connection:
        connection.execute(
            "UPDATE jobs SET url_canonical='https://boards.greenhouse.io/synthetic/jobs/1'"
        )
    draft = workspace.draft(1, "cv_bullet")
    workspace.settings.application.mode = "auto"

    def forbid_inference():
        raise AssertionError("Manual preparation cannot invoke inference")

    workspace.generator_factory = forbid_inference
    with connect_database(workspace.settings.database_path) as connection:
        before = list(connection.iterdump())
        packet = workspace.application_packet(1)
        assert list(connection.iterdump()) == before
        assert packet["mode"] == "manual"
        assert packet["owner_review_required"]
        assert packet["documents"][0]["draft_id"] == draft["id"]
        assert packet["documents"][0]["evidence_ids"] == ("EV-001",)
        assert packet["missing_documents"] == ("cover_letter",)
        connection.execute("UPDATE evidence SET review_status='withdrawn'")
        connection.commit()
        refreshed = workspace.application_packet(1)
        assert not refreshed["documents"]
        assert set(refreshed["missing_documents"]) == {"cover_letter", "cv_bullet"}


@pytest.mark.parametrize(
    "change",
    [
        "UPDATE evidence SET text='Changed fact.'",
        "UPDATE evidence SET review_status='pending'",
        "UPDATE jobs SET description_text='Changed posting'",
    ],
)
def test_revalidates_sources_before_draft_write(workspace, change):
    def mutate():
        with connect_database(workspace.settings.database_path) as connection:
            connection.execute(change)

    workspace.generator_factory = lambda: Generator(callback=mutate)
    with pytest.raises(ValueError, match="sources changed"):
        workspace.draft(1, "cv_bullet")
    with connect_database(workspace.settings.database_path) as connection:
        assert connection.execute("SELECT COUNT(*) FROM drafts").fetchone()[0] == 0


@pytest.mark.parametrize("legal,approved", [(0, 1), (1, 0), (0, 0), (1, 1)])
def test_exact_approved_legal_bank_only(workspace, legal, approved):
    question = "Describe your permanent resident status"
    with connect_database(workspace.settings.database_path) as connection:
        connection.execute(
            "INSERT INTO answer_bank VALUES(?,?,?,?)",
            (question, "Owner's synthetic answer.", legal, approved),
        )
    result = workspace.draft(1, "short_answer", question)
    assert (result["status"] == "ready_for_review") == bool(legal and approved)
    result = workspace.draft(1, "short_answer", question + "?")
    assert result["status"] == "refused"


@pytest.mark.parametrize("answer", ("", "Fictional exhibit answer. " * 200))
def test_legal_answer_outside_draft_limits_is_refused_without_truncation(workspace, answer):
    question = "Describe your permanent resident status"
    bank = LocalAnswerBank(workspace.settings)
    saved = bank.save(question, answer, is_legal=True)
    bank.approve(question, fingerprint=saved.fingerprint)
    result = workspace.draft(1, "short_answer", question)
    assert result["status"] == "refused"
    current = bank.get(question, include_answer=True)
    assert current.approved_by_user and current.answer == answer


def test_ask_persists_run_and_tool_events(workspace):
    workspace.generator_factory = lambda: Generator(
        [
            '{"action":"tool","tool":"search_jobs","arguments":{}}',
            '{"action":"final","call":0,"selection":"ids"}',
        ]
    )
    result = workspace.ask("Which jobs?")
    assert result["status"] == "answered"
    with connect_database(workspace.settings.database_path) as connection:
        row = connection.execute("SELECT * FROM agent_runs").fetchone()
        assert row["model_revision"] == "a" * 64
        assert row["finished_at"] and row["steps"] == 2
        assert json.loads(row["result_json"])["text"] == result["text"]
        trace = connection.execute("SELECT * FROM tool_calls").fetchone()
        assert trace["tool"] == "search_jobs" and trace["step"] == 1


def test_failure_safe_and_logged(workspace):
    def fail():
        raise ValueError("SECRET PRIVATE CONTENT")

    workspace.generator_factory = fail
    result = workspace.ask("question")
    assert result["status"] == "error"
    assert "SECRET" not in json.dumps(result)
    with connect_database(workspace.settings.database_path) as connection:
        assert connection.execute("SELECT status FROM agent_runs").fetchone()[0] == "error"


def test_read_views_work_while_inference_busy(workspace):
    workspace._busy.acquire()
    try:
        assert workspace.jobs("", 10)[0]["id"] == 1
        assert workspace.job(1)["match"]["job_id"] == 1
        assert workspace.evidence()[0]["review_status"] == "confirmed"
        assert workspace.tracker()["applications"] == []
        assert "ML Engineer" in workspace.digest()
        with pytest.raises(ValueError, match="already running"):
            workspace.ask("jobs")
    finally:
        workspace._busy.release()


def test_speech_reads_stored_answer_only(workspace):
    class Voice:
        def synthesize(self, text, *, cancel):
            assert text == "Checked stored answer"
            return type("Audio", (), {"audio": b"RIFF"})()

    workspace.settings.voice.enabled = True
    workspace.settings.voice.spoken_replies = True
    workspace.voice_service = Voice()
    with connect_database(workspace.settings.database_path) as connection:
        fingerprint = ToolRegistry(SQLiteToolContext(connection)).source_fingerprint()
        connection.execute(
            "INSERT INTO agent_runs(run_id,question,status,result_json) "
            "VALUES('answer','q','answered',?)",
            (
                json.dumps(
                    {
                        "status": "answered",
                        "text": "Checked stored answer",
                        "source_fingerprint": fingerprint,
                    }
                ),
            ),
        )
        connection.execute(
            "INSERT INTO agent_runs(run_id,question,status,result_json) "
            "VALUES('error','q','error',?)",
            (json.dumps({"status": "answered", "text": "Checked stored answer"}),),
        )
    assert workspace.synthesize("answer", Event()) == b"RIFF"
    with pytest.raises(ValueError):
        workspace.synthesize("error", Event())
    with pytest.raises(ValueError):
        workspace.synthesize("arbitrary text", Event())


@pytest.mark.parametrize("kind", ["evidence", "draft"])
def test_answer_rechecks_sources_after_final_generation(workspace, kind):
    calls = 0

    def withdraw():
        nonlocal calls
        calls += 1
        if calls == (2 if kind == "evidence" else 3):
            with connect_database(workspace.settings.database_path) as connection:
                connection.execute("UPDATE evidence SET review_status='withdrawn'")

    responses = ['{"action":"tool","tool":"get_evidence","arguments":{}}']
    if kind == "draft":
        responses = [
            '{"action":"tool","tool":"draft_document","arguments":{"job_id":"J1","kind":"cv_bullet"}}',
            '{"evidence_ids":["EV-001"]}',
        ]
    workspace.generator_factory = lambda: Generator(
        [*responses, '{"action":"final","call":0,"selection":"records"}'], callback=withdraw
    )
    answer = workspace.ask("Describe my Python experience")
    assert answer["status"] == "error"
    assert answer["error"] == "answer_sources_changed"
    assert "Built a Python model" not in answer["text"]


def test_evidence_answer_retains_context_and_blocks_withdrawn_playback(workspace):
    workspace.generator_factory = lambda: Generator(
        [
            '{"action":"tool","tool":"get_evidence","arguments":{}}',
            '{"action":"final","call":0,"selection":"records"}',
        ]
    )
    answer = workspace.ask("Describe my Python experience")
    assert answer["value"] == [
        {"id": "EV-001", "text": "Synthetic project.\nBuilt a Python model."}
    ]
    workspace.settings.voice.spoken_replies = True
    with connect_database(workspace.settings.database_path) as connection:
        connection.execute("UPDATE evidence SET review_status='withdrawn'")
    with pytest.raises(ValueError, match="sources changed"):
        workspace.synthesize(answer["run_id"], Event())


def test_revoked_bank_answer_cannot_be_spoken(workspace):
    question = "Describe your marital status"
    with connect_database(workspace.settings.database_path) as connection:
        connection.execute("UPDATE evidence SET text='I am married.'")
    assert workspace.draft(1, "short_answer", question)["status"] == "refused"
    with connect_database(workspace.settings.database_path) as connection:
        connection.execute(
            "INSERT INTO answer_bank VALUES(?,?,1,1)", (question, "Synthetic approved answer.")
        )
    answer = workspace.ask(question)
    assert answer["value"] == "Synthetic approved answer."
    workspace.settings.voice.spoken_replies = True
    with connect_database(workspace.settings.database_path) as connection:
        connection.execute("UPDATE answer_bank SET approved_by_user=0")
    with pytest.raises(ValueError, match="sources changed"):
        workspace.synthesize(answer["run_id"], Event())


def test_populated_v9_upgrade_preserves_history(tmp_path):
    path = tmp_path / "legacy.sqlite3"
    with connect_database(path) as connection:
        for migration in sorted(MIGRATIONS_DIRECTORY.glob("*.sql"))[:9]:
            _execute_migration(connection, migration.read_text(encoding="utf-8"))
        connection.execute("PRAGMA user_version=9")
        connection.execute("INSERT INTO agent_runs VALUES('old','old question',1)")
        connection.execute(
            "INSERT INTO tool_calls(run_id,tool,args_json) VALUES('old','get_job','{}')"
        )
        connection.commit()
        migrate_database(connection)
        assert connection.execute("SELECT question,status FROM agent_runs").fetchone()[:] == (
            "old question",
            "legacy",
        )
        assert connection.execute("PRAGMA foreign_key_check").fetchone() is None
    workspace = Workspace(Settings(data_dir=tmp_path, database_path=path))
    assert workspace.jobs("", 10) == []


def test_get_rejects_old_schema_without_migration(tmp_path):
    path = tmp_path / "old.sqlite3"
    with connect_database(path) as connection:
        connection.execute("PRAGMA user_version=9")
    workspace = Workspace(Settings(database_path=path))
    with pytest.raises(ValueError, match="upgrade"):
        workspace.jobs("", 10)
    with connect_database(path) as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 9


def test_agent_draft_callback_persists_and_returns_same_checked_fact(workspace):
    workspace.generator_factory = lambda: Generator(
        [
            '{"action":"tool","tool":"draft_document","arguments":{"job_id":"J1","kind":"cv_bullet"}}',
            '{"evidence_ids":["EV-001"]}',
            '{"action":"final","call":0,"selection":"records"}',
        ]
    )
    result = workspace.ask("Prepare a CV bullet for J1")
    assert result["status"] == "answered"
    assert result["value"] == [
        {"id": "EV-001", "text": "Synthetic project.\nBuilt a Python model."}
    ]
    assert workspace.drafts()[0]["owner_review_required"] is True
    with connect_database(workspace.settings.database_path) as connection:
        assert connection.execute("SELECT tool FROM tool_calls").fetchone()[0] == "draft_document"


def test_digest_escapes_markup_and_markdown(workspace):
    with connect_database(workspace.settings.database_path) as connection:
        connection.execute("UPDATE jobs SET title='![image](https://external.test/x) <script>'")
    digest = workspace.digest()
    assert "![image]" not in digest
    assert "<script>" not in digest
    assert "\\!\\[image\\]" in digest


def test_no_exact_bank_match_cannot_reuse_other_approved_answer(workspace):
    with connect_database(workspace.settings.database_path) as connection:
        connection.execute(
            "INSERT INTO answer_bank VALUES('Work authorization','Approved synthetic answer',1,1)"
        )
    assert workspace.draft(1, "short_answer", "Describe your visa status")["status"] == "refused"
