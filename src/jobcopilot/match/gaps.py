"""Compare the skills wanted jobs ask for with the candidate's evidence.

For each approved skill the jobs require, the report counts the jobs and
suggests one action:

- add to CV: confirmed evidence exists, but none of it comes from the CV;
- review evidence: only unconfirmed evidence mentions the skill;
- build a small project: no evidence, but a curated related skill is evidenced;
- learn: nothing related is evidenced.

Skills already backed by confirmed CV evidence are not gaps and are omitted.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from jobcopilot.graph.skills import SkillGraph, evidence_for, related_skills, skill_name
from jobcopilot.match.facts import JobFacts

Action = Literal["add to CV", "review evidence", "build a small project", "learn"]
UNCONFIRMED = frozenset({"pending"})


@dataclass(frozen=True)
class Gap:
    skill: str
    jobs: int
    must: int
    nice: int
    action: Action
    evidence_ids: tuple[str, ...] = ()
    related_skill: str | None = None


def _sources(graph: SkillGraph, evidence_ids: Sequence[str]) -> set[str]:
    return {str(graph.nodes[("evidence", item)]["source"]) for item in evidence_ids}


def gap_report(jobs: Sequence[JobFacts], graph: SkillGraph) -> list[Gap]:
    """List gaps across the given jobs, most often required first."""
    counts: dict[int, list[int]] = {}
    for job in jobs:
        for requirement in job.requirements:
            entry = counts.setdefault(requirement.skill_id, [0, 0])
            entry[0 if requirement.level == "must" else 1] += 1
    gaps = []
    for skill_id, (must, nice) in counts.items():
        name = skill_name(graph, skill_id)
        confirmed = evidence_for(graph, skill_id)
        if confirmed:
            if "cv" in _sources(graph, confirmed):
                continue
            gap = Gap(name, must + nice, must, nice, "add to CV", tuple(confirmed))
        elif pending := evidence_for(graph, skill_id, UNCONFIRMED):
            gap = Gap(name, must + nice, must, nice, "review evidence", tuple(pending))
        else:
            gap = Gap(name, must + nice, must, nice, "learn")
            for other in related_skills(graph, skill_id):
                support = evidence_for(graph, other)
                if support:
                    gap = Gap(
                        name,
                        must + nice,
                        must,
                        nice,
                        "build a small project",
                        tuple(support),
                        skill_name(graph, other),
                    )
                    break
        gaps.append(gap)
    return sorted(gaps, key=lambda gap: (-gap.jobs, -gap.must, gap.skill))
