"""Reject numeric and string substitutes for legal-answer approval."""

from typing import Any

import pytest
from pydantic import ValidationError

from jobcopilot.attestation import attestation_question, contains_attestation
from jobcopilot.draft import ApprovedAnswer


@pytest.mark.parametrize("field", ["approved_by_user", "is_legal"])
@pytest.mark.parametrize("value", [1, 1.0, "true", False, 0, None])
def test_legal_flags_require_exact_true(field: str, value: Any) -> None:
    data = {
        "id": "synthetic-bank-entry",
        "question": "A synthetic legal question?",
        "text": "Synthetic approved answer",
        "approved_by_user": True,
        "is_legal": True,
    }
    data[field] = value
    with pytest.raises(ValidationError):
        ApprovedAnswer.model_validate(data)


@pytest.mark.parametrize(
    "text",
    [
        "I declare under penalty of perjury that all information supplied is complete and correct.",
        "By submitting this application, I agree to the terms and conditions.",
        "I acknowledge this privacy notice.",
        "I accept the terms of service.",
        "I confirm that the supplied details are correct.",
    ],
)
def test_shared_gate_detects_conventional_consent_and_declarations(text: str) -> None:
    assert contains_attestation(text)
    assert attestation_question(text) == text
