"""Parse public board responses offline; retain each original job as provenance."""

import json
import re
from datetime import datetime
from html import unescape
from html.parser import HTMLParser
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, JsonValue, ValidationError

from jobcopilot.sources.models import RawPosting, SourceName


class _JobPayload(BaseModel):
    model_config = ConfigDict(strict=True)

    payload: dict[str, JsonValue]


class SourcePayloadError(ValueError):
    """Report invalid board data without exposing its contents."""


class _TextParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.hidden: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in {"script", "style"}:
            self.hidden.append(tag)
        elif not self.hidden and tag in {
            "p",
            "div",
            "br",
            "li",
            "ul",
            "ol",
            "h1",
            "h2",
            "h3",
            "h4",
            "h5",
            "h6",
            "section",
            "article",
            "blockquote",
            "tr",
            "td",
            "th",
            "hr",
        }:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if self.hidden:
            if tag == self.hidden[-1]:
                self.hidden.pop()
        else:
            self.handle_starttag(tag, [])

    def handle_data(self, data: str) -> None:
        if not self.hidden:
            self.parts.append(data)


def _html_text(value: str, *, encoded: bool = False) -> str:
    parser = _TextParser()
    # Greenhouse encodes editor HTML; decode one layer before parsing markup.
    parser.feed(unescape(value) if encoded else value)
    parser.close()
    lines = [re.sub(r"[^\S\n]+", " ", line).strip() for line in "".join(parser.parts).splitlines()]
    return "\n".join(line for line in lines if line)


def html_to_text(value: str) -> str:
    """Convert HTML to text with one line per block element, dropping scripts and styles."""
    return _html_text(value)


def _object(value: object) -> dict[str, object]:
    if not isinstance(value, dict) or any(not isinstance(key, str) for key in value):
        raise SourcePayloadError("Expected a job object")
    return value


def _string(value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        raise SourcePayloadError("Missing or invalid required text")
    return value


def _optional_string(value: object) -> str | None:
    return None if value is None else _string(value)


def _jobs(payload: object, *, wrapped: bool) -> list[object]:
    value = _object(payload).get("jobs") if wrapped else payload
    if not isinstance(value, list):
        raise SourcePayloadError("Expected a job list")
    return value


def _posting(
    source: SourceName,
    board: str,
    company: str,
    fetched_at: datetime,
    job: dict[str, object],
    provider_id: str,
    url: str,
    title: str,
    description: str,
    location: str | None,
) -> RawPosting:
    try:
        _JobPayload.model_validate({"payload": job})
        payload_json = json.dumps(job, ensure_ascii=False, allow_nan=False)
        payload_json.encode("utf-8")
        return RawPosting(
            source=source,
            source_id=json.dumps([_string(board), provider_id], ensure_ascii=False),
            company=_string(company),
            fetched_at=fetched_at,
            url=url,
            title=title,
            description_text=description,
            location=location,
            payload_json=payload_json,
        )
    except (ValidationError, TypeError, ValueError, OverflowError, RecursionError):
        raise SourcePayloadError("Invalid job provenance or content") from None


def _validate_context(board: str, company: str, fetched_at: datetime) -> None:
    _string(board)
    _string(company)
    if not isinstance(fetched_at, datetime) or fetched_at.utcoffset() is None:
        raise SourcePayloadError("Fetch timestamp must include a timezone")


def _append(postings: list[RawPosting], posting: RawPosting, seen: set[str]) -> None:
    if posting.source_id in seen:
        raise SourcePayloadError("Duplicate provider job identity")
    seen.add(posting.source_id)
    postings.append(posting)


def parse_greenhouse(
    payload: object, board_token: str, company: str, fetched_at: datetime
) -> list[RawPosting]:
    """Parse a Greenhouse jobs response fetched with content=true atomically."""
    _validate_context(board_token, company, fetched_at)
    postings: list[RawPosting] = []
    seen: set[str] = set()
    for value in _jobs(payload, wrapped=True):
        job = _object(value)
        identifier = job.get("id")
        if type(identifier) is not int or identifier <= 0:
            raise SourcePayloadError("Missing or invalid provider job identity")
        location = job.get("location")
        location_name = (
            None if location is None else _optional_string(_object(location).get("name"))
        )
        _append(
            postings,
            _posting(
                "greenhouse",
                board_token,
                company,
                fetched_at,
                job,
                str(identifier),
                _string(job.get("absolute_url")),
                _string(job.get("title")),
                _html_text(_string(job.get("content")), encoded=True),
                location_name,
            ),
            seen,
        )
    return postings


def parse_lever(
    payload: object, board_token: str, company: str, fetched_at: datetime
) -> list[RawPosting]:
    """Parse an ungrouped Lever JSON posting list atomically."""
    _validate_context(board_token, company, fetched_at)
    postings: list[RawPosting] = []
    seen: set[str] = set()
    for value in _jobs(payload, wrapped=False):
        job = _object(value)
        identifier = _string(job.get("id"))
        sections: list[str] = []
        description = job.get("description")
        if description is not None:
            if not isinstance(description, str):
                raise SourcePayloadError("Invalid description section")
            sections.append(_html_text(description))
        lists = job.get("lists", [])
        if not isinstance(lists, list):
            raise SourcePayloadError("Invalid description sections")
        for section in lists:
            item = _object(section)
            sections.extend([_string(item.get("text")), _html_text(_string(item.get("content")))])
        for field in ("additional", "salaryDescription"):
            content = job.get(field)
            if content is not None:
                if not isinstance(content, str):
                    raise SourcePayloadError("Invalid description section")
                sections.append(_html_text(content))
        categories = job.get("categories")
        location = (
            None if categories is None else _optional_string(_object(categories).get("location"))
        )
        _append(
            postings,
            _posting(
                "lever",
                board_token,
                company,
                fetched_at,
                job,
                identifier,
                _string(job.get("hostedUrl")),
                _string(job.get("text")),
                "\n".join(section for section in sections if section),
                location,
            ),
            seen,
        )
    return postings


def parse_ashby(
    payload: object, board_token: str, company: str, fetched_at: datetime
) -> list[RawPosting]:
    """Parse listed Ashby postings, deriving identity from the hosted job URL."""
    _validate_context(board_token, company, fetched_at)
    postings: list[RawPosting] = []
    seen: set[str] = set()
    for value in _jobs(payload, wrapped=True):
        job = _object(value)
        listed = job.get("isListed")
        if type(listed) is not bool:
            raise SourcePayloadError("Missing or invalid listing visibility")
        if not listed:
            continue
        url = _string(job.get("jobUrl"))
        try:
            parsed = urlsplit(url)
        except ValueError:
            raise SourcePayloadError("Invalid hosted job identity") from None
        if parsed.hostname != "jobs.ashbyhq.com" or not parsed.path.strip("/"):
            raise SourcePayloadError("Invalid hosted job identity")
        # The public schema documents jobUrl, not a provider ID or fixed path shape.
        identifier = url
        _append(
            postings,
            _posting(
                "ashby",
                board_token,
                company,
                fetched_at,
                job,
                identifier,
                url,
                _string(job.get("title")),
                _html_text(_string(job.get("descriptionHtml"))),
                _optional_string(job.get("location")),
            ),
            seen,
        )
    return postings
