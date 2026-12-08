"""Store evidence items with stable IDs, linked skills and review status."""

import hashlib
import re
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict

from jobcopilot.ingest.normalize import normalize_text
from jobcopilot.profile.skill_scan import build_patterns, detect_skills

EvidenceSource = Literal["cv", "github", "portfolio", "linkedin", "note"]
ReviewStatus = Literal["pending", "confirmed", "rejected", "withdrawn"]
SOURCES = frozenset({"cv", "github", "portfolio", "linkedin", "note"})
MAX_TEXT_CHARACTERS = 4000


class EvidenceError(ValueError):
    """Reject malformed evidence drafts and invalid review actions."""


def content_ref(prefix: str, *parts: str | None) -> str:
    """Derive a stable reference for items without a natural identity."""
    joined = "\n".join(part or "" for part in parts)
    return f"{prefix}:{hashlib.sha256(joined.encode('utf-8')).hexdigest()[:16]}"


@dataclass(frozen=True)
class EvidenceDraft:
    """Describe one evidence item before it receives a stable ID."""

    source: EvidenceSource
    source_ref: str
    text: str
    context: str | None = None
    url: str | None = None
    date: str | None = None

    def __post_init__(self) -> None:
        if self.source not in SOURCES:
            raise EvidenceError("Unknown evidence source")
        if not isinstance(self.source_ref, str) or not 1 <= len(self.source_ref) <= 300:
            raise EvidenceError("Evidence needs a source reference")
        text = normalize_text(self.text) if isinstance(self.text, str) else ""
        if not text or len(text) > MAX_TEXT_CHARACTERS or text != self.text:
            raise EvidenceError("Evidence text must be normalized and nonempty")


class EvidenceSummary(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True)

    source: str
    created: int
    updated: int
    unchanged: int
    withdrawn: int
    skill_links: int


class EvidenceItem(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True)

    id: str
    source: str
    text: str
    context: str | None
    url: str | None
    date: str | None
    review_status: ReviewStatus
    skills: tuple[str, ...]


def _next_number(connection: sqlite3.Connection) -> int:
    row = connection.execute("SELECT MAX(CAST(substr(id, 4) AS INTEGER)) FROM evidence").fetchone()
    return int(row[0] or 0) + 1


def store_evidence(
    connection: sqlite3.Connection,
    source: EvidenceSource,
    drafts: Sequence[EvidenceDraft],
    imported_at: str,
) -> EvidenceSummary:
    """Replace one source's evidence atomically while keeping IDs stable.

    An item keeps its ID while its source reference is unchanged. Changed text
    returns it to pending review. Items missing from this import become
    withdrawn rather than deleted, so earlier citations remain traceable.
    Usable skill links are recomputed from the text on every import. Existing
    unapproved associations remain as provenance while the text is unchanged.
    """
    if source not in SOURCES:
        raise EvidenceError("Unknown evidence source")
    references = [draft.source_ref for draft in drafts]
    if len(set(references)) != len(references):
        raise EvidenceError("Two evidence items share a source reference")
    if any(draft.source != source for draft in drafts):
        raise EvidenceError("Every draft must come from the imported source")
    # Open the savepoint first: seeding skills writes, and a write before the
    # savepoint would start an outer transaction that releasing never commits.
    savepoint = f"evidence_{uuid4().hex}"
    connection.execute(f"SAVEPOINT {savepoint}")
    created = updated = unchanged = links = 0
    try:
        patterns = build_patterns(connection)
        existing = {
            str(row[0]): row
            for row in connection.execute(
                "SELECT source_ref, id, text, context, url, date, review_status "
                "FROM evidence WHERE source = ? AND source_ref IS NOT NULL",
                (source,),
            )
        }
        number = _next_number(connection)
        for draft in drafts:
            row = existing.get(draft.source_ref)
            facts = (draft.text, draft.context, draft.url, draft.date)
            if row is None:
                evidence_id = f"EV-{number:03d}"
                number += 1
                connection.execute(
                    "INSERT INTO evidence (id, source, text, url, date, source_ref, context, "
                    "review_status, imported_at) VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', ?)",
                    (
                        evidence_id,
                        source,
                        draft.text,
                        draft.url,
                        draft.date,
                        draft.source_ref,
                        draft.context,
                        imported_at,
                    ),
                )
                created += 1
            else:
                evidence_id = str(row[1])
                if (row[2], row[3], row[4], row[5]) != facts or row[6] == "withdrawn":
                    connection.execute(
                        "UPDATE evidence SET text = ?, context = ?, url = ?, date = ?, "
                        "review_status = 'pending', imported_at = ? WHERE id = ?",
                        (
                            draft.text,
                            draft.context,
                            draft.url,
                            draft.date,
                            imported_at,
                            evidence_id,
                        ),
                    )
                    updated += 1
                else:
                    unchanged += 1
            if row is not None and row[2] == draft.text:
                # Keep reviewed-out associations as provenance while refreshing usable links.
                connection.execute(
                    "DELETE FROM evidence_skills WHERE evidence_id = ? AND skill_id IN "
                    "(SELECT id FROM skills WHERE review_status = 'approved')",
                    (evidence_id,),
                )
            else:
                connection.execute(
                    "DELETE FROM evidence_skills WHERE evidence_id = ?", (evidence_id,)
                )
            names = sorted(detect_skills(draft.text, patterns))
            if names:
                placeholders = ",".join("?" for _ in names)
                cursor = connection.execute(
                    "INSERT OR IGNORE INTO evidence_skills (evidence_id, skill_id) "
                    f"SELECT ?, id FROM skills WHERE canonical_name IN ({placeholders}) "
                    "AND review_status = 'approved'",
                    (evidence_id, *names),
                )
                links += cursor.rowcount
        missing = set(existing) - set(references)
        withdrawn = 0
        for reference in sorted(missing):
            cursor = connection.execute(
                "UPDATE evidence SET review_status = 'withdrawn' "
                "WHERE source = ? AND source_ref = ? AND review_status != 'withdrawn'",
                (source, reference),
            )
            withdrawn += cursor.rowcount
        connection.execute(f"RELEASE SAVEPOINT {savepoint}")
    except BaseException:
        connection.execute(f"ROLLBACK TO SAVEPOINT {savepoint}")
        connection.execute(f"RELEASE SAVEPOINT {savepoint}")
        raise
    return EvidenceSummary(
        source=source,
        created=created,
        updated=updated,
        unchanged=unchanged,
        withdrawn=withdrawn,
        skill_links=links,
    )


def _items(connection: sqlite3.Connection, where: str, values: Sequence[str]) -> list[EvidenceItem]:
    rows = connection.execute(
        "SELECT id, source, text, context, url, date, review_status FROM evidence "
        f"{where} ORDER BY CAST(substr(id, 4) AS INTEGER)",
        values,
    ).fetchall()
    items = []
    for row in rows:
        skills = tuple(
            str(name[0])
            for name in connection.execute(
                "SELECT skills.canonical_name FROM evidence_skills "
                "JOIN skills ON skills.id = evidence_skills.skill_id "
                "WHERE evidence_skills.evidence_id = ? AND skills.review_status = 'approved' "
                "ORDER BY skills.canonical_name",
                (row[0],),
            )
        )
        items.append(
            EvidenceItem(
                id=str(row[0]),
                source=str(row[1]),
                text=str(row[2]),
                context=None if row[3] is None else str(row[3]),
                url=None if row[4] is None else str(row[4]),
                date=None if row[5] is None else str(row[5]),
                review_status=row[6],
                skills=skills,
            )
        )
    return items


def list_evidence(
    connection: sqlite3.Connection,
    status: ReviewStatus | None = None,
    source: EvidenceSource | None = None,
) -> list[EvidenceItem]:
    """List evidence in ID order, optionally filtered by review status and source."""
    clauses: list[str] = []
    values: list[str] = []
    if status is not None:
        if status not in {"pending", "confirmed", "rejected", "withdrawn"}:
            raise EvidenceError("Unknown evidence review status")
        clauses.append("review_status = ?")
        values.append(status)
    if source is not None:
        if source not in SOURCES:
            raise EvidenceError("Unknown evidence source")
        clauses.append("source = ?")
        values.append(source)
    where = "WHERE " + " AND ".join(clauses) if clauses else ""
    return _items(connection, where, values)


def set_evidence_status(
    connection: sqlite3.Connection,
    evidence_ids: Sequence[str],
    status: Literal["confirmed", "rejected", "pending"],
) -> list[EvidenceItem]:
    """Record the owner's review of evidence; withdrawn items cannot be confirmed."""
    if status not in {"confirmed", "rejected", "pending"}:
        raise EvidenceError("Choose confirmed, rejected or pending")
    if not evidence_ids:
        raise EvidenceError("Provide at least one evidence ID")
    savepoint = f"evidence_{uuid4().hex}"
    connection.execute(f"SAVEPOINT {savepoint}")
    try:
        for evidence_id in evidence_ids:
            row = connection.execute(
                "SELECT review_status FROM evidence WHERE id = ?", (evidence_id,)
            ).fetchone()
            if row is None:
                raise EvidenceError(f"Unknown evidence ID: {evidence_id}")
            if row[0] == "withdrawn":
                raise EvidenceError(f"Evidence is no longer in its source: {evidence_id}")
            connection.execute(
                "UPDATE evidence SET review_status = ? WHERE id = ?", (status, evidence_id)
            )
        connection.execute(f"RELEASE SAVEPOINT {savepoint}")
    except BaseException:
        connection.execute(f"ROLLBACK TO SAVEPOINT {savepoint}")
        connection.execute(f"RELEASE SAVEPOINT {savepoint}")
        raise
    placeholders = ",".join("?" for _ in evidence_ids)
    return _items(connection, f"WHERE id IN ({placeholders})", list(evidence_ids))


SOURCE_NAMES = {
    "cv": "CV",
    "github": "GitHub",
    "portfolio": "Portfolio",
    "linkedin": "LinkedIn",
    "note": "Note",
}


def evidence_label(source: str, context: str | None, text: str) -> str:
    """Name an evidence item by where it comes from, such as "CV · Data Scientist, Acme".

    The label is for people; the evidence ID stays the stable reference.
    """
    name = SOURCE_NAMES.get(source, source.title())
    detail = (context or "").split(">")[-1].strip()
    if source == "github":
        detail = text.split(":", 1)[0].strip() or detail
    elif source == "linkedin" and detail.casefold().endswith("position"):
        detail = text.split(".", 1)[0]
    elif source == "linkedin":
        detail = re.sub(r"^LinkedIn\s+", "", detail, flags=re.IGNORECASE)
        detail = detail[:1].upper() + detail[1:]
    # Dates and asides make a label long without helping to recognise it.
    detail = re.sub(r"\s*\([^)]*\)", "", detail)
    detail = re.sub(r",\s*(?:19|20)\d{2}\b.*$", "", detail).strip(" ,")
    if not detail:
        detail = " ".join(text.split()[:6])
    if len(detail) > 60:
        detail = detail[:59].rstrip() + "…"
    return f"{name} · {detail}"
