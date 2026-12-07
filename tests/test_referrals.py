"""Check employer matching, referrer ranking and the referral evaluation offline."""

import json
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path

import pytest
from typer.testing import CliRunner

from jobcopilot.cli import app
from jobcopilot.db import connect_database, migrate_database
from jobcopilot.evaluation.persona_evidence import PERSONA_ROOT
from jobcopilot.evaluation.referrals import run_referral_matching
from jobcopilot.match.referrals import (
    match_company,
    match_connections,
    referrers_for_company,
    role_relevance,
)

DIRECTORY = [
    (1, "Cohere"),
    (2, "Cerebras Systems"),
    (3, "Linear"),
    (4, "AutoTrader.ca"),
    (5, "Sentry"),
]


@pytest.mark.parametrize(
    "raw,company,confidence",
    [
        ("Cohere", "Cohere", "exact"),
        ("COHERE, Inc.", "Cohere", "exact"),
        ("Cerebras", "Cerebras Systems", "variant"),
        ("AutoTrader", "AutoTrader.ca", "variant"),
        ("Sentry (Functional Software)", "Sentry", "variant"),
        ("Linear Technology", "Linear", "possible"),
        ("Linear Algebra Club", None, "none"),
        ("Shopify", None, "none"),
        ("", None, "none"),
        (None, None, "none"),
    ],
)
def test_company_match_rules(raw: str | None, company: str | None, confidence: str) -> None:
    found = match_company(raw, DIRECTORY)
    assert (found.company, found.confidence) == (company, confidence)
    assert found.company_id is None or found.company == dict(DIRECTORY)[found.company_id]


def test_equally_good_employers_are_ambiguous() -> None:
    found = match_company("Wave", [(1, "Wave"), (2, "WAVE Inc."), (3, "Wave Financial")])
    assert (found.company_id, found.confidence, found.candidates) == (None, "possible", (1, 2))
    assert "several employers" in found.reason


@pytest.mark.parametrize(
    "position,score",
    [
        ("Senior Machine Learning Engineer", 3.0),
        ("Applied Scientist", 3.0),
        ("Technical Recruiter", 2.0),
        ("Software Engineer", 1.0),
        ("Account Executive", 0.5),
        (None, 0.5),
    ],
)
def test_role_relevance(position: str | None, score: float) -> None:
    assert role_relevance(position) == score


@pytest.fixture
def connection(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    with closing(connect_database(tmp_path / "referrals.sqlite3")) as opened:
        migrate_database(opened)
        opened.executemany(
            "INSERT INTO companies (id, name, normalized_name) VALUES (?, ?, ?)",
            [(1, "Cohere", "cohere"), (2, "Linear", "linear")],
        )
        opened.executemany(
            "INSERT INTO connections (name, company_raw, position, connected_on) "
            "VALUES (?, ?, ?, ?)",
            [
                ("Old Recruiter", "Cohere", "Technical Recruiter", "01 Jan 2020"),
                ("New Recruiter", "Cohere Inc.", "Talent Partner", "01 Jan 2025"),
                ("ML Person", "cohere", "Machine Learning Engineer", "01 Jan 2019"),
                ("Sales Person", "Cohere", "Account Executive", "01 Jan 2025"),
                ("Maybe Linear", "Linear Technology", "Data Scientist", "01 Jan 2024"),
                ("Elsewhere", "Shopify", "ML Engineer", "01 Jan 2024"),
            ],
        )
        yield opened


def test_referrers_are_ranked_by_relevance_then_recency(connection: sqlite3.Connection) -> None:
    names = [item.name for item in referrers_for_company(connection, 1)]
    assert names == ["ML Person", "New Recruiter", "Old Recruiter", "Sales Person"]
    assert referrers_for_company(connection, 2) == []
    possible = referrers_for_company(connection, 2, include_possible=True)
    assert [(item.name, item.confidence) for item in possible] == [("Maybe Linear", "possible")]
    with pytest.raises(ValueError):
        referrers_for_company(connection, 99)


def test_a_closer_employer_takes_the_connection(connection: sqlite3.Connection) -> None:
    connection.execute(
        "INSERT INTO companies (id, name, normalized_name) "
        "VALUES (3, 'Linear Technology', 'linear technology')"
    )
    assert referrers_for_company(connection, 2, include_possible=True) == []
    exact = referrers_for_company(connection, 3)
    assert [(item.name, item.confidence) for item in exact] == [("Maybe Linear", "exact")]


def test_tied_employers_offer_the_connection_only_as_possible(
    connection: sqlite3.Connection,
) -> None:
    connection.execute(
        "INSERT INTO companies (id, name, normalized_name) VALUES (3, 'Cohere Inc.', 'cohere inc')"
    )
    assert referrers_for_company(connection, 1) == []
    for company_id in (1, 3):
        possible = referrers_for_company(connection, company_id, include_possible=True)
        assert len(possible) == 4
        assert {item.confidence for item in possible} == {"possible"}


def test_only_confident_matches_are_stored(connection: sqlite3.Connection) -> None:
    counts = match_connections(connection)
    assert counts == {"exact": 4, "variant": 0, "possible": 1, "none": 1}
    stored = dict(connection.execute("SELECT name, company_id FROM connections").fetchall())
    assert stored["Maybe Linear"] is None and stored["Elsewhere"] is None
    assert stored["ML Person"] == 1


def test_referral_evaluation_never_confidently_picks_a_wrong_employer() -> None:
    report = run_referral_matching()
    assert report["items"] == 50
    assert report["correct"] == {"strict": 42, "lenient": 48}
    wrong_confident = [
        item for item in report["errors"] if item["confidence"] in {"exact", "variant"}
    ]
    assert wrong_confident == []


def test_referral_commands_match_and_rank_persona_connections(tmp_path: Path) -> None:
    config = tmp_path / "config.toml"
    config.write_text('data_dir = "."\n', encoding="utf-8", newline="\n")
    runner = CliRunner()
    imported = runner.invoke(
        app,
        [
            "profile",
            "import",
            "--linkedin",
            str(PERSONA_ROOT / "linkedin"),
            "--config",
            str(config),
        ],
    )
    assert imported.exit_code == 0, imported.output
    assert json.loads(imported.stdout)["connection_matches"]["none"] == 50
    with closing(connect_database(tmp_path / "jobcopilot.sqlite3")) as opened:
        opened.execute(
            "INSERT INTO companies (id, name, normalized_name) VALUES (1, 'Cohere', 'cohere')"
        )
        opened.execute(
            "INSERT INTO jobs (id, company_id, title, url_canonical, description_text, "
            "first_seen, last_seen) VALUES (7, 1, 'ML Engineer', 'https://jobs.example/7', "
            "'Build models.', '2026-11-15', '2026-11-15')"
        )
        opened.commit()
    matched = runner.invoke(app, ["referrals", "match", "--config", str(config)])
    assert matched.exit_code == 0, matched.output
    counts = json.loads(matched.stdout)
    assert sum(counts.values()) == 50 and counts["exact"] >= 1
    found = runner.invoke(app, ["referrals", "find", "7", "--config", str(config)])
    assert found.exit_code == 0, found.output
    listed = json.loads(found.stdout)
    assert listed["company"] == "Cohere" and listed["referrers"]
    assert all(item["confidence"] in {"exact", "variant"} for item in listed["referrers"])
    relevance = [item["relevance"] for item in listed["referrers"]]
    assert relevance == sorted(relevance, reverse=True)
    missing = runner.invoke(app, ["referrals", "find", "99", "--config", str(config)])
    assert missing.exit_code == 2 and "Unknown job ID: 99" in missing.output
