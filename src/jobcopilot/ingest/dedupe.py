"""Identify duplicates using exact URL identity with explicit conflict vetoes."""

from dataclasses import dataclass

from jobcopilot.ingest.normalize import canonicalize_url, normalize_company_name

BASELINE_VERSION = "exact-canonical-url-v1"


@dataclass(frozen=True)
class DedupeInput:
    """Supply posting identity facts without evaluator annotations."""

    company: str
    url: str
    requisition_id: str | None = None

    def __post_init__(self) -> None:
        """Reject incomplete identity facts before comparing records."""
        if not isinstance(self.company, str) or not normalize_company_name(self.company):
            raise ValueError("A nonempty company name is required")
        if not isinstance(self.url, str):
            raise ValueError("A posting URL is required")
        canonicalize_url(self.url)
        if self.requisition_id is not None and (
            not isinstance(self.requisition_id, str) or not self.requisition_id.strip()
        ):
            raise ValueError("An explicit requisition identity must be nonempty text")


def are_duplicates(left: DedupeInput, right: DedupeInput) -> bool:
    """Require matching canonical URLs without known company/requisition conflicts.

    Missing requisition IDs are unknown. Names normalize Unicode, whitespace and
    case only. This baseline does not strip company suffixes or compare job text.
    """
    if normalize_company_name(left.company) != normalize_company_name(right.company):
        return False
    if (
        left.requisition_id is not None
        and right.requisition_id is not None
        and left.requisition_id != right.requisition_id
    ):
        return False
    return canonicalize_url(left.url) == canonicalize_url(right.url)
