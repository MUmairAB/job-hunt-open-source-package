"""Edit and approve exact answers through explicit local owner controls."""

import hashlib
import json
import re
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Literal

from jobcopilot.apply.schema import AnswerValue
from jobcopilot.config import Settings
from jobcopilot.db import connect_database, get_database_version, latest_schema_version

MAX_QUESTION_LENGTH = 4000
MAX_ANSWER_LENGTH = 16384
MAX_CHECKBOX_CHOICES = 200
AnswerKind = Literal["scalar", "choices"]
_ENTRY_QUERY = (
    "SELECT bank.question_pattern, bank.answer, bank.is_legal, bank.approved_by_user, "
    "metadata.answer_kind, metadata.content_fingerprint FROM answer_bank AS bank "
    "LEFT JOIN answer_bank_metadata AS metadata USING (question_pattern)"
)


class AnswerBankError(ValueError):
    """Report an answer-bank failure without exposing private input."""


@dataclass(frozen=True)
class AnswerBankRecord:
    """Describe an exact stored entry, with text available on an explicit read."""

    question: str
    answer_kind: AnswerKind | None
    fingerprint: str | None = field(repr=False)
    is_legal: bool
    approved_by_user: bool
    answer: str | None = field(default=None, repr=False)
    value: AnswerValue | None = field(default=None, repr=False)


def _validate_text(value: object, maximum: int, error: str, *, nonblank: bool = False) -> str:
    if (
        not isinstance(value, str)
        or len(value) > maximum
        or "\x00" in value
        or (nonblank and not value.strip())
    ):
        raise AnswerBankError(error)
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise AnswerBankError(error) from None
    return value


def _encode_answer(answer: AnswerValue) -> tuple[AnswerKind, str]:
    kind: AnswerKind = "scalar"
    if isinstance(answer, tuple):
        kind = "choices"
        if len(answer) > MAX_CHECKBOX_CHOICES:
            raise AnswerBankError("invalid_answer")
        choices = tuple(
            _validate_text(choice, MAX_ANSWER_LENGTH, "invalid_answer", nonblank=True)
            for choice in answer
        )
        if len(set(choices)) != len(choices):
            raise AnswerBankError("invalid_answer")
        answer = json.dumps(choices, ensure_ascii=False, separators=(",", ":"))
    return kind, _validate_text(answer, MAX_ANSWER_LENGTH, "invalid_answer")


def _content_fingerprint(question: str, answer: str, is_legal: bool, kind: AnswerKind) -> str:
    content = json.dumps(
        (question, answer, is_legal, kind), ensure_ascii=False, separators=(",", ":")
    )
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def _json_array(answer: str) -> list[object] | None:
    if not answer.lstrip().startswith("["):
        return None
    try:
        # Numbers cannot be checkbox choices, so their size need not affect array detection.
        decoded = json.loads(answer, parse_int=lambda _: None)
    except ValueError:
        return None
    return decoded if isinstance(decoded, list) else None


def _read_kind_and_value(
    question: str, answer: str, is_legal: bool, kind: object, fingerprint: object
) -> tuple[AnswerKind | None, AnswerValue | None]:
    if kind == "scalar" and fingerprint == _content_fingerprint(
        question, answer, is_legal, "scalar"
    ):
        return "scalar", answer
    if kind == "choices" and fingerprint == _content_fingerprint(
        question, answer, is_legal, "choices"
    ):
        try:
            choices = _json_array(answer)
        except RecursionError:
            return None, None
        if choices is not None and all(isinstance(choice, str) for choice in choices):
            return "choices", tuple(choice for choice in choices if isinstance(choice, str))
    if kind is None and fingerprint is None:
        # Legacy arrays could be text or selections. Only a deliberate save can classify them.
        try:
            if _json_array(answer) is None:
                return "scalar", answer
        except RecursionError:
            return None, None
    return None, None


def _from_row(row: sqlite3.Row, *, include_answer: bool = False) -> AnswerBankRecord:
    if any(
        type(row[flag]) is not int or row[flag] not in (0, 1)
        for flag in ("is_legal", "approved_by_user")
    ) or any(type(row[column]) is not str for column in ("question_pattern", "answer")):
        raise AnswerBankError("answer_bank_unavailable")
    question, answer, is_legal = row["question_pattern"], row["answer"], bool(row["is_legal"])
    kind, value = _read_kind_and_value(
        question, answer, is_legal, row["answer_kind"], row["content_fingerprint"]
    )
    return AnswerBankRecord(
        question=question,
        answer_kind=kind,
        fingerprint=_content_fingerprint(question, answer, is_legal, kind) if kind else None,
        is_legal=is_legal,
        approved_by_user=kind is not None and bool(row["approved_by_user"]),
        answer=answer if include_answer else None,
        value=value if include_answer else None,
    )


def _find(connection: sqlite3.Connection, question: str) -> sqlite3.Row | None:
    row: sqlite3.Row | None = connection.execute(
        _ENTRY_QUERY + " WHERE bank.question_pattern = ?",
        (question,),
    ).fetchone()
    return row


def _require_row(connection: sqlite3.Connection, question: str) -> sqlite3.Row:
    row = _find(connection, question)
    if row is None:
        raise AnswerBankError("answer_not_found")
    return row


def _save_metadata(
    connection: sqlite3.Connection, question: str, kind: AnswerKind, fingerprint: str
) -> None:
    connection.execute(
        "INSERT INTO answer_bank_metadata(question_pattern, answer_kind, content_fingerprint) "
        "VALUES (?, ?, ?) ON CONFLICT(question_pattern) DO UPDATE SET "
        "answer_kind = excluded.answer_kind, content_fingerprint = excluded.content_fingerprint",
        (question, kind, fingerprint),
    )


def read_answer_record(
    connection: sqlite3.Connection, question: str, *, include_answer: bool = False
) -> AnswerBankRecord | None:
    """Read the effective answer and approval in the caller's current database snapshot."""
    row = _find(connection, question)
    return _from_row(row, include_answer=include_answer) if row is not None else None


def read_approved_scalar_attestation(connection: sqlite3.Connection, question: str) -> str | None:
    """Read approved legal text for an exact question."""
    record = read_answer_record(connection, question, include_answer=True)
    if record is not None and record.approved_by_user and record.is_legal:
        return record.answer if record.answer_kind == "scalar" else None
    return None


class LocalAnswerBank:
    """Use the configured workspace database for explicit local answer controls."""

    def __init__(self, settings: Settings) -> None:
        self._database_path: Path = settings.database_path

    @contextmanager
    def _connection(self, *, write: bool = False) -> Iterator[sqlite3.Connection]:
        try:
            with (
                closing(
                    connect_database(self._database_path, read_only=not write, must_exist=True)
                ) as connection,
                connection,
            ):
                # Serialize the approval comparison and update against concurrent edits.
                connection.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                if get_database_version(connection) != latest_schema_version():
                    raise AnswerBankError("schema_unavailable")
                yield connection
        except (OSError, sqlite3.Error):
            raise AnswerBankError("answer_bank_unavailable") from None

    def save(
        self,
        question: str,
        answer: AnswerValue,
        *,
        is_legal: bool,
        replaces_question: str | None = None,
    ) -> AnswerBankRecord:
        """Save exact text or ordered checkbox choices, clearing approval on changes."""
        question = _validate_text(question, MAX_QUESTION_LENGTH, "invalid_question", nonblank=True)
        if type(is_legal) is not bool:
            raise AnswerBankError("invalid_flag")
        kind, stored_answer = _encode_answer(answer)
        fingerprint = _content_fingerprint(question, stored_answer, is_legal, kind)
        previous = (
            question
            if replaces_question is None
            else _validate_text(
                replaces_question, MAX_QUESTION_LENGTH, "invalid_question", nonblank=True
            )
        )
        with self._connection(write=True) as connection:
            row = (
                _find(connection, previous)
                if replaces_question is None
                else _require_row(connection, previous)
            )
            if row is None:
                connection.execute(
                    "INSERT INTO answer_bank(question_pattern, answer, is_legal, approved_by_user) "
                    "VALUES (?, ?, ?, 0)",
                    (question, stored_answer, is_legal),
                )
            else:
                current = _from_row(row)
                if current.fingerprint == fingerprint:
                    if row["answer_kind"] is None:
                        _save_metadata(connection, question, kind, fingerprint)
                    return current
                if question != previous and _find(connection, question) is not None:
                    raise AnswerBankError("answer_question_exists")
                connection.execute(
                    "UPDATE answer_bank SET question_pattern = ?, answer = ?, is_legal = ?, "
                    "approved_by_user = 0 WHERE question_pattern = ?",
                    (question, stored_answer, is_legal, previous),
                )
            _save_metadata(connection, question, kind, fingerprint)
        return AnswerBankRecord(question, kind, fingerprint, is_legal, False)

    def approve(self, question: str, *, fingerprint: str) -> AnswerBankRecord:
        """Approve the exact current content identified by the provided fingerprint."""
        question = _validate_text(question, MAX_QUESTION_LENGTH, "invalid_question", nonblank=True)
        if not isinstance(fingerprint, str) or not re.fullmatch(r"[0-9a-f]{64}", fingerprint):
            raise AnswerBankError("invalid_fingerprint")
        with self._connection(write=True) as connection:
            row = _require_row(connection, question)
            current = _from_row(row)
            if current.answer_kind is None:
                raise AnswerBankError("answer_review_required")
            if current.fingerprint != fingerprint:
                raise AnswerBankError("answer_content_changed")
            if row["answer_kind"] is None:
                _save_metadata(connection, question, current.answer_kind, fingerprint)
            if not current.approved_by_user:
                connection.execute(
                    "UPDATE answer_bank SET approved_by_user = 1 WHERE question_pattern = ?",
                    (question,),
                )
        return replace(current, approved_by_user=True)

    def withdraw(self, question: str) -> AnswerBankRecord:
        """Clear approval while preserving the stored question, answer and classification."""
        question = _validate_text(question, MAX_QUESTION_LENGTH, "invalid_question", nonblank=True)
        with self._connection(write=True) as connection:
            row = _require_row(connection, question)
            current = _from_row(row)
            if row["approved_by_user"]:
                connection.execute(
                    "UPDATE answer_bank SET approved_by_user = 0 WHERE question_pattern = ?",
                    (question,),
                )
        return replace(current, approved_by_user=False)

    def get(self, question: str, *, include_answer: bool = False) -> AnswerBankRecord:
        """Read one exact entry and optionally reveal its privately stored text."""
        question = _validate_text(question, MAX_QUESTION_LENGTH, "invalid_question", nonblank=True)
        if type(include_answer) is not bool:
            raise AnswerBankError("invalid_flag")
        with self._connection() as connection:
            record = read_answer_record(connection, question, include_answer=include_answer)
            if record is None:
                raise AnswerBankError("answer_not_found")
            return record

    def list_entries(self) -> tuple[AnswerBankRecord, ...]:
        """List entry metadata ordered by exact question."""
        with self._connection() as connection:
            return tuple(
                _from_row(row)
                for row in connection.execute(_ENTRY_QUERY + " ORDER BY bank.question_pattern")
            )
