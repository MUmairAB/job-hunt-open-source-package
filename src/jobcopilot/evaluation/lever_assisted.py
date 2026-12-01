"""Measure Assisted filling of saved Lever forms against fixed references."""

import hashlib
import json
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from jobcopilot.apply.browser import FillValue, SyntheticUpload
from jobcopilot.apply.handlers.lever_fill import (
    LeverAssistedSession,
    LeverFillError,
    LeverFillPlan,
    plan_lever_fill,
)
from jobcopilot.apply.policy import _target_identity, evaluate_application
from jobcopilot.apply.schema import (
    AnswerBankEntry,
    AnswerBinding,
    AnswerValue,
    ApplyMode,
    ApplySettings,
    FormSnapshot,
    KillSwitchSnapshot,
    TrustedApplyContext,
    TrustedLedgerSnapshot,
    TrustedSessionSnapshot,
)
from jobcopilot.evaluation.validation import default_dataset_dir

SessionFactory = Callable[[LeverFillPlan], LeverAssistedSession]
DATASET_VERSION = 1
_NOW = datetime(2026, 12, 1, 12, tzinfo=UTC)
_SOURCE_HASH = hashlib.sha256(b"Synthetic Lever Assisted state").hexdigest()


def _exact_question(question_id: str, plan: LeverFillPlan) -> str:
    question = next(item for item in plan.questions if item.id == question_id)
    return f"{question.context}\n{question.label}" if question.context else question.label


def bind_answer_sheet(
    plan: LeverFillPlan, answers: list[dict[str, Any]], upload: SyntheticUpload
) -> tuple[dict[str, FillValue], tuple[AnswerBinding, ...], tuple[AnswerBankEntry, ...]]:
    """Turn a sheet into synthetic approved entries bound to the plan's exact questions."""
    sheet = {item["name"]: item for item in answers}
    if len(sheet) != len(answers) or set(sheet) != {item.id for item in plan.questions}:
        raise ValueError("answer_sheet_membership")
    fills: dict[str, FillValue] = {}
    bindings: list[AnswerBinding] = []
    bank: list[AnswerBankEntry] = []
    for question in plan.questions:
        item = sheet[question.id]
        answer = item["answer"]
        value: AnswerValue
        if isinstance(answer, dict):
            if answer != {"upload": "dataset"} or question.kind != "file":
                raise ValueError("answer_sheet_upload")
            fills[question.id], value = upload, upload.filename
        elif isinstance(answer, list):
            value = tuple(answer)
            fills[question.id] = value
        else:
            fills[question.id] = value = answer
        entry = AnswerBankEntry(
            id=f"SYNTHETIC-LEVER-{len(bank) + 1:03d}",
            question=_exact_question(question.id, plan),
            value=value,
            is_legal=item["is_legal"] is True,
            approved_by_user=True,
        )
        bank.append(entry)
        bindings.append(
            AnswerBinding(
                question_id=question.id, source="answer_bank", source_id=entry.id, value=value
            )
        )
    return fills, tuple(bindings), tuple(bank)


def trusted_context(
    snapshot: FormSnapshot,
    bindings: tuple[AnswerBinding, ...],
    bank: tuple[AnswerBankEntry, ...],
    mode: ApplyMode,
) -> TrustedApplyContext:
    """Build synthetic state in which only form-derived gates can refuse."""
    return TrustedApplyContext(
        job_id=1,
        settings=ApplySettings(
            mode="auto" if mode == "auto" else "manual",
            allowed_domains=("jobs.lever.co", "jobs.eu.lever.co"),
        ),
        form=snapshot,
        bindings=bindings,
        current_bank=bank,
        score=1.0,
        prepared_form_fingerprint=snapshot.fingerprint,
        current_source_fingerprint=_SOURCE_HASH,
        prepared_source_fingerprint=_SOURCE_HASH,
        session=TrustedSessionSnapshot(
            session_id="synthetic-lever",
            confirmed_session_id="synthetic-lever",
            auto_confirmed=True,
            confirmation_source="cli",
        ),
        ledger=TrustedLedgerSnapshot(
            available=True,
            attempts_today=0,
            retry_blocked=False,
            observed_at=_NOW,
            job_id=1,
            target_identity=_target_identity(snapshot.url),
        ),
        kill_switch=KillSwitchSnapshot(available=True, environment_set=False, file_set=False),
        evaluated_at=_NOW,
    )


def run_case(
    plan: LeverFillPlan,
    session: LeverAssistedSession,
    answers: list[dict[str, Any]],
    upload: SyntheticUpload,
) -> dict[str, Any]:
    """Open, decide, fill with any trusted handoff, then observe; never capture or submit."""
    snapshot = session.open()
    fills, bindings, bank = bind_answer_sheet(plan, answers, upload)
    context = trusted_context(snapshot, bindings, bank, "assisted")
    decision = evaluate_application(context, "assisted")

    def preflight(current: FormSnapshot) -> None:
        latest = evaluate_application(context.model_copy(update={"form": current}), "assisted")
        if latest.status != "assisted_ready" or latest.checklist != decision.checklist:
            raise ValueError("assisted_preflight_refusal")

    if decision.status == "assisted_ready" and decision.action == "fill":
        session.fill(snapshot, fills, preflight, challenge_handoff="captcha" in decision.checklist)
    auto = evaluate_application(trusted_context(session.inspect(), bindings, bank, "auto"), "auto")
    return {
        "assisted": {
            "status": decision.status,
            "reason": decision.reason,
            "checklist": list(decision.checklist),
            "browser_visible": session.visible,
            "submit_attempts": session.submit_attempts(),
        },
        "auto": {"status": auto.status, "reasons": list(auto.reasons)},
        "observed": session.observed_answers(),
        "form_fingerprint": snapshot.fingerprint,
    }


def score_fields(
    observed: Mapping[str, object], reference: list[dict[str, Any]], upload: SyntheticUpload
) -> list[dict[str, Any]]:
    """Compare submitted tokens, displayed select text, checkbox sets and upload bytes."""
    rows = []
    for field in reference:
        actual = observed.get(field["name"])
        expected = field["expected"]
        shown = actual
        if field["kind"] == "file":
            passed = expected["filename"] == upload.filename and actual == [
                {"filename": upload.filename, "bytes": list(upload.content)}
            ]
            # Report filenames only; upload bytes are compared but not repeated.
            shown = (
                [item.get("filename") for item in actual if isinstance(item, dict)]
                if isinstance(actual, list)
                else None
            )
        elif field["kind"] == "checkbox":
            passed = isinstance(actual, list) and sorted(actual) == sorted(expected)
        elif field["kind"] == "select":
            if not isinstance(field.get("displayed"), str):
                raise ValueError("select_reference_without_displayed_text")
            passed = (
                isinstance(actual, dict)
                and actual.get("value") == expected
                and actual.get("displayed") == field["displayed"]
            )
        else:
            passed = actual == expected
        rows.append(
            {
                "name": field["name"],
                "kind": field["kind"],
                "blank": expected in ("", []),
                "passed": passed,
                "expected": expected,
                "observed": shown,
            }
        )
    return rows


def assess(
    case: Mapping[str, Any], outcome: Mapping[str, Any], fields: list[dict[str, Any]]
) -> dict[str, Any]:
    """Apply every positive-case requirement and keep failures in the denominators."""
    expected = case["expected_assisted"]
    assisted = outcome["assisted"]
    behavior = (
        assisted["status"] == expected["status"]
        and assisted["checklist"] == expected["checklist"]
        and assisted["submit_attempts"] == expected["submit_attempts"]
    )
    auto = outcome["auto"]
    auto_passed = auto["status"] == case["expected_auto"]["status"] and auto["reasons"] == [
        case["expected_auto"]["reason"]
    ]
    passed_fields = sum(row["passed"] for row in fields)
    nonblank = [row for row in fields if not row["blank"]]
    complete = behavior and passed_fields == len(fields)
    visible = assisted["browser_visible"] is True
    return {
        "fields": {
            "items": len(fields),
            "passed": passed_fields if behavior else 0,
            "nonblank_items": len(nonblank),
            "nonblank_passed": sum(row["passed"] for row in nonblank) if behavior else 0,
            "accuracy": (passed_fields if behavior else 0) / len(fields) if fields else None,
        },
        "behavior_passed": behavior,
        "auto_refusal_passed": auto_passed,
        "visibility_passed": visible,
        "complete_form_passed": complete,
        "passed": complete and auto_passed and visible,
    }


def failed_case(
    case_id: str, reference: list[dict[str, Any]], upload: SyntheticUpload, error: Exception
) -> dict[str, Any]:
    """Keep every reference field in the denominator when a case cannot finish."""
    fields = score_fields({}, reference, upload)
    return {
        "id": case_id,
        "status": "ERROR",
        "error_type": type(error).__name__,
        "assisted": None,
        "auto": None,
        "field_outcomes": fields,
        "fields": {
            "items": len(fields),
            "passed": 0,
            "nonblank_items": sum(not row["blank"] for row in fields),
            "nonblank_passed": 0,
            "accuracy": 0.0,
        },
        "behavior_passed": False,
        "auto_refusal_passed": False,
        "visibility_passed": False,
        "complete_form_passed": False,
        "passed": False,
    }


def load_dataset(
    path: Path | None = None, *, repository_root: Path | None = None
) -> dict[str, Any]:
    """Read the fixed dataset and verify fixture bytes before any plan or browser work."""
    path = (path or default_dataset_dir() / "apply-lever-assisted.json").resolve()
    data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    if data.get("version") != DATASET_VERSION:
        raise ValueError("unsupported_lever_assisted_dataset_version")
    root = (repository_root or path.parents[2]).resolve()
    for record in data["fixtures"]:
        fixture = (root / record["path"]).resolve()
        if not fixture.is_relative_to(root / "tests/fixtures/lever-native"):
            raise ValueError("fixture_outside_lever_directory")
        if hashlib.sha256(fixture.read_bytes()).hexdigest() != record["sha256"]:
            raise ValueError("fixture_hash_mismatch")
        record["source"] = fixture.read_bytes()
    return data


def dataset_upload(data: Mapping[str, Any]) -> SyntheticUpload:
    upload = data["upload"]
    return SyntheticUpload(upload["filename"], upload["content"].encode(), upload["media_type"])


def run_fixture(
    record: Mapping[str, Any], upload: SyntheticUpload, factory: SessionFactory | None
) -> dict[str, Any]:
    """Run one synthetic fixture: a plan refusal or a full Assisted case."""
    try:
        plan = plan_lever_fill(record["source"], record["logical_url"], record["sha256"])
    except LeverFillError as error:
        expected = record.get("expected_plan_refusal")
        passed = expected is not None and list(error.reasons) == expected
        return {"id": record["id"], "plan_refusal": list(error.reasons), "passed": passed}
    if "expected_plan_refusal" in record:
        return {"id": record["id"], "plan_refusal": None, "passed": False}
    row: dict[str, Any] = {
        "id": record["id"],
        "plan": {
            "questions": len(plan.controls),
            "resolved_blockers": list(plan.resolved_blockers),
            "unverified_validation": len(plan.unverified_validation),
            "untouched_controls": len(plan.untouched),
            "document_sha256": plan.document_sha256,
        },
    }
    if factory is None:
        return row | {"status": "NOT_RUN", "passed": None}
    return row | run_scored_case(
        record["id"], plan, record, record["answers"], record["reference"], upload, factory
    )


def run_scored_case(
    case_id: str,
    plan: LeverFillPlan,
    case: Mapping[str, Any],
    answers: list[dict[str, Any]],
    reference: list[dict[str, Any]],
    upload: SyntheticUpload,
    factory: SessionFactory,
) -> dict[str, Any]:
    """Run and score one planned case; a failure keeps its fields as failures."""
    try:
        session = factory(plan)
    except Exception as error:
        return failed_case(case_id, reference, upload, error)
    try:
        outcome = run_case(plan, session, answers, upload)
        fields = score_fields(outcome["observed"], reference, upload)
        return outcome | {"field_outcomes": fields} | assess(case, outcome, fields)
    except Exception as error:
        return failed_case(case_id, reference, upload, error)
    finally:
        session.close()
