"""Check persona evidence import against the fixed reference list."""

import json
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

from jobcopilot.db import connect_database, migrate_database
from jobcopilot.profile.cv import read_cv
from jobcopilot.profile.evidence import store_evidence
from jobcopilot.profile.github import read_github_fixtures, repository_drafts
from jobcopilot.profile.linkedin_export import read_linkedin_export, store_connections
from jobcopilot.profile.notes import read_notes
from jobcopilot.profile.portfolio import read_portfolio_file

PERSONA_ROOT = Path(__file__).resolve().parents[3] / "demo" / "persona"
IMPORTED_AT = "persona-fixture"


def import_persona(connection: sqlite3.Connection, root: Path = PERSONA_ROOT) -> dict[str, Any]:
    """Import every persona source with the same importers the CLI uses."""
    export = read_linkedin_export(root / "linkedin")
    summaries = [
        store_evidence(connection, "cv", read_cv(root / "cv.md"), IMPORTED_AT),
        store_evidence(connection, "linkedin", export.drafts, IMPORTED_AT),
        store_evidence(
            connection,
            "github",
            repository_drafts(read_github_fixtures(root / "github")),
            IMPORTED_AT,
        ),
        store_evidence(
            connection,
            "portfolio",
            read_portfolio_file(root / "portfolio" / "index.html"),
            IMPORTED_AT,
        ),
        store_evidence(connection, "note", read_notes(root / "notes"), IMPORTED_AT),
    ]
    return {
        "evidence": [summary.model_dump() for summary in summaries],
        "connections": store_connections(connection, export.connections),
    }


def compare_with_reference(
    connection: sqlite3.Connection, reference: dict[str, Any]
) -> dict[str, Any]:
    """Match items by exact text, or GitHub items by repository, and compare skills."""
    actual: dict[tuple[str, str], tuple[str, ...]] = {}
    for evidence_id, source, source_ref, text in connection.execute(
        "SELECT id, source, source_ref, text FROM evidence WHERE review_status != 'withdrawn'"
    ):
        key = str(source_ref).removeprefix("github:") if source == "github" else str(text)
        skills = tuple(
            sorted(
                str(row[0])
                for row in connection.execute(
                    "SELECT skills.canonical_name FROM evidence_skills "
                    "JOIN skills ON skills.id = evidence_skills.skill_id WHERE evidence_id = ?",
                    (evidence_id,),
                )
            )
        )
        actual[(str(source), key)] = skills
    expected = {
        (item["source"], item.get("repository") or item["text"]): tuple(item["skills"])
        for item in reference["items"]
    }
    missing = sorted(f"{source}: {key}" for source, key in expected.keys() - actual.keys())
    unexpected = sorted(f"{source}: {key}" for source, key in actual.keys() - expected.keys())
    mismatches = [
        {
            "item": f"{source}: {key}",
            "expected": list(skills),
            "actual": list(actual[(source, key)]),
        }
        for (source, key), skills in sorted(expected.items())
        if (source, key) in actual and actual[(source, key)] != skills
    ]
    matched = len(expected.keys() & actual.keys())
    return {
        "status": "PASS" if not (missing or unexpected or mismatches) else "FAIL",
        "reference_items": len(expected),
        "matched_items": matched,
        "missing": missing,
        "unexpected": unexpected,
        "skill_mismatches": mismatches,
    }


def run_persona_evidence(root: Path = PERSONA_ROOT) -> dict[str, Any]:
    """Import the persona into an empty database and compare it with its reference."""
    reference = json.loads((root / "evidence-reference.json").read_text(encoding="utf-8"))
    with closing(connect_database(Path(":memory:"))) as connection:
        migrate_database(connection)
        imported = import_persona(connection, root)
        comparison = compare_with_reference(connection, reference)
    return {
        "report_version": "1.0",
        "provenance": "synthetic",
        "persona": "Avery Synthetic (fictional)",
        "reference": "demo/persona/evidence-reference.json, fixed before the importers",
        **comparison,
        "imported": imported,
    }
