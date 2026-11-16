"""Build the skills graph from storage and answer evidence questions with it.

Nodes are ("job", id), ("company", id), ("skill", id), ("evidence", id) and
("connection", id). Edges are keyed by type: a job REQUIRES a skill (with a
must or nice level) and is POSTED_BY a company; evidence DEMONSTRATES a
skill; a skill is RELATED_TO a curated neighbour, in both directions; a
connection WORKS_AT a company when the employer match is exact or a variant.
Unapproved skill nodes retain their status but have no usable skill edges.
"""

import json
import sqlite3
from collections.abc import Sequence
from functools import cache
from importlib.resources import files

import networkx as nx

from jobcopilot.match.facts import JobFacts
from jobcopilot.match.referrals import CONFIDENT, load_directory

CONFIRMED = frozenset({"confirmed"})
type Node = tuple[str, int | str]
type SkillGraph = nx.MultiDiGraph[Node]


@cache
def load_relations() -> tuple[tuple[str, str], ...]:
    """Return the curated related-skill pairs shipped with the package."""
    text = files("jobcopilot.graph").joinpath("skill_relations.json").read_text("utf-8")
    data = json.loads(text)
    return tuple((str(left), str(right)) for left, right in data["related"])


def build_graph(connection: sqlite3.Connection, jobs: Sequence[JobFacts] = ()) -> SkillGraph:
    """Read skills, evidence, employers and connections, plus the given jobs."""
    graph: SkillGraph = nx.MultiDiGraph()
    names: dict[str, int] = {}
    for skill_id, name, status in connection.execute(
        "SELECT id, canonical_name, review_status FROM skills ORDER BY id"
    ):
        graph.add_node(("skill", int(skill_id)), name=str(name), status=str(status))
        if status == "approved":
            names[str(name)] = int(skill_id)
    for evidence_id, source, status in connection.execute(
        "SELECT id, source, review_status FROM evidence ORDER BY id"
    ):
        graph.add_node(("evidence", str(evidence_id)), source=str(source), status=str(status))
    for evidence_id, skill_id in connection.execute(
        "SELECT evidence_id, skill_id FROM evidence_skills ORDER BY evidence_id, skill_id"
    ):
        if _approved_skill(graph, ("skill", int(skill_id))):
            graph.add_edge(
                ("evidence", str(evidence_id)), ("skill", int(skill_id)), key="DEMONSTRATES"
            )
    for left, right in load_relations():
        if left in names and right in names:
            graph.add_edge(("skill", names[left]), ("skill", names[right]), key="RELATED_TO")
            graph.add_edge(("skill", names[right]), ("skill", names[left]), key="RELATED_TO")
    for company_id, name in connection.execute("SELECT id, name FROM companies ORDER BY id"):
        graph.add_node(("company", int(company_id)), name=str(name))
    directory = load_directory(connection)
    for connection_id, name, company_raw, position in connection.execute(
        "SELECT id, name, company_raw, position FROM connections ORDER BY id"
    ):
        node = ("connection", int(connection_id))
        graph.add_node(node, name=str(name), position=position)
        found = directory.match(company_raw)
        if found.confidence in CONFIDENT and found.company_id is not None:
            graph.add_edge(node, ("company", found.company_id), key="WORKS_AT")
    for job in jobs:
        node = ("job", job.job_id)
        graph.add_node(node, title=job.title, requirement_source=job.requirement_source)
        graph.add_edge(node, ("company", job.company_id), key="POSTED_BY")
        for requirement in job.requirements:
            if not _approved_skill(graph, ("skill", requirement.skill_id)):
                continue
            graph.add_edge(
                node, ("skill", requirement.skill_id), key="REQUIRES", level=requirement.level
            )
    return graph


def _approved_skill(graph: SkillGraph, node: Node) -> bool:
    """Require an approved vocabulary entry before using any skill association."""
    return node in graph and graph.nodes[node].get("status") == "approved"


def skill_name(graph: SkillGraph, skill_id: int) -> str:
    return str(graph.nodes[("skill", skill_id)]["name"])


def evidence_for(
    graph: SkillGraph, skill_id: int, statuses: frozenset[str] = CONFIRMED
) -> list[str]:
    """List evidence IDs that demonstrate a skill, in ID order."""
    node = ("skill", skill_id)
    if not _approved_skill(graph, node):
        return []
    found = {
        str(source[1])
        for source, _, key in graph.in_edges(node, keys=True)
        if key == "DEMONSTRATES" and graph.nodes[source]["status"] in statuses
    }
    return sorted(found, key=lambda value: (len(value), value))


def related_skills(graph: SkillGraph, skill_id: int) -> list[int]:
    """List curated neighbours of a skill, ordered by name."""
    node = ("skill", skill_id)
    if not _approved_skill(graph, node):
        return []
    neighbours = {
        int(target[1])
        for _, target, key in graph.out_edges(node, keys=True)
        if key == "RELATED_TO" and _approved_skill(graph, target)
    }
    return sorted(neighbours, key=lambda other: skill_name(graph, other))


def demonstrated_skills(
    graph: SkillGraph, statuses: frozenset[str] = CONFIRMED
) -> dict[int, list[str]]:
    """Map each skill with qualifying evidence to its evidence IDs."""
    found: dict[int, set[str]] = {}
    for source, target, key in graph.edges(keys=True):
        if (
            key == "DEMONSTRATES"
            and _approved_skill(graph, target)
            and graph.nodes[source]["status"] in statuses
        ):
            found.setdefault(int(target[1]), set()).add(str(source[1]))
    return {
        skill_id: sorted(ids, key=lambda value: (len(value), value))
        for skill_id, ids in found.items()
    }


def connections_at(graph: SkillGraph, company_id: int) -> list[int]:
    """List connections whose employer confidently matches a company."""
    node = ("company", company_id)
    if node not in graph:
        return []
    return sorted(
        int(source[1]) for source, _, key in graph.in_edges(node, keys=True) if key == "WORKS_AT"
    )
