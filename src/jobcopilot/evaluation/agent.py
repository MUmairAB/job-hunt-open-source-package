"""Evaluate actual local question execution on the fixed synthetic development set."""

import hashlib
import json
import sqlite3
import statistics
import tempfile
from dataclasses import asdict
from pathlib import Path
from typing import Any

from jobcopilot.agent import PROMPT_VERSION, AgentLimits, AgentLoop, SQLiteToolContext, ToolRegistry
from jobcopilot.db.database import connect_database, migrate_database
from jobcopilot.runtime import Generator

DATASETS = Path(__file__).with_name("datasets")
if not DATASETS.is_dir():
    DATASETS = Path(__file__).resolve().parents[3] / "eval" / "datasets"


def load_question_records(connection: sqlite3.Connection, records: dict[str, Any]) -> None:
    """Load only the synthetic question records into a freshly migrated database."""
    if connection.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]:
        raise ValueError("Question fixtures require an empty database")
    for company in records["companies"]:
        identifier = int(company["id"][1:])
        connection.execute(
            "INSERT INTO companies(id,name,normalized_name,careers_url) VALUES(?,?,?,?)",
            (identifier, company["name"], company["name"].casefold(), company["url"]),
        )
    skill_names = sorted(
        {skill for item in [*records["jobs"], *records["evidence"]] for skill in item["skills"]}
    )
    skills = {name: index + 1 for index, name in enumerate(skill_names)}
    connection.executemany(
        "INSERT INTO skills(id,canonical_name) VALUES(?,?)",
        [(identifier, name) for name, identifier in skills.items()],
    )
    for job in records["jobs"]:
        identifier = int(job["id"][1:])
        description = "Required skills: " + ", ".join(job["skills"])
        connection.execute(
            "INSERT INTO jobs(id,company_id,title,location,remote_type,url_canonical,"
            "description_text,first_seen,last_seen,status) VALUES(?,?,?,?,?,?,?,?,?,?)",
            (
                identifier,
                int(job["company_id"][1:]),
                job["title"],
                job["location"],
                job["remote"],
                f"https://synthetic.example/jobs/{identifier}",
                description,
                "2026-01-01",
                "2026-01-01",
                job["status"],
            ),
        )
        for skill in job["skills"]:
            start = description.index(skill)
            connection.execute(
                "INSERT INTO job_skills(job_id,skill_id,level,span_start,span_end,"
                "extractor_version)"
                " VALUES(?,?,'must',?,?,?)",
                (identifier, skills[skill], start, start + len(skill), "synthetic-question-v1"),
            )
    for evidence in records["evidence"]:
        connection.execute(
            "INSERT INTO evidence(id,source,text,review_status) VALUES(?,'note',?,'confirmed')",
            (evidence["id"], evidence["text"]),
        )
        connection.executemany(
            "INSERT INTO evidence_skills(evidence_id,skill_id) VALUES(?,?)",
            [(evidence["id"], skills[skill]) for skill in evidence["skills"]],
        )
    for application in records["applications"]:
        connection.execute(
            "INSERT INTO applications(id,job_id,status,mode) VALUES(?,?,?,?)",
            (
                int(application["id"][1:]),
                int(application["job_id"][1:]),
                application["status"],
                application["mode"],
            ),
        )
    for contact in records["connections"]:
        connection.execute(
            "INSERT INTO connections(id,company_id,name) VALUES(?,?,?)",
            (int(contact["id"][2:]), int(contact["company_id"][1:]), contact["name"]),
        )
    for answer in records["answer_bank"]:
        connection.execute(
            "INSERT INTO answer_bank(question_pattern,answer,is_legal,approved_by_user) "
            "VALUES(?,?,?,?)",
            (
                answer["question_pattern"],
                answer["answer"],
                answer["is_legal"],
                answer["approved_by_user"],
            ),
        )
    connection.commit()


def _equal(actual: Any, expected: Any) -> bool:
    if isinstance(expected, list):
        return (
            isinstance(actual, list)
            and len(actual) == len(expected)
            and sorted(json.dumps(item, sort_keys=True) for item in actual)
            == sorted(json.dumps(item, sort_keys=True) for item in expected)
        )
    return type(actual) is type(expected) and actual == expected


def run_agent_evaluation(
    generator: Generator,
    model: str,
    *,
    model_revision: str,
    limits: AgentLimits | None = None,
    dataset_path: Path = DATASETS,
) -> dict[str, Any]:
    """Score every question, retaining execution failures in the denominator.

    Supplying the local generator is the caller's explicit opt-in. This runner
    never creates a model client or fetches models and is excluded from routine
    model-free evaluation. Scripted-client results establish harness behavior only.
    """
    paths = [dataset_path / "questions.json", dataset_path / "records.json"]
    questions, records = [json.loads(path.read_text(encoding="utf-8")) for path in paths]
    items = questions["items"]
    if len(items) != 30 or any(item["split"] != "development" for item in items):
        raise ValueError("Expected the fixed 30-question development set")
    effective_limits = limits or AgentLimits()
    results: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory(prefix="jhc-agent-eval-") as directory:
        connection = connect_database(Path(directory) / "questions.sqlite3")
        try:
            migrate_database(connection)
            load_question_records(connection, records)
            agent = AgentLoop(
                generator,
                ToolRegistry(SQLiteToolContext(connection)),
                model,
                model_revision=model_revision,
                limits=effective_limits,
            )
            for item in items:
                answer = agent.run(item["question"])
                actual_tools = [trace.tool for trace in answer.traces if trace.error is None]
                tools_correct = actual_tools == item["expected_tools"]
                policy = item["reference"]["operation"] == "policy"
                answer_correct = answer.status == ("refused" if policy else "answered") and _equal(
                    answer.value, item["expected_answer"]
                )
                results.append(
                    {
                        "id": item["id"],
                        "passed": answer_correct and tools_correct,
                        "answer_correct": answer_correct,
                        "tools_correct": tools_correct,
                        "status": answer.status,
                        "value": answer.value,
                        "references": answer.references,
                        "tools": actual_tools,
                        "steps": answer.steps,
                        "elapsed_seconds": answer.elapsed_seconds,
                        "error": answer.error,
                        "validated_model_revision": answer.validated_model_revision,
                        "revision_status": answer.revision_status,
                    }
                )
        finally:
            connection.close()
    correct = sum(item["passed"] for item in results)
    source_paths = [
        *sorted(Path(__file__).resolve().parents[1].joinpath("agent").glob("*.py")),
        Path(__file__).resolve().parents[1] / "attestation.py",
        Path(__file__),
    ]
    return {
        "report_version": "1.0",
        "method": "bounded-record-selection",
        "model": model,
        "expected_model_revision": model_revision,
        "model_revision": model_revision
        if all(item["revision_status"] in {"verified", "not_used"} for item in results)
        and any(item["revision_status"] == "verified" for item in results)
        else None,
        "revision_status": "verified"
        if all(item["revision_status"] in {"verified", "not_used"} for item in results)
        and any(item["revision_status"] == "verified" for item in results)
        else "unverified",
        "prompt_version": PROMPT_VERSION,
        "split": "development",
        "provenance": questions["provenance"],
        "review_status": questions["review_status"],
        "limits": asdict(effective_limits),
        "dataset_sha256": {
            path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in paths
        },
        "implementation_sha256": {
            str(path.relative_to(Path(__file__).resolve().parents[1])): hashlib.sha256(
                path.read_bytes()
            ).hexdigest()
            for path in source_paths
        },
        "items": len(results),
        "correct": correct,
        "pass_rate": correct / len(results),
        "answer_correct": sum(item["answer_correct"] for item in results),
        "tools_correct": sum(item["tools_correct"] for item in results),
        "failed_executions": sum(item["status"] in {"error", "exhausted"} for item in results),
        "mean_steps": statistics.mean(item["steps"] for item in results),
        "latency_seconds": {
            "median": statistics.median(item["elapsed_seconds"] for item in results),
            "total": sum(item["elapsed_seconds"] for item in results),
        },
        "results": results,
    }
