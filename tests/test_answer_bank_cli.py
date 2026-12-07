"""Keep explicit answer editing and approval separate from model requests."""

import json

import pytest
from typer.testing import CliRunner

from jobcopilot.apply.answer_bank import LocalAnswerBank
from jobcopilot.cli import app
from jobcopilot.config import Settings
from jobcopilot.db import connect_database, migrate_database

QUESTION = "May the fictional workshop display the mock sample?"
ANSWER = "  Display the fictional Paper Moon only.\n"


@pytest.fixture
def setup(tmp_path):
    root = tmp_path / "private"
    root.mkdir()
    settings = Settings(data_dir=root)
    with connect_database(settings.database_path) as connection:
        migrate_database(connection)
    config = root / "config.toml"
    config.write_text("", encoding="utf-8", newline="\n")
    answer = root / "answer.txt"
    answer.write_text(ANSWER, encoding="utf-8", newline="\n")
    return settings, config, answer


def invoke(config, *arguments):
    return CliRunner().invoke(app, ["answers", *arguments, "--config", str(config)])


def test_save_starts_pending_without_echoing_private_text(setup):
    settings, config, answer = setup
    result = invoke(config, "save", QUESTION, "--answer-file", str(answer), "--legal")
    assert result.exit_code == 0, result.output
    metadata = json.loads(result.stdout)
    assert metadata["approved_by_user"] is False and metadata["is_legal"] is True
    assert not {"answer", "value", "fingerprint"}.intersection(metadata)
    assert ANSWER.strip() not in result.output
    assert LocalAnswerBank(settings).get(QUESTION, include_answer=True).answer == ANSWER


def test_approval_is_explicit_and_rejects_stale_content(setup):
    settings, config, _ = setup
    bank = LocalAnswerBank(settings)
    original = bank.save(QUESTION, ANSWER, is_legal=True)
    bank.save(QUESTION, "Fictional revised answer", is_legal=True)
    failed = invoke(config, "approve", QUESTION, "--fingerprint", original.fingerprint)
    assert failed.exit_code == 2 and "Fictional revised answer" not in failed.output
    current = bank.get(QUESTION)
    approved = invoke(config, "approve", QUESTION, "--fingerprint", current.fingerprint)
    assert approved.exit_code == 0, approved.output
    assert json.loads(approved.stdout)["approved_by_user"] is True


def test_default_show_and_list_hide_text_and_explicit_show_reveals_it(setup):
    settings, config, _ = setup
    LocalAnswerBank(settings).save(QUESTION, ANSWER, is_legal=False)
    for arguments in (("show", QUESTION), ("list",)):
        result = invoke(config, *arguments)
        assert result.exit_code == 0, result.output
        assert ANSWER.strip() not in result.output
        records = json.loads(result.stdout)
        records = records if isinstance(records, list) else [records]
        assert all(not {"answer", "value", "fingerprint"}.intersection(row) for row in records)
    shown = invoke(config, "show", QUESTION, "--include-answer")
    assert shown.exit_code == 0, shown.output
    assert json.loads(shown.stdout)["answer"] == ANSWER
    assert json.loads(shown.stdout)["fingerprint"]


def test_withdrawal_preserves_the_written_answer(setup):
    settings, config, _ = setup
    bank = LocalAnswerBank(settings)
    item = bank.save(QUESTION, ANSWER, is_legal=True)
    bank.approve(QUESTION, fingerprint=item.fingerprint)
    result = invoke(config, "withdraw", QUESTION)
    assert result.exit_code == 0 and "answer" not in json.loads(result.stdout)
    current = bank.get(QUESTION, include_answer=True)
    assert not current.approved_by_user and current.answer == ANSWER


@pytest.mark.parametrize("kind", ["outside", "symlink", "oversized"])
def test_answer_file_boundary_rejects_before_writing(setup, tmp_path, kind):
    settings, config, answer = setup
    if kind == "outside":
        answer = tmp_path / "outside.txt"
        answer.write_text(ANSWER, encoding="utf-8", newline="\n")
    elif kind == "symlink":
        alias = answer.with_name("alias.txt")
        alias.symlink_to(answer)
        answer = alias
    else:
        answer.write_bytes(b"x" * 100000)
    result = invoke(config, "save", QUESTION, "--answer-file", str(answer))
    assert result.exit_code == 2 and ANSWER.strip() not in result.output
    assert LocalAnswerBank(settings).list_entries() == ()


def test_checkbox_json_requires_an_explicit_choices_flag(setup):
    settings, config, answer = setup
    answer.write_text('["Paper Moon", "Café Sketch"]', encoding="utf-8", newline="\n")
    result = invoke(config, "save", QUESTION, "--answer-file", str(answer), "--choices")
    assert result.exit_code == 0, result.output
    saved = LocalAnswerBank(settings).get(QUESTION, include_answer=True)
    assert json.loads(saved.answer) == ["Paper Moon", "Café Sketch"]
    assert not saved.approved_by_user


def test_missing_storage_is_not_created(tmp_path):
    config = tmp_path / "config.toml"
    config.write_text("", encoding="utf-8", newline="\n")
    answer = tmp_path / "answer.txt"
    answer.write_text(ANSWER, encoding="utf-8", newline="\n")
    result = invoke(config, "save", QUESTION, "--answer-file", str(answer))
    assert result.exit_code == 2 and not (tmp_path / "jobcopilot.sqlite3").exists()


def test_deeply_nested_choice_file_has_a_redacted_failure(setup):
    settings, config, answer = setup
    private_text = "Fictional private review phrase"
    answer.write_text(
        "[" * 10000 + json.dumps(private_text) + "]" * 10000, encoding="utf-8", newline="\n"
    )
    result = invoke(config, "save", QUESTION, "--answer-file", str(answer), "--choices")
    assert result.exit_code == 2
    assert result.exception is not None and not isinstance(result.exception, RecursionError)
    assert private_text not in result.output and "Traceback" not in result.output
    assert LocalAnswerBank(settings).list_entries() == ()


def test_ancestor_symlink_loop_has_a_redacted_failure(setup):
    settings, config, _ = setup
    first = settings.data_dir / "first"
    second = settings.data_dir / "second"
    first.symlink_to(second, target_is_directory=True)
    second.symlink_to(first, target_is_directory=True)
    result = invoke(config, "save", QUESTION, "--answer-file", str(first / "answer.txt"))
    assert result.exit_code == 2
    assert "Traceback" not in result.output and str(first) not in result.output
    assert LocalAnswerBank(settings).list_entries() == ()
