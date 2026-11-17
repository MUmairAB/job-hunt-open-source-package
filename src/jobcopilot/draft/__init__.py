"""Expose evidence-preserving draft generation for local application review."""

from jobcopilot.draft.schema import (
    ApprovedAnswer,
    CheckedDraft,
    Citation,
    DraftContext,
    DraftEvidence,
    DraftKind,
    DraftRequest,
    DraftSentence,
)
from jobcopilot.draft.writer import PROMPT_REVISION, write_draft

__all__ = [
    "PROMPT_REVISION",
    "ApprovedAnswer",
    "CheckedDraft",
    "Citation",
    "DraftContext",
    "DraftEvidence",
    "DraftKind",
    "DraftRequest",
    "DraftSentence",
    "write_draft",
]
