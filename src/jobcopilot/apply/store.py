"""Reserve durable Auto attempts before a trusted submission action."""

import hashlib
import json
import re
import sqlite3
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import cast
from urllib.parse import unquote, urlsplit

_ACTIVE_STATUSES = frozenset({"reserved", "submitted", "uncertain"})
_ALL_STATUSES = _ACTIVE_STATUSES | {"aborted"}
_GREENHOUSE_TARGET = re.compile(
    r"https://(?:job-)?boards\.greenhouse\.io(/[A-Za-z0-9_-]+/jobs/[0-9]+)"
)
MAX_TEXT_ARTIFACT_BYTES = 4 * 1024 * 1024
MAX_SCREENSHOT_BYTES = 10 * 1024 * 1024
_INTENT_FIELDS = (
    "job_id",
    "application_id",
    "target_identity",
    "retry_identity",
    "idempotency_key",
    "session_id",
    "form_hash",
    "answers_hash",
    "source_hash",
    "form_snapshot_path",
    "screenshot_path",
    "screenshot_hash",
    "answers_path",
    "answers_json",
    "reserved_at",
)


class LedgerRefusal(ValueError):
    """Expose a bounded refusal reason without disclosing private records."""

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(reason)


@dataclass(frozen=True)
class LedgerSnapshot:
    """Describe a current database observation for the runtime policy adapter."""

    available: bool
    attempts_today: int | None
    existing_status: str | None
    retry_blocked: bool
    observed_at: datetime
    job_id: int
    target_identity: str
    reason: str | None = None


@dataclass(frozen=True)
class AuditArtifacts:
    """Name private artifacts captured before reserving an Auto action."""

    form_snapshot: Path
    screenshot: Path
    answers: Path


@dataclass(frozen=True, eq=False)
class Reservation:
    """Carry a process-local handle issued by one ledger instance."""

    attempt_id: int
    application_id: int
    idempotency_key: str
    reserved_at: datetime


AnswerValue = str | Sequence[str]


def canonical_target_identity(target_url: str) -> str:
    """Derive a stable HTTPS host/path identity without cosmetic query values."""
    if not isinstance(target_url, str) or any(ord(c) <= 32 for c in target_url):
        raise LedgerRefusal("invalid_target")
    try:
        parsed = urlsplit(target_url)
        host = parsed.hostname
        if (
            parsed.scheme != "https"
            or not host
            or parsed.username is not None
            or parsed.password is not None
            or parsed.port not in (None, 443)
            or "\\" in target_url
            or "%" in parsed.netloc
        ):
            raise LedgerRefusal("invalid_target")
        host = host.encode("idna").decode("ascii").lower()
    except (ValueError, UnicodeError) as error:
        raise LedgerRefusal("invalid_target") from error
    decoded_path = unquote(parsed.path)
    if (
        re.search(r"%2f|%5c|%25", parsed.path, re.IGNORECASE)
        or "\\" in decoded_path
        or any(ord(c) <= 32 for c in decoded_path)
        or any(part in (".", "..") for part in decoded_path.split("/"))
    ):
        raise LedgerRefusal("invalid_target")
    return f"https://{host}{decoded_path.rstrip('/') or '/'}"


def _retry_identity(target: str) -> str:
    """Match the two known Greenhouse board hosts for the same tenant and post."""
    greenhouse = _GREENHOUSE_TARGET.fullmatch(target)
    if greenhouse is not None:
        return f"https://job-boards.greenhouse.io{greenhouse[1]}"
    return target


def _matches_historical_job(row: sqlite3.Row, job_id: int, retry_identity: str) -> bool:
    if row["job_id"] == job_id:
        return True
    try:
        historical_target = canonical_target_identity(row["url_canonical"])
    except LedgerRefusal:
        return False
    return _retry_identity(historical_target) == retry_identity


def _utc(value: datetime) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise LedgerRefusal("invalid_clock")
    return value.astimezone(UTC)


def _timestamp(value: str) -> datetime:
    try:
        return _utc(datetime.fromisoformat(value))
    except (TypeError, ValueError) as error:
        raise LedgerRefusal("ledger_unavailable") from error


def _digest(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


class SQLiteApplicationLedger:
    """Serialize reservations, counts and outcomes on a migrated private database.

    Only trusted application code may instantiate this class or call its mutation
    methods. Reservation handles are not request DTOs or evidence of policy approval.
    """

    def __init__(
        self,
        connection: sqlite3.Connection,
        *,
        private_root: Path,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.connection = connection
        self.private_root = private_root.resolve()
        self.clock = clock
        self._handles: dict[int, Reservation] = {}
        self._issued_intents: dict[int, tuple[object, ...]] = {}

    @contextmanager
    def _transaction(self) -> Iterator[None]:
        if self.connection.in_transaction:
            raise LedgerRefusal("active_transaction")
        if self.connection.execute("PRAGMA foreign_keys").fetchone()[0] != 1:
            raise LedgerRefusal("ledger_unavailable")
        try:
            self.connection.execute("BEGIN IMMEDIATE")
            yield
            self.connection.commit()
        except BaseException:
            self.connection.rollback()
            raise

    def _artifact(
        self, path: Path, *, maximum_bytes: int = MAX_TEXT_ARTIFACT_BYTES
    ) -> tuple[str, bytes]:
        try:
            resolved = path.resolve(strict=True)
            if not resolved.is_relative_to(self.private_root) or not resolved.is_file():
                raise LedgerRefusal("invalid_audit_artifact")
            if resolved.stat().st_size > maximum_bytes:
                raise LedgerRefusal("invalid_audit_artifact")
            with resolved.open("rb") as artifact:
                content = artifact.read(maximum_bytes + 1)
            if not content or len(content) > maximum_bytes:
                raise LedgerRefusal("invalid_audit_artifact")
            return str(resolved), content
        except OSError as error:
            raise LedgerRefusal("invalid_audit_artifact") from error

    def _observe(
        self, job_id: int, target: str, now: datetime, *, owned_attempt_id: int | None = None
    ) -> LedgerSnapshot:
        if type(job_id) is not int or job_id <= 0:
            raise LedgerRefusal("invalid_job")
        if self.connection.execute("SELECT 1 FROM jobs WHERE id=?", (job_id,)).fetchone() is None:
            raise LedgerRefusal("invalid_job")
        attempts = self.connection.execute("SELECT * FROM application_attempts").fetchall()
        retry_identity = _retry_identity(target)
        count = 0
        existing = None
        linked_submissions: dict[int, datetime] = {}
        for row in attempts:
            if row["status"] not in _ALL_STATUSES or row["mode"] != "auto":
                raise LedgerRefusal("ledger_unavailable")
            application = self.connection.execute(
                "SELECT job_id FROM applications WHERE id=?", (row["application_id"],)
            ).fetchone()
            expected_key = _digest(
                json.dumps([row["job_id"], row["target_identity"]], separators=(",", ":")).encode()
            )
            if (
                application is None
                or application[0] != row["job_id"]
                or row["idempotency_key"] != expected_key
                or row["retry_identity"] != _retry_identity(row["target_identity"])
                or row["action_started"] not in (0, 1)
                or (row["status"] == "aborted" and row["action_started"] != 0)
                or (row["status"] == "submitted" and row["action_started"] != 1)
                or ((row["status"] == "submitted") != (row["submission_id"] is not None))
            ):
                raise LedgerRefusal("ledger_unavailable")
            reserved_at = _timestamp(row["reserved_at"])
            updated_at = _timestamp(row["updated_at"])
            if updated_at < reserved_at or reserved_at > now or updated_at > now:
                raise LedgerRefusal("ledger_unavailable")
            if row["status"] == "submitted":
                submission = self.connection.execute(
                    "SELECT application_id, mode FROM submissions WHERE id=?",
                    (row["submission_id"],),
                ).fetchone()
                if (
                    submission is None
                    or submission["application_id"] != row["application_id"]
                    or submission["mode"] != "auto"
                ):
                    raise LedgerRefusal("ledger_unavailable")
                linked_submissions[row["submission_id"]] = reserved_at
            if row["status"] in _ACTIVE_STATUSES:
                # A started action can still take effect after midnight. Count it
                # while pending and on the day its outcome becomes uncertain.
                count += reserved_at.date() == now.date() or (
                    row["action_started"]
                    and (
                        row["status"] == "reserved"
                        or (row["status"] == "uncertain" and updated_at.date() == now.date())
                    )
                )
                if row["id"] != owned_attempt_id and (
                    row["job_id"] == job_id or row["retry_identity"] == retry_identity
                ):
                    existing = row["status"]
        # Imported mail can establish a prior application without an audit
        # submission row. It affects retry eligibility but consumes no Auto slot.
        history = self.connection.execute(
            "SELECT a.job_id, j.url_canonical FROM applications a JOIN jobs j ON j.id=a.job_id "
            "WHERE a.applied_at IS NOT NULL OR EXISTS ("
            "SELECT 1 FROM application_events e WHERE e.application_id=a.id "
            "AND e.type IN ('submitted','received','assessment','interview','rejection','offer'))"
        )
        if any(_matches_historical_job(row, job_id, retry_identity) for row in history):
            existing = "submitted"
        legacy = self.connection.execute(
            "SELECT s.id, s.mode, s.submitted_at, a.job_id, j.url_canonical FROM submissions s "
            "JOIN applications a ON a.id=s.application_id LEFT JOIN jobs j ON j.id=a.job_id"
        ).fetchall()
        for row in legacy:
            if row["mode"] not in ("manual", "assisted", "auto"):
                raise LedgerRefusal("ledger_unavailable")
            if row["id"] not in linked_submissions and _matches_historical_job(
                row, job_id, retry_identity
            ):
                existing = "submitted"
            if row["mode"] != "auto":
                continue
            submitted_at = _timestamp(row["submitted_at"])
            if submitted_at > now:
                raise LedgerRefusal("ledger_unavailable")
            if row["id"] not in linked_submissions or (
                linked_submissions[row["id"]].date() != submitted_at.date()
            ):
                count += submitted_at.date() == now.date()
        return LedgerSnapshot(True, count, existing, existing is not None, now, job_id, target)

    def read_snapshot(self, job_id: int, target_url: str) -> LedgerSnapshot:
        """Read current cap usage and retry locks, refusing unavailable state."""
        now = _utc(self.clock())
        target = canonical_target_identity(target_url)
        try:
            with self._transaction():
                now = _utc(self.clock())
                return self._observe(job_id, target, now)
        except (sqlite3.Error, LedgerRefusal):
            return LedgerSnapshot(
                False, None, None, True, now, job_id, target, "ledger_unavailable"
            )

    def read_transaction_snapshot(self, job_id: int, target_url: str) -> LedgerSnapshot:
        """Read budget and retry state in a caller-owned read-only transaction.

        Keep this observation consistent with the caller's job and evidence
        reads. It neither starts nor completes a transaction and authorizes no
        action; reservations still perform their own atomic write checks.
        """
        now = _utc(self.clock())
        target = canonical_target_identity(target_url)
        try:
            if (
                not self.connection.in_transaction
                or self.connection.execute("PRAGMA query_only").fetchone()[0] != 1
                or self.connection.execute("PRAGMA foreign_keys").fetchone()[0] != 1
            ):
                raise LedgerRefusal("ledger_unavailable")
            return self._observe(job_id, target, now)
        except (sqlite3.Error, LedgerRefusal):
            return LedgerSnapshot(
                False, None, None, True, now, job_id, target, "ledger_unavailable"
            )

    def reserve_auto(
        self,
        *,
        job_id: int,
        target_url: str,
        answers: Mapping[str, AnswerValue],
        source_hash: str,
        session_id: str,
        artifacts: AuditArtifacts,
        daily_cap: int,
        application_id: int | None = None,
    ) -> Reservation:
        """Atomically reserve one UTC budget slot immediately before the action."""
        if type(daily_cap) is not int or daily_cap <= 0:
            raise LedgerRefusal("invalid_daily_cap")
        if not isinstance(source_hash, str) or re.fullmatch(r"[0-9a-f]{64}", source_hash) is None:
            raise LedgerRefusal("invalid_source_hash")
        if not isinstance(session_id, str) or not session_id.strip():
            raise LedgerRefusal("invalid_session")
        exact_answers: dict[str, str | list[str]] = {}
        for question, answer in answers.items():
            if not isinstance(question, str) or not question:
                raise LedgerRefusal("invalid_answers")
            if isinstance(answer, str):
                exact_answers[question] = answer
            elif isinstance(answer, (list, tuple)) and all(
                isinstance(item, str) for item in answer
            ):
                exact_answers[question] = list(answer)
            else:
                raise LedgerRefusal("invalid_answers")
        answers_json = json.dumps(exact_answers, sort_keys=True, ensure_ascii=False)
        snapshot_path, form_bytes = self._artifact(artifacts.form_snapshot)
        screenshot_path, screenshot_bytes = self._artifact(
            artifacts.screenshot, maximum_bytes=MAX_SCREENSHOT_BYTES
        )
        answers_path, answers_bytes = self._artifact(artifacts.answers)
        try:
            if json.loads(answers_bytes) != exact_answers:
                raise LedgerRefusal("invalid_answers_artifact")
        except (ValueError, UnicodeDecodeError) as error:
            raise LedgerRefusal("invalid_answers_artifact") from error
        target = canonical_target_identity(target_url)
        retry_identity = _retry_identity(target)
        key = _digest(json.dumps([job_id, target], separators=(",", ":")).encode())
        with self._transaction():
            now = _utc(self.clock())
            observed = self._observe(job_id, target, now)
            if observed.retry_blocked:
                raise LedgerRefusal(
                    "already_submitted"
                    if observed.existing_status == "submitted"
                    else "review_required"
                )
            if observed.attempts_today is None or observed.attempts_today >= daily_cap:
                raise LedgerRefusal("daily_cap")
            if application_id is None:
                cursor = self.connection.execute(
                    "INSERT INTO applications(job_id, mode, status, channel) "
                    "VALUES(?, 'auto', 'submission_intent', 'ats')",
                    (job_id,),
                )
                application_id = int(cursor.lastrowid or 0)
            else:
                application = self.connection.execute(
                    "SELECT job_id FROM applications WHERE id=?", (application_id,)
                ).fetchone()
                if (
                    type(application_id) is not int
                    or application is None
                    or application[0] != job_id
                ):
                    raise LedgerRefusal("invalid_application")
            cursor = self.connection.execute(
                "INSERT INTO application_attempts(job_id, application_id, target_identity, "
                "retry_identity, "
                "idempotency_key, mode, status, session_id, form_hash, answers_hash, source_hash, "
                "form_snapshot_path, screenshot_path, screenshot_hash, answers_path, answers_json, "
                "reserved_at, updated_at) "
                "VALUES(?,?,?,?,?, 'auto', 'reserved', ?,?,?,?,?,?,?,?,?,?,?)",
                (
                    job_id,
                    application_id,
                    target,
                    retry_identity,
                    key,
                    session_id,
                    _digest(form_bytes),
                    _digest(answers_bytes),
                    source_hash,
                    snapshot_path,
                    screenshot_path,
                    _digest(screenshot_bytes),
                    answers_path,
                    answers_json,
                    now.isoformat(),
                    now.isoformat(),
                ),
            )
            reservation = Reservation(int(cursor.lastrowid or 0), application_id, key, now)
            issued_row = self.connection.execute(
                "SELECT * FROM application_attempts WHERE id=?", (reservation.attempt_id,)
            ).fetchone()
            issued_intent = tuple(issued_row[field] for field in _INTENT_FIELDS)
        self._handles[reservation.attempt_id] = reservation
        self._issued_intents[reservation.attempt_id] = issued_intent
        return reservation

    def _reserved(self, reservation: Reservation) -> sqlite3.Row:
        if self._handles.get(reservation.attempt_id) is not reservation:
            raise LedgerRefusal("invalid_reservation")
        row = self.connection.execute(
            "SELECT * FROM application_attempts WHERE id=?", (reservation.attempt_id,)
        ).fetchone()
        if row is None or row["status"] != "reserved":
            raise LedgerRefusal("review_required")
        if tuple(row[field] for field in _INTENT_FIELDS) != self._issued_intents.get(
            reservation.attempt_id
        ):
            raise LedgerRefusal("invalid_reservation")
        return cast(sqlite3.Row, row)

    def read_snapshot_for_reservation(self, reservation: Reservation) -> LedgerSnapshot:
        """Exclude only this verified prepared intent from its final policy recheck.

        Reject invalid handles and changed state rather than returning authorization.
        The runtime must still evaluate every submission gate and call
        ``mark_action_started`` before invoking its single submission action.
        """
        try:
            with self._transaction():
                row = self._reserved(reservation)
                now = self._transition_time(row)
                return self._observe_owned_reservation(row, now)
        except sqlite3.Error as error:
            raise LedgerRefusal("ledger_unavailable") from error

    def _observe_owned_reservation(self, row: sqlite3.Row, now: datetime) -> LedgerSnapshot:
        if row["action_started"]:
            raise LedgerRefusal("review_required")
        if now.date() != _timestamp(row["reserved_at"]).date():
            raise LedgerRefusal("reservation_expired")
        self._check_artifacts(row)
        observed = self._observe(
            row["job_id"], row["target_identity"], now, owned_attempt_id=row["id"]
        )
        if observed.retry_blocked:
            raise LedgerRefusal("review_required")
        if observed.attempts_today is None or observed.attempts_today < 1:
            raise LedgerRefusal("ledger_unavailable")
        return LedgerSnapshot(
            True,
            observed.attempts_today - 1,
            None,
            False,
            now,
            row["job_id"],
            row["target_identity"],
        )

    def _transition_time(self, row: sqlite3.Row) -> datetime:
        now = _utc(self.clock())
        if now < _timestamp(row["updated_at"]) or now < _timestamp(row["reserved_at"]):
            raise LedgerRefusal("invalid_clock")
        return now

    def _check_artifacts(self, row: sqlite3.Row) -> None:
        for path_column, hash_column in (
            ("form_snapshot_path", "form_hash"),
            ("screenshot_path", "screenshot_hash"),
            ("answers_path", "answers_hash"),
        ):
            _, content = self._artifact(
                Path(row[path_column]),
                maximum_bytes=(
                    MAX_SCREENSHOT_BYTES
                    if path_column == "screenshot_path"
                    else MAX_TEXT_ARTIFACT_BYTES
                ),
            )
            if _digest(content) != row[hash_column]:
                raise LedgerRefusal("audit_artifact_changed")

    def mark_action_started(self, reservation: Reservation, *, daily_cap: int) -> None:
        """Atomically recheck ledger gates and persist possible submission effects."""
        if type(daily_cap) is not int or daily_cap <= 0:
            raise LedgerRefusal("invalid_daily_cap")
        with self._transaction():
            row = self._reserved(reservation)
            now = self._transition_time(row)
            observed = self._observe_owned_reservation(row, now)
            if observed.attempts_today is None or observed.attempts_today >= daily_cap:
                raise LedgerRefusal("daily_cap")
            started_at = _utc(self.clock())
            if started_at < now:
                raise LedgerRefusal("invalid_clock")
            if started_at.date() != now.date():
                raise LedgerRefusal("reservation_expired")
            self.connection.execute(
                "UPDATE application_attempts SET action_started=1, updated_at=? WHERE id=?",
                (started_at.isoformat(), reservation.attempt_id),
            )

    def abort_before_action(self, reservation: Reservation) -> None:
        """Release a slot only while no submission action has started."""
        with self._transaction():
            row = self._reserved(reservation)
            if row["action_started"]:
                raise LedgerRefusal("review_required")
            self.connection.execute(
                "UPDATE application_attempts SET status='aborted', updated_at=? WHERE id=?",
                (self._transition_time(row).isoformat(), reservation.attempt_id),
            )

    def mark_uncertain(self, reservation: Reservation) -> None:
        """Retain the budget slot and retry lock when the outcome is unknown."""
        with self._transaction():
            row = self._reserved(reservation)
            self.connection.execute(
                "UPDATE application_attempts SET status='uncertain', updated_at=? WHERE id=?",
                (self._transition_time(row).isoformat(), reservation.attempt_id),
            )

    def mark_submitted(
        self,
        reservation: Reservation,
        *,
        outcome_snapshot: Path,
        outcome_screenshot: Path,
    ) -> int:
        """Record a trusted positive confirmation and its private audit artifacts."""
        snapshot_path, snapshot_bytes = self._artifact(outcome_snapshot)
        screenshot_path, screenshot_bytes = self._artifact(
            outcome_screenshot, maximum_bytes=MAX_SCREENSHOT_BYTES
        )
        with self._transaction():
            row = self._reserved(reservation)
            if not row["action_started"]:
                raise LedgerRefusal("action_not_started")
            now = self._transition_time(row).isoformat()
            self._check_artifacts(row)
            cursor = self.connection.execute(
                "INSERT INTO submissions(application_id, mode, "
                "form_snapshot_path, screenshot_path, "
                "answers_json, submitted_at) VALUES(?, 'auto', ?,?,?,?)",
                (
                    row["application_id"],
                    row["form_snapshot_path"],
                    row["screenshot_path"],
                    row["answers_json"],
                    now,
                ),
            )
            submission_id = int(cursor.lastrowid or 0)
            self.connection.execute(
                "UPDATE application_attempts SET status='submitted', "
                "submission_id=?, updated_at=?, "
                "outcome_snapshot_path=?, outcome_snapshot_hash=?, outcome_screenshot_path=?, "
                "outcome_screenshot_hash=? WHERE id=?",
                (
                    submission_id,
                    now,
                    snapshot_path,
                    _digest(snapshot_bytes),
                    screenshot_path,
                    _digest(screenshot_bytes),
                    reservation.attempt_id,
                ),
            )
            self.connection.execute(
                "UPDATE applications SET mode='auto', status='submitted', applied_at=? WHERE id=?",
                (now, row["application_id"]),
            )
            self.connection.execute(
                "INSERT INTO application_events(application_id, type, occurred_at) "
                "VALUES(?, 'submitted', ?)",
                (row["application_id"], now),
            )
        return submission_id

    def recover_stale_reservations(self, *, before: datetime) -> int:
        """Mark interrupted intents uncertain without inferring submission success."""
        cutoff = _utc(before)
        with self._transaction():
            now = _utc(self.clock())
            if cutoff > now:
                raise LedgerRefusal("invalid_recovery_cutoff")
            rows = self.connection.execute(
                "SELECT id, reserved_at FROM application_attempts WHERE status='reserved'"
            ).fetchall()
            identifiers = [row["id"] for row in rows if _timestamp(row["reserved_at"]) <= cutoff]
            self.connection.executemany(
                "UPDATE application_attempts SET status='uncertain', updated_at=? WHERE id=?",
                [(now.isoformat(), identifier) for identifier in identifiers],
            )
        return len(identifiers)
