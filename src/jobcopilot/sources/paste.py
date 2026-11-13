"""Import pasted posting text without network access or markup execution."""

import hashlib
import json
from datetime import UTC, datetime

from jobcopilot.sources.models import RawPosting


def import_pasted_text(
    text: str,
    *,
    url: str | None = None,
    title: str | None = None,
    company: str | None = None,
    location: str | None = None,
    fetched_at: datetime | None = None,
) -> RawPosting:
    """Preserve pasted text, including text supplied with blocked-domain links.

    An origin URL is metadata only. No URL, markup or embedded instruction is
    fetched or executed. Missing company/title remain unknown until reviewed.
    """
    identity = url if url is not None else text
    return RawPosting(
        source="paste",
        source_id=hashlib.sha256(identity.encode("utf-8")).hexdigest(),
        url=url,
        fetched_at=fetched_at if fetched_at is not None else datetime.now(UTC),
        title=title,
        company=company,
        location=location,
        description_text=text,
        payload_json=json.dumps({"text": text}, ensure_ascii=False),
    )
