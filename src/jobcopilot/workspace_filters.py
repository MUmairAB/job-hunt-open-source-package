"""Narrow a ranked job list by fit, employer and work type."""

from dataclasses import dataclass
from typing import Any

WORK_TYPES = ("remote", "hybrid", "onsite")


def work_type(remote_type: object, location: object) -> str | None:
    """Return remote, hybrid or onsite from extracted fields, else from the location text."""
    value = str(remote_type or "").casefold()
    if value in WORK_TYPES:
        return value
    text = str(location or "").casefold()
    for kind in ("remote", "hybrid"):
        if kind in text:
            return kind
    return None


@dataclass(frozen=True)
class JobFilters:
    """Narrow the job list; every field left at its default keeps all jobs."""

    passes: bool = False
    employer: str = ""
    work_type: str = ""
    min_fit: int = 0

    def __post_init__(self) -> None:
        if len(self.employer) > 200 or self.work_type not in {"", *WORK_TYPES}:
            raise ValueError("Invalid job filters")
        if type(self.min_fit) is not int or not 0 <= self.min_fit <= 100:
            raise ValueError("Invalid job filters")

    def accepts(self, item: dict[str, Any]) -> bool:
        match = item["match"]
        return (
            (not self.passes or bool(match["passed_filters"]))
            and (not self.employer or item["company"].casefold() == self.employer.casefold())
            and (not self.work_type or item["work_type"] == self.work_type)
            and round(match["score"] * 100) >= self.min_fit
        )
