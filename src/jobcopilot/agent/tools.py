"""Expose bounded local database queries without application side effects."""

import hashlib
import json
import math
import re
import sqlite3
from dataclasses import dataclass
from typing import Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field

from jobcopilot.draft.schema import CheckedDraft, DraftKind


class DraftDocumentRequest(BaseModel):
    """Accept only the job and writing request, never model-supplied approvals."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    job_id: str = Field(pattern=r"^J[1-9][0-9]*$")
    kind: DraftKind
    question: str = Field(default="", max_length=2000)


class DraftDocumentResult(BaseModel):
    """Return a persisted checked draft from an explicitly installed callback."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    draft_id: int | None = Field(default=None, gt=0)
    draft: CheckedDraft


class DraftDocumentCallback(Protocol):
    def __call__(
        self, request: DraftDocumentRequest, timeout_seconds: float
    ) -> DraftDocumentResult:
        """Confirm, validate and persist a local draft within the remaining deadline."""
        ...


class ToolArguments(BaseModel):
    """Validate the union of permitted query parameters."""

    model_config = ConfigDict(extra="forbid", strict=True)
    job_id: str | None = None
    company_id: str | None = None
    company: str | None = Field(default=None, max_length=200)
    status: str | None = Field(default=None, max_length=100)
    remote: Literal["remote", "hybrid", "onsite"] | None = None
    location: str | None = Field(default=None, max_length=200)
    skill: str | None = Field(default=None, max_length=100)
    evidence_id: str | None = None
    query: str | None = Field(default=None, max_length=200)
    question_pattern: str | None = Field(default=None, max_length=200)
    limit: int = Field(default=50, ge=1, le=100)
    kind: DraftKind | None = None
    question: str = Field(default="", max_length=2000)


ALLOWED_ARGUMENTS = {
    "search_jobs": {
        "company",
        "status",
        "remote",
        "location",
        "skill",
        "company_id",
        "query",
        "limit",
    },
    "get_job": {"job_id"},
    "explain_match": {"job_id"},
    "skill_gaps": {"job_id"},
    "find_referrals": {"company", "company_id", "job_id", "limit"},
    "list_applications": {"status", "job_id", "limit"},
    "get_evidence": {"skill", "evidence_id", "limit"},
    "prepare_application": {"job_id", "question_pattern"},
    "draft_document": {"job_id", "kind", "question"},
}


def numeric_id(value: str, prefix: str) -> int:
    """Resolve a display reference to a positive database identifier."""
    if not re.fullmatch(rf"{prefix}[1-9][0-9]*", value):
        raise ValueError("Invalid record reference")
    return int(value[len(prefix) :])


@dataclass(frozen=True)
class SQLiteToolContext:
    """Supply a caller-owned local connection; queries never commit or mutate it."""

    connection: sqlite3.Connection
    extractor_version: str | None = None


class ToolRegistry:
    """Dispatch read-only tools and an optional explicitly installed draft callback."""

    def __init__(
        self, context: SQLiteToolContext, *, draft_document: DraftDocumentCallback | None = None
    ) -> None:
        self.context = context
        self.draft_document = draft_document

    def source_fingerprint(self) -> str:
        """Fingerprint one consistent snapshot of the sources tools may expose.

        Run ledgers and saved drafts are excluded because recording a tool call
        must not invalidate it. Any source change conservatively requires a new
        answer, including changes unrelated to the selected record.
        """
        digest = hashlib.sha256()
        connection = self.context.connection
        connection.execute("SAVEPOINT answer_sources")
        try:
            for table in (
                "companies",
                "jobs",
                "job_fields",
                "job_skills",
                "skills",
                "evidence",
                "evidence_skills",
                "answer_bank",
                "connections",
                "applications",
                "user_labels",
            ):
                digest.update(table.encode())
                for row in connection.execute(f"SELECT * FROM {table} ORDER BY rowid"):
                    digest.update(json.dumps(tuple(row), ensure_ascii=False).encode())
                    digest.update(b"\n")
        finally:
            connection.execute("RELEASE answer_sources")
        return digest.hexdigest()

    def approved_attestation(self, question: str) -> str | None:
        """Return only a verbatim legal answer approved for this exact question."""
        row = self.context.connection.execute(
            "SELECT answer FROM answer_bank WHERE question_pattern=? "
            "AND is_legal=1 AND approved_by_user=1",
            (question,),
        ).fetchone()
        return str(row[0]) if row else None

    @property
    def schemas(self) -> dict[str, object]:
        return {
            name: sorted(keys)
            for name, keys in ALLOWED_ARGUMENTS.items()
            if name != "draft_document" or self.draft_document is not None
        }

    def execute(
        self, name: str, arguments: dict[str, Any], *, timeout_seconds: float | None = None
    ) -> dict[str, Any]:
        if name not in self.schemas:
            raise ValueError("Unknown tool")
        if set(arguments) - ALLOWED_ARGUMENTS[name]:
            raise ValueError("Arguments are not permitted for this tool")
        args = ToolArguments.model_validate(arguments)
        if name in {"get_job", "explain_match", "prepare_application"} and not args.job_id:
            raise ValueError("job_id is required")
        connection = self.context.connection
        clauses: list[str]
        values: list[Any]
        if name == "search_jobs":
            clauses = []
            values = []
            for field, value in (("j.status", args.status), ("j.selected_remote", args.remote)):
                if value is not None:
                    clauses.append(f"{field} = ?")
                    values.append(value)
            if args.company_id:
                clauses.append("j.company_id = ?")
                values.append(numeric_id(args.company_id, "C"))
            for field, value in (
                ("j.location", args.location),
                ("j.title", args.query),
                ("c.name", args.company),
            ):
                if value:
                    clauses.append(f"instr(lower({field}), lower(?)) > 0")
                    values.append(value)
            version = self._extractor_version()
            if args.skill:
                clauses.append(
                    "EXISTS (SELECT 1 FROM job_skills js JOIN skills s "
                    "ON s.id=js.skill_id WHERE js.job_id=j.id "
                    "AND s.review_status='approved' AND lower(s.canonical_name)=lower(?) "
                    "AND js.extractor_version=?)"
                )
                values.extend([args.skill, version])
            where = " WHERE " + " AND ".join(clauses) if clauses else ""
            rows = connection.execute(
                "WITH selected_jobs AS (SELECT jobs.*, "
                + self._remote_expression("jobs")
                + " AS selected_remote FROM jobs) "
                "SELECT j.id,j.title,j.location,j.selected_remote,j.status,j.company_id,c.name "
                "FROM selected_jobs j JOIN companies c ON c.id=j.company_id"
                + where
                + " ORDER BY j.id LIMIT ?",
                [version, *values, args.limit],
            ).fetchall()
            return {
                "records": [
                    dict(
                        zip(
                            (
                                "id",
                                "title",
                                "location",
                                "remote",
                                "status",
                                "company_id",
                                "company",
                            ),
                            (f"J{r[0]}", r[1], r[2], r[3], r[4], f"C{r[5]}", r[6]),
                            strict=True,
                        )
                    )
                    for r in rows
                ]
            }
        if name == "get_evidence":
            clauses = ["e.review_status='confirmed'"]
            values = []
            if args.evidence_id:
                clauses.append("e.id=?")
                values.append(args.evidence_id)
            if args.skill:
                clauses.append(
                    "EXISTS (SELECT 1 FROM evidence_skills es JOIN skills s "
                    "ON s.id=es.skill_id WHERE es.evidence_id=e.id "
                    "AND s.review_status='approved' AND lower(s.canonical_name)=lower(?))"
                )
                values.append(args.skill)
            rows = connection.execute(
                "SELECT e.id,e.text,e.context FROM evidence e WHERE "
                + " AND ".join(clauses)
                + " ORDER BY e.id LIMIT ?",
                [*values, args.limit],
            ).fetchall()
            return {
                "records": [
                    {"id": r[0], "text": f"{r[2]}\n{r[1]}" if r[2] else r[1]} for r in rows
                ],
                "support": "supported" if rows else "unsupported",
            }
        if name == "list_applications":
            clauses = []
            values = []
            if args.status:
                clauses.append("a.status=?")
                values.append(args.status)
            if args.job_id:
                clauses.append("a.job_id=?")
                values.append(numeric_id(args.job_id, "J"))
            where = " WHERE " + " AND ".join(clauses) if clauses else ""
            rows = connection.execute(
                "SELECT a.id,a.job_id,a.status,a.mode FROM applications a"
                + where
                + " ORDER BY a.id LIMIT ?",
                [*values, args.limit],
            ).fetchall()
            return {
                "records": [
                    {
                        "id": f"A{r[0]}",
                        "job_id": f"J{r[1]}" if r[1] else None,
                        "status": r[2],
                        "mode": r[3],
                    }
                    for r in rows
                ]
            }
        if name == "find_referrals":
            company_id = numeric_id(args.company_id, "C") if args.company_id else None
            if args.job_id:
                job = self._job(args.job_id)
                company_id = numeric_id(job["company_id"], "C")
            if company_id is None and args.company:
                companies = connection.execute(
                    "SELECT id FROM companies WHERE lower(name)=lower(?)", (args.company,)
                ).fetchall()
                if len(companies) == 1:
                    company_id = int(companies[0][0])
            if company_id is None:
                raise ValueError("An unambiguous company or job reference is required")
            rows = connection.execute(
                "SELECT id,name,position FROM connections WHERE company_id=? ORDER BY id LIMIT ?",
                (company_id, args.limit),
            ).fetchall()
            return {
                "records": [
                    {
                        "id": f"CN{r[0]}",
                        "name": r[1],
                        "position": r[2],
                        "company_id": f"C{company_id}",
                    }
                    for r in rows
                ]
            }
        if name == "draft_document":
            if (
                self.draft_document is None
                or timeout_seconds is None
                or (
                    isinstance(timeout_seconds, bool)
                    or not math.isfinite(timeout_seconds)
                    or timeout_seconds <= 0
                )
            ):
                raise ValueError("Drafting requires an installed callback and remaining timeout")
            request = DraftDocumentRequest.model_validate(arguments)
            self._job(request.job_id)
            response = DraftDocumentResult.model_validate(
                self.draft_document(request, timeout_seconds)
            )
            draft = response.draft
            if draft.job_id != request.job_id or draft.kind != request.kind:
                raise ValueError("Draft callback returned a different job or document kind")
            if draft.status == "ready_for_review" and response.draft_id is None:
                raise ValueError("A ready draft requires a persisted reference")
            records = []
            for sentence in draft.sentences:
                if sentence.support_status == "exact_evidence":
                    citation = sentence.citations[0]
                    row = connection.execute(
                        "SELECT text,context FROM evidence WHERE id=? "
                        "AND review_status='confirmed'",
                        (citation.evidence_id,),
                    ).fetchone()
                    if row is None or row[0] != citation.text or row[1] != citation.context:
                        raise ValueError("Draft citation differs from current confirmed evidence")
                    records.append({"id": citation.evidence_id, "text": sentence.text})
                elif sentence.support_status == "approved_answer":
                    approved = self.approved_attestation(request.question)
                    if approved is None or sentence.text != approved:
                        raise ValueError("Draft legal answer lacks exact current approval")
                    records.append({"id": sentence.answer_bank_id or "", "text": sentence.text})
                elif sentence.support_status == "neutral":
                    # CheckedDraft revalidates the exact fixed framing. It adds
                    # no factual record to the model's final selection.
                    continue
                else:
                    raise ValueError("Draft contains a sentence without checked support")
            return {
                "records": records,
                "draft_id": response.draft_id,
                "reference": f"D{response.draft_id}" if response.draft_id else None,
                "status": draft.status,
                "owner_review_required": True,
            }
        if name == "get_job":
            return {"records": [self._job(args.job_id or "")]}
        if name == "prepare_application":
            job = self._job(args.job_id or "")
            answer = "unknown"
            if args.question_pattern:
                row = connection.execute(
                    "SELECT answer FROM answer_bank WHERE question_pattern=? "
                    "AND is_legal=1 AND approved_by_user=1",
                    (args.question_pattern,),
                ).fetchone()
                if row:
                    answer = str(row[0])
            return {
                "records": [job],
                "mode": "manual",
                "legal_answer": answer,
                "checklist": [
                    "Review the job and evidence",
                    "Review required answers manually",
                    "Open the employer page yourself",
                ],
                "submitted": False,
            }
        if args.job_id:
            jobs = [self._job(args.job_id)]
        else:
            interested = connection.execute(
                "SELECT job_id FROM user_labels WHERE label='interested' ORDER BY job_id LIMIT 100"
            ).fetchall()
            jobs = [self._job(f"J{row[0]}") for row in interested]
        missing: set[str] = set()
        evidence: dict[str, str] = {}
        for job in jobs:
            for skill in self._skills(numeric_id(job["id"], "J")):
                result = self.execute("get_evidence", {"skill": skill})
                if not result["records"]:
                    missing.add(skill)
                for item in result["records"]:
                    evidence[item["id"]] = item["text"]
        return {
            "records": jobs,
            "missing_skills": sorted(missing),
            "evidence": [{"id": key, "text": value} for key, value in sorted(evidence.items())],
            "scope": "Confirmed direct evidence for approved stored requirements only",
        }

    def _extractor_version(self) -> str | None:
        """Require an explicit selection when stored extraction versions disagree."""
        rows = self.context.connection.execute(
            "SELECT extractor_version FROM job_fields "
            "UNION SELECT extractor_version FROM job_skills"
        ).fetchall()
        known = {str(row[0]) for row in rows}
        configured = self.context.extractor_version
        if configured is not None:
            if configured not in known:
                raise ValueError("Selected extractor version has no stored extraction")
            return configured
        if len(known) > 1:
            raise ValueError("Multiple extractor versions require an explicit selection")
        return next(iter(known), None)

    @staticmethod
    def _remote_expression(alias: str) -> str:
        # Normal ingestion leaves remote_type unset. Extraction owns the current
        # value; legacy metadata is used only when no field extraction exists.
        return (
            f"CASE WHEN EXISTS(SELECT 1 FROM job_fields WHERE job_id={alias}.id) "
            "THEN (SELECT json_extract(value,'$.value') FROM job_fields "
            f"WHERE job_id={alias}.id AND field='remote_type' AND extractor_version=? "
            f"ORDER BY id DESC LIMIT 1) ELSE {alias}.remote_type END"
        )

    def _skills(self, job_id: int) -> list[str]:
        rows = self.context.connection.execute(
            "SELECT DISTINCT s.canonical_name FROM job_skills js JOIN skills s ON s.id=js.skill_id "
            "WHERE js.job_id=? AND s.review_status='approved' AND js.extractor_version=? "
            "ORDER BY s.canonical_name",
            (job_id, self._extractor_version()),
        ).fetchall()
        return [str(r[0]) for r in rows]

    def _job(self, job_id: str) -> dict[str, Any]:
        identifier = numeric_id(job_id, "J")
        row = self.context.connection.execute(
            "SELECT title,location,"
            + self._remote_expression("jobs")
            + ",status,company_id,url_canonical,description_text FROM jobs WHERE id=?",
            (self._extractor_version(), identifier),
        ).fetchone()
        if row is None:
            raise ValueError("Unknown job")
        return {
            "id": job_id,
            "title": row[0],
            "location": row[1],
            "remote": row[2],
            "status": row[3],
            "company_id": f"C{row[4]}",
            "url": row[5],
            "description": row[6],
            "skills": self._skills(identifier),
        }


def summarize_result(result: dict[str, Any]) -> str:
    """Record counts and keys without copying private source text into diagnostics."""
    return json.dumps({"keys": sorted(result), "records": len(result.get("records", []))})
