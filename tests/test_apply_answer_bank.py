"""Exercise local answer-bank controls with fictional content and temporary SQLite."""

import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from threading import Event

import pytest

from jobcopilot.agent import SQLiteToolContext, ToolRegistry
from jobcopilot.apply import answer_bank
from jobcopilot.apply.answer_bank import AnswerBankError, LocalAnswerBank
from jobcopilot.config import Settings
from jobcopilot.db import (
    connect_database,
    database,
    get_database_version,
    latest_schema_version,
    migrate_database,
)

REFERENCE = json.loads(
    (Path(__file__).resolve().parents[1] / "eval/datasets/answer-bank.json").read_text(
        encoding="utf-8"
    )
)["examples"]
QUESTION = REFERENCE["question"]
ANSWER = REFERENCE["answer"]
REVISED_ANSWER = REFERENCE["revised_answer"]
NEW_QUESTION = REFERENCE["new_question"]


@pytest.fixture
def settings(tmp_path):
    settings = Settings(data_dir=tmp_path / "private")
    settings.data_dir.mkdir()
    with closing(connect_database(settings.database_path)) as connection:
        migrate_database(connection)
    return settings


@pytest.fixture
def bank(settings):
    return LocalAnswerBank(settings)


@pytest.fixture
def approved_entry(bank):
    prepared = bank.save(QUESTION, ANSWER, is_legal=True)
    return bank.approve(QUESTION, fingerprint=prepared.fingerprint)


@pytest.mark.parametrize("is_legal", (True, False))
def test_pending_insert(bank, is_legal):
    result = bank.save(QUESTION, ANSWER, is_legal=is_legal)
    assert result.is_legal is is_legal
    assert result.approved_by_user is False
    assert bank.get(QUESTION) == result


def test_verbatim_text(bank):
    bank.save(QUESTION, ANSWER, is_legal=True)
    displayed = bank.get(QUESTION, include_answer=True)
    assert displayed.question == QUESTION
    assert displayed.answer == ANSWER


@pytest.mark.parametrize("variant", (QUESTION.lower(), QUESTION.split("\n")[1], QUESTION + " "))
def test_exact_question(bank, variant):
    bank.save(QUESTION, ANSWER, is_legal=True)
    with pytest.raises(AnswerBankError, match="^answer_not_found$"):
        bank.get(variant)


def test_approve_current(bank, settings):
    review = bank.save(QUESTION, ANSWER, is_legal=True)
    with closing(connect_database(settings.database_path, read_only=True)) as connection:
        tools = ToolRegistry(SQLiteToolContext(connection))
        assert tools.approved_attestation(QUESTION) is None
        before = tools.source_fingerprint()
        approval = bank.approve(QUESTION, fingerprint=review.fingerprint)
        assert approval.approved_by_user
        assert approval.fingerprint == review.fingerprint
        assert tools.source_fingerprint() != before
        assert tools.approved_attestation(QUESTION) == ANSWER


def test_approve_stale(bank):
    original = bank.save(QUESTION, ANSWER, is_legal=True)
    bank.save(QUESTION, REVISED_ANSWER, is_legal=True)
    with pytest.raises(AnswerBankError, match="^answer_content_changed$"):
        bank.approve(QUESTION, fingerprint=original.fingerprint)
    assert bank.get(QUESTION).approved_by_user is False


def test_approve_other(bank):
    first = bank.save(QUESTION, ANSWER, is_legal=True)
    bank.save(NEW_QUESTION, ANSWER, is_legal=True)
    with pytest.raises(AnswerBankError, match="^answer_content_changed$"):
        bank.approve(NEW_QUESTION, fingerprint=first.fingerprint)
    assert bank.get(NEW_QUESTION).approved_by_user is False


def test_answer_edit(bank, approved_entry):
    updated = bank.save(QUESTION, REVISED_ANSWER, is_legal=True)
    assert updated.fingerprint != approved_entry.fingerprint
    assert updated.approved_by_user is False
    assert bank.get(QUESTION, include_answer=True).answer == REVISED_ANSWER


def test_legal_edit(bank, approved_entry):
    updated = bank.save(QUESTION, ANSWER, is_legal=False)
    assert updated.fingerprint != approved_entry.fingerprint
    assert updated.approved_by_user is False
    assert updated.is_legal is False
    with pytest.raises(AnswerBankError, match="^answer_content_changed$"):
        bank.approve(QUESTION, fingerprint=approved_entry.fingerprint)


def test_question_edit(bank, approved_entry):
    renamed = bank.save(NEW_QUESTION, ANSWER, is_legal=True, replaces_question=QUESTION)
    assert renamed.fingerprint != approved_entry.fingerprint
    assert renamed.approved_by_user is False
    with pytest.raises(AnswerBankError, match="^answer_not_found$"):
        bank.get(QUESTION)
    stored = bank.get(NEW_QUESTION, include_answer=True)
    assert stored.answer == stored.value == ANSWER


def test_rename_collision(bank, approved_entry):
    occupied = bank.save(NEW_QUESTION, REVISED_ANSWER, is_legal=False)
    with pytest.raises(AnswerBankError, match="^answer_question_exists$"):
        bank.save(NEW_QUESTION, ANSWER, is_legal=True, replaces_question=QUESTION)
    assert bank.get(QUESTION) == approved_entry
    assert bank.get(NEW_QUESTION) == occupied


def test_unchanged_save(bank, approved_entry, settings):
    with closing(connect_database(settings.database_path)) as connection:
        connection.executescript(
            "CREATE TRIGGER prevent_noop_update BEFORE UPDATE ON answer_bank "
            "BEGIN SELECT RAISE(ABORT, 'unexpected bank update'); END;"
            "CREATE TRIGGER prevent_noop_insert BEFORE INSERT ON answer_bank "
            "BEGIN SELECT RAISE(ABORT, 'unexpected bank insert'); END;"
            "CREATE TRIGGER prevent_noop_delete BEFORE DELETE ON answer_bank "
            "BEGIN SELECT RAISE(ABORT, 'unexpected bank delete'); END;"
        )
    assert bank.save(QUESTION, ANSWER, is_legal=True) == approved_entry


def test_withdraw(bank, approved_entry, settings):
    with closing(connect_database(settings.database_path, read_only=True)) as connection:
        tools = ToolRegistry(SQLiteToolContext(connection))
        before = tools.source_fingerprint()
        assert tools.approved_attestation(QUESTION) == ANSWER
        withdrawn = bank.withdraw(QUESTION)
        assert withdrawn.approved_by_user is False
        assert withdrawn.is_legal is True
        assert withdrawn.fingerprint == approved_entry.fingerprint
        assert bank.get(QUESTION, include_answer=True).answer == ANSWER
        assert tools.source_fingerprint() != before
        assert tools.approved_attestation(QUESTION) is None


def test_redacted_metadata(bank):
    prepared = bank.save(QUESTION, ANSWER, is_legal=True)
    approved = bank.approve(QUESTION, fingerprint=prepared.fingerprint)
    assert approved == bank.get(QUESTION)
    assert bank.list_entries() == (approved,)
    withdrawn = bank.withdraw(QUESTION)
    for result in (prepared, approved, withdrawn):
        assert result.answer is None
        assert "mock sample" not in repr(result)
        assert result.fingerprint not in repr(result)
    explicit = bank.get(QUESTION, include_answer=True)
    assert explicit.answer == ANSWER
    assert "mock sample" not in repr(explicit)


def test_checkbox(bank):
    question = REFERENCE["checkbox_question"]
    choices = REFERENCE["checkbox_answer"]
    bank.save(question, tuple(choices), is_legal=False)
    stored = bank.get(question, include_answer=True)
    assert stored.answer_kind == "choices"
    assert stored.value == tuple(choices)
    assert json.loads(stored.answer) == choices

    literal = '  ["Café Sketch"]  '
    bank.save(question, literal, is_legal=False)
    stored = bank.get(question, include_answer=True)
    assert stored.answer_kind == "scalar"
    assert stored.answer == stored.value == literal


@pytest.mark.parametrize(
    ("question", "answer", "error"),
    (
        ("", ANSWER, "invalid_question"),
        (" \n\t", ANSWER, "invalid_question"),
        ("q" * (answer_bank.MAX_QUESTION_LENGTH + 1), ANSWER, "invalid_question"),
        (42, ANSWER, "invalid_question"),
        (QUESTION, 42, "invalid_answer"),
        (QUESTION, "a" * (answer_bank.MAX_ANSWER_LENGTH + 1), "invalid_answer"),
        (QUESTION, "answer\x00text", "invalid_answer"),
        (QUESTION, "\ud800", "invalid_answer"),
        (QUESTION, ("Café Sketch", "Café Sketch"), "invalid_answer"),
        (QUESTION, ("Café Sketch", 42), "invalid_answer"),
        (QUESTION, (" \n",), "invalid_answer"),
        (QUESTION, tuple(str(index) for index in range(201)), "invalid_answer"),
    ),
)
def test_input_bounds(bank, question, answer, error):
    with pytest.raises(AnswerBankError, match=f"^{error}$"):
        bank.save(question, answer, is_legal=True)
    assert bank.list_entries() == ()


@pytest.mark.parametrize("value", (0, 1, "true", None))
def test_strict_flags(bank, value):
    with pytest.raises(AnswerBankError, match="^invalid_flag$"):
        bank.save(QUESTION, ANSWER, is_legal=value)
    bank.save(QUESTION, ANSWER, is_legal=True)
    with pytest.raises(AnswerBankError, match="^invalid_flag$"):
        bank.get(QUESTION, include_answer=value)


def test_missing_storage(tmp_path):
    settings = Settings(data_dir=tmp_path / "missing")
    bank = LocalAnswerBank(settings)
    with pytest.raises(AnswerBankError, match="^answer_bank_unavailable$"):
        bank.list_entries()
    with pytest.raises(AnswerBankError, match="^answer_bank_unavailable$"):
        bank.save(QUESTION, ANSWER, is_legal=True)
    assert not settings.data_dir.exists()


@pytest.mark.parametrize("offset", (-1, 1))
def test_schema_mismatch(settings, bank, offset):
    version = latest_schema_version() + offset
    with closing(connect_database(settings.database_path)) as connection:
        connection.execute(f"PRAGMA user_version={version}")
        with pytest.raises(AnswerBankError, match="^schema_unavailable$"):
            bank.list_entries()
        with pytest.raises(AnswerBankError, match="^schema_unavailable$"):
            bank.save(QUESTION, ANSWER, is_legal=True)
        assert get_database_version(connection) == version
        assert list(connection.execute("SELECT * FROM answer_bank")) == []


def test_persisted_compatibility(settings, bank):
    with closing(connect_database(settings.database_path)) as connection, connection:
        connection.executemany(
            "INSERT INTO answer_bank VALUES (?, ?, ?, ?)",
            ((QUESTION, ANSWER, 1, 1), (NEW_QUESTION, REVISED_ANSWER, 0, 0)),
        )
    old = bank.get(QUESTION, include_answer=True)
    assert old.approved_by_user and old.is_legal and old.answer == ANSWER
    unapproved = bank.get(NEW_QUESTION, include_answer=True)
    assert unapproved.approved_by_user is False
    assert unapproved.answer == REVISED_ANSWER
    bank.approve(NEW_QUESTION, fingerprint=unapproved.fingerprint)
    assert bank.get(QUESTION, include_answer=True) == old


def test_version_eleven_upgrade_requires_explicit_kind_for_legacy_array(tmp_path, monkeypatch):
    settings = Settings(data_dir=tmp_path)
    old_migrations = tmp_path / "version-eleven-migrations"
    old_migrations.mkdir()
    for migration in database.MIGRATIONS_DIRECTORY.glob("[0-9]*.sql"):
        if int(migration.name.split("_", 1)[0]) <= 11:
            (old_migrations / migration.name).write_bytes(migration.read_bytes())
    array = '["Email"]'
    with closing(connect_database(settings.database_path)) as connection:
        with monkeypatch.context() as patch:
            patch.setattr(database, "MIGRATIONS_DIRECTORY", old_migrations)
            assert migrate_database(connection) == 11
        with connection:
            connection.executemany(
                "INSERT INTO answer_bank VALUES (?, ?, 1, 1)",
                ((QUESTION, array), (NEW_QUESTION, ANSWER)),
            )
        assert migrate_database(connection) == latest_schema_version()
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
        assert connection.execute("SELECT count(*) FROM answer_bank").fetchone()[0] == 2
        bank = LocalAnswerBank(settings)
        tools = ToolRegistry(SQLiteToolContext(connection))
        migrated = bank.get(QUESTION, include_answer=True)
        assert migrated.answer == array and migrated.is_legal
        assert migrated.answer_kind is migrated.fingerprint is migrated.value is None
        assert migrated.approved_by_user is False
        assert tools.approved_attestation(QUESTION) is None
        assert tools.approved_attestation(NEW_QUESTION) == ANSWER
        with pytest.raises(AnswerBankError, match="^answer_review_required$"):
            bank.approve(QUESTION, fingerprint="a" * 64)
        bank.withdraw(QUESTION)
        assert (
            connection.execute(
                "SELECT approved_by_user FROM answer_bank WHERE question_pattern = ?", (QUESTION,)
            ).fetchone()[0]
            == 0
        )

        choices = bank.save(QUESTION, ("Email",), is_legal=True)
        assert choices.answer_kind == "choices" and not choices.approved_by_user
        bank.approve(QUESTION, fingerprint=choices.fingerprint)
        assert tools.approved_attestation(QUESTION) is None

        scalar = bank.save(QUESTION, array, is_legal=True)
        assert scalar.answer_kind == "scalar" and not scalar.approved_by_user
        assert scalar.fingerprint != choices.fingerprint
        with pytest.raises(AnswerBankError, match="^answer_content_changed$"):
            bank.approve(QUESTION, fingerprint=choices.fingerprint)
        bank.approve(QUESTION, fingerprint=scalar.fingerprint)
        assert tools.approved_attestation(QUESTION) == array


@pytest.mark.parametrize(
    "update",
    (
        "UPDATE answer_bank SET answer = 'changed synthetic value'",
        "UPDATE answer_bank SET is_legal = 0",
        "UPDATE answer_bank SET question_pattern = 'changed synthetic question'",
        "UPDATE answer_bank_metadata SET answer_kind = 'choices'",
        "UPDATE answer_bank_metadata SET content_fingerprint = lower(hex(zeroblob(32)))",
    ),
)
def test_mismatched_metadata_clears_effective_approval(bank, settings, approved_entry, update):
    with closing(connect_database(settings.database_path)) as connection, connection:
        tools = ToolRegistry(SQLiteToolContext(connection))
        before = tools.source_fingerprint()
        connection.execute(update)
        assert tools.source_fingerprint() != before
    (record,) = bank.list_entries()
    assert not record.approved_by_user
    assert record.answer_kind is record.fingerprint is None
    bank.withdraw(record.question)
    with closing(connect_database(settings.database_path)) as connection:
        assert connection.execute("SELECT approved_by_user FROM answer_bank").fetchone()[0] == 0


@pytest.mark.parametrize("array", ("[" * 2000 + "0" + "]" * 2000, "[" + "1" * 5000 + "]"))
def test_legacy_array_decoding_limits_cannot_make_the_answer_scalar(bank, settings, array):
    with closing(connect_database(settings.database_path)) as connection, connection:
        connection.execute("INSERT INTO answer_bank VALUES (?, ?, 1, 1)", (QUESTION, array))
    record = bank.get(QUESTION, include_answer=True)
    assert record.answer == array
    assert record.answer_kind is None and not record.approved_by_user


@pytest.mark.parametrize("edit_answer", (False, True))
def test_losing_metadata_cannot_revive_approval(bank, settings, approved_entry, edit_answer):
    with closing(connect_database(settings.database_path)) as connection, connection:
        if edit_answer:
            connection.execute(
                "UPDATE answer_bank SET answer = ? WHERE question_pattern = ?",
                (REVISED_ANSWER, QUESTION),
            )
            assert (
                ToolRegistry(SQLiteToolContext(connection)).approved_attestation(QUESTION) is None
            )
        connection.execute(
            "DELETE FROM answer_bank_metadata WHERE question_pattern = ?", (QUESTION,)
        )
    current = bank.get(QUESTION, include_answer=True)
    assert not current.approved_by_user
    assert current.answer == (REVISED_ANSWER if edit_answer else ANSWER)
    with closing(connect_database(settings.database_path)) as connection:
        assert ToolRegistry(SQLiteToolContext(connection)).approved_attestation(QUESTION) is None


def test_concurrent_edit(settings, bank, monkeypatch):
    revised = bank.save(QUESTION, REVISED_ANSWER, is_legal=True)
    prepared = bank.save(QUESTION, ANSWER, is_legal=True)
    approval_waiting = Event()

    def observe_approval(*args, **kwargs):
        connection = connect_database(*args, **kwargs)

        def observe_write_lock(statement):
            if statement == "BEGIN IMMEDIATE":
                approval_waiting.set()

        connection.set_trace_callback(observe_write_lock)
        return connection

    monkeypatch.setattr(answer_bank, "connect_database", observe_approval)
    with ThreadPoolExecutor(max_workers=1) as executor:
        with closing(connect_database(settings.database_path)) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute(
                "UPDATE answer_bank SET answer = ?, approved_by_user = 0 "
                "WHERE question_pattern = ?",
                (REVISED_ANSWER, QUESTION),
            )
            connection.execute(
                "UPDATE answer_bank_metadata SET content_fingerprint = ? "
                "WHERE question_pattern = ?",
                (revised.fingerprint, QUESTION),
            )
            approval = executor.submit(bank.approve, QUESTION, fingerprint=prepared.fingerprint)
            assert approval_waiting.wait(timeout=2)
        with pytest.raises(AnswerBankError, match="^answer_content_changed$"):
            approval.result(timeout=5)
    current = bank.get(QUESTION, include_answer=True)
    assert current.answer == REVISED_ANSWER
    assert current.approved_by_user is False
