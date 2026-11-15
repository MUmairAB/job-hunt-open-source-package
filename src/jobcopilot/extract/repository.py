"""Persist verified extraction spans only against the source that was processed."""

import json
import sqlite3
from uuid import uuid4

from jobcopilot.extract.normalization import persist_job_skills
from jobcopilot.extract.schema import Extraction, validate_extraction


def persist_extraction(
    connection: sqlite3.Connection,
    job_id: int,
    description: str,
    extraction: Extraction,
    extractor_version: str,
) -> int:
    """Replace one version's fields atomically while refusing changed source text.

    Missing evidence remains unknown and creates no fabricated span. Existing
    versions are retained until the job's source description changes. Required
    and preferred skills are also stored as normalized job_skills for the same
    version; unknown names become pending skills for owner review. Stored quote
    provenance does not establish semantic correctness.
    """
    if type(job_id) is not int or job_id <= 0:
        raise ValueError("Invalid job identity")
    if not isinstance(extractor_version, str) or not 1 <= len(extractor_version.strip()) <= 512:
        raise ValueError("Invalid extractor version")
    checked = validate_extraction(description, extraction)
    fields: list[tuple[str, str, int, int]] = []
    for name in Extraction.model_fields:
        value = getattr(checked, name)
        items = value if isinstance(value, tuple) else (value,)
        for item in items:
            if item is None or item.span is None:
                continue
            content = item.model_dump(mode="json", exclude={"span"})
            fields.append(
                (
                    name,
                    json.dumps(content, ensure_ascii=False, allow_nan=False),
                    item.span.start,
                    item.span.end,
                )
            )
    savepoint = f"extract_{uuid4().hex}"
    connection.execute(f"SAVEPOINT {savepoint}")
    try:
        current = connection.execute(
            "SELECT description_text FROM jobs WHERE id = ?", (job_id,)
        ).fetchone()
        if current is None or current[0] != description:
            raise ValueError("Job source changed; extract the current description again")
        connection.execute(
            "DELETE FROM job_fields WHERE job_id = ? AND extractor_version = ?",
            (job_id, extractor_version),
        )
        connection.executemany(
            "INSERT INTO job_fields "
            "(job_id, field, value, span_start, span_end, extractor_version) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            [
                (job_id, name, content, start, end, extractor_version)
                for name, content, start, end in fields
            ],
        )
        persist_job_skills(connection, job_id, checked, extractor_version)
        connection.execute(f"RELEASE SAVEPOINT {savepoint}")
    except BaseException:
        connection.execute(f"ROLLBACK TO SAVEPOINT {savepoint}")
        connection.execute(f"RELEASE SAVEPOINT {savepoint}")
        raise
    return len(fields)
