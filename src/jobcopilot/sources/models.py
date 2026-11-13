"""Validate source records without fetching their URLs."""

import hashlib
import json
from datetime import datetime
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, JsonValue, field_validator

SourceName = Literal["greenhouse", "lever", "ashby", "jobbank", "adzuna", "jooble", "paste"]


def validate_reference_url(value: str) -> str:
    """Accept an HTTPS reference; this is not permission to fetch it."""
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except ValueError:
        raise ValueError("Invalid source reference URL") from None
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or port == 0
        or any(character.isspace() or ord(character) < 32 for character in value)
        or "\\" in value
    ):
        raise ValueError("Source references require HTTPS without credentials")
    return value


class RawPosting(BaseModel):
    """Preserve source identity, immutable text and the original JSON payload.

    Source IDs must include board identity when the provider uses board-local IDs.
    URLs are references only: source authorization and network destination checks
    belong to the fetching boundary, including blocked domains and DNS resolution.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    source: SourceName
    source_id: str
    url: str | None = None
    fetched_at: datetime
    title: str | None = None
    company: str | None = None
    location: str | None = None
    description_text: str
    payload_json: str

    @field_validator("payload_json")
    @classmethod
    def canonicalize_payload(cls, value: str) -> str:
        """Keep an immutable JSON object snapshot and reject nonfinite values."""
        try:
            payload = json.loads(value)
            if not isinstance(payload, dict):
                raise ValueError("Payload must be a JSON object")
            return json.dumps(payload, sort_keys=True, ensure_ascii=False, allow_nan=False)
        except (ValueError, TypeError):
            raise ValueError("Payload must be a finite JSON object") from None

    @property
    def payload(self) -> dict[str, JsonValue]:
        """Return a fresh copy so callers cannot mutate source provenance."""
        payload: dict[str, JsonValue] = json.loads(self.payload_json)
        return payload

    @field_validator("source_id", "description_text")
    @classmethod
    def require_content(cls, value: str) -> str:
        """Reject empty identity or text while preserving exact source offsets."""
        if not value.strip():
            raise ValueError("Source identity and description must not be empty")
        return value

    @field_validator("url")
    @classmethod
    def validate_url(cls, value: str | None) -> str | None:
        """Validate optional reference syntax without accessing the network."""
        return validate_reference_url(value) if value is not None else None

    @field_validator("fetched_at")
    @classmethod
    def require_timezone(cls, value: datetime) -> datetime:
        """Require an unambiguous timestamp for provenance."""
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("Fetch timestamp must include a timezone")
        return value

    @property
    def content_hash(self) -> str:
        """Hash source content independently of fetch time and key ordering."""
        content = {
            "url": self.url,
            "title": self.title,
            "company": self.company,
            "location": self.location,
            "description_text": self.description_text,
            "payload": self.payload,
        }
        serialized = json.dumps(content, sort_keys=True, ensure_ascii=False, allow_nan=False)
        return hashlib.sha256(serialized.encode("utf-8")).hexdigest()
