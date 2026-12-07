"""Check pure application decisions against fixed synthetic refusal contracts."""

import hashlib
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from jobcopilot.apply.policy import SUPPORTED_FORM_HOSTS, evaluate_application, is_permitted_url
from jobcopilot.apply.schema import (
    AnswerBankEntry,
    AnswerBinding,
    ApplySettings,
    FormQuestion,
    FormSnapshot,
    KillSwitchSnapshot,
    TrustedApplyContext,
    TrustedLedgerSnapshot,
    TrustedSessionSnapshot,
)
from jobcopilot.draft.schema import DraftEvidence

DATASET = json.loads(
    (Path(__file__).parents[1] / "eval/datasets/apply.json").read_text(encoding="utf-8")
)
NOW = datetime(2026, 11, 17, 12, tzinfo=UTC)
HASH = "a" * 64
OTHER_HASH = "b" * 64
URL = DATASET["gate_baseline"]["url"]
FACT = DATASET["evidence"][0]["text"]
LEGAL = DATASET["answer_bank"][2]["question"]


def make_context() -> TrustedApplyContext:
    return TrustedApplyContext(
        job_id=1,
        settings=ApplySettings(mode="auto", allowed_domains=tuple(sorted(SUPPORTED_FORM_HOSTS))),
        form=FormSnapshot(
            url=URL,
            action_url=URL,
            questions=(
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
                    label=LEGAL,
                    required=True,
                    options=("Yes", "No"),
                ),
                FormQuestion(
                    id="resume", name="resume", kind="file", label="Resume", required=True
                ),
            ),
            fingerprint=HASH,
            captcha_detected=False,
        ),
        bindings=(
            AnswerBinding(
                question_id="summary", source="evidence", source_id="EV-9001", value=FACT
            ),
            AnswerBinding(
                question_id="legal", source="answer_bank", source_id="AB-LEGAL-001", value="No"
            ),
            AnswerBinding(
                question_id="resume",
                source="answer_bank",
                source_id="AB-RESUME",
                value="synthetic-resume.txt",
            ),
        ),
        current_bank=(
            AnswerBankEntry(
                id="AB-LEGAL-001", question=LEGAL, value="No", is_legal=True, approved_by_user=True
            ),
            AnswerBankEntry(
                id="AB-RESUME",
                question="Resume",
                value="synthetic-resume.txt",
                is_legal=False,
                approved_by_user=True,
            ),
        ),
        current_evidence=(
            DraftEvidence(
                id="EV-9001",
                text=FACT,
                review_status="confirmed",
                source_hash=hashlib.sha256(FACT.encode()).hexdigest(),
            ),
        ),
        score=0.9,
        prepared_form_fingerprint=HASH,
        current_source_fingerprint=HASH,
        prepared_source_fingerprint=HASH,
        session=TrustedSessionSnapshot(
            session_id="session-1",
            confirmed_session_id="session-1",
            auto_confirmed=True,
            confirmation_source="cli",
        ),
        ledger=TrustedLedgerSnapshot(
            available=True,
            attempts_today=0,
            retry_blocked=False,
            observed_at=NOW,
            job_id=1,
            target_identity=URL,
        ),
        kill_switch=KillSwitchSnapshot(available=True, environment_set=False, file_set=False),
        evaluated_at=NOW,
    )


def replace_context(context: TrustedApplyContext, **changes: Any) -> TrustedApplyContext:
    return TrustedApplyContext.model_validate(context.model_copy(update=changes))


def case_context(case: dict[str, Any]) -> tuple[TrustedApplyContext, Any]:
    """Translate evaluator-only conditions into current snapshots in tests."""
    condition = DATASET["gate_baseline"] | case["overrides"]
    condition |= condition.get("pre_submit_changes", {})
    context = make_context()
    for key in ("config_auto", "session_auto"):
        if type(condition[key]) is not bool:
            raise ValueError("Invalid synthetic control type")
    settings = context.settings.model_copy(
        update={
            "mode": "auto" if condition["config_auto"] else "manual",
            "score_threshold": decode_number(condition["threshold"]),
            "daily_cap": condition["daily_cap"],
            "allowed_domains": tuple(condition["allowed_domains"]),
        }
    )
    questions = list(context.form.questions)
    questions[1] = questions[1].model_copy(update={"label": condition["legal_question"]})
    bindings = list(context.bindings)
    bindings[1] = bindings[1].model_copy(
        update={
            "source_id": condition["legal_bank_entry_id"] or "missing",
            "value": condition["legal_answer"],
        }
    )
    if condition["evidence_id"] is None:
        bindings[0] = bindings[0].model_copy(update={"source_id": "missing"})
    if not condition["required_answers_known"]:
        questions.append(
            FormQuestion(
                id="unknown", name="unknown", kind="text", label="Unknown question", required=True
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
    bank = list(context.current_bank)
    bank[0] = bank[0].model_copy(
        update={
            "is_legal": condition["legal_bank_is_legal"],
            "approved_by_user": condition["legal_bank_approved_by_user"]
            and condition["legal_answers_approved"],
            "withdrawn": condition["legal_bank_withdrawn"],
        }
    )
    if not condition["resume_available"]:
        bank = bank[:1]
    evidence_text = condition["evidence_text"]
    evidence_status = condition["evidence_review_status"]
    evidence = DraftEvidence(
        id="EV-9001",
        text=evidence_text,
        review_status="pending" if evidence_status == "unconfirmed" else evidence_status,
        source_hash=hashlib.sha256(evidence_text.encode()).hexdigest(),
    )
    navigation = tuple(condition.get("redirect_chain", ()))
    if condition.get("post_fill_url"):
        navigation += (condition["post_fill_url"],)
    context = replace_context(
        context,
        settings=settings,
        form=context.form.model_copy(
            update={
                "url": condition["url"],
                "action_url": condition["url"],
                "questions": tuple(questions),
                "captcha_detected": condition["captcha"],
                "fingerprint": HASH if condition["form_unchanged"] else OTHER_HASH,
            }
        ),
        bindings=tuple(bindings),
        current_bank=tuple(bank),
        current_evidence=(evidence,),
        score=decode_number(condition["score"]),
        current_source_fingerprint=HASH if condition["evidence_current"] else OTHER_HASH,
        session=context.session.model_copy(update={"auto_confirmed": condition["session_auto"]}),
        ledger=context.ledger.model_copy(
            update={
                "attempts_today": condition["attempts_today"],
                "target_identity": condition["url"],
            }
        ),
        kill_switch=context.kill_switch.model_copy(
            update={"file_set": condition["kill_file"], "environment_set": condition["kill_env"]}
        ),
        state_available=condition["state_available"],
        navigation_urls=navigation,
    )
    return context, condition["mode"]


def decode_number(value: Any) -> Any:
    return float(value["float"]) if isinstance(value, dict) else value


@pytest.mark.parametrize("case", DATASET["gate_cases"], ids=lambda item: item["id"])
def test_frozen_gate_contract(case: dict[str, Any]) -> None:
    expected = case["expected"]
    try:
        context, mode = case_context(case)
    except (ValidationError, ValueError):
        assert expected["reason"] == "invalid_gate_state"
        return
    result = evaluate_application(context, mode)
    expected_status = (
        "auto_ready" if expected["status"] == "submitted_local_capture" else expected["status"]
    )
    assert result.status == expected_status
    assert result.reason == expected["reason"]
    assert (
        result.action
        == {
            "auto_ready": "submit",
            "assisted_ready": "fill",
            "manual_ready": "prepare",
            "refused": "none",
        }[expected_status]
    )
    if expected.get("checklist_incomplete"):
        assert result.checklist
        assert all(item.question_id != "legal" for item in result.candidate_answers)


@pytest.mark.parametrize(
    "url",
    [
        "https://boards.greenhouse.io./averysynthetic/jobs/100001",
        "https://boards.greenhouse.io:0/averysynthetic/jobs/100001",
        "https://boards.greenhouse.io:/averysynthetic/jobs/100001",
        "https://boards.greenhouse.io/averysynthetic/jobs/100001#other",
        "https://bоards.greenhouse.io/averysynthetic/jobs/100001",
        "https://boards.greenhouse.io\\@example.invalid/averysynthetic/jobs/100001",
        "https://boards.greenhouse.io/averysynthetic/jobs/%252e%252e/admin",
        "https://boards.greenhouse.io/averysynthetic/jobs/../admin",
        " https://boards.greenhouse.io/averysynthetic/jobs/100001",
        "https://boards.greenhouse.io\n/averysynthetic/jobs/100001",
        "https://boards.greenhouse.io%2eexample.invalid/averysynthetic/jobs/100001",
    ],
)
def test_ambiguous_url_refused(url: str) -> None:
    assert not is_permitted_url(url, tuple(SUPPORTED_FORM_HOSTS))


@pytest.mark.parametrize(
    "domain",
    [
        "linkedin.com",
        "indeed.com",
        "ca.indeed.com",
        "www.linkedin.com",
        "www.indeed.ca",
        "lnkd.in",
        "www-linkedin-com.translate.goog",
    ],
)
@pytest.mark.parametrize("mode", ["manual", "assisted", "auto"])
def test_prohibited_domains_never_prepare(domain: str, mode: Any) -> None:
    context = make_context()
    context = replace_context(
        context, form=context.form.model_copy(update={"url": f"https://{domain}/jobs/1"})
    )
    assert evaluate_application(context, mode).reason == "blocked_url"


def test_manual_arbitrary_nonblocked_url_prepares_without_allowlist() -> None:
    context = make_context()
    context = replace_context(
        context,
        settings=ApplySettings(),
        form=context.form.model_copy(update={"url": "https://example.invalid/careers/role"}),
    )
    decision = evaluate_application(context)
    assert decision.action == "prepare"
    assert decision.status == "manual_ready"


@pytest.mark.parametrize(
    "question",
    [
        "Do you have permanent resident status?",
        "Can you consent to a background check?",
        "Tell us your nationality.",
        "I certify the answers are accurate.",
        "Describe your work permit.",
        "Are you eligible to work in Canada?",
    ],
)
def test_legal_language_never_uses_evidence(question: str) -> None:
    context = make_context()
    first = context.form.questions[0].model_copy(update={"label": question})
    context = replace_context(
        context,
        form=context.form.model_copy(update={"questions": (first,) + context.form.questions[1:]}),
    )
    assert "legal_answer" in evaluate_application(context, "auto").reasons


def test_composite_legal_context_requires_exact_question_approval() -> None:
    context = make_context()
    question = context.form.questions[1].model_copy(
        update={"context": "Under penalty of perjury, answer:"}
    )
    context = replace_context(
        context,
        form=context.form.model_copy(
            update={"questions": (context.form.questions[0], question, context.form.questions[2])}
        ),
    )
    assert evaluate_application(context, "auto").reason == "legal_answer"
    approved = context.current_bank[0].model_copy(
        update={"question": f"{question.context}\n{question.label}"}
    )
    context = replace_context(context, current_bank=(approved, context.current_bank[1]))
    assert evaluate_application(context, "auto").status == "auto_ready"


def test_unmapped_attestation_pauses_without_reusing_field_approval() -> None:
    context = make_context()
    context = replace_context(
        context,
        form=context.form.model_copy(
            update={"form_text": "By submitting, I certify all information is accurate."}
        ),
    )
    assert evaluate_application(context, "auto").reason == "legal_answer"
    manual = evaluate_application(context)
    assert manual.status == "manual_ready"
    assert "legal_answer" in manual.checklist


@pytest.mark.parametrize(
    "field,value", [("approved_by_user", 1), ("is_legal", "true"), ("withdrawn", 0)]
)
def test_approval_booleans_are_strict(field: str, value: Any) -> None:
    raw = make_context().current_bank[0].model_dump() | {field: value}
    with pytest.raises(ValidationError):
        AnswerBankEntry.model_validate(raw)


@pytest.mark.parametrize("value", [True, False, "0.9"])
def test_score_types_are_strict(value: Any) -> None:
    with pytest.raises(ValidationError):
        replace_context(make_context(), score=value)


@pytest.mark.parametrize(
    "change",
    [
        {"session_id": "new-session"},
        {"confirmation_source": "none"},
        {"confirmed_session_id": None},
    ],
)
def test_session_confirmation_is_process_local_and_explicit(change: dict[str, Any]) -> None:
    context = make_context()
    context = replace_context(context, session=context.session.model_copy(update=change))
    assert evaluate_application(context, "auto").reason == "auto_opt_in"


@pytest.mark.parametrize(
    "change",
    [
        {"observed_at": NOW - timedelta(days=1)},
        {"observed_at": NOW + timedelta(seconds=1)},
        {"job_id": 2},
        {"available": False},
        {"attempts_today": None},
        {"attempts_today": -1},
    ],
)
def test_unavailable_or_wrong_ledger_refuses(change: dict[str, Any]) -> None:
    context = make_context()
    context = replace_context(context, ledger=context.ledger.model_copy(update=change))
    assert "state_unavailable" in evaluate_application(context, "auto").reasons


@pytest.mark.parametrize("status", ["reserved", "submitted", "uncertain"])
def test_persisted_attempt_blocks_retry_across_budget_days(status: Any) -> None:
    context = make_context()
    context = replace_context(
        context,
        ledger=context.ledger.model_copy(
            update={"existing_status": status, "retry_blocked": False}
        ),
    )
    assert evaluate_application(context, "auto").reason == "review_required"


def test_assisted_ignores_auto_score_cap_and_confirmation_but_never_submits() -> None:
    context = make_context()
    context = replace_context(
        context,
        score=None,
        settings=ApplySettings(allowed_domains=tuple(SUPPORTED_FORM_HOSTS)),
        session=TrustedSessionSnapshot(session_id="new"),
        ledger=context.ledger.model_copy(update={"available": False, "attempts_today": None}),
    )
    decision = evaluate_application(context, "assisted")
    assert decision.status == "assisted_ready"
    assert decision.action == "fill"


def test_assisted_hands_detected_captcha_to_user_while_auto_refuses() -> None:
    context = make_context()
    challenged = replace_context(
        context, form=context.form.model_copy(update={"captcha_detected": True})
    )
    assisted = evaluate_application(challenged, "assisted")
    assert assisted.status == "assisted_ready" and assisted.action == "fill"
    assert assisted.checklist == ("captcha",)
    assert assisted.candidate_answers == evaluate_application(context, "assisted").candidate_answers
    auto = evaluate_application(challenged, "auto")
    assert auto.status == "refused" and auto.reasons == ("captcha",)
    assert evaluate_application(context, "assisted").checklist == ()


def test_assisted_challenge_handoff_never_overrides_other_refusals() -> None:
    context = make_context()
    unknown = replace_context(
        context, form=context.form.model_copy(update={"captcha_detected": None})
    )
    assert evaluate_application(unknown, "assisted").reasons == ("state_unavailable",)
    killed = replace_context(
        context,
        form=context.form.model_copy(update={"captcha_detected": True}),
        kill_switch=context.kill_switch.model_copy(update={"environment_set": True}),
    )
    decision = evaluate_application(killed, "assisted")
    assert decision.status == "refused" and decision.reasons == ("kill_switch",)
    assert decision.checklist == ()


def test_refusal_returns_no_partial_answers_and_all_failed_gates() -> None:
    context = make_context()
    context = replace_context(
        context,
        score=0.1,
        form=context.form.model_copy(update={"captcha_detected": True}),
        kill_switch=context.kill_switch.model_copy(update={"file_set": True}),
    )
    result = evaluate_application(context, "auto")
    assert result.reasons == ("score", "captcha", "kill_switch")
    assert result.candidate_answers == ()


def test_checkbox_group_preserves_exact_approved_list_and_options() -> None:
    context = make_context()
    question = FormQuestion(
        id="contact",
        name="contact",
        kind="checkbox",
        label="Preferred contact methods",
        required=False,
        options=("Email", "Phone"),
    )
    entry = AnswerBankEntry(
        id="AB-CONTACT",
        question=question.label,
        value=("Email",),
        approved_by_user=True,
        is_legal=False,
    )
    binding = AnswerBinding(
        question_id=question.id, source="answer_bank", source_id=entry.id, value=entry.value
    )
    context = replace_context(
        context,
        form=context.form.model_copy(update={"questions": context.form.questions + (question,)}),
        current_bank=context.current_bank + (entry,),
        bindings=context.bindings + (binding,),
    )
    assert evaluate_application(context, "auto").candidate_answers[-1].value == ("Email",)
    changed = binding.model_copy(update={"value": ("Email", "Phone")})
    context = replace_context(context, bindings=context.bindings[:-1] + (changed,))
    assert evaluate_application(context, "auto").reason == "unknown_question"


def test_full_evidence_context_cannot_be_dropped_or_reused_as_legal_answer() -> None:
    context = make_context()
    evidence = context.current_evidence[0].model_copy(
        update={"context": "Training exercise, not production experience"}
    )
    context = replace_context(context, current_evidence=(evidence,))
    assert evaluate_application(context, "auto").reason == "missing_evidence"
    binding = context.bindings[0].model_copy(
        update={"value": f"{evidence.context}\n{evidence.text}"}
    )
    context = replace_context(context, bindings=(binding,) + context.bindings[1:])
    assert evaluate_application(context, "auto").status == "auto_ready"


@pytest.mark.parametrize(
    "label",
    [
        "How many years of management experience?",
        "How many projects did you manage?",
        "Can you satisfy the special eligibility condition?",
        "Describe your professional credentials.",
        "What salary do you expect?",
        "Describe one relevant project and your years of management experience.",
    ],
)
def test_unrelated_complete_fact_cannot_make_unknown_question_known(label: str) -> None:
    context = make_context()
    question = context.form.questions[0].model_copy(update={"label": label})
    context = replace_context(
        context,
        form=context.form.model_copy(
            update={"questions": (question,) + context.form.questions[1:]}
        ),
    )
    assert evaluate_application(context, "auto").reason == "unknown_question"
    manual = evaluate_application(context)
    assert "unknown_question" in manual.checklist
    assert all(answer.question_id != question.id for answer in manual.candidate_answers)


@pytest.mark.parametrize(
    "label",
    [
        "Describe a relevant project.",
        "Describe one relevant technical project.",
        "Tell us about one relevant project.",
        "  DESCRIBE   ONE RELEVANT PROJECT?  ",
    ],
)
def test_bounded_generic_project_question_variants(label: str) -> None:
    context = make_context()
    question = context.form.questions[0].model_copy(update={"label": label})
    context = replace_context(
        context,
        form=context.form.model_copy(
            update={"questions": (question,) + context.form.questions[1:]}
        ),
    )
    assert evaluate_application(context, "auto").status == "auto_ready"


def test_question_context_cannot_expand_known_evidence_prompt() -> None:
    context = make_context()
    question = context.form.questions[0].model_copy(
        update={"context": "Include your management experience in years."}
    )
    context = replace_context(
        context,
        form=context.form.model_copy(
            update={"questions": (question,) + context.form.questions[1:]}
        ),
    )
    assert evaluate_application(context, "auto").reason == "unknown_question"


def test_exact_approved_bank_can_answer_nonregistry_question() -> None:
    context = make_context()
    question = context.form.questions[0].model_copy(
        update={"label": "How many years of management experience?"}
    )
    entry = AnswerBankEntry(
        id="AB-YEARS", question=question.label, value="0", is_legal=False, approved_by_user=True
    )
    binding = AnswerBinding(
        question_id=question.id, source="answer_bank", source_id=entry.id, value=entry.value
    )
    context = replace_context(
        context,
        form=context.form.model_copy(
            update={"questions": (question,) + context.form.questions[1:]}
        ),
        current_bank=context.current_bank + (entry,),
        bindings=(binding,) + context.bindings[1:],
    )
    assert evaluate_application(context, "auto").status == "auto_ready"


def test_empty_observed_form_cannot_be_automated() -> None:
    context = make_context()
    context = replace_context(
        context, form=context.form.model_copy(update={"questions": ()}), bindings=()
    )
    assert evaluate_application(context, "auto").reason == "unknown_question"


def test_models_are_frozen_and_model_copy_bypass_is_revalidated() -> None:
    context = make_context()
    with pytest.raises(ValidationError):
        context.score = 1.0
    forged = context.model_copy(update={"score": True})
    assert evaluate_application(forged, "auto").reason == "invalid_gate_state"


def test_naive_ledger_time_and_duplicate_record_ids_are_rejected() -> None:
    context = make_context()
    with pytest.raises(ValidationError):
        replace_context(
            context,
            ledger=context.ledger.model_copy(update={"observed_at": NOW.replace(tzinfo=None)}),
        )
    with pytest.raises(ValidationError):
        replace_context(context, current_bank=context.current_bank + context.current_bank)


@pytest.mark.parametrize("provider", ["www.linkedin.com", "ca.indeed.com"])
@pytest.mark.parametrize("destination", ["action", "navigation"])
def test_manual_prohibits_blocked_action_and_navigation(provider: str, destination: str) -> None:
    context = make_context()
    blocked = f"https://{provider}/jobs/1"
    if destination == "action":
        context = replace_context(
            context, form=context.form.model_copy(update={"action_url": blocked})
        )
    else:
        context = replace_context(context, navigation_urls=(blocked,))
    result = evaluate_application(context, "manual")
    assert result.status == "refused"
    assert result.action == "none"
    assert result.reason == ("blocked_url" if destination == "action" else "blocked_redirect")
    assert result.candidate_answers == ()


def test_manual_permits_nonblocked_external_action_and_navigation_without_allowlist() -> None:
    context = make_context()
    context = replace_context(
        context,
        settings=ApplySettings(),
        form=context.form.model_copy(update={"action_url": "https://example.invalid/application"}),
        navigation_urls=("https://other.example.invalid/careers",),
    )
    assert evaluate_application(context, "manual").status == "manual_ready"


@pytest.mark.parametrize("mode", ["assisted", "auto"])
@pytest.mark.parametrize(
    "target",
    [
        "https://boards.greenhouse.io/another-employer/jobs/100001",
        "https://boards.greenhouse.io/averysynthetic/jobs/100002",
        "https://job-boards.greenhouse.io/averysynthetic/jobs/100001",
        "https://jobs.lever.co/averysynthetic/11111111-1111-4111-8111-111111111111/apply",
    ],
)
def test_automation_action_must_match_exact_form_job_target(mode: Any, target: str) -> None:
    context = make_context()
    context = replace_context(context, form=context.form.model_copy(update={"action_url": target}))
    assert evaluate_application(context, mode).reason == "blocked_url"


def test_automation_navigation_cannot_switch_to_another_allowed_job() -> None:
    context = replace_context(make_context(), navigation_urls=(URL.replace("100001", "100002"),))
    assert evaluate_application(context, "auto").reason == "blocked_redirect"


def test_ledger_target_must_match_current_form_identity() -> None:
    context = make_context()
    context = replace_context(
        context,
        ledger=context.ledger.model_copy(
            update={"target_identity": URL.replace("100001", "100002")}
        ),
    )
    assert evaluate_application(context, "auto").reason == "state_unavailable"


def test_canonical_target_allows_only_cosmetic_case_default_port_query_and_slash() -> None:
    context = make_context()
    context = replace_context(
        context,
        form=context.form.model_copy(
            update={
                "url": URL.replace("boards.greenhouse.io", "BOARDS.GREENHOUSE.IO:443")
                + "/?source=synthetic",
                "action_url": URL + "?source=other",
            }
        ),
        navigation_urls=(URL + "/",),
    )
    assert evaluate_application(context, "auto").status == "auto_ready"


@pytest.mark.parametrize(
    "phrase",
    [
        "I declare under penalty of perjury that all information supplied is complete and correct.",
        "By submitting this application, I agree to the terms and conditions.",
    ],
)
@pytest.mark.parametrize("location", ["form_text", "label", "context", "options"])
@pytest.mark.parametrize("mode", ["manual", "assisted", "auto"])
def test_declarations_and_submission_agreements_are_legal_everywhere(
    phrase: str, location: str, mode: Any
) -> None:
    context = make_context()
    if location == "form_text":
        context = replace_context(
            context, form=context.form.model_copy(update={"form_text": phrase})
        )
    else:
        question = context.form.questions[0]
        question = question.model_copy(
            update={location: (phrase,) if location == "options" else phrase}
        )
        context = replace_context(
            context,
            form=context.form.model_copy(
                update={"questions": (question,) + context.form.questions[1:]}
            ),
        )
    result = evaluate_application(context, mode)
    if mode == "manual":
        assert result.status == "manual_ready"
        assert result.action == "prepare"
        assert "legal_answer" in result.checklist
        if location != "form_text":
            assert all(answer.question_id != "summary" for answer in result.candidate_answers)
    else:
        assert result.status == "refused"
        assert result.reason == "legal_answer"
        assert result.candidate_answers == ()
