"""Collect what matching knows about each job from storage."""

import json
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from jobcopilot.profile.skill_scan import build_patterns, detect_skills

Level = Literal["must", "nice"]


@dataclass(frozen=True)
class Requirement:
    skill_id: int
    name: str
    level: Level


@dataclass(frozen=True)
class JobFacts:
    """One job's source fields, chosen extraction and approved skill requirements.

    Must-haves come first, each level in the order the posting states them.
    Requirements come from the extraction when it produced at least one
    approved skill; otherwise they are the approved skills a keyword scan finds
    in the description, all treated as must-haves. Extracted names outside the
    approved vocabulary are kept as unrecognized, for review.
    """

    job_id: int
    company_id: int
    company: str
    title: str
    location: str | None
    description: str
    extracted: bool
    seniority: str | None
    remote_type: str | None
    visa: str | None
    locations: tuple[str, ...]
    years_min: float | None
    years_max: float | None
    requirements: tuple[Requirement, ...]
    requirement_source: Literal["extraction", "scan"]
    unrecognized: tuple[str, ...]


def extractor_versions(connection: sqlite3.Connection) -> list[str]:
    """List stored extractor versions, most widely used first."""
    rows = connection.execute(
        "SELECT extractor_version, COUNT(DISTINCT job_id) AS jobs FROM job_fields "
        "GROUP BY extractor_version ORDER BY jobs DESC, extractor_version"
    ).fetchall()
    return [str(row[0]) for row in rows]


def _value(raw: str) -> object:
    data = json.loads(raw)
    return data.get("value") if isinstance(data, dict) and "value" in data else data


def _first(fields: dict[str, list[object]], name: str) -> str | None:
    values = fields.get(name)
    return str(values[0]) if values else None


def load_job_facts(
    connection: sqlite3.Connection,
    job_ids: Sequence[int] | None = None,
    extractor_version: str | None = None,
) -> list[JobFacts]:
    """Load jobs in ID order, open jobs only unless IDs are given."""
    if job_ids is None:
        rows = connection.execute(
            "SELECT jobs.id, jobs.company_id, companies.name, jobs.title, jobs.location, "
            "jobs.description_text FROM jobs JOIN companies ON companies.id = jobs.company_id "
            "WHERE jobs.status = 'open' ORDER BY jobs.id"
        ).fetchall()
    else:
        wanted = sorted(set(job_ids))
        rows = []
        for start in range(0, len(wanted), 500):
            chunk = wanted[start : start + 500]
            placeholders = ",".join("?" for _ in chunk)
            rows += connection.execute(
                "SELECT jobs.id, jobs.company_id, companies.name, jobs.title, jobs.location, "
                "jobs.description_text FROM jobs JOIN companies ON companies.id = jobs.company_id "
                f"WHERE jobs.id IN ({placeholders}) ORDER BY jobs.id",
                chunk,
            ).fetchall()
        if len(rows) != len(wanted):
            found = {int(row[0]) for row in rows}
            missing = next(job_id for job_id in wanted if job_id not in found)
            raise ValueError(f"Unknown job ID: {missing}")
    patterns = build_patterns(connection, write_seeds=False)
    skill_ids = {
        str(row[1]): int(row[0])
        for row in connection.execute(
            "SELECT id, canonical_name FROM skills WHERE review_status = 'approved'"
        )
    }
    facts = []
    for job_id, company_id, company, title, location, description in rows:
        fields: dict[str, list[object]] = {}
        skills: list[tuple[int, str, str, str]] = []
        if extractor_version is not None:
            for field, value in connection.execute(
                "SELECT field, value FROM job_fields WHERE job_id = ? AND extractor_version = ? "
                "ORDER BY id",
                (job_id, extractor_version),
            ):
                fields.setdefault(str(field), []).append(_value(str(value)))
            skills = [
                (int(row[0]), str(row[1]), str(row[2]), str(row[3]))
                for row in connection.execute(
                    "SELECT skills.id, skills.canonical_name, skills.review_status, "
                    "job_skills.level FROM job_skills "
                    "JOIN skills ON skills.id = job_skills.skill_id "
                    "WHERE job_skills.job_id = ? AND job_skills.extractor_version = ? "
                    "ORDER BY job_skills.span_start, skills.canonical_name",
                    (job_id, extractor_version),
                )
            ]
        extracted = bool(fields) or bool(skills)
        requirements: dict[int, Requirement] = {}
        for skill_id, name, status, level in skills:
            if status != "approved":
                continue
            current = requirements.get(skill_id)
            if current is None or (current.level == "nice" and level == "must"):
                requirements[skill_id] = Requirement(
                    skill_id, name, "must" if level == "must" else "nice"
                )
        unrecognized = tuple(
            dict.fromkeys(name for _, name, status, _ in skills if status == "pending")
        )
        source: Literal["extraction", "scan"] = "extraction"
        if not requirements:
            source = "scan"
            for name in sorted(detect_skills(f"{title}\n{description}", patterns)):
                if name in skill_ids:
                    requirements[skill_ids[name]] = Requirement(skill_ids[name], name, "must")
        years = fields.get("years_experience", [None])[0]
        years_min = years_max = None
        if isinstance(years, dict):
            years_min = years.get("minimum")
            years_max = years.get("maximum")

        facts.append(
            JobFacts(
                job_id=int(job_id),
                company_id=int(company_id),
                company=str(company),
                title=str(title),
                location=None if location is None else str(location),
                description=str(description),
                extracted=extracted,
                seniority=_first(fields, "seniority"),
                remote_type=_first(fields, "remote_type"),
                visa=_first(fields, "visa_sponsorship"),
                locations=tuple(str(value) for value in fields.get("locations", [])),
                years_min=None if years_min is None else float(years_min),
                years_max=None if years_max is None else float(years_max),
                requirements=tuple(
                    sorted(requirements.values(), key=lambda item: item.level != "must")
                ),
                requirement_source=source,
                unrecognized=unrecognized,
            )
        )
    return facts
