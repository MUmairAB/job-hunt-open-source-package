"""Check job facts, the skills graph, coverage, ranking and the keyword baseline."""

import sqlite3
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path

import pytest

from jobcopilot.config import MatchSettings, TargetSettings
from jobcopilot.db import connect_database, migrate_database
from jobcopilot.extract.normalization import ensure_seed_skills
from jobcopilot.graph.skills import (
    build_graph,
    connections_at,
    demonstrated_skills,
    evidence_for,
    load_relations,
    related_skills,
)
from jobcopilot.match.baselines import terms, tfidf_scores
from jobcopilot.match.facts import extractor_versions, load_job_facts
from jobcopilot.match.scorer import coverage, lexical_role_match, rank_jobs, rescale
from jobcopilot.profile.evidence import EvidenceDraft, store_evidence

VERSION = "unique-quotes-v7:test-model:0"
TARGET = TargetSettings(
    roles=["Machine Learning Engineer"],
    commute_cities=["Toronto"],
    max_years_required=4,
)


def _skill(connection: sqlite3.Connection, name: str) -> int:
    return int(
        connection.execute("SELECT id FROM skills WHERE canonical_name = ?", (name,)).fetchone()[0]
    )


@pytest.fixture
def connection(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    with closing(connect_database(tmp_path / "match.sqlite3")) as opened:
        migrate_database(opened)
        ensure_seed_skills(opened)
        opened.execute(
            "INSERT INTO skills (canonical_name, review_status) VALUES ('Vibe coding', 'pending')"
        )
        opened.executemany(
            "INSERT INTO companies (id, name, normalized_name) VALUES (?, ?, ?)",
            [(1, "Cohere", "cohere"), (2, "Elsewhere", "elsewhere")],
        )
        jobs = [
            (1, 1, "Machine Learning Engineer", "Toronto, ON", "Python, PyTorch and Kubernetes."),
            (2, 1, "Senior Staff Engineer", "Toronto, ON", "Lead the platform. Python."),
            (3, 2, "Account Executive", "Toronto, ON", "Sell things. We use Python and Snowflake."),
            (4, 2, "ML Engineer", "Remote - US", "Python and TensorFlow."),
        ]
        opened.executemany(
            "INSERT INTO jobs (id, company_id, title, location, url_canonical, description_text, "
            "first_seen, last_seen) VALUES (?, ?, ?, ?, ?, ?, '2026-11-15', '2026-11-15')",
            [
                (job_id, company, title, location, f"https://jobs.example/{job_id}", text)
                for job_id, company, title, location, text in jobs
            ],
        )
        opened.executemany(
            "INSERT INTO job_fields (job_id, field, value, span_start, span_end, "
            "extractor_version) VALUES (?, ?, ?, 0, 1, ?)",
            [
                (1, "seniority", '{"value": "intermediate"}', VERSION),
                (1, "years_experience", '{"minimum": 2.0, "maximum": null}', VERSION),
                (1, "locations", '{"value": "Toronto"}', VERSION),
                (2, "seniority", '{"value": "senior"}', VERSION),
                (4, "remote_type", '{"value": "remote"}', VERSION),
            ],
        )
        requirements = [
            (1, "Kubernetes", "nice"),
            (1, "Python", "must"),
            (1, "PyTorch", "must"),
            (1, "Vibe coding", "must"),
            (2, "Vibe coding", "must"),
            (4, "TensorFlow", "must"),
        ]
        opened.executemany(
            "INSERT INTO job_skills (job_id, skill_id, level, span_start, span_end, "
            "extractor_version) VALUES (?, ?, ?, ?, ?, ?)",
            [
                (job, _skill(opened, name), level, 10 * index, 10 * index + 1, VERSION)
                for index, (job, name, level) in enumerate(requirements)
            ],
        )
        store_evidence(
            opened,
            "cv",
            [
                EvidenceDraft("cv", "cv:1", "Built fraud models in Python and PyTorch."),
                EvidenceDraft("cv", "cv:2", "Ran Kubernetes clusters for a hobby."),
            ],
            "2026-11-15T00:00:00+00:00",
        )
        opened.execute("UPDATE evidence SET review_status = 'confirmed' WHERE id = 'EV-001'")
        opened.execute(
            "INSERT INTO connections (name, company_raw, position) "
            "VALUES ('Jordan', 'Cohere Inc.', 'Recruiter')"
        )
        opened.commit()
        yield opened


def test_facts_use_extraction_and_fall_back_to_a_scan(connection: sqlite3.Connection) -> None:
    assert extractor_versions(connection) == [VERSION]
    facts = {job.job_id: job for job in load_job_facts(connection, [1, 2, 3, 4], VERSION)}
    first = facts[1]
    assert first.extracted and first.seniority == "intermediate" and first.years_min == 2.0
    assert first.locations == ("Toronto",)
    assert [(item.name, item.level) for item in first.requirements] == [
        ("Python", "must"),
        ("PyTorch", "must"),
        ("Kubernetes", "nice"),
    ]
    assert first.unrecognized == ("Vibe coding",)
    # Only a pending skill was extracted, so the description is scanned instead.
    assert facts[2].requirement_source == "scan"
    assert [item.name for item in facts[2].requirements] == ["Python"]
    assert not facts[3].extracted and facts[3].requirement_source == "scan"
    assert {item.name for item in facts[3].requirements} == {"Python", "Snowflake"}
    with pytest.raises(ValueError, match="Unknown job ID: 9"):
        load_job_facts(connection, [1, 9], VERSION)
    assert [job.job_id for job in load_job_facts(connection)] == [1, 2, 3, 4]


def test_graph_counts_only_confirmed_evidence(connection: sqlite3.Connection) -> None:
    facts = load_job_facts(connection, [1], VERSION)
    graph = build_graph(connection, facts)
    python, kubernetes = _skill(connection, "Python"), _skill(connection, "Kubernetes")
    assert evidence_for(graph, python) == ["EV-001"]
    assert evidence_for(graph, kubernetes) == []
    assert evidence_for(graph, kubernetes, frozenset({"pending"})) == ["EV-002"]
    assert python in demonstrated_skills(graph)
    tensorflow, pytorch = _skill(connection, "TensorFlow"), _skill(connection, "PyTorch")
    assert pytorch in related_skills(graph, tensorflow)
    assert connections_at(graph, 1) == [1] and connections_at(graph, 2) == []
    requires = [
        (target, data["level"])
        for _, target, key, data in graph.out_edges(("job", 1), keys=True, data=True)
        if key == "REQUIRES"
    ]
    assert len(requires) == 3


def test_relations_name_only_seed_skills() -> None:
    from jobcopilot.extract.normalization import load_seed_skills

    names = {seed.name for seed in load_seed_skills()}
    pairs = load_relations()
    assert pairs and all(left in names and right in names for left, right in pairs)
    assert len(set(pairs)) == len(pairs)


def test_coverage_weights_levels_and_related_credit(connection: sqlite3.Connection) -> None:
    facts = {job.job_id: job for job in load_job_facts(connection, [1, 4], VERSION)}
    graph = build_graph(connection, list(facts.values()))
    share, matched, missing = coverage(facts[1], graph, MatchSettings())
    # Python and PyTorch are evidenced (2 of 2.5); Kubernetes evidence is still pending.
    assert share == pytest.approx(2 / 2.5)
    assert [item.skill for item in matched] == ["Python", "PyTorch"]
    assert matched[0].evidence_ids == ("EV-001",)
    assert [(item.skill, item.level) for item in missing] == [("Kubernetes", "nice")]
    related_share, related, _ = coverage(facts[4], graph, MatchSettings())
    assert related_share == pytest.approx(0.5)
    assert related[0].via == "PyTorch"


def test_ranking_puts_filtered_jobs_last(connection: sqlite3.Connection) -> None:
    facts = load_job_facts(connection, [1, 2, 3, 4], VERSION)
    graph = build_graph(connection, facts)
    results = rank_jobs(facts, graph, TARGET, MatchSettings())
    assert [result.job_id for result in results] == [1, 3, 4, 2]
    assert [result.passed_filters for result in results] == [True, True, False, False]
    assert results[0].components == {"coverage": 0.8, "role": 1.0}
    assert results[0].score == pytest.approx(0.9)
    assert "Requirements read by keyword scan" in results[1].red_flags[-1]
    profile = {1: 0.2, 2: 0.9, 3: 0.9, 4: 0.5}
    with_profile = rank_jobs(
        facts, graph, TARGET, MatchSettings(), profile, {1: 1, 2: 1, 3: 0, 4: 1}
    )
    # Rescaled profile: job 1 lowest (0), jobs 2 and 3 highest (1).
    assert with_profile[0].components == {"coverage": 0.8, "role": 1.0, "profile": 0.0}
    assert [result.job_id for result in with_profile] == [1, 3, 2, 4]


def test_role_match_and_rescaling() -> None:
    assert lexical_role_match("Senior ML Engineer", ["Machine Learning Engineer"]) == 1.0
    assert lexical_role_match("Account Executive", ["Machine Learning Engineer"]) == 0.0
    assert lexical_role_match("Anything", []) == 0.0
    assert rescale({1: 2.0, 2: 4.0}) == {1: 0.0, 2: 1.0}
    assert rescale({1: 3.0, 2: 3.0}) == {1: 0.0, 2: 0.0}
    assert rescale({}) == {}


def test_tfidf_prefers_shared_rare_terms() -> None:
    assert terms("C++ and C# with Python") == ["c++", "c#", "python"]
    scores = tfidf_scores(
        "pytorch fraud models",
        {1: "We build fraud models with PyTorch.", 2: "We sell shoes.", 3: "Models of shoes."},
    )
    assert scores[1] > scores[3] > scores[2] == 0.0
    assert tfidf_scores("", {1: "text"}) == {1: 0.0}


def test_gap_actions(connection: sqlite3.Connection) -> None:
    from jobcopilot.match.gaps import gap_report

    store_evidence(
        connection,
        "note",
        [EvidenceDraft("note", "note:1", "Queries Snowflake every day.")],
        "2026-11-15T00:00:00+00:00",
    )
    connection.execute("UPDATE evidence SET review_status = 'confirmed' WHERE source = 'note'")
    facts = load_job_facts(connection, [1, 3, 4], VERSION)
    gaps = {gap.skill: gap for gap in gap_report(facts, build_graph(connection, facts))}
    # Python and PyTorch are backed by confirmed CV evidence, so they are not gaps.
    assert set(gaps) == {"Kubernetes", "Snowflake", "TensorFlow"}
    assert gaps["Kubernetes"].action == "review evidence"
    assert gaps["Kubernetes"].evidence_ids == ("EV-002",)
    assert gaps["Snowflake"].action == "add to CV"
    assert gaps["TensorFlow"].action == "build a small project"
    assert gaps["TensorFlow"].related_skill == "PyTorch"


def test_referral_evidence_choice_and_shortening() -> None:
    from jobcopilot.match.messages import choose_evidence, shorten
    from jobcopilot.match.scorer import MatchResult, SkillMatch

    result = MatchResult(
        job_id=1,
        rank=1,
        title="ML Engineer",
        company="Cohere",
        location=None,
        score=1.0,
        passed_filters=True,
        components={},
        matched=(
            SkillMatch("Python", "must", ("EV-001", "EV-002")),
            SkillMatch("PyTorch", "must", ("EV-001",)),
            SkillMatch("SQL", "nice", ("EV-003",)),
            SkillMatch("JAX", "must", ("EV-009",), via="PyTorch"),
        ),
        missing=(),
        unrecognized=(),
        requirement_source="extraction",
        filters=(),
    )
    chosen = choose_evidence(result)
    assert [(item.evidence_id, item.skills) for item in chosen] == [
        ("EV-001", ("Python", "PyTorch")),
        ("EV-003", ("SQL",)),
    ]
    assert shorten("Short.") == "Short."
    assert shorten("First sentence here. Second one is long.", 25) == "First sentence here."
    assert shorten("word " * 60, 20).endswith("…")


def test_referral_draft_asks_to_confirm_anything_but_an_exact_employer() -> None:
    from jobcopilot.match.messages import draft_referral
    from jobcopilot.match.referrals import Referrer
    from jobcopilot.match.scorer import MatchResult

    result = MatchResult(
        1, 1, "ML Engineer", "Ada Health", None, 0.0, True, {}, (), (), (), "scan", ()
    )
    for confidence, warned in (("exact", False), ("variant", True), ("possible", True)):
        referrer = Referrer(1, "Sam Example", None, "Ada", confidence, "reason", 1.0)  # type: ignore[arg-type]
        warnings = draft_referral(result, referrer, {}).warnings
        assert any("Confirm that Sam Example" in item for item in warnings) is warned
