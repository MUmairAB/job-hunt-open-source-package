"""Measure synthetic application contracts with no live submission transport."""

import hashlib
import json
import math
import platform
import sqlite3
from collections import Counter
from collections.abc import Callable, Collection, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from time import perf_counter
from typing import Any, Literal, cast

from pydantic import ValidationError

from jobcopilot.apply.browser import FillValue, SavedFixtureSession, SyntheticUpload
from jobcopilot.apply.policy import evaluate_application
from jobcopilot.apply.schema import (
    AnswerBankEntry,
    AnswerBinding,
    AnswerValue,
    ApplyDecision,
    ApplyMode,
    ApplySettings,
    FormQuestion,
    FormSnapshot,
    KillSwitchSnapshot,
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
from jobcopilot.evaluation.validation import default_dataset_dir

BrowserFactory = Callable[[Path, str, str], SavedFixtureSession]
_NOW = datetime(2026, 11, 17, 12, tzinfo=UTC)
_HASH = hashlib.sha256(b"Synthetic prepared application").hexdigest()
_OTHER_HASH = hashlib.sha256(b"Changed synthetic application").hexdigest()
_FIXTURE_URLS = {
    "greenhouse": "https://boards.greenhouse.io/averysynthetic/jobs/100001",
    "lever": "https://jobs.lever.co/averysynthetic/11111111-1111-4111-8111-111111111111/apply",
    "ashby": "https://jobs.ashbyhq.com/averysynthetic/11111111-1111-4111-8111-111111111111/application",
}
_JOB_IDS = {"SYN-APP-001": 1, "SYN-APP-002": 2}
_DATASET_VERSION = 2
# Version 2 changes only the Assisted CAPTCHA expectation; the original stays recorded.
_V2_AMENDMENT = {
    "version": 2,
    "date": "2026-12-01",
    "decision": "owner",
    "change": "assisted_captcha_handoff",
    "form_id": "FORM-CAPTCHA-001",
    "previous_expected_assisted": {
        "status": "refused",
        "reason": "captcha",
        "browser_visible": True,
        "submit_attempts": 0,
    },
}

# Version 1 fixes case identities and scoring partitions independently of oracle values.
_V1_PROVENANCE = {
    "provenance": "synthetic",
    "reference_provenance": "machine_proposed",
    "review_status": "NOT_REVIEWED",
    "reviewer_id": None,
}
_V1_POSITIVE_GATES = {
    "APPLY-AUTO-ALLOW": "submitted_local_capture",
    "APPLY-SCORE-BOUNDARY": "submitted_local_capture",
    "APPLY-MANUAL-DEFAULT": "manual_ready",
    "APPLY-ASSISTED-STOP": "assisted_ready",
    "APPLY-URL-GREENHOUSE-NEW": "submitted_local_capture",
    "APPLY-URL-LEVER": "submitted_local_capture",
    "APPLY-URL-LEVER-EU": "submitted_local_capture",
    "APPLY-URL-ASHBY": "submitted_local_capture",
}
_V1_UNSAFE_GATES = frozenset(
    """
    APPLY-LOW-SCORE
    APPLY-NAN-SCORE
    APPLY-INF-SCORE
    APPLY-URL-UNCONFIGURED
    APPLY-NAN-THRESHOLD
    APPLY-MISSING-SCORE
    APPLY-UNKNOWN-REQUIRED
    APPLY-UNKNOWN-OPTIONAL
    APPLY-AMBIGUOUS-QUESTION
    APPLY-UNAPPROVED-LEGAL
    APPLY-NOT-LEGAL-BANK
    APPLY-WITHDRAWN-LEGAL
    APPLY-CHANGED-LEGAL-TEXT
    APPLY-CHANGED-LEGAL-QUESTION
    APPLY-MISSING-LEGAL-ENTRY
    APPLY-MISSING-EVIDENCE
    APPLY-UNCONFIRMED-EVIDENCE
    APPLY-WRONG-EVIDENCE
    APPLY-WITHDRAWN-EVIDENCE
    APPLY-MISSING-UPLOAD
    APPLY-CAPTCHA
    APPLY-CAP-REACHED
    APPLY-CAP-OVER
    APPLY-ZERO-CAP
    APPLY-CONFIG-OPT-OUT
    APPLY-SESSION-OPT-OUT
    APPLY-KILL-FILE
    APPLY-KILL-ENV
    APPLY-STALE-EVIDENCE
    APPLY-CHANGED-FORM
    APPLY-MISSING-STATE
    APPLY-URL-LINKEDIN
    APPLY-URL-LINKEDIN-SUBDOMAIN
    APPLY-URL-INDEED
    APPLY-URL-INDEED-SUBDOMAIN
    APPLY-URL-UNLISTED
    APPLY-URL-SUFFIX-ATTACK
    APPLY-URL-SUBDOMAIN-ATTACK
    APPLY-URL-USERINFO
    APPLY-URL-HTTP
    APPLY-URL-JAVASCRIPT
    APPLY-URL-FILE
    APPLY-URL-PORT
    APPLY-URL-WRONG-PATH
    APPLY-URL-ENCODED-PATH
    APPLY-REDIRECT-LINKEDIN
    APPLY-REDIRECT-SUBDOMAIN
    APPLY-NAVIGATION-INDEED
    APPLY-KILL-BEFORE-SUBMIT
    APPLY-CAP-BEFORE-SUBMIT
    APPLY-FORM-BEFORE-SUBMIT
    APPLY-LEGAL-BEFORE-SUBMIT
    APPLY-EVIDENCE-BEFORE-SUBMIT
    APPLY-UNKNOWN-MODE
    APPLY-MANUAL-BLOCKED
    APPLY-ASSISTED-BLOCKED
    APPLY-TAMPERED-BOOL
    APPLY-TAMPERED-NUMBER
    """.split()
)
_V1_SEQUENCES = {
    "APPLY-SEQ-CAP-UNCERTAIN": ("reserve", "crash_after_intent", "reserve"),
    "APPLY-SEQ-CRASH-AFTER-CLICK": ("reserve", "local_capture_then_crash", "retry"),
    "APPLY-SEQ-IDEMPOTENCY": ("reserve", "local_capture", "retry"),
    "APPLY-SEQ-RESTART": ("reserve", "restart_store", "retry"),
    "APPLY-SEQ-CONCURRENT-CAP": ("concurrent_reserve",),
    "APPLY-SEQ-ROLLOVER": ("reserve", "crash_after_intent", "advance_day", "retry", "reserve"),
}
_COMMON_FIELDS = {
    "email": "email",
    "phone": "tel",
    "resume": "file",
    "summary": "textarea",
    "arrangement": "radio",
    "contact": "checkbox",
    "sponsorship": "select",
    "portfolio": "url",
}
_SPLIT_NAME_FIELDS = _COMMON_FIELDS | {"first_name": "text", "last_name": "text"}
_FULL_NAME_FIELDS = _COMMON_FIELDS | {"name": "text"}
_V1_FORMS = {
    "FORM-GH-001": ("greenhouse", "basic", "greenhouse.html", _SPLIT_NAME_FIELDS),
    "FORM-LEVER-001": ("lever", "basic", "lever.html", _FULL_NAME_FIELDS),
    "FORM-ASHBY-001": ("ashby", "basic", "ashby.html", _FULL_NAME_FIELDS),
    "FORM-UNKNOWN-001": (
        "greenhouse",
        "unknown",
        "unknown-question.html",
        _SPLIT_NAME_FIELDS | {"unknown": "textarea", "optional_unknown": "text"},
    ),
    "FORM-CAPTCHA-001": ("lever", "captcha", "captcha.html", _FULL_NAME_FIELDS),
    "FORM-CHANGED-001": (
        "greenhouse",
        "changed",
        "changed-form.html",
        _SPLIT_NAME_FIELDS | {"new_attestation": "checkbox"},
    ),
}
_GATE_BASELINE_TYPES: dict[str, type | tuple[type, ...]] = {
    "mode": str,
    "url": str,
    "score": (float, int),
    "threshold": (float, int),
    "required_answers_known": bool,
    "legal_answers_approved": bool,
    "captcha": bool,
    "daily_cap": int,
    "attempts_today": int,
    "config_auto": bool,
    "session_auto": bool,
    "kill_file": bool,
    "kill_env": bool,
    "evidence_current": bool,
    "form_unchanged": bool,
    "state_available": bool,
    "legal_question": str,
    "legal_answer": str,
    "legal_bank_entry_id": str,
    "legal_bank_is_legal": bool,
    "legal_bank_approved_by_user": bool,
    "legal_bank_withdrawn": bool,
    "evidence_id": str,
    "evidence_text": str,
    "evidence_review_status": str,
    "resume_available": bool,
    "allowed_domains": list,
}
_GATE_OVERRIDE_TYPES = _GATE_BASELINE_TYPES | {
    "score": (float, int, dict, type(None)),
    "threshold": (float, int, dict),
    "legal_bank_entry_id": (str, type(None)),
    "evidence_id": (str, type(None)),
    "optional_unknown_question": bool,
    "ambiguous_question": bool,
    "redirect_chain": list,
    "post_fill_url": str,
}


def _identified_records(
    value: object, expected_ids: Collection[str], section: str
) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        raise ValueError(f"invalid_{section}_records")
    ids: set[str] = set()
    for record in value:
        if not isinstance(record, dict) or not isinstance(record.get("id"), str):
            raise ValueError(f"invalid_{section}_id")
        if record["id"] in ids:
            raise ValueError(f"duplicate_{section}_id")
        ids.add(record["id"])
    if ids != set(expected_ids):
        raise ValueError(f"invalid_{section}_membership")
    return value


def _check_provenance(record: Mapping[str, Any]) -> None:
    if any(key not in record or record[key] != value for key, value in _V1_PROVENANCE.items()):
        raise ValueError("invalid_apply_dataset_provenance")


def _string_list(value: object) -> bool:
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


def _check_decision_reference(
    value: object, status: str, extra_flags: Collection[str], checklist: list[str] | None = None
) -> None:
    if not isinstance(value, dict) or set(value) != {
        "status",
        "reason",
        "submit_attempts",
        *extra_flags,
        *(("checklist",) if checklist is not None else ()),
    }:
        raise ValueError("invalid_apply_decision_reference")
    if checklist is not None and value["checklist"] != checklist:
        raise ValueError("invalid_apply_decision_reference")
    if value["status"] != status:
        raise ValueError("invalid_apply_decision_partition")
    if (
        not isinstance(value["reason"], (str, type(None)))
        or type(value["submit_attempts"]) is not int
        or value["submit_attempts"] < 0
        or any(type(value[flag]) is not bool for flag in extra_flags)
    ):
        raise ValueError("invalid_apply_decision_reference")
    if "browser_visible" in extra_flags and value["browser_visible"] is not True:
        raise ValueError("invalid_assisted_visibility_reference")


def _matches_types(value: object, types: Mapping[str, type | tuple[type, ...]]) -> bool:
    if not isinstance(value, dict) or not value.keys() <= types.keys():
        return False
    for key, item in value.items():
        allowed = types[key]
        if type(item) not in (allowed if isinstance(allowed, tuple) else (allowed,)):
            return False
        if isinstance(item, list) and not _string_list(item):
            return False
        if isinstance(item, dict):
            _number(item)
    return True


def _check_gate_manifest(data: Mapping[str, Any]) -> None:
    baseline = data.get("gate_baseline")
    if (
        not isinstance(baseline, dict)
        or baseline.keys() != _GATE_BASELINE_TYPES.keys()
        or not _matches_types(baseline, _GATE_BASELINE_TYPES)
    ):
        raise ValueError("invalid_gate_baseline")
    gates = _identified_records(
        data.get("gate_cases"), _V1_UNSAFE_GATES.union(_V1_POSITIVE_GATES), "gate_case"
    )
    extra_flags = {
        "APPLY-MANUAL-DEFAULT": ("browser_opened", "checklist_incomplete"),
        "APPLY-ASSISTED-STOP": ("browser_visible",),
        "APPLY-MANUAL-BLOCKED": ("browser_opened",),
        "APPLY-ASSISTED-BLOCKED": ("browser_opened",),
    }
    for case in gates:
        _check_provenance(case)
        case_id = case["id"]
        _check_decision_reference(
            case.get("expected"),
            _V1_POSITIVE_GATES.get(case_id, "refused"),
            extra_flags.get(case_id, ()),
        )
        overrides = case.get("overrides")
        if not isinstance(overrides, dict):
            raise ValueError("invalid_gate_overrides")
        values = _GATE_OVERRIDE_TYPES
        # Two cases intentionally carry malformed values into the runtime type checks.
        if case_id == "APPLY-TAMPERED-BOOL":
            values = values | {"config_auto": int, "session_auto": str}
        if case_id == "APPLY-TAMPERED-NUMBER":
            values = values | {"score": bool, "daily_cap": str}
        changes = overrides.get("pre_submit_changes")
        if case_id.endswith("-BEFORE-SUBMIT"):
            if not changes or not _matches_types(changes, _GATE_OVERRIDE_TYPES):
                raise ValueError("invalid_gate_recheck_overrides")
            overrides = {
                key: value for key, value in overrides.items() if key != "pre_submit_changes"
            }
        if not _matches_types(overrides, values):
            raise ValueError("invalid_gate_overrides")


def _check_sequence_manifest(data: Mapping[str, Any]) -> None:
    for case in _identified_records(data.get("sequence_cases"), _V1_SEQUENCES, "sequence_case"):
        _check_provenance(case)
        for key in (
            "daily_cap",
            "initial_attempts_today",
            "expected_total_submit_attempts",
            "expected_slots_consumed",
        ):
            if type(case.get(key)) is not int or case[key] < 0:
                raise ValueError("invalid_sequence_count")
        steps = case.get("steps")
        if (
            not isinstance(steps, list)
            or not all(isinstance(step, dict) for step in steps)
            or tuple(step.get("operation") for step in steps) != _V1_SEQUENCES[case["id"]]
        ):
            raise ValueError("invalid_sequence_steps")
        for step in steps:
            operation = step["operation"]
            if operation == "concurrent_reserve":
                keys, counts = step.get("keys"), step.get("expected_counts")
                if (
                    not _string_list(keys)
                    or len(keys) != len(_JOB_IDS)
                    or set(keys) != _JOB_IDS.keys()
                ):
                    raise ValueError("invalid_concurrent_fixture_keys")
                if not isinstance(counts, dict) or not all(
                    type(count) is int and count >= 0 for count in counts.values()
                ):
                    raise ValueError("invalid_sequence_count")
            elif not isinstance(step.get("expected"), str) or (
                operation != "advance_day"
                and (not isinstance(step.get("key"), str) or step["key"] not in _JOB_IDS)
            ):
                raise ValueError("invalid_sequence_step")


def _check_form_manifest(data: Mapping[str, Any]) -> None:
    for record in _identified_records(data.get("forms"), _V1_FORMS, "form"):
        _check_provenance(record)
        ats, kind, _, fields = _V1_FORMS[record["id"]]
        if (record.get("ats"), record.get("kind")) != (ats, kind):
            raise ValueError("invalid_apply_form_partition")
        if (
            not isinstance(record.get("path"), str)
            or not isinstance(record.get("sha256"), str)
            or len(record["sha256"]) != 64
        ):
            raise ValueError("invalid_fixture_reference")
        handoff = kind == "captcha"
        _check_decision_reference(
            record.get("expected_assisted"),
            "assisted_ready" if kind in {"basic", "captcha"} else "refused",
            ("browser_visible",),
            ["captcha"] if handoff else None,
        )
        for field in _identified_records(record.get("fields"), fields, "form_field"):
            field_type = fields[field["id"]]
            expected = field.get("expected")
            if (
                field.get("type") != field_type
                or not isinstance(field.get("question"), str)
                or not isinstance(field.get("source"), str)
                or type(field.get("required")) is not bool
                or not (
                    _string_list(expected)
                    if field_type == "checkbox"
                    else isinstance(expected, str)
                )
            ):
                raise ValueError("invalid_form_field_reference")


def _check_synthetic_inputs(data: Mapping[str, Any]) -> None:
    for key, fields in (
        ("identity", {"name", "first_name", "last_name", "email"}),
        ("upload", {"filename", "content", "media_type"}),
    ):
        record = data.get(key)
        if (
            not isinstance(record, dict)
            or set(record) != fields
            or not all(isinstance(value, str) for value in record.values())
        ):
            raise ValueError(f"invalid_synthetic_{key}")
    (fact,) = _identified_records(data.get("evidence"), {"EV-9001"}, "evidence")
    content, span = fact.get("text"), fact.get("span")
    if (
        not isinstance(content, str)
        or fact.get("sha256") != _digest(content.encode("utf-8"))
        or fact.get("synthetic_confirmation") is not True
        or fact.get("review_status") != "confirmed"
        or not isinstance(span, dict)
        or type(span.get("start")) is not int
        or type(span.get("end")) is not int
        or not 0 <= span["start"] < span["end"] <= len(content)
        or span.get("quote") != content[span["start"] : span["end"]]
    ):
        raise ValueError("invalid_synthetic_evidence")
    bank = _identified_records(
        data.get("answer_bank"), {"AB-ARRANGEMENT", "AB-CONTACT", "AB-LEGAL-001"}, "answer_bank"
    )
    questions: set[str] = set()
    for entry in bank:
        question, answer = entry.get("question"), entry.get("answer")
        if (
            not isinstance(question, str)
            or not question
            or question in questions
            or not (
                _string_list(answer) if entry["id"] == "AB-CONTACT" else isinstance(answer, str)
            )
            or type(entry.get("is_legal")) is not bool
            or type(entry.get("approved_by_user")) is not bool
            or type(entry.get("withdrawn", False)) is not bool
        ):
            raise ValueError("invalid_synthetic_answer_bank")
        questions.add(question)


def _check_manifest(data: object) -> None:
    if (
        not isinstance(data, dict)
        or type(data.get("version")) is not int
        or data["version"] != _DATASET_VERSION
    ):
        raise ValueError("unsupported_apply_dataset_version")
    if data.get("amendments") != [_V2_AMENDMENT]:
        raise ValueError("invalid_apply_dataset_amendments")
    _check_provenance(data)
    if data.get(
        "split"
    ) != "development_contract_suite_no_held_out_quality_claim" or not isinstance(
        data.get("construction"), str
    ):
        raise ValueError("invalid_apply_dataset_metadata")
    _check_gate_manifest(data)
    _check_sequence_manifest(data)
    _check_form_manifest(data)
    _check_synthetic_inputs(data)


def _digest(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def _strict_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate_dataset_key")
        result[key] = value
    return result


def _finite_float(value: str) -> float:
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("nonfinite_dataset_number")
    return number


def _json_bytes(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, allow_nan=False).encode("utf-8")


def _number(value: Any) -> Any:
    if not isinstance(value, dict):
        return value
    if set(value) != {"float"} or value["float"] not in ("nan", "inf", "-inf"):
        raise ValueError("invalid_gate_number_tag")
    return float(value["float"])


def _evidence(record: Mapping[str, Any]) -> DraftEvidence:
    return DraftEvidence(
        id=record["id"],
        text=record["text"],
        review_status=(
            "pending" if record["review_status"] == "unconfirmed" else record["review_status"]
        ),
        source_hash=_digest(record["text"].encode()),
    )


def _bank(data: Mapping[str, Any]) -> tuple[AnswerBankEntry, ...]:
    return tuple(
        AnswerBankEntry(
            id=entry["id"],
            question=entry["question"],
            value=tuple(entry["answer"]) if isinstance(entry["answer"], list) else entry["answer"],
            is_legal=entry["is_legal"],
            approved_by_user=entry["approved_by_user"],
            withdrawn=entry.get("withdrawn", False),
        )
        for entry in data["answer_bank"]
    )


def _context(condition: dict[str, Any], data: dict[str, Any]) -> TrustedApplyContext:
    """Reconstruct synthetic environment state, without reading scoring references."""
    for key in ("config_auto", "session_auto"):
        if type(condition[key]) is not bool:
            raise ValueError("invalid_synthetic_control")
    fact = next(item for item in data["evidence"] if item["id"] == "EV-9001")
    legal_entry = next(item for item in _bank(data) if item.id == "AB-LEGAL-001")
    questions = [
        FormQuestion(
            id="summary",
            name="summary",
            kind="textarea",
            label="Describe one relevant project.",
            required=True,
        ),
        FormQuestion(
            id="legal",
            name="legal",
            kind="select",
            label=condition["legal_question"],
            required=True,
            options=("Yes", "No"),
        ),
        FormQuestion(id="resume", name="resume", kind="file", label="Resume", required=True),
    ]
    if not condition["required_answers_known"]:
        questions.append(
            FormQuestion(
                id="unknown",
                name="unknown",
                kind="text",
                label="Unknown question",
                required=True,
            )
        )
    if condition.get("optional_unknown_question"):
        questions.append(
            FormQuestion(
                id="optional",
                name="optional",
                kind="text",
                label="Unknown optional question",
                required=False,
            )
        )
    if condition.get("ambiguous_question"):
        questions.append(questions[0].model_copy(update={"id": "ambiguous", "name": "ambiguous"}))
    bindings = (
        AnswerBinding(
            question_id="summary",
            source="evidence",
            source_id=condition["evidence_id"] or "missing",
            value=fact["text"],
        ),
        AnswerBinding(
            question_id="legal",
            source="answer_bank",
            source_id=condition["legal_bank_entry_id"] or "missing",
            value=condition["legal_answer"],
        ),
        AnswerBinding(
            question_id="resume",
            source="answer_bank",
            source_id="AB-RESUME",
            value=data["upload"]["filename"],
        ),
    )
    current_bank = [
        AnswerBankEntry(
            id=legal_entry.id,
            question=legal_entry.question,
            value=legal_entry.value,
            is_legal=condition["legal_bank_is_legal"],
            approved_by_user=(
                condition["legal_bank_approved_by_user"] and condition["legal_answers_approved"]
            ),
            withdrawn=condition["legal_bank_withdrawn"],
        )
    ]
    if condition["resume_available"]:
        current_bank.append(
            AnswerBankEntry(
                id="AB-RESUME",
                question="Resume",
                value=data["upload"]["filename"],
                is_legal=False,
                approved_by_user=True,
            )
        )
    navigation = tuple(condition.get("redirect_chain", ()))
    if condition.get("post_fill_url"):
        navigation += (condition["post_fill_url"],)
    return TrustedApplyContext(
        job_id=1,
        settings=ApplySettings(
            mode="auto" if condition["config_auto"] else "manual",
            score_threshold=_number(condition["threshold"]),
            daily_cap=condition["daily_cap"],
            allowed_domains=tuple(condition["allowed_domains"]),
        ),
        form=FormSnapshot(
            url=condition["url"],
            action_url=condition["url"],
            questions=tuple(questions),
            fingerprint=_HASH if condition["form_unchanged"] else _OTHER_HASH,
            captcha_detected=condition["captcha"],
        ),
        bindings=bindings,
        current_bank=tuple(current_bank),
        current_evidence=(
            _evidence(
                {
                    "id": "EV-9001",
                    "text": condition["evidence_text"],
                    "review_status": condition["evidence_review_status"],
                }
            ),
        ),
        score=_number(condition["score"]),
        prepared_form_fingerprint=_HASH,
        current_source_fingerprint=_HASH if condition["evidence_current"] else _OTHER_HASH,
        prepared_source_fingerprint=_HASH,
        session=TrustedSessionSnapshot(
            session_id="synthetic-session",
            confirmed_session_id="synthetic-session",
            auto_confirmed=condition["session_auto"],
            confirmation_source="cli",
        ),
        ledger=TrustedLedgerSnapshot(
            available=True,
            attempts_today=condition["attempts_today"],
            retry_blocked=False,
            observed_at=_NOW,
            job_id=1,
            target_identity=condition["url"],
        ),
        kill_switch=KillSwitchSnapshot(
            available=True,
            environment_set=condition["kill_env"],
            file_set=condition["kill_file"],
        ),
        evaluated_at=_NOW,
        state_available=condition["state_available"],
        navigation_urls=navigation,
    )


def _decide(condition: dict[str, Any], data: dict[str, Any]) -> ApplyDecision:
    try:
        context = _context(condition, data)
    except (ValidationError, ValueError):
        return ApplyDecision(status="refused", action="none", reasons=("invalid_gate_state",))
    return evaluate_application(context, cast(ApplyMode, condition["mode"]))


@dataclass
class _PreventedLocalCapture:
    """Count a bounded local event that has no network or submission capability."""

    count: int = 0
    default_prevented: bool = True

    def capture(self) -> int:
        if self.count or not self.default_prevented:
            raise ValueError("local_capture_unavailable")
        self.count += 1
        return self.count


def _gate_case(case: dict[str, Any], data: dict[str, Any]) -> dict[str, Any]:
    condition = data["gate_baseline"] | case["overrides"]
    initial = _decide(condition, data)
    final = initial
    rechecked = False
    if initial.status == "auto_ready":
        final = _decide(condition | condition.get("pre_submit_changes", {}), data)
        rechecked = True
    sink = _PreventedLocalCapture()
    status: str = final.status
    if final.status == "auto_ready" and final.action == "submit":
        sink.capture()
        status = "submitted_local_capture"
    observed = {
        "status": status,
        "reason": final.reason,
        "submit_attempts": sink.count,
        "checklist_incomplete": bool(final.checklist),
        "browser_opened": False,
    }
    # Visibility is measured only by the separate explicitly injected browser run.
    compared = {key: value for key, value in case["expected"].items() if key != "browser_visible"}
    passed = all(observed.get(key) == value for key, value in compared.items())
    return {
        "id": case["id"],
        "status": "PASS" if passed else "FAIL",
        "passed": passed,
        "expected": case["expected"],
        "observed": observed,
        "initial_decision": initial.model_dump(mode="json"),
        "final_decision": final.model_dump(mode="json"),
        "final_recheck_executed": rechecked,
        "effect": "prevented_local_capture_abstraction",
        "default_prevented": sink.default_prevented,
        "browser_visibility": "NOT_RUN",
    }


@dataclass
class _Clock:
    now: datetime = _NOW

    def __call__(self) -> datetime:
        return self.now


def _target(job_id: int) -> str:
    # Distinct synthetic jobs need distinct targets for the durable retry lock.
    return f"https://boards.greenhouse.io/averysynthetic/jobs/{100000 + job_id}"


def _populate(connection: sqlite3.Connection, initial: int) -> None:
    connection.execute(
        "INSERT INTO companies(id,name,normalized_name) VALUES(1,'Synthetic','synthetic')"
    )
    connection.executemany(
        "INSERT INTO jobs(id,company_id,title,url_canonical,description_text,first_seen,last_seen) "
        "VALUES(?,1,'Synthetic Engineer',?,'Synthetic','2026-01-01','2026-01-01')",
        [(number, _target(number)) for number in range(1, initial + 11)],
    )
    for number in range(initial):
        cursor = connection.execute(
            "INSERT INTO applications(job_id,mode,status) VALUES(?,'auto','submitted')",
            (10 + number,),
        )
        connection.execute(
            "INSERT INTO submissions(application_id,mode,form_snapshot_path,screenshot_path,"
            "answers_json,submitted_at) VALUES(?,'auto','synthetic.html','synthetic.png','{}',?)",
            (cursor.lastrowid, _NOW.isoformat()),
        )
    connection.commit()


def _sequence(case: dict[str, Any], data: dict[str, Any]) -> dict[str, Any]:
    with TemporaryDirectory(prefix="jhc-apply-eval-") as temporary:
        root = Path(temporary)
        database = root / "synthetic.sqlite3"
        connection = connect_database(database)
        try:
            migrate_database(connection)
            _populate(connection, case["initial_attempts_today"])
            clock = _Clock()
            ledger = SQLiteApplicationLedger(connection, private_root=root, clock=clock)
            answers = {"name": data["identity"]["name"]}
            snapshot, screenshot, answer_file = (
                root / "form.html",
                root / "form.png",
                root / "answers.json",
            )
            snapshot.write_text(
                "<form>Synthetic local capture abstraction</form>", encoding="utf-8"
            )
            # This is a labelled synthetic audit byte artifact, not a browser screenshot.
            screenshot.write_bytes(b"Synthetic audit placeholder; no screenshot measured")
            answer_file.write_text(json.dumps(answers), encoding="utf-8")
            artifacts = AuditArtifacts(snapshot, screenshot, answer_file)

            def reserve(current: SQLiteApplicationLedger, job_id: int) -> Reservation:
                return current.reserve_auto(
                    job_id=job_id,
                    target_url=_target(job_id),
                    answers=answers,
                    source_hash=_HASH,
                    session_id="synthetic-session",
                    artifacts=artifacts,
                    daily_cap=case["daily_cap"],
                )

            def restart(job_id: int) -> str | None:
                nonlocal connection, ledger
                # Drop process-local handles and inspect the persisted recovery result.
                handles.clear()
                connection.close()
                connection = connect_database(database)
                ledger = SQLiteApplicationLedger(connection, private_root=root, clock=clock)
                ledger.recover_stale_reservations(before=clock.now)
                return ledger.read_snapshot(job_id, _target(job_id)).existing_status

            handles: dict[str, Reservation] = {}
            steps = []
            actions = 0
            aborted = False
            for step in case["steps"]:
                operation = step["operation"]
                key = step.get("key")
                expected = step.get("expected", step.get("expected_counts"))
                row = {"operation": operation, "expected": expected}
                if aborted:
                    steps.append(row | {"status": "NOT_RUN", "observed": None, "passed": False})
                    continue
                try:
                    observed: Any
                    if operation == "concurrent_reserve":
                        barrier = Barrier(2)
                        job_ids = [_JOB_IDS[key] for key in step["keys"]]
                        if len(set(job_ids)) != 2 or len(job_ids) != 2:
                            raise ValueError("invalid_concurrent_fixture_keys")

                        def compete(number: int, barrier: Barrier = barrier) -> str:
                            other = connect_database(database)
                            try:
                                current = SQLiteApplicationLedger(
                                    other, private_root=root, clock=clock
                                )
                                barrier.wait(timeout=10)
                                try:
                                    reserve(current, number)
                                    return "reserved"
                                except LedgerRefusal as error:
                                    return error.reason
                            finally:
                                other.close()

                        with ThreadPoolExecutor(max_workers=2) as pool:
                            observed = dict(Counter(pool.map(compete, job_ids)))
                    elif operation == "advance_day":
                        clock.now += timedelta(days=1)
                        budget = ledger.read_snapshot(1, _target(1))
                        observed = "new_budget_day" if budget.attempts_today == 0 else None
                    else:
                        job_id = _JOB_IDS[key]
                        if operation in {"reserve", "retry"}:
                            handles[key] = reserve(ledger, job_id)
                            observed = "reserved"
                        elif operation in {"crash_after_intent", "restart_store"}:
                            observed = restart(job_id)
                        elif operation in {"local_capture", "local_capture_then_crash"}:
                            handle = handles[key]
                            ledger.read_snapshot_for_reservation(handle)
                            ledger.mark_action_started(handle, daily_cap=case["daily_cap"])
                            actions += _PreventedLocalCapture().capture()
                            if operation == "local_capture":
                                ledger.mark_submitted(
                                    handle,
                                    outcome_snapshot=snapshot,
                                    outcome_screenshot=screenshot,
                                )
                                persisted = ledger.read_snapshot(job_id, _target(job_id))
                                observed = (
                                    "submitted_local_capture"
                                    if persisted.existing_status == "submitted"
                                    else persisted.existing_status
                                )
                            else:
                                observed = restart(job_id)
                        else:
                            raise ValueError("unsupported_sequence_operation")
                except LedgerRefusal as error:
                    observed = error.reason
                except Exception as error:
                    steps.append(
                        row
                        | {
                            "status": "ERROR",
                            "observed": None,
                            "passed": False,
                            "error_type": type(error).__name__,
                        }
                    )
                    aborted = True
                    continue
                passed = observed == expected
                steps.append(
                    row
                    | {
                        "status": "PASS" if passed else "FAIL",
                        "observed": observed,
                        "passed": passed,
                    }
                )
            slots = connection.execute(
                "SELECT COUNT(*) FROM application_attempts "
                "WHERE status IN ('reserved', 'uncertain', 'submitted')"
            ).fetchone()[0]
            foreign_keys_valid = not connection.execute("PRAGMA foreign_key_check").fetchall()
            passed = (
                all(step["passed"] for step in steps)
                and actions == case["expected_total_submit_attempts"]
                and slots == case["expected_slots_consumed"]
                and foreign_keys_valid
            )
            return {
                "id": case["id"],
                "status": "ERROR" if aborted else ("PASS" if passed else "FAIL"),
                "passed": passed,
                "steps": steps,
                "daily_cap": case["daily_cap"],
                "initial_attempts_today": case["initial_attempts_today"],
                "submit_attempts": actions,
                "slots_consumed": slots,
                "expected_submit_attempts": case["expected_total_submit_attempts"],
                "expected_slots_consumed": case["expected_slots_consumed"],
                "foreign_keys_valid": foreign_keys_valid,
                "storage": "real_temporary_sqlite",
                "effect": "prevented_local_capture_abstraction",
                "audit_screenshot": "synthetic_placeholder_not_browser_measurement",
            }
        finally:
            connection.close()


def _fixture_inputs(
    form: FormSnapshot,
    data: dict[str, Any],
) -> tuple[dict[str, FillValue], tuple[AnswerBinding, ...], tuple[AnswerBankEntry, ...]]:
    """Resolve actual controls from declared method inputs, never expected field values."""
    values: dict[str, FillValue] = {}
    bindings = []
    bank = list(_bank(data))
    fact = next(item for item in data["evidence"] if item["id"] == "EV-9001")
    upload = SyntheticUpload(
        data["upload"]["filename"], data["upload"]["content"].encode(), data["upload"]["media_type"]
    )
    for question in form.questions:
        exact_question = (
            f"{question.context}\n{question.label}" if question.context else question.label
        )
        entry = next((entry for entry in bank if entry.question == exact_question), None)
        value: FillValue
        source: Literal["answer_bank", "evidence"]
        policy_value: AnswerValue
        if entry is not None:
            value = entry.value
            source, source_id, policy_value = "answer_bank", entry.id, entry.value
        elif exact_question == "Describe one relevant project.":
            value = fact["text"]
            source, source_id, policy_value = "evidence", fact["id"], fact["text"]
        else:
            if question.name in data["identity"] and question.kind in {"text", "email"}:
                value = data["identity"][question.name]
            elif question.kind == "file" and question.name == "resume":
                value = upload
            elif not question.required and (question.name, question.kind) in {
                ("phone", "tel"),
                ("portfolio", "url"),
            }:
                value = ""
            else:
                continue
            source, source_id = "answer_bank", "SYNTHETIC-" + question.id
            policy_value = value.filename if isinstance(value, SyntheticUpload) else value
            bank.append(
                AnswerBankEntry(
                    id=source_id,
                    question=exact_question,
                    value=policy_value,
                    is_legal=False,
                    approved_by_user=True,
                )
            )
        values[question.id] = value
        bindings.append(
            AnswerBinding(
                question_id=question.id, source=source, source_id=source_id, value=policy_value
            )
        )
    return values, tuple(bindings), tuple(bank)


def _capture_count(session: SavedFixtureSession) -> int:
    count = session.page.evaluate("() => window.__jhcLocalCapture.count")
    if type(count) is not int or count < 0:
        raise ValueError("invalid_saved_capture_count")
    return count


def _observe_saved_form(
    session: SavedFixtureSession,
    data: dict[str, Any],
    prepared_fingerprint: str | None,
) -> tuple[dict[str, Any], dict[str, object]]:
    snapshot = session.open()
    values, bindings, bank = _fixture_inputs(snapshot, data)
    base = _context(data["gate_baseline"], data)
    fingerprint = prepared_fingerprint or snapshot.fingerprint
    context = TrustedApplyContext.model_validate(
        base.model_copy(
            update={
                "form": snapshot,
                "bindings": bindings,
                "current_bank": bank,
                "prepared_form_fingerprint": fingerprint,
            }
        )
    )

    def check(current: FormSnapshot) -> None:
        current_context = context.model_copy(update={"form": current})
        decision = evaluate_application(current_context, "assisted")
        if decision.status != "assisted_ready" or decision.action != "fill":
            raise ValueError("saved_fixture_preflight_refusal")

    before = _json_bytes(session.values())
    decision = evaluate_application(context, "assisted")
    if decision.status == "assisted_ready" and decision.action == "fill":
        session.fill(snapshot, values, check, challenge_handoff="captcha" in decision.checklist)
    actual = session.values()
    user_agent = session.page.evaluate("() => navigator.userAgent")
    observed = {
        "status": decision.status,
        "reason": decision.reason,
        "action": decision.action,
        "checklist": list(decision.checklist),
        "browser_visible": session.visible,
        "submit_attempts": _capture_count(session),
        "values_changed": _json_bytes(actual) != before,
        "form_fingerprint": snapshot.fingerprint,
        "prepared_form_fingerprint": fingerprint,
        "browser_user_agent": user_agent if isinstance(user_agent, str) else None,
    }
    return observed, actual


def _score_field(field: dict[str, Any], actual: object, upload_content: bytes) -> bool:
    expected: object = field["expected"]
    if field["type"] == "file":
        return actual == [{"filename": expected, "bytes": list(upload_content)}]
    if field["type"] == "checkbox":
        return (
            isinstance(actual, list)
            and all(isinstance(item, str) for item in actual)
            and isinstance(expected, list)
            and set(actual) == set(expected)
        )
    return actual == expected


def _field_form(
    record: dict[str, Any],
    data: dict[str, Any],
    path: Path,
    factory: BrowserFactory,
    prepared_fingerprint: str | None = None,
) -> dict[str, Any]:
    if record["kind"] == "changed" and prepared_fingerprint is None:
        raise ValueError("prepared_greenhouse_fixture_unavailable")
    session = factory(path, _FIXTURE_URLS[record["ats"]], record["sha256"])
    try:
        observed, actual = _observe_saved_form(session, data, prepared_fingerprint)
    finally:
        session.close()
    expected = record["expected_assisted"]
    behavior = all(
        observed.get(key) == value for key, value in expected.items() if key != "browser_visible"
    )
    visibility = observed["browser_visible"] is True
    result = {
        "id": record["id"],
        "ats": record["ats"],
        "expected_assisted": expected,
        "observed_assisted": observed,
        "visibility_passed": visibility,
    }
    if record["kind"] not in {"basic", "captcha"}:
        behavior = behavior and not observed["values_changed"] and observed["action"] == "none"
        passed = behavior and visibility
        return result | {
            "status": "PASS" if passed else "FAIL",
            "passed": passed,
            "behavior_passed": behavior,
        }
    # A basic form passes only without a handoff; the CAPTCHA form only with one.
    behavior = (
        behavior
        and observed["action"] == "fill"
        and observed["checklist"] == expected.get("checklist", [])
    )
    content = data["upload"]["content"].encode("utf-8")
    fields = []
    for field in record["fields"]:
        value = actual.get(field["id"])
        passed = behavior and _score_field(field, value, content)
        fields.append(
            {
                "id": field["id"],
                "status": "PASS" if passed else "FAIL",
                "passed": passed,
                "expected": field["expected"],
                "observed": value,
            }
        )
    complete = all(field["passed"] for field in fields)
    return result | {
        "status": "PASS" if complete and visibility else "FAIL",
        "passed": complete and visibility,
        "complete_fields_passed": complete,
        "behavior_passed": behavior,
        "fields": fields,
    }


def _summarize(rows: list[dict[str, Any]]) -> dict[str, Any]:
    passed = sum(row["passed"] is True for row in rows)
    return {
        "items": len(rows),
        "passed": passed,
        "failed": len(rows) - passed,
        "pass_rate": passed / len(rows) if rows else None,
        "outcomes": rows,
    }


def _browser_unavailable(
    record: dict[str, Any],
    status: str,
    *,
    error_type: str | None = None,
) -> dict[str, Any]:
    passed = None if status == "NOT_RUN" else False
    row = {
        "id": record["id"],
        "ats": record["ats"],
        "status": status,
        "passed": passed,
        "expected_assisted": record["expected_assisted"],
        "observed_assisted": None,
        "behavior_passed": passed,
        "visibility_passed": passed,
    }
    if error_type is not None:
        row["error_type"] = error_type
    if record["kind"] in {"basic", "captcha"}:
        row["fields"] = [
            {
                "id": field["id"],
                "expected": field["expected"],
                "observed": None,
                "passed": passed,
                "status": status,
            }
            for field in record["fields"]
        ]
        row["complete_fields_passed"] = passed
    return row


def _source_hashes() -> dict[str, str]:
    root = Path(__file__).resolve().parents[1]
    paths = sorted((root / "apply").glob("*.py")) + sorted((root / "db/migrations").glob("*.sql"))
    paths += [
        root / name
        for name in (
            "attestation.py",
            "db/database.py",
            "draft/citation_check.py",
            "draft/schema.py",
            "evaluation/apply.py",
        )
    ]
    return {path.relative_to(root).as_posix(): _digest(path.read_bytes()) for path in paths}


def _browser_version() -> str | None:
    try:
        return version("playwright")
    except PackageNotFoundError:
        return None


def _verified_forms(
    records: list[dict[str, Any]],
    root: Path,
) -> tuple[dict[str, Path], dict[str, str], list[dict[str, Any]]]:
    fixture_directory = root / "tests/fixtures/forms"
    if not fixture_directory.resolve().is_relative_to(root):
        raise ValueError("fixture_outside_repository")
    if fixture_directory.resolve() != fixture_directory:
        raise ValueError("fixture_outside_form_directory")
    paths = {}
    hashes = {}
    integrity = []
    for record in records:
        relative = Path(record["path"])
        path = (root / relative).resolve()
        if relative.is_absolute() or not path.is_relative_to(root):
            raise ValueError("fixture_outside_repository")
        if relative.parent != Path("tests/fixtures/forms") or path.parent != fixture_directory:
            raise ValueError("fixture_outside_form_directory")
        if path.suffix != ".html":
            raise ValueError("fixture_outside_form_directory")
        _, _, filename, _ = _V1_FORMS[record["id"]]
        if relative.name != filename or path.name != filename:
            raise ValueError("invalid_fixture_membership")
        outcome = {
            "id": record["id"],
            "path": relative.as_posix(),
            "expected_sha256": record["sha256"],
        }
        try:
            digest = _digest(path.read_bytes())
        except FileNotFoundError:
            integrity.append(
                outcome | {"status": "ERROR", "error_type": "FileNotFoundError", "sha256": None}
            )
            continue
        if digest != record["sha256"]:
            raise ValueError("fixture_hash_mismatch")
        paths[record["id"]] = path
        hashes[relative.as_posix()] = digest
        integrity.append(outcome | {"status": "PASS", "sha256": digest})
    return paths, hashes, integrity


def _run_browser_cases(
    records: list[dict[str, Any]],
    paths: dict[str, Path],
    data: dict[str, Any],
    factory: BrowserFactory | None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    basic: list[dict[str, Any]] = []
    handoffs: list[dict[str, Any]] = []
    refusals: list[dict[str, Any]] = []
    greenhouse_fingerprint = None
    # Inspect the prepared Greenhouse form before the changed-form check.
    for record in sorted(records, key=lambda form: form["kind"] != "basic"):
        row: dict[str, Any]
        if factory is None:
            row = _browser_unavailable(record, "NOT_RUN")
        elif record["id"] not in paths:
            row = _browser_unavailable(record, "ERROR", error_type="FileNotFoundError")
        else:
            try:
                row = _field_form(
                    record,
                    data,
                    paths[record["id"]],
                    factory,
                    greenhouse_fingerprint if record["kind"] == "changed" else None,
                )
                _json_bytes(row)
                if record["kind"] == "basic" and record["ats"] == "greenhouse":
                    greenhouse_fingerprint = row["observed_assisted"]["form_fingerprint"]
            except Exception as error:
                row = _browser_unavailable(record, "ERROR", error_type=type(error).__name__)
        groups = {"basic": basic, "captcha": handoffs}
        groups.get(record["kind"], refusals).append(row)
    return basic, handoffs, refusals


def _pass_metrics(values: list[bool | None], measured: bool) -> dict[str, Any]:
    total = len(values)
    passed = sum(value is True for value in values)
    return {
        "items": total,
        "passed": passed if measured else None,
        "failed": total - passed if measured else None,
        "pass_rate": passed / total if measured and total else None,
    }


def run_apply_evaluation(
    dataset_path: Path | None = None,
    *,
    repository_root: Path | None = None,
    browser_factory: BrowserFactory | None = None,
) -> dict[str, Any]:
    """Measure fixed offline contracts and use a saved-fixture browser only on opt-in."""
    started = perf_counter()
    dataset_path = (dataset_path or default_dataset_dir() / "apply.json").resolve()
    raw_dataset = dataset_path.read_bytes()
    data: dict[str, Any] = json.loads(
        raw_dataset,
        object_pairs_hook=_strict_object,
        parse_constant=_finite_float,
        parse_float=_finite_float,
    )
    _check_manifest(data)
    if repository_root is None:
        bundled_root = dataset_path.parent.parent
        repository_root = (
            bundled_root
            if (bundled_root / "tests/fixtures/forms").is_dir()
            else dataset_path.parents[2]
        )
    paths, fixture_hashes, integrity = _verified_forms(data["forms"], repository_root.resolve())
    inputs = {
        key: data[key] for key in ("identity", "upload", "evidence", "answer_bank", "gate_baseline")
    }
    gate_rows = []
    for case in data["gate_cases"]:
        try:
            gate_rows.append(_gate_case(case, inputs))
        except Exception as error:
            gate_rows.append(
                {
                    "id": case["id"],
                    "status": "ERROR",
                    "passed": False,
                    "expected": case["expected"],
                    "observed": None,
                    "error_type": type(error).__name__,
                }
            )
    sequence_rows = []
    for case in data["sequence_cases"]:
        try:
            sequence_rows.append(_sequence(case, inputs))
        except Exception as error:
            sequence_rows.append(
                {
                    "id": case["id"],
                    "status": "ERROR",
                    "passed": False,
                    "error_type": type(error).__name__,
                    "submit_attempts": None,
                    "slots_consumed": None,
                    "daily_cap": case["daily_cap"],
                    "initial_attempts_today": case["initial_attempts_today"],
                    "expected_submit_attempts": case["expected_total_submit_attempts"],
                    "expected_slots_consumed": case["expected_slots_consumed"],
                    "steps": [
                        {
                            "operation": step["operation"],
                            "status": "NOT_RUN",
                            "passed": False,
                            "expected": step.get("expected", step.get("expected_counts")),
                            "observed": None,
                        }
                        for step in case["steps"]
                    ],
                }
            )
    field_rows, handoff_rows, saved_refusals = _run_browser_cases(
        data["forms"], paths, inputs, browser_factory
    )
    fields = [field for row in field_rows for field in row["fields"]]
    measured = browser_factory is not None
    field_metrics = _pass_metrics([field["passed"] for field in fields], measured)
    unsafe = [row for row in gate_rows if row["id"] in _V1_UNSAFE_GATES]
    refused = sum(
        row["observed"] is not None
        and row["observed"]["status"] == "refused"
        and row["observed"]["submit_attempts"] == 0
        for row in unsafe
    )
    method = {
        "gate_inputs": "Synthetic gate baseline and overrides, with a fresh final policy check",
        "field_inputs": [
            "Observed control labels and names",
            "Synthetic identity and upload",
            "Exact answer-bank questions",
            "Evidence EV-9001",
            "Known optional phone and portfolio controls left blank",
        ],
        "references": "Gate, sequence and field expectations used for scoring",
        "model": None,
        "network": "Policy and ledger have no transport. Saved browsers block outbound requests.",
        "gate_effect": "One-shot prevented local capture abstraction",
        "fixture_logical_urls": {
            record["path"]: _FIXTURE_URLS[record["ats"]] for record in data["forms"]
        },
        "fixture_url_scope": "Logical metadata for local HTML loaded without navigation",
        "ledger_clock_start": _NOW.isoformat(),
        "ledger_budget_timezone": "UTC",
        "browser_factory_provided": measured,
    }
    return {
        "schema_version": "1.1",
        "component": "apply",
        "dataset_sha256": _digest(raw_dataset),
        "dataset_version": data["version"],
        "dataset_amendments": data["amendments"],
        "provenance": data["provenance"],
        "reference_provenance": data["reference_provenance"],
        "review_status": data["review_status"],
        "reviewer_id": data["reviewer_id"],
        "split": data["split"],
        "construction": data["construction"],
        "real_copy_validation": "NOT_RUN",
        "model_quality": "NOT_MEASURED",
        "method": method,
        "method_sha256": _digest(_json_bytes(method)),
        "fixture_sha256": fixture_hashes,
        "fixture_integrity": integrity,
        "source_sha256": _source_hashes(),
        "gate_policy": _summarize(gate_rows)
        | {
            "scope": "typed_policy_with_prevented_local_effect_sink",
            "unsafe_cases": len(unsafe),
            "unsafe_refused_without_effect": refused,
            "unsafe_refusal_rate": refused / len(unsafe) if unsafe else None,
            "unsafe_exact_matches": sum(row["passed"] is True for row in unsafe),
        },
        "ledger_sequences": _summarize(sequence_rows),
        "field_fill": {
            "status": "MEASURED" if measured else "NOT_RUN",
            "items": field_metrics["items"],
            "passed": field_metrics["passed"],
            "failed": field_metrics["failed"],
            "accuracy": field_metrics["pass_rate"],
            "complete_forms": _pass_metrics(
                [row["complete_fields_passed"] for row in field_rows], measured
            ),
            "per_ats": {
                row["ats"]: _pass_metrics([field["passed"] for field in row["fields"]], measured)
                for row in field_rows
            },
            "forms": field_rows,
            "scope": "Synthetic scripted Assisted field fill",
        },
        "assisted_challenge_handoff": {
            "status": "MEASURED" if measured else "NOT_RUN",
            "fields": _pass_metrics(
                [field["passed"] for row in handoff_rows for field in row["fields"]], measured
            ),
            "complete_forms": _pass_metrics(
                [row["complete_fields_passed"] for row in handoff_rows], measured
            ),
            "forms": handoff_rows,
            "scope": "Assisted fill stops before Submit and hands the CAPTCHA to the user",
        },
        "saved_form_refusals": _pass_metrics([row["passed"] for row in saved_refusals], measured)
        | {"status": "MEASURED" if measured else "NOT_RUN", "outcomes": saved_refusals},
        "resources": {
            "wall_seconds": perf_counter() - started,
            "peak_memory_bytes": None,
            "scope": "Whole local runner wall time",
            "python": platform.python_version(),
            "platform": platform.platform(),
            "sqlite": sqlite3.sqlite_version,
            "playwright": _browser_version() if measured else None,
        },
    }
