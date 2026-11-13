"""Fetch configured public ATS boards through the guarded source transport."""

import json
import re
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Literal, Protocol

from jobcopilot.sources.boards import parse_ashby, parse_greenhouse, parse_lever
from jobcopilot.sources.models import RawPosting, SourceName
from jobcopilot.sources.transport import SourceResponse


class BoardFetchError(ValueError):
    """Report incomplete or unsupported collection without exposing payloads."""


class BoardTransport(Protocol):
    """Require the guarded read contract while allowing offline fixtures."""

    def get(self, url: str) -> SourceResponse: ...


def _object_without_duplicates(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise BoardFetchError("Board response contains ambiguous JSON keys")
        result[key] = value
    return result


def _reject_constant(value: str) -> object:
    raise BoardFetchError("Board response contains nonfinite JSON numbers")


def fetch_board(
    source: SourceName,
    board_token: str,
    company: str,
    transport: BoardTransport,
    *,
    lever_region: Literal["global", "eu"] = "global",
    max_pages: int = 20,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> list[RawPosting]:
    """Collect a whole board or fail before returning a partial result.

    A board token is configured explicitly; company names are supplied rather
    than inferred from arbitrary posting text. Source-specific access approval
    remains a prerequisite. Job Bank and credential-based sources are disabled.
    """
    if source not in {"greenhouse", "lever", "ashby"}:
        raise BoardFetchError("This source is disabled; use manually pasted posting text")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,199}", board_token):
        raise BoardFetchError("Invalid board token")
    if not company.strip() or lever_region not in {"global", "eu"}:
        raise BoardFetchError("Invalid company or source region")
    if type(max_pages) is not int or not 1 <= max_pages <= 100:
        raise BoardFetchError("Page limit must be between 1 and 100")
    fetched_at = now()
    postings: list[RawPosting] = []
    seen: set[str] = set()
    for page in range(max_pages):
        if source == "greenhouse":
            url = f"https://boards-api.greenhouse.io/v1/boards/{board_token}/jobs?content=true"
        elif source == "ashby":
            url = f"https://api.ashbyhq.com/posting-api/job-board/{board_token}"
        else:
            host = "api.lever.co" if lever_region == "global" else "api.eu.lever.co"
            url = f"https://{host}/v0/postings/{board_token}?mode=json&limit=100&skip={page * 100}"
        response = transport.get(url)
        if response.status != 200:
            raise BoardFetchError("Board did not return a successful response")
        try:
            payload = json.loads(
                response.body.decode("utf-8"),
                object_pairs_hook=_object_without_duplicates,
                parse_constant=_reject_constant,
            )
        except (UnicodeError, json.JSONDecodeError, RecursionError):
            raise BoardFetchError("Board response is not valid UTF-8 JSON") from None
        parser = {"greenhouse": parse_greenhouse, "lever": parse_lever, "ashby": parse_ashby}[
            source
        ]
        batch = parser(payload, board_token, company, fetched_at)
        if source == "lever" and len(batch) > 100:
            raise BoardFetchError("Board response exceeds the requested page size")
        for posting in batch:
            if posting.source_id in seen:
                raise BoardFetchError("Board pages repeat provider identities")
            seen.add(posting.source_id)
            postings.append(posting)
        if source != "lever" or len(batch) < 100:
            return postings
    raise BoardFetchError("Board page limit reached; collection is incomplete")
