"""Build a self-contained demo workspace from synthetic data, without network or model.

The workspace holds a fictional candidate, 30 synthetic postings at fictional
employers, fictional connections and a synthetic mailbox. Posting fields come
from labels written with the postings rather than from a model, so matching,
gaps, referrals, tracking, the digest and the browser interface all work
offline. Questions and drafts still need a configured local model.
"""

import json
import shutil
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from jobcopilot.config import load_settings
from jobcopilot.db import connect_database, migrate_database
from jobcopilot.evaluation.distillation import parse_generation
from jobcopilot.extract.repository import persist_extraction
from jobcopilot.ingest.repository import ingest_postings
from jobcopilot.profile.cv import read_cv
from jobcopilot.profile.evidence import set_evidence_status, store_evidence
from jobcopilot.profile.github import read_github_fixtures, repository_drafts
from jobcopilot.profile.linkedin_export import read_linkedin_export, store_connections
from jobcopilot.profile.notes import read_notes
from jobcopilot.profile.portfolio import read_portfolio_file
from jobcopilot.sources import import_pasted_text
from jobcopilot.tracker.mbox import read_mbox
from jobcopilot.tracker.rules import classify
from jobcopilot.tracker.store import import_messages

# Fixed times keep a rebuilt workspace identical apart from tracker reminders.
POSTED_AT = datetime(2026, 11, 2, 12, 0, tzinfo=UTC)
IMPORTED_AT = "2026-11-02T12:00:00+00:00"
CONFIG_HEADER = """\
# Demo workspace built by `jhc demo`. Every person, employer, posting and email
# here is fictional. Delete this directory to remove the demo.
"""


class DemoError(ValueError):
    """Report bundled demo data that cannot be imported as written."""


@dataclass(frozen=True)
class DemoSummary:
    """Count what the demo workspace contains."""

    config: Path
    jobs: int
    evidence: int
    connections: int
    emails: int
    applications: int
    example_job: int


def demo_data() -> Path:
    """Return the bundled demo data, packaged in a wheel or at the source root."""
    packaged = Path(__file__).resolve().parent / "demo_data"
    if packaged.is_dir():
        return packaged
    return Path(__file__).resolve().parents[2] / "demo"


def _config_text(root: Path, extractor_version: str) -> str:
    target = (root / "persona" / "target.toml").read_text(encoding="utf-8")
    # Drop the fixture's own header comment; the demo header replaces it.
    target = target[target.index("\n[target]") + 1 :]
    return (
        CONFIG_HEADER
        + "\n"
        + target.rstrip()
        + "\n\n[match]\n"
        + "# Posting fields come from the demo labels, not from a model.\n"
        + f'extractor_version = "{extractor_version}"\n'
        + '\n[application]\nmode = "manual"\n'
    )


def _import_jobs(connection: sqlite3.Connection, document: dict[str, Any]) -> dict[str, int]:
    jobs = document["jobs"]
    version = document["extractor_version"]
    if not isinstance(jobs, list) or not isinstance(version, str):
        raise DemoError("Demo postings are malformed")
    ingest_postings(
        connection,
        [
            import_pasted_text(
                job["text"],
                url=job["url"],
                title=job["title"],
                company=job["company"],
                location=job["location"],
                fetched_at=POSTED_AT,
            )
            for job in jobs
        ],
    )
    identities = {}
    for job in jobs:
        rows = connection.execute(
            "SELECT jobs.id, jobs.description_text FROM jobs "
            "JOIN companies ON companies.id = jobs.company_id "
            "WHERE companies.name = ? AND jobs.title = ?",
            (job["company"], job["title"]),
        ).fetchall()
        if len(rows) != 1 or rows[0][1] != job["text"]:
            raise DemoError(f"Demo posting {job['key']} was not stored as written")
        job_id = int(rows[0][0])
        rejected: list[str] = []
        extraction = parse_generation(job["text"], json.dumps(job["labels"]), rejected)
        if rejected:
            raise DemoError(f"Demo labels for {job['key']} quote text that is not unique")
        persist_extraction(connection, job_id, job["text"], extraction, version)
        identities[str(job["key"])] = job_id
    return identities


def _import_candidate(connection: sqlite3.Connection, root: Path) -> tuple[int, int]:
    persona = root / "persona"
    export = read_linkedin_export(persona / "linkedin")
    store_evidence(connection, "cv", read_cv(persona / "cv.md"), IMPORTED_AT)
    store_evidence(connection, "linkedin", export.drafts, IMPORTED_AT)
    store_evidence(
        connection,
        "github",
        repository_drafts(read_github_fixtures(persona / "github")),
        IMPORTED_AT,
    )
    store_evidence(
        connection,
        "portfolio",
        read_portfolio_file(persona / "portfolio" / "index.html"),
        IMPORTED_AT,
    )
    store_evidence(connection, "note", read_notes(persona / "notes"), IMPORTED_AT)
    # The persona is synthetic and checked against a fixed reference, so the demo
    # confirms its evidence. With real data, each item is reviewed by its owner.
    identifiers = [
        str(row[0])
        for row in connection.execute(
            "SELECT id FROM evidence WHERE review_status = 'pending' ORDER BY id"
        )
    ]
    if identifiers:
        set_evidence_status(connection, identifiers, "confirmed")
    extra = read_linkedin_export(root / "connections").connections
    connections = store_connections(connection, [*export.connections, *extra])
    return len(identifiers), connections


def build_demo(directory: Path) -> DemoSummary:
    """Create the demo workspace in a new or empty directory."""
    if directory.exists() and (not directory.is_dir() or any(directory.iterdir())):
        raise FileExistsError(f"{directory} is not a new or empty directory")
    root = demo_data()
    document = json.loads((root / "jobs.json").read_text(encoding="utf-8"))
    created = not directory.exists()
    directory.mkdir(parents=True, exist_ok=True)
    config = directory / "config.toml"
    try:
        config.write_text(_config_text(root, document["extractor_version"]), encoding="utf-8")
        settings = load_settings(config)
        with closing(connect_database(settings.database_path)) as connection:
            migrate_database(connection)
            identities = _import_jobs(connection, document)
            evidence, connections = _import_candidate(connection, root)
            mail = import_messages(
                connection,
                read_mbox(root / "persona" / "mail" / "persona.mbox"),
                IMPORTED_AT,
                classify,
            )
            connection.commit()
    except BaseException:
        # The directory was empty, so everything in it is from this build.
        for path in directory.iterdir():
            if path.is_dir() and not path.is_symlink():
                shutil.rmtree(path)
            else:
                path.unlink()
        if created:
            directory.rmdir()
        raise
    return DemoSummary(
        config=config,
        jobs=len(identities),
        evidence=evidence,
        connections=connections,
        emails=mail.stored,
        applications=mail.applications_created,
        example_job=identities["J19"],
    )
