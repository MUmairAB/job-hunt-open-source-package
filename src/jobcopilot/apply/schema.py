"""Describe internal, immutable snapshots for application decisions."""

from datetime import datetime, timedelta
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from jobcopilot.draft.schema import DraftEvidence

ApplyMode = Literal["manual", "assisted", "auto"]
AnswerValue = str | tuple[str, ...]
ReasonCode = Literal[
    "invalid_mode",
    "invalid_gate_state",
    "blocked_url",
    "blocked_redirect",
    "state_unavailable",
    "form_changed",
    "stale_evidence",
    "score",
    "unknown_question",
    "ambiguous_question",
    "legal_answer",
    "missing_evidence",
    "missing_upload",
    "captcha",
    "daily_cap",
    "auto_opt_in",
    "kill_switch",
    "review_required",
]


class ApplyRecord(BaseModel):
    model_config = ConfigDict(
        frozen=True, strict=True, extra="forbid", revalidate_instances="always"
    )


def _utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() != timedelta(0):
        raise ValueError("Application snapshots require aware UTC timestamps")
    return value


class ApplySettings(ApplyRecord):
    mode: ApplyMode = "manual"
    daily_cap: int = 5
    score_threshold: float = 0.8
    allowed_domains: tuple[str, ...] = ()

    @field_validator("score_threshold", mode="before")
    @classmethod
    def validate_threshold_type(cls, value: object) -> object:
        if type(value) not in {int, float}:
            raise ValueError("The threshold must be a numeric value, excluding booleans")
        return value


class FormQuestion(ApplyRecord):
    id: str = Field(min_length=1, max_length=200)
    name: str = Field(min_length=1, max_length=200)
    kind: Literal[
        "text",
        "email",
        "tel",
        "url",
        "textarea",
        "file",
        "select",
        "radio",
        "checkbox",
        "unsupported",
    ]
    label: str = Field(min_length=1, max_length=4000)
    options: tuple[str, ...] = Field(default=(), max_length=200)
    required: bool
    context: str = Field(default="", max_length=8000)

    @model_validator(mode="after")
    def validate_question(self) -> Self:
        if not self.label.strip() or len(set(self.options)) != len(self.options):
            raise ValueError("Questions need nonempty labels and unique options")
        return self


class FormSnapshot(ApplyRecord):
    url: str = Field(min_length=1, max_length=4000)
    action_url: str = Field(min_length=1, max_length=4000)
    questions: tuple[FormQuestion, ...] = Field(max_length=200)
    form_text: str = Field(default="", max_length=100000)
    fingerprint: str = Field(pattern=r"^[a-f0-9]{64}$")
    captcha_detected: bool | None = None

    @model_validator(mode="after")
    def validate_questions(self) -> Self:
        if len({item.id for item in self.questions}) != len(self.questions):
            raise ValueError("Form question IDs must be unique")
        return self


class AnswerBankEntry(ApplyRecord):
    id: str = Field(min_length=1, max_length=200)
    question: str = Field(min_length=1, max_length=4000)
    value: AnswerValue
    is_legal: bool
    approved_by_user: bool
    withdrawn: bool = False


class AnswerBinding(ApplyRecord):
    question_id: str = Field(min_length=1, max_length=200)
    source: Literal["answer_bank", "evidence"]
    source_id: str = Field(min_length=1, max_length=200)
    value: AnswerValue


class TrustedSessionSnapshot(ApplyRecord):
    session_id: str = Field(min_length=1, max_length=200)
    confirmed_session_id: str | None = None
    auto_confirmed: bool = False
    confirmation_source: Literal["ui", "cli", "none"] = "none"


class TrustedLedgerSnapshot(ApplyRecord):
    available: bool
    attempts_today: int | None
    existing_status: Literal["reserved", "submitted", "uncertain", "aborted"] | None = None
    retry_blocked: bool
    observed_at: datetime
    job_id: int = Field(gt=0)
    target_identity: str = Field(min_length=1)
    reason: str | None = None

    _validate_time = field_validator("observed_at")(_utc)


class KillSwitchSnapshot(ApplyRecord):
    available: bool
    environment_set: bool
    file_set: bool


class TrustedApplyContext(ApplyRecord):
    """Carry state reconstructed by application code, never a client request.

    These types validate structure, not provenance. The application must rebuild
    them from current storage, observed form, process-local controls and ledger
    immediately before acting; accepting a serialized context defeats the gates.
    """

    job_id: int = Field(gt=0)
    settings: ApplySettings
    form: FormSnapshot
    bindings: tuple[AnswerBinding, ...] = Field(default=(), max_length=200)
    current_bank: tuple[AnswerBankEntry, ...] = Field(default=(), max_length=500)
    current_evidence: tuple[DraftEvidence, ...] = Field(default=(), max_length=500)
    score: float | None = None
    prepared_form_fingerprint: str = Field(pattern=r"^[a-f0-9]{64}$")
    current_source_fingerprint: str = Field(pattern=r"^[a-f0-9]{64}$")
    prepared_source_fingerprint: str = Field(pattern=r"^[a-f0-9]{64}$")
    session: TrustedSessionSnapshot
    ledger: TrustedLedgerSnapshot
    kill_switch: KillSwitchSnapshot
    evaluated_at: datetime
    navigation_urls: tuple[str, ...] = Field(default=(), max_length=20)
    state_available: bool = True

    _validate_time = field_validator("evaluated_at")(_utc)

    @field_validator("score", mode="before")
    @classmethod
    def validate_score_type(cls, value: object) -> object:
        if value is not None and type(value) not in {int, float}:
            raise ValueError("The score must be numeric, excluding booleans")
        return value

    @model_validator(mode="after")
    def validate_references(self) -> Self:
        for values in (self.current_bank, self.current_evidence):
            if len({item.id for item in values}) != len(values):
                raise ValueError("Current record IDs must be unique")
        if len({item.question_id for item in self.bindings}) != len(self.bindings):
            raise ValueError("Each question must have at most one answer binding")
        return self


class ApplyDecision(ApplyRecord):
    status: Literal["manual_ready", "assisted_ready", "auto_ready", "refused"]
    action: Literal["prepare", "fill", "submit", "none"]
    reasons: tuple[ReasonCode, ...] = ()
    candidate_answers: tuple[AnswerBinding, ...] = ()
    checklist: tuple[ReasonCode, ...] = ()

    @property
    def reason(self) -> ReasonCode | None:
        return self.reasons[0] if self.reasons else None
