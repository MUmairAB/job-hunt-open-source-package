"""Prepare a local application packet without opening or submitting a form."""

import json
import os
from contextlib import closing
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Literal

from pydantic import ValidationError

from jobcopilot.agent import SQLiteToolContext, ToolRegistry
from jobcopilot.apply.policy import is_permitted_url
from jobcopilot.config import Settings
from jobcopilot.db import connect_database, get_database_version, latest_schema_version
from jobcopilot.draft import CheckedDraft, DraftRequest
from jobcopilot.workspace import Workspace


@dataclass(frozen=True)
class ManualDocument:
    """Preserve one current checked draft and its source references."""

    draft_id: int
    kind: str
    text: str
    evidence_ids: tuple[str, ...]
    question: str
    answer_bank_ids: tuple[str, ...]
    owner_review_required: Literal[True] = True


@dataclass(frozen=True)
class ManualPacket:
    job_id: int
    title: str
    company: str
    source_url: str
    posting_status: str
    documents: tuple[ManualDocument, ...]
    missing_documents: tuple[str, ...]
    checklist: tuple[str, ...]
    source_fingerprint: str
    mode: Literal["manual"] = "manual"
    browser_opened: Literal[False] = False
    submission_attempts: Literal[0] = 0
    owner_review_required: Literal[True] = True

    def to_json(self) -> str:
        """Serialize private preparation material without changing storage."""
        return json.dumps(asdict(self), ensure_ascii=False, indent=2) + "\n"


def prepare_manual_packet(settings: Settings, job_id: int) -> ManualPacket:
    """Collect current saved drafts; leave missing documents and questions for review.

    This operation never loads a model, opens a browser, fills fields or changes
    application history. An explicit Manual packet stays Manual even when the
    configuration selects a different application mode.
    """
    if type(job_id) is not int or job_id <= 0:
        raise ValueError("A positive saved job ID is required")
    workspace = Workspace(settings)
    with closing(
        connect_database(settings.database_path, read_only=True, must_exist=True)
    ) as connection:
        if get_database_version(connection) != latest_schema_version():
            raise ValueError("Initialize or upgrade local storage first")
        sources = ToolRegistry(SQLiteToolContext(connection))
        fingerprint = sources.source_fingerprint()
        job = workspace.job(job_id)
        url = str(job["url_canonical"])
        if not is_permitted_url(url, (), manual=True):
            raise ValueError("This destination is unavailable for application preparation")
        requests = {
            int(row["id"]): row["request_json"]
            for row in connection.execute(
                "SELECT id,request_json FROM drafts WHERE job_id=?", (job_id,)
            )
        }
        documents: dict[tuple[str, str], ManualDocument] = {}
        for record in workspace.drafts():
            if str(record.get("job_id")) not in {str(job_id), f"J{job_id}"}:
                continue
            if record.get("stale_source") or record.get("status") != "ready_for_review":
                continue
            try:
                checked = CheckedDraft.model_validate_json(
                    json.dumps(
                        {key: record[key] for key in CheckedDraft.model_fields if key in record}
                    )
                )
                request = DraftRequest.model_validate_json(requests[int(record["id"])])
            except (ValidationError, TypeError, KeyError):
                continue
            key = (checked.kind, request.question)
            if key in documents:
                continue  # Saved drafts arrive newest first.
            references = tuple(
                sorted(
                    {
                        citation.evidence_id
                        for sentence in checked.sentences
                        for citation in sentence.citations
                    }
                )
            )
            bank_ids = tuple(
                sorted(
                    {
                        sentence.answer_bank_id
                        for sentence in checked.sentences
                        if sentence.answer_bank_id is not None
                    }
                )
            )
            if bank_ids and not request.question:
                continue
            documents[key] = ManualDocument(
                draft_id=int(record["id"]),
                kind=checked.kind,
                text=checked.text,
                evidence_ids=references,
                question=request.question,
                answer_bank_ids=bank_ids,
            )
        if sources.source_fingerprint() != fingerprint:
            raise ValueError("Sources changed during preparation; prepare a new packet")
    kinds = {kind for kind, _question in documents}
    missing = tuple(kind for kind in ("cover_letter", "cv_bullet") if kind not in kinds)
    checklist = [
        "Review the original posting and confirm that applications are still open.",
        "Review every prepared statement against its complete cited source.",
        "Use the prepared CV bullets when updating your own CV; they are not a full CV export.",
        "Inspect all form questions; leave unknown answers unresolved for your review.",
        "Use only your exact approved answers for legal or attestation questions.",
        "Open the application yourself, review attachments and answers, and submit yourself.",
    ]
    if missing:
        names = {"cover_letter": "cover letter", "cv_bullet": "CV bullet"}
        checklist.insert(
            1, "Prepare the missing drafts: " + ", ".join(names[kind] for kind in missing) + "."
        )
    return ManualPacket(
        job_id=job_id,
        title=str(job["title"]),
        company=str(job["company"]),
        source_url=url,
        posting_status=str(job["status"]),
        documents=tuple(documents.values()),
        missing_documents=missing,
        checklist=tuple(checklist),
        source_fingerprint=fingerprint,
    )


def write_manual_packet(packet: ManualPacket, destination: Path, private_root: Path) -> Path:
    """Write a new packet only inside the configured private data directory."""
    root = private_root.resolve()
    if destination.is_symlink():
        raise ValueError("Application packet destination cannot be a symbolic link")
    path = destination.resolve()
    if not path.is_relative_to(root):
        raise ValueError("Application packets must stay inside private data_dir")
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    directory = root
    for part in path.parent.relative_to(root).parts:
        directory = directory / part
        directory.mkdir(mode=0o700, exist_ok=True)
    if not path.parent.resolve().is_relative_to(root):
        raise ValueError("Application packet directory leaves private data_dir")
    content = packet.to_json()
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(path, flags, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
        stream.write(content)
    return path
