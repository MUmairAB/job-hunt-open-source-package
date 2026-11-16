"""Read email from a local mbox file, such as a Google Takeout export.

Nothing is sent anywhere. Messages without a usable date are skipped and
counted; a missing Message-ID is replaced by a hash of the raw message.
"""

import hashlib
import mailbox
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC
from email import message_from_bytes, policy
from email.message import EmailMessage
from email.utils import getaddresses, parsedate_to_datetime
from pathlib import Path

from jobcopilot.ingest.normalize import normalize_text
from jobcopilot.sources.boards import html_to_text

MAX_BODY_CHARACTERS = 20_000


class MailboxError(ValueError):
    """Report an unreadable mailbox without echoing message content."""


@dataclass(frozen=True)
class MailMessage:
    """The parts of one email the tracker uses; the date is ISO 8601 in UTC."""

    message_id: str
    thread_key: str
    sender_name: str
    sender_address: str
    subject: str
    date: str
    body_text: str


def _ids(value: str | None) -> list[str]:
    return [part for part in (value or "").split() if part.startswith("<") and part.endswith(">")]


def _body(message: EmailMessage) -> str:
    part = message.get_body(preferencelist=("plain", "html"))
    if part is None:
        return ""
    try:
        content = part.get_content()
    except (LookupError, UnicodeError, KeyError):
        payload = part.get_payload(decode=True)
        content = payload.decode("utf-8", "replace") if isinstance(payload, bytes) else ""
    if not isinstance(content, str):
        return ""
    if part.get_content_subtype() == "html":
        content = html_to_text(content)
    lines = [" ".join(line.split()) for line in content.splitlines()]
    return "\n".join(line for line in lines if line)[:MAX_BODY_CHARACTERS]


def parse_message(raw: bytes) -> MailMessage | None:
    """Parse one raw message; return None when it has no usable date."""
    message = message_from_bytes(raw, policy=policy.default)
    if not isinstance(message, EmailMessage):
        return None
    try:
        parsed = parsedate_to_datetime(str(message.get("Date", "")))
    except (TypeError, ValueError, IndexError):
        return None
    if parsed is None:
        return None
    moment = parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)
    message_id = next(iter(_ids(str(message.get("Message-ID", "")))), None)
    if message_id is None:
        message_id = f"<sha256-{hashlib.sha256(raw).hexdigest()[:32]}@mbox.invalid>"
    gmail_thread = str(message.get("X-GM-THRID", "")).strip()
    references = _ids(str(message.get("References", "")))
    replied = _ids(str(message.get("In-Reply-To", "")))
    if gmail_thread:
        thread_key = f"gmail:{gmail_thread}"
    else:
        thread_key = (references or replied or [message_id])[0]
    addresses = getaddresses([str(message.get("From", ""))])
    name, address = addresses[0] if addresses else ("", "")
    return MailMessage(
        message_id=message_id,
        thread_key=thread_key,
        sender_name=normalize_text(name),
        sender_address=address.strip().casefold(),
        subject=normalize_text(str(message.get("Subject", ""))),
        date=moment.isoformat(timespec="seconds"),
        body_text=_body(message),
    )


def read_mbox(path: Path) -> Iterator[MailMessage | None]:
    """Yield parsed messages in file order; None marks a skipped message."""
    if not path.is_file():
        raise MailboxError("Mailbox path must be an existing mbox file")
    box = mailbox.mbox(path, create=False)
    try:
        for key in box.iterkeys():
            yield parse_message(box.get_bytes(key))
    finally:
        box.close()
