"""Check mbox reading with synthetic messages."""

import mailbox
from email.message import EmailMessage
from pathlib import Path

import pytest

from jobcopilot.tracker.mbox import MailboxError, parse_message, read_mbox


def _message(**headers: str) -> EmailMessage:
    message = EmailMessage()
    for name, value in headers.items():
        message[name.replace("_", "-")] = value
    return message


def _write(path: Path, messages: list[EmailMessage | bytes]) -> Path:
    box = mailbox.mbox(path)
    for message in messages:
        box.add(message)
    box.flush()
    box.close()
    return path


def test_plain_message_with_thread_and_encoded_subject(tmp_path: Path) -> None:
    message = _message(
        From='"Northwind Recruiting" <No-Reply@Jobs.Northwind.example>',
        To="avery.synthetic@example.invalid",
        Subject="=?utf-8?q?Your_application_=E2=80=93_ML_Engineer?=",
        Date="Mon, 14 Sep 2026 15:02:00 -0400",
        Message_ID="<b@mail.example.invalid>",
        References="<a@mail.example.invalid> <b0@mail.example.invalid>",
    )
    message.set_content("Hi Avery,\n\n   Thanks for   applying.\n")
    (parsed,) = read_mbox(_write(tmp_path / "box.mbox", [message]))
    assert parsed is not None
    assert parsed.message_id == "<b@mail.example.invalid>"
    assert parsed.thread_key == "<a@mail.example.invalid>"
    assert parsed.sender_name == "Northwind Recruiting"
    assert parsed.sender_address == "no-reply@jobs.northwind.example"
    assert parsed.subject == "Your application – ML Engineer"
    assert parsed.date == "2026-09-14T19:02:00+00:00"
    assert parsed.body_text == "Hi Avery,\nThanks for applying."


def test_html_bodies_alternatives_and_gmail_threads() -> None:
    html_only = _message(Date="Tue, 15 Sep 2026 10:00:00 +0000", Message_ID="<h@x.invalid>")
    html_only.set_content(
        "<html><body><p>Hello</p><script>x()</script><p>We'd like to talk.</p></body></html>",
        subtype="html",
    )
    parsed = parse_message(html_only.as_bytes())
    assert parsed is not None and parsed.body_text == "Hello\nWe'd like to talk."
    both = _message(Date="Tue, 15 Sep 2026 10:00:00 +0000", X_GM_THRID="1793")
    both.set_content("Plain wins.")
    both.add_alternative("<p>HTML loses.</p>", subtype="html")
    parsed = parse_message(both.as_bytes())
    assert parsed is not None
    assert parsed.body_text == "Plain wins." and parsed.thread_key == "gmail:1793"
    # A missing Message-ID becomes a stable hash of the raw message.
    assert parsed.message_id.startswith("<sha256-")
    assert parse_message(both.as_bytes()) == parsed


def test_dates_charsets_and_skips() -> None:
    naive = _message(Date="Tue, 15 Sep 2026 10:00:00 -0000", Message_ID="<n@x.invalid>")
    naive.set_content("x")
    parsed = parse_message(naive.as_bytes())
    assert parsed is not None and parsed.date == "2026-09-15T10:00:00+00:00"
    undated = _message(Message_ID="<u@x.invalid>")
    undated.set_content("x")
    assert parse_message(undated.as_bytes()) is None
    garbled = _message(Date="not a date", Message_ID="<g@x.invalid>")
    garbled.set_content("x")
    assert parse_message(garbled.as_bytes()) is None
    raw = (
        b"From: a@x.invalid\r\nDate: Tue, 15 Sep 2026 10:00:00 +0000\r\n"
        b"Message-ID: <c@x.invalid>\r\nContent-Type: text/plain; charset=x-unknown\r\n\r\n"
        b"caf\xc3\xa9 offer\r\n"
    )
    parsed = parse_message(raw)
    assert parsed is not None and parsed.body_text == "café offer"


def test_missing_mailbox_is_refused(tmp_path: Path) -> None:
    with pytest.raises(MailboxError):
        list(read_mbox(tmp_path / "absent.mbox"))
