"""Validate explicit board directories and report complete board outcomes."""

import sqlite3
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal, Self
from urllib.parse import parse_qs, urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from jobcopilot.ingest.lifecycle import DEFAULT_CLOSE_AFTER_MISSED_FETCHES, record_board_collection
from jobcopilot.ingest.normalize import normalize_company_name
from jobcopilot.sources.fetch import BoardTransport, fetch_board
from jobcopilot.sources.models import validate_reference_url


class BoardReference(BaseModel):
    """Keep reviewed directory metadata distinct from live API availability."""

    model_config = ConfigDict(
        extra="forbid", strict=True, frozen=True, revalidate_instances="always"
    )
    company: str = Field(min_length=1)
    source: Literal["greenhouse", "lever", "ashby"]
    board_token: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,199}$")
    region: Literal["global", "eu"] = "global"
    reference_url: str
    checked_date: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    canada_relevance_evidence_url: str
    verification_status: Literal["verified_board_reference"]

    @field_validator("reference_url", "canada_relevance_evidence_url")
    @classmethod
    def validate_reference(cls, value: str) -> str:
        return validate_reference_url(value)

    @model_validator(mode="after")
    def check_board(self) -> Self:
        if not self.company.strip() or (self.source != "lever" and self.region != "global"):
            raise ValueError("Invalid company or board region")
        parsed = urlsplit(self.reference_url)
        expected_hosts = {
            "greenhouse": {"boards.greenhouse.io", "job-boards.greenhouse.io"},
            "lever": {"jobs.lever.co"} if self.region == "global" else {"jobs.eu.lever.co"},
            "ashby": {"jobs.ashbyhq.com"},
        }
        matches_board = parsed.path.strip("/").split("/")[0] == self.board_token
        if self.source == "greenhouse" and parsed.path in {"/embed/job_app", "/embed/job_board"}:
            matches_board = parse_qs(parsed.query).get("for") == [self.board_token]
        if parsed.hostname not in expected_hosts[self.source] or not matches_board:
            raise ValueError("Reference does not match the configured public board")
        return self


class BoardDirectory(BaseModel):
    """Reject duplicate employers before a collection run starts."""

    model_config = ConfigDict(
        extra="forbid", strict=True, frozen=True, revalidate_instances="always"
    )
    schema_version: Literal[1]
    boards: tuple[BoardReference, ...] = Field(min_length=1, max_length=100)

    @model_validator(mode="after")
    def check_unique_companies(self) -> Self:
        # Provider identities omit the Lever region, so one token may appear once.
        identities = {(board.source, board.board_token) for board in self.boards}
        companies = {normalize_company_name(board.company) for board in self.boards}
        if len(identities) != len(self.boards) or len(companies) != len(self.boards):
            raise ValueError("Directory employers and boards must be unique")
        return self


def load_directory(path: Path) -> BoardDirectory:
    """Load local reviewed metadata without fetching its evidence links."""
    return BoardDirectory.model_validate_json(path.read_text(encoding="utf-8"))


def _fixed_clock(moment: datetime) -> Callable[[], datetime]:
    """Give every posting from one board read the same observation time."""
    return lambda: moment


def collect_directory(
    connection: sqlite3.Connection,
    directory: BoardDirectory,
    transport: BoardTransport,
    *,
    close_after_missed_fetches: int = DEFAULT_CLOSE_AFTER_MISSED_FETCHES,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> list[dict[str, str | int]]:
    """Store each complete board atomically and distinguish empty and failed reads.

    A failed board cannot erase previously stored jobs or count as a missed fetch.
    Successful and empty reads update missed-fetch counts and may close jobs.
    The caller must not hold an open transaction; each board commits on its own.
    One transport instance carries host spacing and budgets across the entire
    run. Errors omit response bodies, URLs and exception messages.
    """
    directory = BoardDirectory.model_validate(directory)
    if connection.in_transaction:
        # Collection commits each board; it must not absorb or discard caller work.
        raise ValueError("Finish the active transaction before collecting boards")
    outcomes: list[dict[str, str | int]] = []
    for board in directory.boards:
        observed_at = now()
        try:
            postings = fetch_board(
                board.source,
                board.board_token,
                board.company,
                transport,
                lever_region=board.region,
                now=_fixed_clock(observed_at),
            )
            summary = record_board_collection(
                connection,
                board.source,
                board.board_token,
                postings,
                observed_at=observed_at,
                region=board.region,
                close_after_missed_fetches=close_after_missed_fetches,
            )
            outcomes.append(
                {
                    "company": board.company,
                    "source": board.source,
                    "board": board.board_token,
                    "status": "SUCCESS" if postings else "EMPTY",
                    "received": len(postings),
                    "raw_inserted": summary.raw_inserted,
                    "jobs_created": summary.jobs_created,
                    "jobs_closed": summary.jobs_closed,
                    "jobs_reopened": summary.jobs_reopened,
                }
            )
        except (ValueError, OSError, sqlite3.Error):
            if connection.in_transaction:
                # Only this collector's board work can be pending here, because
                # collection refuses to start inside a caller transaction.
                connection.rollback()
            outcomes.append(
                {
                    "company": board.company,
                    "source": board.source,
                    "board": board.board_token,
                    "status": "FAILED",
                    "received": 0,
                    "raw_inserted": 0,
                    "jobs_created": 0,
                    "jobs_closed": 0,
                    "jobs_reopened": 0,
                }
            )
    return outcomes
