"""Run saved forms against current state and an isolated application ledger."""

import hashlib
import json
import os
import sqlite3
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from tempfile import mkdtemp
from types import TracebackType
from typing import Literal, Self

from pydantic import Field, ValidationError, field_validator

from jobcopilot.apply.browser import (
    FillValue,
    SavedBrowserError,
    SavedFixtureSession,
    SyntheticUpload,
)
from jobcopilot.apply.forms import FormInspectionError
from jobcopilot.apply.policy import evaluate_application, is_permitted_url
from jobcopilot.apply.schema import (
    AnswerBankEntry,
    AnswerBinding,
    ApplyDecision,
    ApplyRecord,
    ApplySettings,
    FormSnapshot,
    KillSwitchSnapshot,
    ReasonCode,
    TrustedApplyContext,
    TrustedLedgerSnapshot,
    TrustedSessionSnapshot,
)
from jobcopilot.apply.store import (
    AuditArtifacts,
    LedgerRefusal,
    Reservation,
    SQLiteApplicationLedger,
)
from jobcopilot.db import connect_database, migrate_database
from jobcopilot.draft.schema import DraftEvidence

ExerciseMode = Literal["assisted", "auto"]
ExerciseStatus = Literal["assisted_filled", "submitted_local_capture", "refused", "review_required"]
_LEDGER_REASONS = {
    "already_submitted": "review_required",
    "review_required": "review_required",
    "daily_cap": "daily_cap",
    "invalid_daily_cap": "daily_cap",
    "invalid_audit_artifact": "audit_unavailable",
    "invalid_answers_artifact": "audit_unavailable",
    "audit_artifact_changed": "audit_unavailable",
}
_BROWSER_REASONS = {
    "captcha": "captcha",
    "navigation_changed": "blocked_redirect",
    "nonlocal_page": "blocked_redirect",
    "form_changed": "form_changed",
    "filled_values_changed": "form_changed",
    "unknown_question": "unknown_question",
    "missing_upload": "missing_upload",
    "upload_type_not_accepted": "missing_upload",
}


class SavedApplicationState(ApplyRecord):
    """Carry application-owned observations for one job and observed form."""

    job_id: int = Field(gt=0, le=2**63 - 1)
    apply_url: str = Field(min_length=1, max_length=4000)
    settings: ApplySettings
    bindings: tuple[AnswerBinding, ...] = Field(default=(), max_length=200)
    current_bank: tuple[AnswerBankEntry, ...] = Field(default=(), max_length=500)
    current_evidence: tuple[DraftEvidence, ...] = Field(default=(), max_length=500)
    score: float | None = None
    source_fingerprint: str = Field(pattern=r"^[a-f0-9]{64}$")
    session: TrustedSessionSnapshot
    kill_switch: KillSwitchSnapshot
    uploads: tuple[tuple[str, SyntheticUpload], ...] = Field(default=(), max_length=200)
    veto: ReasonCode | None = None

    @field_validator("score", mode="before")
    @classmethod
    def validate_score_type(cls, value: object) -> object:
        if value is not None and type(value) not in {int, float}:
            raise ValueError("The score must be numeric, excluding booleans")
        return value


SavedStateReader = Callable[[int, FormSnapshot, ExerciseMode], SavedApplicationState]


@dataclass(frozen=True)
class SavedApplicationOutcome:
    """Report an exercise outcome without including applicant data."""

    mode: ExerciseMode
    status: ExerciseStatus
    reason: str | None = None
    local_capture_count: int | None = 0
    receipt_path: Path | None = None
    handoff: tuple[ReasonCode, ...] = ()


@dataclass(frozen=True)
class _PreparedApplication:
    form: FormSnapshot
    source_fingerprint: str
    session_id: str
    answers: tuple[AnswerBinding, ...]
    fills: dict[str, FillValue]
    handoff: tuple[ReasonCode, ...]


class _Refusal(ValueError):
    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(reason)


def _now() -> datetime:
    return datetime.now(UTC)


def _write_private_json(path: Path, value: object) -> None:
    staged = path.with_suffix(".partial")
    descriptor = os.open(staged, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as output:
            json.dump(value, output, ensure_ascii=False, sort_keys=True)
            output.write("\n")
            output.flush()
            os.fsync(output.fileno())
        os.link(staged, path)
    finally:
        staged.unlink()


def _save_before_capture(
    session: SavedFixtureSession, directory: Path, prepared: _PreparedApplication
) -> AuditArtifacts:
    try:
        form, screenshot = session.save_private_artifacts(directory / "before")
        answers = directory / "answers.json"
        _write_private_json(answers, {item.question_id: item.value for item in prepared.answers})
        return AuditArtifacts(form, screenshot, answers)
    except Exception:
        # A driver failure can carry private page content in its original error.
        raise _Refusal("audit_unavailable") from None


def _fill_values(
    form: FormSnapshot, answers: tuple[AnswerBinding, ...], state: SavedApplicationState
) -> dict[str, FillValue]:
    uploads = dict(state.uploads)
    if len(uploads) != len(state.uploads) or uploads.keys() - {
        question.id for question in form.questions if question.kind == "file"
    }:
        raise _Refusal("missing_upload")
    fills: dict[str, FillValue] = {item.question_id: item.value for item in answers}
    for question in form.questions:
        if question.kind != "file":
            continue
        value = fills.get(question.id)
        upload = uploads.get(question.id)
        if upload is not None and upload.filename == value:
            fills[question.id] = upload
        elif question.required or value != "" or upload is not None:
            raise _Refusal("missing_upload")
    return fills


class SavedApplicationExercise:
    """Own fresh private storage for a sequence of strictly local saved-form runs."""

    def __init__(
        self,
        private_root: Path,
        read_state: SavedStateReader,
        *,
        clock: Callable[[], datetime] = _now,
    ) -> None:
        private_root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.directory = Path(mkdtemp(prefix="saved-form-exercise-", dir=private_root.resolve()))
        database = self.directory / "saved-form-exercise.sqlite3"
        database.touch(mode=0o600, exist_ok=False)
        self._connection = connect_database(database, must_exist=True)
        try:
            migrate_database(self._connection)
        except BaseException:
            self._connection.close()
            raise
        self._ledger = SQLiteApplicationLedger(
            self._connection, private_root=self.directory, clock=clock
        )
        self._read_state = read_state
        self._clock = clock

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        _type: type[BaseException] | None,
        _value: BaseException | None,
        _traceback: TracebackType | None,
    ) -> None:
        self._connection.close()

    def _time(self) -> datetime:
        current = self._clock()
        if not isinstance(current, datetime) or current.utcoffset() is None:
            raise _Refusal("state_unavailable")
        return current.astimezone(UTC)

    def _state(
        self, job_id: int, form: FormSnapshot, requested_mode: ExerciseMode
    ) -> SavedApplicationState:
        try:
            observed = self._read_state(job_id, form, requested_mode)
        except Exception:
            # The reader can fail with configuration or private storage details.
            raise _Refusal("state_unavailable") from None
        if type(observed) is not SavedApplicationState:
            raise _Refusal("invalid_gate_state")
        state = SavedApplicationState.model_validate(observed)
        if state.job_id != job_id:
            raise _Refusal("state_unavailable")
        if state.apply_url != form.url or not is_permitted_url(
            state.apply_url, state.settings.allowed_domains
        ):
            raise _Refusal("blocked_url")
        if state.veto is not None:
            raise _Refusal(state.veto)
        return state

    def _enroll(self, state: SavedApplicationState) -> None:
        # Keep the exercise job eligible for the ledger's foreign key checks.
        observed_at = self._time().isoformat()
        with self._connection:
            self._connection.execute(
                "INSERT OR IGNORE INTO companies(id, name, normalized_name) "
                "VALUES (1, 'Saved form exercise', 'saved form exercise')"
            )
            self._connection.execute(
                "INSERT OR IGNORE INTO jobs(id, company_id, title, url_canonical, "
                "description_text, first_seen, last_seen) "
                "VALUES (?, 1, 'Saved form exercise', ?, '', ?, ?)",
                (state.job_id, state.apply_url, observed_at, observed_at),
            )
        row = self._connection.execute(
            "SELECT url_canonical FROM jobs WHERE id = ?", (state.job_id,)
        ).fetchone()
        if row is None or row["url_canonical"] != state.apply_url:
            raise _Refusal("blocked_url")

    def _evaluate(
        self,
        state: SavedApplicationState,
        form: FormSnapshot,
        mode: ExerciseMode,
        prepared: _PreparedApplication | None = None,
        reservation: Reservation | None = None,
    ) -> ApplyDecision:
        ledger = (
            self._ledger.read_snapshot(state.job_id, state.apply_url)
            if reservation is None
            else self._ledger.read_snapshot_for_reservation(reservation)
        )
        if not ledger.available:
            raise _Refusal("state_unavailable")
        context = TrustedApplyContext(
            job_id=state.job_id,
            settings=state.settings,
            form=form,
            bindings=state.bindings,
            current_bank=state.current_bank,
            current_evidence=state.current_evidence,
            score=state.score,
            prepared_form_fingerprint=prepared.form.fingerprint if prepared else form.fingerprint,
            current_source_fingerprint=state.source_fingerprint,
            prepared_source_fingerprint=(
                prepared.source_fingerprint if prepared else state.source_fingerprint
            ),
            session=state.session,
            ledger=TrustedLedgerSnapshot.model_validate(asdict(ledger)),
            kill_switch=state.kill_switch,
            evaluated_at=self._time(),
        )
        decision = evaluate_application(context, mode)
        expected_action = "submit" if mode == "auto" else "fill"
        if decision.action != expected_action:
            raise _Refusal(decision.reason or "invalid_gate_state")
        if prepared is not None:
            if state.session.session_id != prepared.session_id:
                raise _Refusal("auto_opt_in" if mode == "auto" else "state_unavailable")
            if (
                decision.candidate_answers != prepared.answers
                or _fill_values(form, decision.candidate_answers, state) != prepared.fills
            ):
                raise _Refusal("stale_evidence")
            if decision.checklist != prepared.handoff:
                raise _Refusal("form_changed")
        return decision

    def _settle_failed_reservation(self, reservation: Reservation, *, started: bool) -> bool:
        try:
            if started:
                self._ledger.mark_uncertain(reservation)
            else:
                self._ledger.abort_before_action(reservation)
            return True
        except (sqlite3.Error, LedgerRefusal):
            return False

    def run(
        self, session: SavedFixtureSession, *, job_id: int, requested_mode: ExerciseMode
    ) -> SavedApplicationOutcome:
        """Fill a visible saved form or capture one prevented local event."""
        if requested_mode not in ("assisted", "auto"):
            raise ValueError("Saved-form exercises require Assisted or Auto")
        if type(session) is not SavedFixtureSession:
            return SavedApplicationOutcome(requested_mode, "refused", "browser_unavailable")
        if type(job_id) is not int or not 0 < job_id < 2**63:
            return SavedApplicationOutcome(requested_mode, "refused", "state_unavailable")
        if requested_mode == "assisted" and session.visible is not True:
            return SavedApplicationOutcome(requested_mode, "refused", "browser_not_visible")
        reservation = None
        started = False
        count: int | None = 0
        try:
            form = session.open()
            state = self._state(job_id, form, requested_mode)
            self._enroll(state)
            decision = self._evaluate(state, form, requested_mode)
            answers = decision.candidate_answers
            prepared = _PreparedApplication(
                form,
                state.source_fingerprint,
                state.session.session_id,
                answers,
                _fill_values(form, answers, state),
                decision.checklist,
            )

            def before_fill(current: FormSnapshot) -> None:
                self._evaluate(
                    self._state(job_id, current, requested_mode), current, requested_mode, prepared
                )

            session.fill(
                form,
                prepared.fills,
                before_fill,
                challenge_handoff="captcha" in prepared.handoff,
            )
            if requested_mode == "assisted":
                return SavedApplicationOutcome(
                    requested_mode, "assisted_filled", handoff=prepared.handoff
                )

            directory = Path(mkdtemp(prefix="attempt-", dir=self.directory))
            artifacts = _save_before_capture(session, directory, prepared)
            current = session.inspect()
            state = self._state(job_id, current, requested_mode)
            self._evaluate(state, current, requested_mode, prepared)
            reservation = self._ledger.reserve_auto(
                job_id=job_id,
                target_url=state.apply_url,
                answers={item.question_id: item.value for item in prepared.answers},
                source_hash=prepared.source_fingerprint,
                session_id=prepared.session_id,
                artifacts=artifacts,
                daily_cap=state.settings.daily_cap,
            )

            def before_capture(current: FormSnapshot) -> None:
                nonlocal started, count
                assert reservation is not None
                latest = self._state(job_id, current, "auto")
                self._evaluate(latest, current, "auto", prepared, reservation)
                started = True
                count = None
                try:
                    self._ledger.mark_action_started(
                        reservation, daily_cap=latest.settings.daily_cap
                    )
                except LedgerRefusal:
                    started = False
                    count = 0
                    raise

            count = session.capture_local(form, before_capture)
            captured_at = self._time()
            snapshot, screenshot = session.save_private_artifacts(directory / "after")
            receipt = directory / "local-capture.json"
            _write_private_json(
                receipt,
                {
                    "event": "prevented_saved_form_capture",
                    "mode": "auto",
                    "acknowledged_at_utc": captured_at.isoformat(),
                    "local_capture_count": count,
                    "job_id": job_id,
                    "attempt_id": reservation.attempt_id,
                    "answers_path": artifacts.answers.name,
                    "upload_fingerprints": {
                        question_id: {
                            "filename": upload.filename,
                            "media_type": upload.media_type,
                            "sha256": hashlib.sha256(upload.content).hexdigest(),
                        }
                        for question_id, upload in prepared.fills.items()
                        if isinstance(upload, SyntheticUpload)
                    },
                    "outcome_snapshot_path": str(snapshot.relative_to(directory)),
                    "outcome_screenshot_path": str(screenshot.relative_to(directory)),
                },
            )
            self._ledger.mark_submitted(
                reservation, outcome_snapshot=snapshot, outcome_screenshot=screenshot
            )
            return SavedApplicationOutcome(
                requested_mode, "submitted_local_capture", None, count, receipt
            )
        except _Refusal as error:
            reason = error.reason
        except LedgerRefusal as error:
            reason = _LEDGER_REASONS.get(error.reason, "state_unavailable")
        except ValidationError:
            reason = "invalid_gate_state"
        except FormInspectionError:
            reason = "form_changed"
        except SavedBrowserError as error:
            reason = _BROWSER_REASONS.get(str(error), "browser_unavailable")
        except sqlite3.Error:
            reason = "state_unavailable"
        except OSError:
            reason = "audit_unavailable"
        except Exception:
            # Browser errors may include locators, form values or other private data.
            reason = "browser_unavailable"
        if reservation is not None:
            settled = self._settle_failed_reservation(reservation, started=started)
            if started or not settled:
                return SavedApplicationOutcome(
                    requested_mode, "review_required", "review_required", count
                )
        return SavedApplicationOutcome(requested_mode, "refused", reason)
