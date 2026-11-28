"""Reconstruct current application observations without modifying the workspace."""

import hashlib
import json
import os
import sqlite3
from collections.abc import Callable, Mapping
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from jobcopilot.agent import SQLiteToolContext, ToolRegistry
from jobcopilot.apply.browser import MAX_UPLOAD_BYTES, SyntheticUpload
from jobcopilot.apply.controller import SavedApplicationState
from jobcopilot.apply.schema import (
    AnswerBankEntry,
    AnswerBinding,
    ApplySettings,
    FormSnapshot,
    KillSwitchSnapshot,
    ReasonCode,
    TrustedSessionSnapshot,
)
from jobcopilot.apply.store import SQLiteApplicationLedger
from jobcopilot.apply.targets import resolve_apply_target
from jobcopilot.config import Settings
from jobcopilot.db import connect_database, get_database_version, latest_schema_version
from jobcopilot.draft.citation_check import render_evidence
from jobcopilot.draft.schema import DraftEvidence
from jobcopilot.graph.skills import build_graph
from jobcopilot.match.facts import extractor_versions, load_job_facts
from jobcopilot.match.scorer import rank_jobs


class ApplicationStateError(ValueError):
    """Refuse an unavailable local observation without exposing its contents."""


@dataclass(frozen=True)
class ReviewedUpload:
    """Bind a privately selected upload to its explicitly reviewed bytes."""

    path: Path
    sha256: str

    def read(self, private_root: Path) -> SyntheticUpload:
        if self.path.is_symlink():
            raise ApplicationStateError("upload_unavailable")
        root = private_root.resolve(strict=True)
        path = self.path.resolve(strict=True)
        if (
            not path.is_relative_to(root)
            or not path.is_file()
            or path.stat().st_size > MAX_UPLOAD_BYTES
        ):
            raise ApplicationStateError("upload_unavailable")
        with path.open("rb") as stream:
            content = stream.read(MAX_UPLOAD_BYTES + 1)
        if hashlib.sha256(content).hexdigest() != self.sha256:
            raise ApplicationStateError("upload_changed")
        media_type = {".txt": "text/plain", ".pdf": "application/pdf"}.get(path.suffix.lower())
        if media_type is None:
            raise ApplicationStateError("upload_unavailable")
        return SyntheticUpload(path.name, content, media_type)


def _fingerprint(connection: sqlite3.Connection) -> str:
    digest = hashlib.sha256(
        ToolRegistry(SQLiteToolContext(connection)).source_fingerprint().encode()
    )
    # Include raw-only newer observations and receipt history that tools do not expose.
    for table in (
        "raw_postings",
        "job_sources",
        "application_events",
        "submissions",
        "application_attempts",
    ):
        digest.update(table.encode())
        for row in connection.execute(f"SELECT * FROM {table} ORDER BY rowid"):
            digest.update(json.dumps(tuple(row), ensure_ascii=False, allow_nan=False).encode())
            digest.update(b"\n")
    return digest.hexdigest()


def _kill_switch(root: Path, environment: Mapping[str, str]) -> KillSwitchSnapshot:
    try:
        directory = root.resolve(strict=True)
        if not directory.is_dir():
            raise OSError("The switch directory is unavailable")
        try:
            (directory / "STOP_APPLICATIONS").lstat()
            file_set = True
        except FileNotFoundError:
            if not directory.is_dir():
                raise OSError("The switch directory is unavailable") from None
            file_set = False
        return KillSwitchSnapshot(
            available=True, environment_set="JHC_KILL_SWITCH" in environment, file_set=file_set
        )
    except OSError:
        return KillSwitchSnapshot(available=False, environment_set=False, file_set=False)


def _bank(connection: sqlite3.Connection, form: FormSnapshot) -> tuple[AnswerBankEntry, ...]:
    entries = []
    for question in form.questions:
        exact = f"{question.context}\n{question.label}" if question.context else question.label
        row = connection.execute(
            "SELECT * FROM answer_bank WHERE question_pattern=?", (exact,)
        ).fetchone()
        if row is None:
            continue
        if any(
            type(row[key]) is not int or row[key] not in (0, 1)
            for key in ("is_legal", "approved_by_user")
        ):
            raise ApplicationStateError("invalid_bank_flags")
        answer = row["answer"]
        if question.kind == "checkbox":
            try:
                choices = json.loads(answer)
            except (TypeError, ValueError):
                raise ApplicationStateError("invalid_bank_value") from None
            if not isinstance(choices, list) or any(not isinstance(item, str) for item in choices):
                raise ApplicationStateError("invalid_bank_value")
            answer = tuple(choices)
        entries.append(
            AnswerBankEntry(
                id=hashlib.sha256(exact.encode()).hexdigest(),
                question=exact,
                value=answer,
                is_legal=bool(row["is_legal"]),
                approved_by_user=bool(row["approved_by_user"]),
            )
        )
    # Repeated question wording must remain ambiguous to the policy, not duplicate IDs.
    return tuple({entry.id: entry for entry in entries}.values())


class ApplicationStateReader:
    """Read fresh state for an explicitly selected saved-form exercise mode.

    Application code supplies the readers and reviewed file selections. A model
    or browser request cannot supply a callback or permission snapshot. No model,
    source transport, migration or workspace write is performed here.
    """

    def __init__(
        self,
        settings_reader: Callable[[], Settings],
        session_reader: Callable[[], TrustedSessionSnapshot],
        *,
        evidence_choices: Mapping[str, str] | None = None,
        uploads: Mapping[str, ReviewedUpload] | None = None,
        environment: Mapping[str, str] | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.settings_reader = settings_reader
        self.session_reader = session_reader
        self.evidence_choices = dict(evidence_choices or {})
        self.uploads = dict(uploads or {})
        self.environment = environment
        self.clock = clock

    def __call__(
        self, job_id: int, form: FormSnapshot, requested_mode: Literal["assisted", "auto"]
    ) -> SavedApplicationState:
        if requested_mode not in ("assisted", "auto"):
            raise ApplicationStateError("state_unavailable")
        settings = self.settings_reader()
        if not isinstance(settings, Settings) or type(job_id) is not int or job_id <= 0:
            raise ApplicationStateError("state_unavailable")
        application = ApplySettings(
            mode=settings.application.mode,
            daily_cap=settings.application.daily_cap,
            score_threshold=settings.application.score_threshold,
            allowed_domains=tuple(settings.application.allowed_domains),
        )
        session = TrustedSessionSnapshot.model_validate(self.session_reader())
        environment = self.environment if self.environment is not None else os.environ
        kill_switch = _kill_switch(settings.data_dir, environment)
        with closing(
            connect_database(settings.database_path, read_only=True, must_exist=True)
        ) as connection:
            connection.execute("PRAGMA query_only=ON")
            connection.execute("BEGIN")
            if get_database_version(connection) != latest_schema_version():
                raise ApplicationStateError("schema_unavailable")
            target = resolve_apply_target(connection, job_id)
            bank = _bank(connection, form)
            selected_ids = sorted(
                {
                    self.evidence_choices[question.id]
                    for question in form.questions
                    if question.id in self.evidence_choices
                }
            )
            placeholders = ",".join("?" for _ in selected_ids) or "NULL"
            evidence = tuple(
                DraftEvidence(
                    id=row["id"],
                    text=row["text"],
                    context=row["context"],
                    review_status=row["review_status"],
                    source_hash=hashlib.sha256(row["text"].encode()).hexdigest(),
                )
                for row in connection.execute(
                    f"SELECT * FROM evidence WHERE id IN ({placeholders}) ORDER BY id", selected_ids
                )
            )
            by_bank = {entry.question: entry for entry in bank}
            by_evidence = {entry.id: entry for entry in evidence}
            bindings = []
            for question in form.questions:
                exact = (
                    f"{question.context}\n{question.label}" if question.context else question.label
                )
                if (entry := by_bank.get(exact)) is not None:
                    bindings.append(
                        AnswerBinding(
                            question_id=question.id,
                            source="answer_bank",
                            source_id=entry.id,
                            value=entry.value,
                        )
                    )
                elif (
                    fact := by_evidence.get(self.evidence_choices.get(question.id, ""))
                ) is not None and fact.review_status == "confirmed":
                    bindings.append(
                        AnswerBinding(
                            question_id=question.id,
                            source="evidence",
                            source_id=fact.id,
                            value=render_evidence(fact),
                        )
                    )
            versions = extractor_versions(connection)
            version = settings.match.extractor_version
            if version is None and len(versions) > 1:
                raise ApplicationStateError("extractor_version_unavailable")
            facts = load_job_facts(
                connection, extractor_version=version or (versions[0] if versions else None)
            )
            matches = rank_jobs(
                facts, build_graph(connection, facts), settings.target, settings.match
            )
            match = next((match for match in matches if match.job_id == job_id), None)
            if match is None:
                raise ApplicationStateError("score_unavailable")
            budget = SQLiteApplicationLedger(
                connection, private_root=settings.data_dir, clock=self.clock
            ).read_transaction_snapshot(job_id, target)
            veto: ReasonCode | None = None
            if not budget.available:
                veto = "state_unavailable"
            elif budget.retry_blocked:
                veto = "review_required"
            elif requested_mode == "auto" and (
                budget.attempts_today is None or budget.attempts_today >= application.daily_cap
            ):
                veto = "daily_cap"
            fingerprint = _fingerprint(connection)
        uploads = tuple(
            (identity, upload.read(settings.data_dir)) for identity, upload in self.uploads.items()
        )
        return SavedApplicationState(
            job_id=job_id,
            apply_url=target,
            settings=application,
            bindings=tuple(bindings),
            current_bank=bank,
            current_evidence=evidence,
            score=match.score if match.passed_filters else None,
            source_fingerprint=fingerprint,
            session=session,
            kill_switch=kill_switch,
            uploads=uploads,
            veto=veto,
        )
