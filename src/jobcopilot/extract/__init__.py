"""Expose typed extraction contracts without loading a model runtime."""

from jobcopilot.extract.schema import (
    ExtractedValue,
    Extraction,
    Salary,
    SourceSpan,
    YearsExperience,
    validate_extraction,
)

__all__ = [
    "ExtractedValue",
    "Extraction",
    "Salary",
    "SourceSpan",
    "YearsExperience",
    "validate_extraction",
]
