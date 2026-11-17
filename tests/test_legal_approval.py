"""Reject numeric and string substitutes for legal-answer approval."""

from typing import Any

import pytest
from pydantic import ValidationError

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
