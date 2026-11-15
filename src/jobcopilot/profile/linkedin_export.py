"""Read a LinkedIn data export from local CSV files; LinkedIn itself is never contacted."""

import csv
import io
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from jobcopilot.ingest.normalize import normalize_text
from jobcopilot.profile.evidence import EvidenceDraft, EvidenceError, content_ref

MAX_FILE_BYTES = 20_000_000
HEADER_SEARCH_ROWS = 20
# Ordered so the more specific header sets are tried first.
KINDS: tuple[tuple[str, frozenset[str]], ...] = (
    ("connections", frozenset({"First Name", "Last Name", "Company", "Position"})),
    ("profile", frozenset({"First Name", "Last Name", "Headline"})),
    ("positions", frozenset({"Company Name", "Title", "Started On"})),
    ("education", frozenset({"School Name", "Degree Name"})),
)


@dataclass(frozen=True)
class ConnectionRecord:
    """Keep only what referral matching needs about another person."""

    name: str
    company_raw: str | None
    position: str | None
    connected_on: str | None


@dataclass(frozen=True)
class LinkedInExport:
    drafts: list[EvidenceDraft]
    connections: list[ConnectionRecord]
    files_used: list[str]
    files_ignored: list[str]


def _table(path: Path) -> tuple[str | None, list[dict[str, str]]]:
    """Find the header row after any preamble and classify the file by its columns."""
    raw = path.read_bytes()
    if len(raw) > MAX_FILE_BYTES:
        raise EvidenceError(f"Export file is larger than 20 MB: {path.name}")
    try:
        rows = list(csv.reader(io.StringIO(raw.decode("utf-8-sig"))))
    except (UnicodeDecodeError, csv.Error):
        raise EvidenceError(f"Export file is not readable UTF-8 CSV: {path.name}") from None
    for index, row in enumerate(rows[:HEADER_SEARCH_ROWS]):
        header = [cell.strip() for cell in row]
        names = set(header)
        kind = next((name for name, required in KINDS if required <= names), None)
        if kind is None and header == ["Name"] and "skill" in path.stem.casefold():
            kind = "skills"
        if kind is not None:
            records = [
                {key: (value or "").strip() for key, value in zip(header, values, strict=False)}
                for values in rows[index + 1 :]
                if any(cell.strip() for cell in values)
            ]
            return kind, records
    return None, []


def _clean(value: str | None) -> str:
    return normalize_text(value or "")


def read_linkedin_export(directory: Path) -> LinkedInExport:
    """Build evidence from profile, positions, skills and education, plus connections."""
    if not directory.is_dir():
        raise EvidenceError("LinkedIn export path must be a directory")
    drafts: list[EvidenceDraft] = []
    connections: list[ConnectionRecord] = []
    used: list[str] = []
    ignored: list[str] = []
    for path in sorted(directory.rglob("*.csv")):
        kind, records = _table(path)
        if kind is None:
            ignored.append(path.name)
            continue
        used.append(path.name)
        for record in records:
            if kind == "profile":
                summary = _clean(record.get("Summary"))
                if summary:
                    drafts.append(
                        EvidenceDraft(
                            "linkedin",
                            "linkedin:profile:summary",
                            summary,
                            context="LinkedIn profile summary",
                        )
                    )
            elif kind == "positions":
                title, company = _clean(record.get("Title")), _clean(record.get("Company Name"))
                if not title or not company:
                    continue
                description = _clean(record.get("Description"))
                started, finished = (
                    _clean(record.get("Started On")),
                    _clean(record.get("Finished On")),
                )
                text = f"{title} at {company}" + (f": {description}" if description else "")
                drafts.append(
                    EvidenceDraft(
                        "linkedin",
                        content_ref("linkedin:position", company, title, started),
                        text,
                        context="LinkedIn position",
                        date=f"{started} to {finished or 'present'}" if started else None,
                    )
                )
            elif kind == "skills":
                name = _clean(record.get("Name"))
                if name:
                    drafts.append(
                        EvidenceDraft(
                            "linkedin",
                            f"linkedin:skill:{name.casefold()}",
                            f"Lists {name} as a skill on LinkedIn.",
                            context="LinkedIn skills",
                        )
                    )
            elif kind == "education":
                school = _clean(record.get("School Name"))
                if not school:
                    continue
                degree = _clean(record.get("Degree Name"))
                start, end = _clean(record.get("Start Date")), _clean(record.get("End Date"))
                notes = _clean(record.get("Notes")).rstrip(".")
                text = ", ".join(part for part in (degree, school) if part)
                if start and end:
                    text += f", {start} to {end}"
                text += "." + (f" {notes}." if notes else "")
                drafts.append(
                    EvidenceDraft(
                        "linkedin",
                        content_ref("linkedin:education", school, degree, start),
                        text,
                        context="LinkedIn education",
                    )
                )
            else:
                name = _clean(f"{record.get('First Name', '')} {record.get('Last Name', '')}")
                if name:
                    connections.append(
                        ConnectionRecord(
                            name=name,
                            company_raw=_clean(record.get("Company")) or None,
                            position=_clean(record.get("Position")) or None,
                            connected_on=_clean(record.get("Connected On")) or None,
                        )
                    )
    unique: dict[str, EvidenceDraft] = {}
    for draft in drafts:
        unique.setdefault(draft.source_ref, draft)
    return LinkedInExport(list(unique.values()), connections, used, ignored)


def store_connections(connection: sqlite3.Connection, records: list[ConnectionRecord]) -> int:
    """Replace stored connections with the latest export, atomically."""
    savepoint = f"connections_{uuid4().hex}"
    connection.execute(f"SAVEPOINT {savepoint}")
    try:
        connection.execute("DELETE FROM connections")
        connection.executemany(
            "INSERT INTO connections (name, company_raw, position, connected_on) "
            "VALUES (?, ?, ?, ?)",
            [(item.name, item.company_raw, item.position, item.connected_on) for item in records],
        )
        connection.execute(f"RELEASE SAVEPOINT {savepoint}")
    except BaseException:
        connection.execute(f"ROLLBACK TO SAVEPOINT {savepoint}")
        connection.execute(f"RELEASE SAVEPOINT {savepoint}")
        raise
    return len(records)
