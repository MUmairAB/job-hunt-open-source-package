"""Define immutable draft inputs and checked output records."""

import hashlib
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

DraftKind = Literal["cover_letter", "cv_bullet", "why_company", "short_answer"]


def neutral_framing(kind: DraftKind) -> str | None:
    """Return fixed framing that makes no applicant or employer claim."""
    return {
        "cover_letter": (
            "Dear hiring team,\n\nPlease consider the following evidence for this application."
        ),
        "cv_bullet": None,
        "why_company": "Relevant background for this opportunity:",
        "short_answer": None,
    }[kind]


class DraftRecord(BaseModel):
    model_config = ConfigDict(
        frozen=True, strict=True, extra="forbid", revalidate_instances="always"
    )


class DraftEvidence(DraftRecord):
    id: str = Field(pattern=r"^EV-[0-9]+$")
    text: str = Field(min_length=1, max_length=4000)
    context: str | None = Field(default=None, max_length=4000)
    review_status: Literal["pending", "confirmed", "rejected", "withdrawn"]
    source_hash: str = Field(pattern=r"^[a-f0-9]{64}$")

    @model_validator(mode="after")
    def validate_hash(self) -> Self:
        if (
            not self.text.strip()
            or self.source_hash != hashlib.sha256(self.text.encode()).hexdigest()
        ):
            raise ValueError("Evidence hash must match the complete unchanged text")
        return self


class ApprovedAnswer(DraftRecord):
    id: str = Field(min_length=1, max_length=100)
    question: str = Field(min_length=1, max_length=2000)
    text: str = Field(min_length=1, max_length=4000)
    approved_by_user: Literal[True]
    is_legal: Literal[True] = True

    @field_validator("approved_by_user", "is_legal", mode="before")
    @classmethod
    def require_explicit_boolean_approval(cls, value: object) -> Literal[True]:
        """Reject numeric truth values at the legal-approval boundary."""
        if value is not True:
            raise ValueError("Legal answers require an explicit boolean approval")
        return True


class DraftContext(DraftRecord):
    job_id: str = Field(min_length=1, max_length=100)
    title: str = Field(min_length=1, max_length=300)
    company: str = Field(min_length=1, max_length=300)
    description: str = Field(max_length=30000)
    evidence: tuple[DraftEvidence, ...] = Field(max_length=100)
    approved_answer: ApprovedAnswer | None = None

    @model_validator(mode="after")
    def validate_ids(self) -> Self:
        if len({item.id for item in self.evidence}) != len(self.evidence):
            raise ValueError("Evidence IDs must be unique")
        return self


class DraftRequest(DraftRecord):
    kind: DraftKind
    question: str = Field(default="", max_length=2000)
    legal_attestation: bool = False


class Citation(DraftRecord):
    evidence_id: str
    source_hash: str
    text: str
    start: int
    end: int
    context: str | None
    context_hash: str | None

    @model_validator(mode="after")
    def validate_snapshot(self) -> Self:
        expected_context_hash = (
            hashlib.sha256(self.context.encode()).hexdigest() if self.context else None
        )
        if (
            self.source_hash != hashlib.sha256(self.text.encode()).hexdigest()
            or self.start != 0
            or self.end != len(self.text)
            or self.context_hash != expected_context_hash
        ):
            raise ValueError("Citation must preserve the full unchanged evidence snapshot")
        return self


class DraftSentence(DraftRecord):
    text: str
    citations: tuple[Citation, ...] = ()
    support_status: Literal["exact_evidence", "approved_answer", "neutral", "removed", "flagged"]
    reason: str | None = None
    answer_bank_id: str | None = None

    @model_validator(mode="after")
    def validate_support(self) -> Self:
        if self.support_status == "exact_evidence":
            if len(self.citations) != 1:
                raise ValueError("Exact evidence needs one complete citation")
            citation = self.citations[0]
            expected = f"{citation.context}\n{citation.text}" if citation.context else citation.text
            if self.text != expected:
                raise ValueError("Claim text must preserve its entire cited snapshot")
        if self.support_status == "approved_answer" and not self.answer_bank_id:
            raise ValueError("Approved answers need an answer-bank reference")
        return self


class CheckedDraft(DraftRecord):
    kind: DraftKind
    job_id: str
    status: Literal["ready_for_review", "refused", "error"]
    sentences: tuple[DraftSentence, ...] = ()
    removed_sentences: tuple[DraftSentence, ...] = ()
    flagged_sentences: tuple[DraftSentence, ...] = ()
    errors: tuple[str, ...] = ()
    owner_review_required: Literal[True] = True
    model: str
    model_revision: str | None = None
    prompt_revision: str
    latency_ms: float

    @model_validator(mode="after")
    def validate_nonempty_draft(self) -> Self:
        if any(
            sentence.support_status == "neutral" and sentence.text != neutral_framing(self.kind)
            for sentence in self.sentences
        ):
            raise ValueError("Neutral framing must match the fixed document template")
        if self.status == "ready_for_review" and not any(
            sentence.support_status in {"exact_evidence", "approved_answer"}
            for sentence in self.sentences
        ):
            raise ValueError("A ready draft needs at least one supported applicant fact")
        if any(sentence.support_status in {"removed", "flagged"} for sentence in self.sentences):
            raise ValueError("Unsupported sentences cannot appear in rendered draft text")
        return self

    @property
    def text(self) -> str:
        return "\n\n".join(sentence.text for sentence in self.sentences)
