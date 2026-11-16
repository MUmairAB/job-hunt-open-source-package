"""Rank jobs for the candidate and explain each position with evidence.

A job's score is a weighted mean of three components, each between 0 and 1:

- coverage: the share of its approved skill requirements backed by confirmed
  evidence, counting nice-to-haves at a lower weight and evidence for a
  curated related skill as partial credit;
- profile: similarity between the candidate profile and the posting;
- role: similarity between the job title and the target roles.

Similarities are rescaled to 0–1 across the jobs being ranked. Jobs that fail
a hard filter rank after every job that does not.
"""

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from jobcopilot.config import MatchSettings, TargetSettings
from jobcopilot.graph.skills import SkillGraph, evidence_for, related_skills, skill_name
from jobcopilot.match.facts import JobFacts, Level
from jobcopilot.match.filters import FilterResult, apply_filters

ABBREVIATIONS = {
    "ai": "artificial intelligence",
    "llm": "large language model",
    "llms": "large language model",
    "ml": "machine learning",
    "mle": "machine learning engineer",
    "nlp": "natural language processing",
    "sr": "senior",
}


@dataclass(frozen=True)
class SkillMatch:
    skill: str
    level: Level
    evidence_ids: tuple[str, ...]
    via: str | None = None


@dataclass(frozen=True)
class MissingSkill:
    skill: str
    level: Level


@dataclass(frozen=True)
class MatchResult:
    job_id: int
    rank: int
    title: str
    company: str
    location: str | None
    score: float
    passed_filters: bool
    components: dict[str, float]
    matched: tuple[SkillMatch, ...]
    missing: tuple[MissingSkill, ...]
    unrecognized: tuple[str, ...]
    requirement_source: str
    filters: tuple[FilterResult, ...]
    red_flags: tuple[str, ...] = field(default=())


def _tokens(text: str) -> set[str]:
    words = re.findall(r"[a-z0-9]+", text.casefold())
    expanded: list[str] = []
    for word in words:
        expanded.extend(ABBREVIATIONS.get(word, word).split())
    return set(expanded)


def lexical_role_match(title: str, roles: Sequence[str]) -> float:
    """Return the largest share of a target role's words found in the title."""
    title_words = _tokens(title)
    best = 0.0
    for role in roles:
        role_words = _tokens(role)
        if role_words:
            best = max(best, len(role_words & title_words) / len(role_words))
    return best


def rescale(values: Mapping[int, float]) -> dict[int, float]:
    """Map scores linearly onto 0–1; equal scores carry no information and become 0."""
    if not values:
        return {}
    low, high = min(values.values()), max(values.values())
    if high <= low:
        return {key: 0.0 for key in values}
    return {key: (value - low) / (high - low) for key, value in values.items()}


def coverage(
    job: JobFacts, graph: SkillGraph, settings: MatchSettings
) -> tuple[float, list[SkillMatch], list[MissingSkill]]:
    """Score evidence-backed requirement coverage and list matched and missing skills."""
    total = earned = 0.0
    matched: list[SkillMatch] = []
    missing: list[MissingSkill] = []
    for requirement in job.requirements:
        weight = 1.0 if requirement.level == "must" else settings.nice_to_have_weight
        total += weight
        direct = evidence_for(graph, requirement.skill_id)
        if direct:
            earned += weight
            matched.append(SkillMatch(requirement.name, requirement.level, tuple(direct)))
            continue
        for other in related_skills(graph, requirement.skill_id):
            support = evidence_for(graph, other)
            if support:
                earned += weight * settings.related_skill_credit
                matched.append(
                    SkillMatch(
                        requirement.name,
                        requirement.level,
                        tuple(support),
                        via=skill_name(graph, other),
                    )
                )
                break
        else:
            missing.append(MissingSkill(requirement.name, requirement.level))
    return (earned / total if total else 0.0), matched, missing


def rank_jobs(
    jobs: Sequence[JobFacts],
    graph: SkillGraph,
    target: TargetSettings,
    settings: MatchSettings,
    profile_similarity: Mapping[int, float] | None = None,
    role_similarity: Mapping[int, float] | None = None,
) -> list[MatchResult]:
    """Rank jobs; similarities are raw scores keyed by job ID, or None when unavailable.

    Without role similarities, the title is compared word by word with the
    target roles. Ties keep job ID order.
    """
    profile = rescale(profile_similarity) if profile_similarity is not None else None
    if role_similarity is not None:
        role = rescale(role_similarity)
    else:
        role = {job.job_id: lexical_role_match(job.title, target.roles) for job in jobs}
    scored = []
    for job in jobs:
        report = apply_filters(job, target)
        share, matched, missing = coverage(job, graph, settings)
        components = {"coverage": share, "role": role.get(job.job_id, 0.0)}
        weights = {"coverage": settings.coverage_weight, "role": settings.role_weight}
        if profile is not None:
            components["profile"] = profile.get(job.job_id, 0.0)
            weights["profile"] = settings.profile_weight
        total = sum(weights.values())
        score = sum(weights[key] * components[key] for key in weights) / total if total else 0.0
        scored.append((job, report, score, components, matched, missing))
    scored.sort(key=lambda item: (not item[1].passed, -item[2], item[0].job_id))
    results = []
    for position, (job, report, score, components, matched, missing) in enumerate(scored, 1):
        flags = list(report.red_flags)
        if job.requirement_source == "scan":
            flags.append("Requirements read by keyword scan; extraction gave no known skills")
        results.append(
            MatchResult(
                job_id=job.job_id,
                rank=position,
                title=job.title,
                company=job.company,
                location=job.location,
                score=round(score, 4),
                passed_filters=report.passed,
                components={key: round(value, 4) for key, value in components.items()},
                matched=tuple(matched),
                missing=tuple(missing),
                unrecognized=job.unrecognized,
                requirement_source=job.requirement_source,
                filters=report.results,
                red_flags=tuple(flags),
            )
        )
    return results
