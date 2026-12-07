"""Evaluate application permissions without performing effects or trusting models."""

import math
import re
from urllib.parse import unquote, urlsplit

from pydantic import ValidationError

from jobcopilot.apply.schema import (
    AnswerBinding,
    ApplyDecision,
    ApplyMode,
    FormQuestion,
    ReasonCode,
    TrustedApplyContext,
)
from jobcopilot.attestation import contains_attestation
from jobcopilot.draft.citation_check import render_evidence
from jobcopilot.sources.blocked import carries_blocked_address, is_blocked_host

SUPPORTED_FORM_HOSTS = frozenset(
    {
        "boards.greenhouse.io",
        "job-boards.greenhouse.io",
        "jobs.lever.co",
        "jobs.eu.lever.co",
        "jobs.ashbyhq.com",
    }
)
_BOARD = r"[A-Za-z0-9_-]+"
_UUID = r"[A-Fa-f0-9]{8}(?:-[A-Fa-f0-9]{4}){3}-[A-Fa-f0-9]{12}"
_EVIDENCE_QUESTIONS = frozenset(
    {
        "describe one relevant project",
        "describe a relevant project",
        "describe one relevant technical project",
        "describe a relevant technical project",
        "describe one project relevant to this role",
        "describe a project relevant to this role",
        "summarize one relevant project",
        "summarise one relevant project",
        "tell us about one relevant project",
        "tell us about a relevant project",
    }
)


def _parsed_host(url: str) -> str | None:
    if not url or not url.isascii() or any(c.isspace() or ord(c) < 32 for c in url):
        return None
    if "\\" in url:
        return None
    try:
        parsed = urlsplit(url)
        host = parsed.hostname
        port = parsed.port
    except ValueError:
        return None
    if (
        parsed.scheme != "https"
        or not host
        or parsed.username is not None
        or parsed.password is not None
        or port not in {None, 443}
        or parsed.netloc.lower() not in {host, f"{host}:443"}
        or host.endswith(".")
        or "%" in parsed.netloc
        or parsed.fragment
        or not re.fullmatch(r"[a-z0-9]+(?:[.-][a-z0-9]+)*", host)
    ):
        return None
    if is_blocked_host(host) or carries_blocked_address(f"{parsed.path}?{parsed.query}"):
        return None
    path = parsed.path
    if (
        re.search(r"%(?:2e|2f|5c|25|00)", path, re.IGNORECASE)
        or any(segment in {".", ".."} for segment in unquote(path).split("/"))
        or any(ord(c) < 32 for c in unquote(path))
    ):
        return None
    return host


def is_permitted_url(url: str, allowed_domains: tuple[str, ...], *, manual: bool = False) -> bool:
    """Validate a source-provided URL; never construct a hosted apply path."""
    host = _parsed_host(url)
    if host is None:
        return False
    if manual:
        return True
    if host not in SUPPORTED_FORM_HOSTS or host not in allowed_domains:
        return False
    path = urlsplit(url).path
    if host in {"boards.greenhouse.io", "job-boards.greenhouse.io"}:
        return re.fullmatch(rf"/{_BOARD}/jobs/[0-9]+/?", path) is not None
    if host in {"jobs.lever.co", "jobs.eu.lever.co"}:
        return re.fullmatch(rf"/{_BOARD}/{_UUID}/apply/?", path) is not None
    return re.fullmatch(rf"/{_BOARD}/{_UUID}/application/?", path) is not None


def _target_identity(url: str) -> str:
    """Identify an already validated target independently of cosmetic URL values."""
    parsed = urlsplit(url)
    return f"https://{parsed.hostname}{unquote(parsed.path).rstrip('/') or '/'}"


def _valid_value(question: FormQuestion, value: str | tuple[str, ...]) -> bool:
    if question.kind == "unsupported":
        return False
    if question.kind == "checkbox":
        return (
            isinstance(value, tuple)
            and len(set(value)) == len(value)
            and all(item in question.options for item in value)
            and (not question.required or bool(value))
        )
    if not isinstance(value, str) or (question.required and not value.strip()):
        return False
    if question.kind in {"select", "radio"}:
        return value in question.options or (not question.required and value == "")
    return True


def _known_evidence_question(question: str) -> bool:
    # This bounded registry permits generic project descriptions. Exact facts do
    # not prove an answer to quantitative, tenure, credential or other questions.
    normalized = " ".join(question.casefold().split()).rstrip(".?")
    return normalized in _EVIDENCE_QUESTIONS


def _resolve_answers(
    context: TrustedApplyContext,
) -> tuple[tuple[AnswerBinding, ...], tuple[ReasonCode, ...]]:
    bindings = {item.question_id: item for item in context.bindings}
    bank = {item.id: item for item in context.current_bank}
    evidence = {item.id: item for item in context.current_evidence}
    reasons: list[ReasonCode] = []
    accepted: list[AnswerBinding] = []
    # Unmapped disclosures cannot inherit approval from an unrelated field.
    if contains_attestation(context.form.form_text):
        reasons.append("legal_answer")
    if any(item not in {question.id for question in context.form.questions} for item in bindings):
        reasons.append("ambiguous_question")
    labels = [f"{item.context}\n{item.label}" for item in context.form.questions]
    ambiguous = {label for label in labels if labels.count(label) > 1}
    for question in context.form.questions:
        exact_question = (
            f"{question.context}\n{question.label}" if question.context else question.label
        )
        legal = contains_attestation("\n".join((exact_question, *question.options)))
        binding = bindings.get(question.id)
        if f"{question.context}\n{question.label}" in ambiguous:
            reasons.append("ambiguous_question")
            continue
        if binding is None:
            reasons.append("legal_answer" if legal else "unknown_question")
            continue
        if binding.source == "answer_bank":
            entry = bank.get(binding.source_id)
            matches = (
                entry is not None
                and entry.question == exact_question
                and entry.value == binding.value
                and entry.approved_by_user
                and not entry.withdrawn
            )
            if legal and (not matches or entry is None or not entry.is_legal):
                reasons.append("legal_answer")
                continue
            if not matches:
                reasons.append("missing_upload" if question.kind == "file" else "unknown_question")
                continue
        else:
            item = evidence.get(binding.source_id)
            if legal:
                reasons.append("legal_answer")
                continue
            if not _known_evidence_question(exact_question):
                reasons.append("unknown_question")
                continue
            if (
                item is None
                or item.review_status != "confirmed"
                or binding.value != render_evidence(item)
                or contains_attestation(render_evidence(item))
            ):
                reasons.append("missing_evidence")
                continue
        if not _valid_value(question, binding.value):
            reasons.append("legal_answer" if legal else "unknown_question")
            continue
        accepted.append(binding)
    return tuple(accepted), tuple(dict.fromkeys(reasons))


def evaluate_application(
    context: TrustedApplyContext, requested_mode: ApplyMode = "manual"
) -> ApplyDecision:
    """Return a pure decision; callers must revalidate immediately before effects."""
    if not isinstance(requested_mode, str) or requested_mode not in {"manual", "assisted", "auto"}:
        return ApplyDecision(status="refused", action="none", reasons=("invalid_mode",))
    try:
        context = TrustedApplyContext.model_validate(context)
    except ValidationError:
        return ApplyDecision(status="refused", action="none", reasons=("invalid_gate_state",))
    manual = requested_mode == "manual"
    if not is_permitted_url(context.form.url, context.settings.allowed_domains, manual=manual):
        return ApplyDecision(status="refused", action="none", reasons=("blocked_url",))
    if not is_permitted_url(
        context.form.action_url, context.settings.allowed_domains, manual=manual
    ):
        return ApplyDecision(status="refused", action="none", reasons=("blocked_url",))
    if any(
        not is_permitted_url(url, context.settings.allowed_domains, manual=manual)
        for url in context.navigation_urls
    ):
        return ApplyDecision(status="refused", action="none", reasons=("blocked_redirect",))
    target_identity = _target_identity(context.form.url)
    if not manual:
        # A permitted provider host does not authorize another employer or job.
        if _target_identity(context.form.action_url) != target_identity:
            return ApplyDecision(status="refused", action="none", reasons=("blocked_url",))
        if any(_target_identity(url) != target_identity for url in context.navigation_urls):
            return ApplyDecision(status="refused", action="none", reasons=("blocked_redirect",))
    answers, answer_reasons = _resolve_answers(context)
    if manual:
        checklist = list(answer_reasons)
        if context.form.captcha_detected is not False:
            checklist.append("captcha")
        if context.form.fingerprint != context.prepared_form_fingerprint:
            checklist.append("form_changed")
        if context.current_source_fingerprint != context.prepared_source_fingerprint:
            checklist.append("stale_evidence")
            answers = ()
        if not context.state_available:
            checklist.append("state_unavailable")
            answers = ()
        return ApplyDecision(
            status="manual_ready",
            action="prepare",
            candidate_answers=answers,
            checklist=tuple(dict.fromkeys(checklist)),
        )
    reasons: list[ReasonCode] = []
    if not context.form.questions:
        reasons.append("unknown_question")
    if not context.state_available:
        reasons.append("state_unavailable")
    if context.form.fingerprint != context.prepared_form_fingerprint:
        reasons.append("form_changed")
    if context.current_source_fingerprint != context.prepared_source_fingerprint:
        reasons.append("stale_evidence")
    if requested_mode == "auto":
        threshold = context.settings.score_threshold
        if (
            context.score is None
            or not math.isfinite(context.score)
            or not 0 <= context.score <= 1
            or not math.isfinite(threshold)
            or not 0 <= threshold <= 1
            or context.score < threshold
        ):
            reasons.append("score")
    reasons.extend(answer_reasons)
    handoff: list[ReasonCode] = []
    if context.form.captcha_detected is None:
        reasons.append("state_unavailable")
    elif context.form.captcha_detected and requested_mode == "auto":
        reasons.append("captcha")
    elif context.form.captcha_detected:
        # Assisted stops before Submit, so the user completes the challenge.
        handoff.append("captcha")
    if not context.kill_switch.available:
        reasons.append("state_unavailable")
    elif context.kill_switch.environment_set or context.kill_switch.file_set:
        reasons.append("kill_switch")
    if requested_mode == "auto":
        ledger = context.ledger
        if (
            not ledger.available
            or ledger.attempts_today is None
            or ledger.attempts_today < 0
            or ledger.job_id != context.job_id
            or ledger.target_identity != target_identity
            or ledger.observed_at.date() != context.evaluated_at.date()
            or ledger.observed_at > context.evaluated_at
        ):
            reasons.append("state_unavailable")
        elif context.settings.daily_cap < 1 or ledger.attempts_today >= context.settings.daily_cap:
            reasons.append("daily_cap")
        if ledger.retry_blocked or ledger.existing_status in {"reserved", "submitted", "uncertain"}:
            reasons.append("review_required")
        session = context.session
        if (
            context.settings.mode != "auto"
            or not session.auto_confirmed
            or session.confirmed_session_id != session.session_id
            or session.confirmation_source not in {"ui", "cli"}
        ):
            reasons.append("auto_opt_in")
    if reasons:
        return ApplyDecision(status="refused", action="none", reasons=tuple(dict.fromkeys(reasons)))
    return ApplyDecision(
        status="auto_ready" if requested_mode == "auto" else "assisted_ready",
        action="submit" if requested_mode == "auto" else "fill",
        candidate_answers=answers,
        checklist=tuple(handoff),
    )
