"""Keep unapproved vocabulary out of matching while preserving reviewed records."""

import sqlite3
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path

import pytest

from jobcopilot.config import MatchSettings
from jobcopilot.db import connect_database, migrate_database
from jobcopilot.evaluation.persona_evidence import run_persona_evidence
from jobcopilot.extract.normalization import ensure_seed_skills, set_skill_status
from jobcopilot.graph.skills import (
    build_graph,
    demonstrated_skills,
    evidence_for,
    related_skills,
)
from jobcopilot.match.facts import JobFacts, Requirement
from jobcopilot.match.gaps import gap_report
from jobcopilot.match.scorer import coverage
from jobcopilot.profile.evidence import (
    EvidenceDraft,
    list_evidence,
    set_evidence_status,
    store_evidence,
)
from jobcopilot.profile.skill_scan import build_patterns, detect_skills


@pytest.fixture
def connection() -> Iterator[sqlite3.Connection]:
    with closing(connect_database(Path(":memory:"))) as opened:
        migrate_database(opened)
        ensure_seed_skills(opened)
        yield opened


def _skill_id(connection: sqlite3.Connection, name: str) -> int:
    row = connection.execute("SELECT id FROM skills WHERE canonical_name = ?", (name,)).fetchone()
    assert row is not None
    return int(row[0])


def _job(connection: sqlite3.Connection) -> JobFacts:
    return JobFacts(
        job_id=1,
        company_id=1,
        company="Invented Harbor Tools",
        title="API Engineer",
        location="Toronto",
        description="Build FastAPI services.",
        extracted=False,
        seniority=None,
        remote_type=None,
        visa=None,
        locations=(),
        years_min=None,
        years_max=None,
        requirements=(Requirement(_skill_id(connection, "FastAPI"), "FastAPI", "must"),),
        requirement_source="scan",
        unrecognized=(),
    )


@pytest.mark.parametrize("status", ["pending", "rejected"])
def test_review_after_confirmation_removes_related_credit_without_deleting_records(
    connection: sqlite3.Connection, status: str
) -> None:
    draft = EvidenceDraft("note", "invented-api-service", "Built a Flask service.")
    store_evidence(connection, "note", [draft], "synthetic")
    set_evidence_status(connection, ["EV-001"], "confirmed")
    flask = _skill_id(connection, "Flask")
    fastapi = _skill_id(connection, "FastAPI")
    job = _job(connection)
    approved = build_graph(connection, [job])
    assert coverage(job, approved, MatchSettings())[0] == 0.5
    connection.execute("UPDATE skills SET review_status = ? WHERE id = ?", (status, flask))
    graph = build_graph(connection, [job])
    assert graph.nodes[("skill", flask)]["status"] == status
    assert evidence_for(graph, flask) == []
    assert flask not in demonstrated_skills(graph)
    assert related_skills(graph, flask) == []
    assert flask not in related_skills(graph, fastapi)
    share, matched, missing = coverage(job, graph, MatchSettings())
    assert share == 0 and matched == []
    assert [skill.skill for skill in missing] == ["FastAPI"]
    gaps = gap_report([job], graph)
    assert len(gaps) == 1 and gaps[0].action == "learn"
    assert gaps[0].related_skill is None and gaps[0].evidence_ids == ()
    evidence = list_evidence(connection)
    assert evidence[0].id == "EV-001" and evidence[0].review_status == "confirmed"
    assert evidence[0].text == draft.text and evidence[0].skills == ()
    assert connection.execute("SELECT COUNT(*) FROM evidence_skills").fetchone()[0] == 1
    assert connection.execute("SELECT COUNT(*) FROM evidence").fetchone()[0] == 1
    assert "Flask" not in detect_skills(
        "Flask services", build_patterns(connection, write_seeds=False)
    )


def test_rejected_seed_stays_rejected_on_reimport(connection: sqlite3.Connection) -> None:
    draft = EvidenceDraft("note", "invented-api-service", "Built a Flask service.")
    store_evidence(connection, "note", [draft], "synthetic")
    set_evidence_status(connection, ["EV-001"], "confirmed")
    set_skill_status(connection, "Flask", "rejected")
    before = connection.execute("SELECT * FROM evidence_skills").fetchall()
    store_evidence(connection, "note", [draft], "synthetic-again")
    assert connection.execute("SELECT * FROM evidence_skills").fetchall() == before
    assert list_evidence(connection)[0].skills == ()
    assert list_evidence(connection)[0].review_status == "confirmed"
    assert (
        connection.execute(
            "SELECT review_status FROM skills WHERE canonical_name = 'Flask'"
        ).fetchone()[0]
        == "rejected"
    )
    assert "Flask" not in detect_skills("Flask services", build_patterns(connection))
    # Explicit reapproval reactivates the retained association.
    set_skill_status(connection, "Flask", "approved")
    assert list_evidence(connection)[0].skills == ("Flask",)
    assert evidence_for(build_graph(connection), _skill_id(connection, "Flask")) == ["EV-001"]


def test_import_does_not_create_unapproved_skill_links(connection: sqlite3.Connection) -> None:
    set_skill_status(connection, "Flask", "rejected")
    connection.execute(
        "INSERT INTO skills(canonical_name, review_status) VALUES ('Feature lattice', 'pending')"
    )
    draft = EvidenceDraft(
        "note", "invented-mixed-service", "Built Flask and FastAPI services with Feature lattice."
    )
    store_evidence(connection, "note", [draft], "synthetic")
    assert list_evidence(connection)[0].skills == ("FastAPI",)
    assert connection.execute("SELECT COUNT(*) FROM evidence_skills").fetchone()[0] == 1
    assert detect_skills(draft.text, build_patterns(connection)) == {"FastAPI"}


def test_changed_text_drops_obsolete_association_but_keeps_evidence_identity(
    connection: sqlite3.Connection,
) -> None:
    original = EvidenceDraft("note", "invented-api-service", "Built a Flask service.")
    store_evidence(connection, "note", [original], "synthetic")
    set_skill_status(connection, "Flask", "rejected")
    revised = EvidenceDraft("note", original.source_ref, "Built a FastAPI service.")
    store_evidence(connection, "note", [revised], "synthetic-revision")
    item = list_evidence(connection)[0]
    assert item.id == "EV-001" and item.text == revised.text
    assert item.skills == ("FastAPI",)
    assert (
        connection.execute(
            "SELECT COUNT(*) FROM evidence_skills WHERE skill_id = ?",
            (_skill_id(connection, "Flask"),),
        ).fetchone()[0]
        == 0
    )
    assert (
        connection.execute(
            "SELECT review_status FROM skills WHERE canonical_name = 'Flask'"
        ).fetchone()[0]
        == "rejected"
    )


def test_approved_persona_evidence_still_matches_reference() -> None:
    report = run_persona_evidence()
    assert report["status"] == "PASS"
    assert report["matched_items"] == report["reference_items"] == 35
