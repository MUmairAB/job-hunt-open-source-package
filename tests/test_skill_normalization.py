"""Check skill normalization, the pending review queue and review actions offline."""

import json
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError
from typer.testing import CliRunner

from jobcopilot.cli import app
from jobcopilot.db import connect_database, database, migrate_database
from jobcopilot.extract.normalization import (
    SeedFile,
    SkillReviewError,
    alias_skill,
    ensure_seed_skills,
    list_skills,
    load_seed_skills,
    resolve_skill,
    set_skill_status,
)
from jobcopilot.extract.repository import persist_extraction
from jobcopilot.extract.schema import validate_extraction
from jobcopilot.extract.skills import SKILL_ALIASES
from jobcopilot.ingest.repository import ingest_postings
from jobcopilot.sources import import_pasted_text

LATEST_SCHEMA = len(list(database.MIGRATIONS_DIRECTORY.glob("[0-9]*_*.sql")))
TEXT = "Python and NLP required. Natural Language Processing (NLP) helps. Prompt evaluation."


@pytest.fixture
def connection(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    with closing(connect_database(tmp_path / "jobcopilot.sqlite3")) as opened:
        migrate_database(opened)
        posting = import_pasted_text(
            TEXT, url="https://jobs.example/one", title="ML Engineer", company="Synthetic"
        )
        ingest_postings(opened, [posting])
        opened.commit()
        yield opened


def entry(value: str, quote: str) -> dict[str, Any]:
    start = TEXT.index(quote)
    return {"value": value, "span": {"start": start, "end": start + len(quote), "quote": quote}}


def persist(connection: sqlite3.Connection, version: str = "v1", **skills: Any) -> None:
    values = {
        "must_have_skills": [entry("Python", "Python"), entry("NLP", "NLP required")],
        "nice_to_have_skills": [
            entry("Natural Language Processing (NLP)", "Natural Language Processing (NLP)"),
            entry("Prompt evaluation", "Prompt evaluation"),
        ],
    } | skills
    persist_extraction(connection, 1, TEXT, validate_extraction(TEXT, values), version)


def linked(connection: sqlite3.Connection, version: str = "v1") -> list[tuple[Any, ...]]:
    return [
        tuple(row)
        for row in connection.execute(
            "SELECT skills.canonical_name, skills.review_status, job_skills.level "
            "FROM job_skills JOIN skills ON skills.id = job_skills.skill_id "
            "WHERE job_skills.extractor_version = ? ORDER BY job_skills.span_start",
            (version,),
        )
    ]


def test_seed_list_is_valid_and_covers_every_comparison_alias() -> None:
    seeds = load_seed_skills()
    keys = {key for seed in seeds for key in seed.keys()}
    assert len(seeds) >= 70
    assert set(SKILL_ALIASES.values()) <= keys


@pytest.mark.parametrize(
    "skills",
    [
        [{"name": "Python", "category": "language"}, {"name": "python", "category": "language"}],
        [
            {"name": "Go", "category": "language"},
            {"name": "Golang tools", "category": "language", "aliases": ["golang"]},
        ],
        [{"name": "Python", "category": "snake"}],
        [{"name": " Python", "category": "language"}],
        [{"name": "Python", "category": "language", "aliases": ["!!!"]}],
    ],
)
def test_invalid_seed_files_are_refused(skills: list[dict[str, Any]]) -> None:
    with pytest.raises(ValidationError):
        SeedFile.model_validate_json(json.dumps({"schema_version": 1, "skills": skills}))


def test_extracted_skills_link_to_canonical_or_pending_skills(
    connection: sqlite3.Connection,
) -> None:
    persist(connection)
    assert linked(connection) == [
        ("Python", "approved", "must"),
        ("Natural language processing", "approved", "must"),
        ("Natural language processing", "approved", "nice"),
        ("Prompt evaluation", "pending", "nice"),
    ]
    persist(connection)
    assert len(linked(connection)) == 4
    persist(connection, "v2", must_have_skills=[entry("python", "Python")], nice_to_have_skills=[])
    assert linked(connection, "v2") == [("Python", "approved", "must")]
    assert len(linked(connection)) == 4
    assert not connection.in_transaction


def test_seeding_is_idempotent_and_keeps_owner_decisions(connection: sqlite3.Connection) -> None:
    ensure_seed_skills(connection)
    count = connection.execute("SELECT count(*) FROM skills").fetchone()[0]
    set_skill_status(connection, "R", "rejected")
    ensure_seed_skills(connection)
    assert connection.execute("SELECT count(*) FROM skills").fetchone()[0] == count
    status = connection.execute(
        "SELECT review_status FROM skills WHERE canonical_name = 'R'"
    ).fetchone()[0]
    assert status == "rejected"


def test_pending_skill_named_like_a_seed_is_approved_by_seeding(
    connection: sqlite3.Connection,
) -> None:
    connection.execute(
        "INSERT INTO skills (canonical_name, review_status) VALUES ('Rust', 'pending')"
    )
    ensure_seed_skills(connection)
    row = connection.execute(
        "SELECT review_status, category FROM skills WHERE canonical_name = 'Rust'"
    ).fetchone()
    assert tuple(row) == ("approved", "language")


def test_ambiguous_names_become_pending_without_taking_other_aliases(
    connection: sqlite3.Connection,
) -> None:
    ensure_seed_skills(connection)
    resolved = resolve_skill(connection, "Python (ML)")
    assert resolved is not None and resolved[1] is True
    owners = dict(
        connection.execute(
            "SELECT alias, skills.canonical_name FROM skill_aliases "
            "JOIN skills ON skills.id = skill_aliases.skill_id "
            "WHERE alias IN ('python', 'machine learning', 'python (ml)')"
        ).fetchall()
    )
    assert owners == {
        "python": "Python",
        "machine learning": "Machine learning",
        "python (ml)": "Python (ML)",
    }
    assert resolve_skill(connection, "Python (ML)") == (resolved[0], False)
    assert resolve_skill(connection, "!!!") is None


def test_pending_queue_lists_job_counts_and_review_actions(
    connection: sqlite3.Connection,
) -> None:
    persist(connection)
    pending = list_skills(connection)
    assert [(item.name, item.jobs) for item in pending] == [("Prompt evaluation", 1)]
    connection.execute("INSERT INTO evidence (id, source, text) VALUES ('EV-001', 'note', 'x')")
    connection.execute(
        "INSERT INTO evidence_skills SELECT 'EV-001', id FROM skills "
        "WHERE canonical_name = 'Prompt evaluation'"
    )
    merged = alias_skill(connection, "prompt evaluation", "Experimentation")
    assert merged.name == "Experimentation" and merged.jobs == 1
    assert "prompt evaluation" in merged.aliases
    assert list_skills(connection) == []
    assert ("Experimentation", "approved", "nice") in linked(connection)
    evidence = connection.execute(
        "SELECT skills.canonical_name FROM evidence_skills "
        "JOIN skills ON skills.id = evidence_skills.skill_id"
    ).fetchall()
    assert [row[0] for row in evidence] == ["Experimentation"]
    persist(connection)
    assert ("Experimentation", "approved", "nice") in linked(connection)
    assert list_skills(connection) == []
    approved = set_skill_status(connection, "R", "rejected")
    assert approved.review_status == "rejected"
    assert set_skill_status(connection, "R", "approved").review_status == "approved"


@pytest.mark.parametrize(
    "name,target,message",
    [
        ("Python", "Machine learning", "pending"),
        ("Prompt evaluation", "Prompt evaluation", "pending"),
        ("Prompt evaluation", "Unknown Thing", "unknown"),
        ("Unknown Thing", "Python", "unknown"),
    ],
)
def test_invalid_alias_requests_are_refused(
    connection: sqlite3.Connection, name: str, target: str, message: str
) -> None:
    persist(connection)
    with pytest.raises(SkillReviewError, match=message):
        alias_skill(connection, name, target)


def test_alias_target_must_be_approved(connection: sqlite3.Connection) -> None:
    persist(connection)
    set_skill_status(connection, "Experimentation", "rejected")
    with pytest.raises(SkillReviewError, match="approved"):
        alias_skill(connection, "Prompt evaluation", "Experimentation")


def test_skills_commands_review_the_queue(tmp_path: Path, connection: sqlite3.Connection) -> None:
    persist(connection)
    connection.commit()
    config = tmp_path / "config.toml"
    config.write_text('data_dir = "."\n', encoding="utf-8", newline="\n")
    storage = tmp_path / "jobcopilot.sqlite3"
    runner = CliRunner()
    before = storage.read_bytes()
    result = runner.invoke(app, ["skills", "list", "--config", str(config)])
    assert result.exit_code == 0, result.output
    assert [item["name"] for item in json.loads(result.stdout)] == ["Prompt evaluation"]
    assert storage.read_bytes() == before
    result = runner.invoke(
        app, ["skills", "alias", "Prompt evaluation", "--to", "Python", "--config", str(config)]
    )
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["name"] == "Python"
    result = runner.invoke(app, ["skills", "reject", "Rust", "--config", str(config)])
    assert json.loads(result.stdout)["review_status"] == "rejected"
    result = runner.invoke(
        app, ["skills", "alias", "Rust", "--to", "Python", "--config", str(config)]
    )
    assert result.exit_code == 2
    assert "pending" in result.output
    result = runner.invoke(app, ["skills", "list", "--status", "maybe", "--config", str(config)])
    assert result.exit_code == 2


def test_upgrade_versions_existing_job_skills(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    earlier = tmp_path / "migrations"
    earlier.mkdir()
    for path in sorted(database.MIGRATIONS_DIRECTORY.glob("00[1-4]_*.sql")):
        (earlier / path.name).write_text(
            path.read_text(encoding="utf-8"), encoding="utf-8", newline="\n"
        )
    storage = tmp_path / "upgrade.sqlite3"
    with monkeypatch.context() as patch:
        patch.setattr(database, "MIGRATIONS_DIRECTORY", earlier)
        with closing(connect_database(storage)) as opened:
            assert migrate_database(opened) == 4
            opened.execute("INSERT INTO companies (name, normalized_name) VALUES ('A', 'a')")
            opened.execute(
                "INSERT INTO jobs (company_id, title, url_canonical, description_text, "
                "first_seen, last_seen) VALUES (1, 'T', 'https://jobs.example/1', 'Python', "
                "'2026-01-01', '2026-01-01')"
            )
            opened.execute("INSERT INTO skills (canonical_name) VALUES ('Python')")
            opened.execute("INSERT INTO job_skills VALUES (1, 1, 'must', 0, 6)")
            opened.commit()
    with closing(connect_database(storage)) as opened:
        assert migrate_database(opened) == LATEST_SCHEMA
        assert tuple(opened.execute("SELECT * FROM job_skills").fetchone()) == (
            1,
            1,
            "must",
            0,
            6,
            "unversioned",
        )
        assert opened.execute("SELECT review_status FROM skills").fetchone()[0] == "approved"
        assert opened.execute("PRAGMA foreign_key_check").fetchall() == []
        indexes = {row[1] for row in opened.execute("PRAGMA index_list(job_skills)")}
        assert "job_skills_skill" in indexes
        with pytest.raises(sqlite3.IntegrityError):
            opened.execute("UPDATE skills SET review_status = 'maybe'")


def test_folding_an_ambiguous_name_persists(connection: sqlite3.Connection) -> None:
    ensure_seed_skills(connection)
    resolved = resolve_skill(connection, "AWS (GCP)")
    assert resolved is not None and resolved[1] is True
    folded = alias_skill(connection, "AWS (GCP)", "AWS")
    assert "aws (gcp)" in folded.aliases
    again = resolve_skill(connection, "AWS (GCP)")
    assert again == (folded.skill_id, False)
    assert list_skills(connection) == []
