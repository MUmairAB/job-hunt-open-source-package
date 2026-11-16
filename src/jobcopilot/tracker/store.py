"""Store job-related email, link it to applications, and list follow-ups.

Only email that passes the job-related filter is stored. Each stored
application email becomes one application event; importing the same mailbox
again adds nothing. An application email is linked to a stored job when the
employer and title are clear, otherwise to the application of an earlier
email in its thread, otherwise to a new application named by the employer the
email states.
"""

import re
import sqlite3
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from uuid import uuid4

from jobcopilot.tracker.link import JobRef, link_message
from jobcopilot.tracker.mbox import MailMessage
from jobcopilot.tracker.rules import (
    PLATFORM_DOMAINS,
    Classification,
    classify,
    context_keys,
    is_job_related,
)

Classifier = Callable[[MailMessage, frozenset[str]], Classification | None]
SHORT_BODY_CHARACTERS = 2000
CHANNELS = {
    "linkedin.com": "linkedin",
    "indeed.com": "indeed",
    "indeedemail.com": "indeed",
    "greenhouse.io": "greenhouse",
    "greenhouse-mail.io": "greenhouse",
    "lever.co": "lever",
    "ashbyhq.com": "ashby",
    "myworkday.com": "workday",
    "smartrecruiters.com": "smartrecruiters",
}
NAME = r"([A-Z][\w&'’-]*(?: (?:of |and |& )?[A-Z][\w&'’-]*){0,4})"
COMPANY_PATTERNS = tuple(
    re.compile(pattern)
    for pattern in (
        rf"[Yy]our application was sent to {NAME}",
        rf"(?:submitted|sent) to {NAME}",
        rf"(?:position|role|opening) (?:at|with) {NAME}",
        rf"(?:applying|application) (?:to|at|with) {NAME}",
        rf"interest in (?:joining )?{NAME}",
        rf"(?:resume|information|details) to {NAME}",
        rf"(?:portez à|candidature chez|candidature à) {NAME}",
        rf"(?m)^{NAME} [·•–-] ",
    )
)
# A signature line such as "Talent Acquisition, Cedarline Logistics".
SIGNATURE = re.compile(rf"^[A-Z][\w ,&/-]{{2,60}}, {NAME}\s*$", re.MULTILINE)
TITLE_PATTERNS = (
    re.compile(r"^indeed application: (.+)$", re.IGNORECASE),
    re.compile(r"application received: (.+)$", re.IGNORECASE),
    re.compile(r"for the ([A-Z][^.\n]{2,80}?) (?:position|role|opening)"),
)
SENDER_NOISE = re.compile(
    r"\b(recruiting|recruitment|careers|talent|team|hiring|hr|jobs|via indeed|people)\b",
    re.IGNORECASE,
)
FINAL = frozenset({"rejection", "offer"})


@dataclass
class ImportSummary:
    read: int = 0
    skipped_undated: int = 0
    not_job_related: int = 0
    duplicates: int = 0
    stored: int = 0
    labels: dict[str, int] = field(default_factory=dict)
    linked_to_jobs: int = 0
    applications_created: int = 0


def _channel(address: str) -> str | None:
    domain = address.rpartition("@")[2].casefold()
    for suffix, name in CHANNELS.items():
        if domain == suffix or domain.endswith("." + suffix):
            return name
    return None


def guess_company(message: MailMessage) -> str:
    """Name the employer an email states: a phrase, a signature, or an organization sender."""
    for pattern in COMPANY_PATTERNS:
        found = pattern.search(message.subject) or pattern.search(message.body_text)
        if found:
            return found.group(1).strip(" .,")[:120]
    signature = SIGNATURE.findall(message.body_text)
    if signature:
        return str(signature[-1]).strip(" .,")[:120]
    cleaned = " ".join(SENDER_NOISE.sub(" ", message.sender_name).split()).strip(" -–")
    if cleaned and cleaned != message.sender_name.strip():
        return cleaned[:120]
    domain = message.sender_address.rpartition("@")[2].casefold()
    if any(domain == item or domain.endswith("." + item) for item in PLATFORM_DOMAINS):
        return "Unknown employer"
    return domain


def guess_title(message: MailMessage) -> str | None:
    for pattern in TITLE_PATTERNS:
        found = pattern.search(message.subject) or pattern.search(message.body_text[:2000])
        if found:
            return " ".join(found.group(1).split())[:160]
    return None


def stored_jobs(connection: sqlite3.Connection) -> list[JobRef]:
    return [
        JobRef(str(row[0]), str(row[1]), str(row[2]))
        for row in connection.execute(
            "SELECT jobs.id, companies.name, jobs.title FROM jobs "
            "JOIN companies ON companies.id = jobs.company_id ORDER BY jobs.id"
        )
    ]


def _refresh(connection: sqlite3.Connection, application_id: int) -> None:
    events = connection.execute(
        "SELECT type, occurred_at FROM application_events WHERE application_id = ? "
        "ORDER BY occurred_at, id",
        (application_id,),
    ).fetchall()
    applied = next((str(row[1]) for row in events if row[0] == "received"), None)
    connection.execute(
        "UPDATE applications SET status = ?, applied_at = COALESCE(?, applied_at) WHERE id = ?",
        (str(events[-1][0]), applied or str(events[0][1]), application_id),
    )


def _same_title(left: str, right: str) -> bool:
    def words(value: str) -> list[str]:
        return re.findall(r"[a-z0-9]+", value.casefold())

    return words(left) == words(right)


def _application(
    connection: sqlite3.Connection, message: MailMessage, job: JobRef | None
) -> tuple[int, bool]:
    """Find or create the application an email belongs to; return its ID and whether new.

    A linked job decides first. Otherwise the email joins its thread's
    application; a thread application without a job takes the linked job.
    """
    thread = connection.execute(
        "SELECT applications.id, applications.job_id FROM application_events "
        "JOIN emails ON emails.id = application_events.email_id "
        "JOIN applications ON applications.id = application_events.application_id "
        "WHERE emails.thread_key = ? ORDER BY application_events.id LIMIT 1",
        (message.thread_key,),
    ).fetchone()
    if job is not None:
        row = connection.execute(
            "SELECT id FROM applications WHERE job_id = ? ORDER BY id LIMIT 1", (int(job.key),)
        ).fetchone()
        if row is not None:
            return int(row[0]), False
        if thread is not None and thread[1] is None:
            connection.execute(
                "UPDATE applications SET job_id = ?, company = ?, title = ? WHERE id = ?",
                (int(job.key), job.company, job.title, int(thread[0])),
            )
            return int(thread[0]), False
    elif thread is not None:
        return int(thread[0]), False
    else:
        tracked = [
            JobRef(f"application:{row[0]}", str(row[1]), str(row[2] or ""))
            for row in connection.execute(
                "SELECT id, company, title FROM applications "
                "WHERE job_id IS NULL AND company IS NOT NULL ORDER BY id"
            )
        ]
        earlier = link_message(message, tracked)
        stated = guess_title(message)
        if earlier is not None and (
            not stated or not earlier.title or _same_title(stated, earlier.title)
        ):
            return int(earlier.key.removeprefix("application:")), False
    cursor = connection.execute(
        "INSERT INTO applications (job_id, company, title, status, channel) "
        "VALUES (?, ?, ?, 'received', ?)",
        (
            int(job.key) if job is not None else None,
            job.company if job is not None else guess_company(message),
            job.title if job is not None else guess_title(message),
            _channel(message.sender_address),
        ),
    )
    return int(cursor.lastrowid or 0), True


def import_messages(
    connection: sqlite3.Connection,
    parsed: Iterable[MailMessage | None],
    imported_at: str,
    classifier: Classifier = classify,
) -> ImportSummary:
    """Store job-related email in date order, atomically, and record application events."""
    summary = ImportSummary()
    kept: list[MailMessage] = []
    for message in parsed:
        summary.read += 1
        if message is None:
            summary.skipped_undated += 1
        elif is_job_related(message):
            kept.append(message)
        else:
            # Later context can make it job-related; its opening is enough for the rules.
            kept.append(replace(message, body_text=message.body_text[:SHORT_BODY_CHARACTERS]))
    kept.sort(key=lambda item: (item.date, item.message_id))
    jobs = stored_jobs(connection)
    known: set[str] = {
        key
        for thread, sender in connection.execute(
            "SELECT thread_key, \"from\" FROM emails WHERE class IS NOT NULL AND class != 'other'"
        )
        for key in (str(thread), "@" + str(sender).rpartition("@")[2])
    }
    savepoint = f"tracker_{uuid4().hex}"
    connection.execute(f"SAVEPOINT {savepoint}")
    try:
        for message in kept:
            if not is_job_related(message, frozenset(known)):
                summary.not_job_related += 1
                continue
            decision = classifier(message, frozenset(known))
            label = decision.label if decision is not None else "other"
            source = "model" if decision is not None and decision.rule == "model" else "rule"
            cursor = connection.execute(
                'INSERT OR IGNORE INTO emails (message_id, "from", sender_name, subject, date, '
                "body_text, class, class_source, thread_key, imported_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    message.message_id,
                    message.sender_address,
                    message.sender_name,
                    message.subject,
                    message.date,
                    message.body_text,
                    label,
                    source,
                    message.thread_key,
                    imported_at,
                ),
            )
            if cursor.rowcount == 0:
                summary.duplicates += 1
                continue
            summary.stored += 1
            summary.labels[label] = summary.labels.get(label, 0) + 1
            if label == "other":
                continue
            known |= context_keys(message)
            job = link_message(message, jobs)
            summary.linked_to_jobs += job is not None
            application_id, created = _application(connection, message, job)
            summary.applications_created += created
            connection.execute(
                "INSERT INTO application_events (application_id, type, email_id, occurred_at) "
                "VALUES (?, ?, ?, ?)",
                (application_id, label, cursor.lastrowid, message.date),
            )
            _refresh(connection, application_id)
        connection.execute(f"RELEASE SAVEPOINT {savepoint}")
    except BaseException:
        connection.execute(f"ROLLBACK TO SAVEPOINT {savepoint}")
        connection.execute(f"RELEASE SAVEPOINT {savepoint}")
        raise
    return summary


@dataclass(frozen=True)
class Application:
    id: int
    company: str | None
    title: str | None
    job_id: int | None
    status: str
    applied_at: str | None
    last_event_at: str
    channel: str | None
    events: int


def list_applications(connection: sqlite3.Connection) -> list[Application]:
    """List tracked applications, most recent activity first."""
    rows = connection.execute(
        "SELECT applications.id, applications.company, applications.title, "
        "applications.job_id, applications.status, applications.applied_at, "
        "MAX(application_events.occurred_at), applications.channel, COUNT(*) "
        "FROM applications JOIN application_events "
        "ON application_events.application_id = applications.id "
        "GROUP BY applications.id ORDER BY MAX(application_events.occurred_at) DESC, "
        "applications.id"
    ).fetchall()
    return [
        Application(
            int(row[0]),
            row[1],
            row[2],
            None if row[3] is None else int(row[3]),
            str(row[4]),
            row[5],
            str(row[6]),
            row[7],
            int(row[8]),
        )
        for row in rows
    ]


def follow_ups(
    connection: sqlite3.Connection, today: date, days: int
) -> list[tuple[Application, int]]:
    """List open applications silent for at least `days`, with the days of silence."""
    due = []
    for application in list_applications(connection):
        if application.status in FINAL:
            continue
        last = datetime.fromisoformat(application.last_event_at).date()
        silent = (today - last).days
        if silent >= days:
            due.append((application, silent))
    return sorted(due, key=lambda item: -item[1])
