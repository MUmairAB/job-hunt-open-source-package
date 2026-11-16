"""Evaluate job ranking against explicitly attributed fictional-persona labels.

The protocol in eval/ranking.md was fixed before any label was read:

- the split groups postings by employer and was generated without labels;
- development selects the embedding model and the component weights from a
  fixed grid by NDCG@10;
- the test split is scored once with the method frozen in
  eval/ranking-method.json, next to the keyword-only and embedding-only
  baselines on the same postings.
"""

import argparse
import hashlib
import json
import random
import sqlite3
import tempfile
import tomllib
from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from contextlib import closing, contextmanager
from dataclasses import dataclass
from math import log2
from pathlib import Path
from typing import Any

from jobcopilot.config import MatchSettings, ModelSettings, TargetSettings
from jobcopilot.db import connect_database
from jobcopilot.evaluation.persona_evidence import PERSONA_ROOT, compare_with_reference
from jobcopilot.graph.skills import SkillGraph, build_graph
from jobcopilot.llm.embeddings import OllamaEmbedder
from jobcopilot.match.baselines import tfidf_scores
from jobcopilot.match.facts import JobFacts, load_job_facts
from jobcopilot.match.filters import apply_filters
from jobcopilot.match.scorer import rank_jobs
from jobcopilot.match.similarity import (
    EmbeddingCache,
    Similarities,
    compute_similarities,
    profile_text,
)

SPLIT_SEED = "persona-ranking-split-v1"
MIN_INTERESTED_PER_SPLIT = 5
K = 10
WEIGHT_LEVELS = (1.0, 0.5, 0.0)
BOOTSTRAP_SAMPLES = 2000
BOOTSTRAP_SEED = "persona-ranking-bootstrap-v1"
REPORT_VERSION = "1.0"
SOURCE_ROOT = Path(__file__).resolve().parents[1]
NICE_TO_HAVE_WEIGHT = 0.5
RELATED_SKILL_CREDIT = 0.5
IMPLEMENTATION_FILES = (
    "config.py",
    "evaluation/ranking.py",
    "extract/normalization.py",
    "extract/skill_seeds.json",
    "graph/skills.py",
    "graph/skill_relations.json",
    "ingest/normalize.py",
    "llm/embeddings.py",
    "match/baselines.py",
    "match/facts.py",
    "match/filters.py",
    "match/locations.py",
    "match/scorer.py",
    "match/similarity.py",
    "profile/skill_scan.py",
)
LIMITATIONS = [
    "One owner labelled postings for a fictional persona from a one-page brief; the labels "
    "are judgments about that brief, not anyone's real preferences.",
    "The persona's target settings were written from the same brief, so the hard filters "
    "apply the preferences the labeller applied; the evaluation measures how well the "
    "pipeline reads them from real postings.",
    "About 75 postings per split from 51 employers; one query (the persona) per split.",
    "Requirements come from the frozen Qwen2.5 14B extraction, whose skill F1 against owner "
    "labels was 0.38 on held-out postings.",
]


class RankingEvaluationError(ValueError):
    """Reject inconsistent packets, labels, splits or frozen settings."""


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def propose_split(packet: Mapping[str, Any], seed: str = SPLIT_SEED) -> dict[str, Any]:
    """Assign whole employers to development until it holds half the items.

    Employers are taken in sha256 order of the seed and their group ID, so the
    split depends on neither labels nor posting content.
    """
    items = packet["items"]
    sizes = Counter(str(item["company_group_id"]) for item in items)
    order = sorted(sizes, key=lambda group: _sha(f"{seed}:{group}"))
    development: set[str] = set()
    count = 0
    for group in order:
        if count * 2 >= len(items):
            break
        development.add(group)
        count += sizes[group]
    names = {
        str(item["item_id"]): "development" if item["company_group_id"] in development else "test"
        for item in items
    }
    split = {
        "version": 1,
        "packet_id": packet["packet_id"],
        "seed": seed,
        "rule": "Employers in sha256 order of seed and company group ID go to development "
        "until it holds at least half the items; the remaining employers form the test split.",
        "rebalance_rule": f"If either split has fewer than {MIN_INTERESTED_PER_SPLIT} "
        "interested items once labels are imported, regenerate with the seed suffixed -2, -3 "
        "and so on before running any method.",
        "development": sorted(key for key, name in names.items() if name == "development"),
        "test": sorted(key for key, name in names.items() if name == "test"),
    }
    groups = {str(item["item_id"]): str(item["company_group_id"]) for item in items}
    split["counts"] = {
        name: {
            "items": len(split[name]),
            "companies": len({groups[key] for key in split[name]}),
        }
        for name in ("development", "test")
    }
    return split


def validate_split(packet: Mapping[str, Any], split: Mapping[str, Any]) -> None:
    """Check that a split covers the packet exactly once and keeps employers together."""
    if split.get("packet_id") != packet.get("packet_id"):
        raise RankingEvaluationError("The split belongs to a different packet")
    development, test = set(split["development"]), set(split["test"])
    items = {str(item["item_id"]): str(item["company_group_id"]) for item in packet["items"]}
    if development & test or development | test != set(items):
        raise RankingEvaluationError("The split must cover every packet item exactly once")
    if {items[key] for key in development} & {items[key] for key in test}:
        raise RankingEvaluationError("An employer appears in both splits")


def split_labels(
    labelled: Mapping[str, Any], split: Mapping[str, Any], name: str
) -> dict[int, bool]:
    """Return one split's labels without treating machine proposals as human review."""
    machine = (
        labelled.get("review_status") == "NOT_REVIEWED"
        and labelled.get("status") == "LABELLED_MACHINE_PROPOSED"
        and labelled.get("annotation_provenance") == "machine_proposed_for_fictional_persona"
    )
    if labelled.get("review_status") != "HUMAN_REVIEWED" and not machine:
        raise RankingEvaluationError(
            "Labels must be imported owner labels or explicit machine proposals"
        )
    validate_split(labelled, split)
    if name not in {"development", "test"}:
        raise RankingEvaluationError("Choose the development or test split")
    wanted = set(split[name])
    labels = {}
    for item in labelled["items"]:
        if item["item_id"] in wanted:
            if item.get("label") not in {"interested", "not"}:
                raise RankingEvaluationError(f"Item has no label: {item['item_id']}")
            labels[int(item["job_id"])] = item["label"] == "interested"
    return labels


def check_balance(labelled: Mapping[str, Any], split: Mapping[str, Any]) -> dict[str, int]:
    """Check the declared human-reference or sparse machine-reference minimum."""
    counts = {
        name: sum(split_labels(labelled, split, name).values()) for name in ("development", "test")
    }
    machine = labelled.get("annotation_provenance") == "machine_proposed_for_fictional_persona"
    minimum = 1 if machine else MIN_INTERESTED_PER_SPLIT
    if min(counts.values()) < minimum:
        raise RankingEvaluationError(
            "A split has too few interested items; regenerate with the next seed suffix"
        )
    return counts


def dcg(gains: Sequence[float]) -> float:
    return sum(gain / log2(position + 2) for position, gain in enumerate(gains))


def ndcg_at_k(ranking: Sequence[int], relevant: Mapping[int, int], k: int = K) -> float:
    """NDCG@k with binary gains; `relevant` maps a job to its number of relevant copies."""
    gains = [1.0 if relevant.get(job, 0) else 0.0 for job in ranking[:k]]
    ideal = [1.0] * min(sum(relevant.values()), k)
    return dcg(gains) / dcg(ideal) if ideal else 0.0


def average_precision(ranking: Sequence[int], relevant: set[int]) -> float:
    hits = 0
    total = 0.0
    for position, job in enumerate(ranking, 1):
        if job in relevant:
            hits += 1
            total += hits / position
    return total / len(relevant) if relevant else 0.0


def metrics(ranking: Sequence[int], labels: Mapping[int, bool]) -> dict[str, float | int]:
    relevant = {job for job, interested in labels.items() if interested}
    top = ranking[:K]
    return {
        "ndcg@10": round(ndcg_at_k(ranking, {job: 1 for job in relevant}), 4),
        "average_precision": round(average_precision(ranking, relevant), 4),
        "precision@10": round(sum(job in relevant for job in top) / K, 4),
        "interested_in_top_10": sum(job in relevant for job in top),
    }


def bootstrap(
    rankings: Mapping[str, Sequence[int]],
    labels: Mapping[int, bool],
    groups: Mapping[int, str],
    comparisons: Sequence[tuple[str, str]],
) -> dict[str, Any]:
    """Resample employers with replacement and report NDCG@10 intervals and paired differences.

    A drawn employer contributes copies of its postings, kept next to each
    other in every ranking. Resamples without an interested posting are skipped
    and counted.
    """
    generator = random.Random(int(_sha(BOOTSTRAP_SEED), 16))
    members: dict[str, list[int]] = {}
    for job, group in sorted(groups.items()):
        members.setdefault(group, []).append(job)
    names = sorted(members)
    samples: dict[str, list[float]] = {name: [] for name in rankings}
    skipped = 0
    for _ in range(BOOTSTRAP_SAMPLES):
        drawn = Counter(generator.choice(names) for _ in names)
        copies = Counter({job: drawn[group] for group in drawn for job in members[group]})
        relevant = {job: count for job, count in copies.items() if labels[job]}
        if not relevant:
            skipped += 1
            continue
        for name, ranking in rankings.items():
            expanded = [job for job in ranking for _ in range(copies.get(job, 0))]
            samples[name].append(ndcg_at_k(expanded, relevant))

    def interval(values: Sequence[float]) -> list[float]:
        ordered = sorted(values)
        low = ordered[int(0.025 * (len(ordered) - 1))]
        high = ordered[int(0.975 * (len(ordered) - 1))]
        return [round(low, 4), round(high, 4)]

    return {
        "samples": BOOTSTRAP_SAMPLES,
        "skipped_without_interested": skipped,
        "unit": "employer",
        "ndcg@10_95_percent_interval": {name: interval(values) for name, values in samples.items()},
        "paired_differences": [
            {
                "method": left,
                "baseline": right,
                "difference_95_percent_interval": interval(
                    [a - b for a, b in zip(samples[left], samples[right], strict=True)]
                ),
                "share_method_better": round(
                    sum(a > b for a, b in zip(samples[left], samples[right], strict=True))
                    / len(samples[left]),
                    4,
                ),
            }
            for left, right in comparisons
        ],
    }


@contextmanager
def evaluation_database(database: Path) -> Iterator[sqlite3.Connection]:
    """Copy storage, check the persona evidence against its reference, then confirm it.

    The original database is opened read-only and never modified.
    """
    with tempfile.TemporaryDirectory(prefix="jhc-ranking-") as directory:
        copy = Path(directory) / "evaluation.sqlite3"
        with (
            closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)) as source,
            closing(sqlite3.connect(copy)) as target,
        ):
            source.backup(target)
        with closing(connect_database(copy)) as connection:
            reference = json.loads(
                (PERSONA_ROOT / "evidence-reference.json").read_text(encoding="utf-8")
            )
            if compare_with_reference(connection, reference)["status"] != "PASS":
                raise RankingEvaluationError("Stored persona evidence does not match its reference")
            excluded = connection.execute(
                "SELECT COUNT(*) FROM evidence WHERE review_status IN ('rejected', 'withdrawn')"
            ).fetchone()[0]
            if excluded:
                raise RankingEvaluationError("Persona evidence must be pending or confirmed")
            connection.execute(
                "UPDATE evidence SET review_status = 'confirmed' WHERE review_status = 'pending'"
            )
            connection.commit()
            yield connection


@dataclass(frozen=True)
class Prepared:
    facts: list[JobFacts]
    graph: SkillGraph
    target: TargetSettings
    profile: str
    keyword: dict[int, float]
    passed: dict[int, bool]
    groups: dict[int, str]
    input_sha256: str


def input_fingerprint(
    connection: sqlite3.Connection, labelled: Mapping[str, Any], extractor_version: str
) -> str:
    """Hash label-blind packet contents and every runtime input for all packet jobs."""
    items = sorted(
        (
            {key: value for key, value in item.items() if key not in {"label", "reason"}}
            for item in labelled["items"]
        ),
        key=lambda item: str(item["item_id"]),
    )
    ignored = {
        "items",
        "status",
        "review_status",
        "split_review_status",
        "reviewer_id",
        "reviewed_at",
        "annotation_provenance",
    }
    packet = {key: value for key, value in labelled.items() if key not in ignored}
    packet["items"] = items
    jobs = sorted({int(item["job_id"]) for item in items})
    projections: dict[str, list[list[Any]]] = {}
    queries = {
        "jobs": "SELECT id, company_id, title, location, description_text FROM jobs ORDER BY id",
        "job_fields": "SELECT job_id, field, value, span_start, span_end, extractor_version "
        "FROM job_fields ORDER BY id",
        "job_skills": "SELECT job_id, skill_id, level, span_start, span_end, extractor_version "
        "FROM job_skills ORDER BY job_id, skill_id, level, span_start, span_end, extractor_version",
        "skills": "SELECT id, canonical_name, review_status FROM skills ORDER BY id",
        "evidence": "SELECT id, source, source_ref, text, review_status FROM evidence ORDER BY id",
        "evidence_skills": "SELECT evidence_id, skill_id FROM evidence_skills "
        "ORDER BY evidence_id, skill_id",
    }
    for name, query in queries.items():
        rows = [list(row) for row in connection.execute(query)]
        if name in {"jobs", "job_fields", "job_skills"}:
            rows = [row for row in rows if row[0] in jobs]
        if name in {"job_fields", "job_skills"}:
            rows = [row for row in rows if row[-1] == extractor_version]
        projections[name] = rows
    return _sha(json.dumps({"packet": packet, "storage": projections}, sort_keys=True))


def prepare(
    connection: sqlite3.Connection,
    labelled: Mapping[str, Any],
    labels: Mapping[int, bool],
    target: TargetSettings,
    extractor_version: str,
) -> Prepared:
    """Load the labelled jobs, check their text against the packet, and compute baselines."""
    items = {int(item["job_id"]): item for item in labelled["items"]}
    all_facts = load_job_facts(connection, sorted(items), extractor_version)
    for job in all_facts:
        item = items[job.job_id]
        if (
            _sha(job.description) != item["description_sha256"]
            or job.description != item["description_text"]
            or job.title != item["title"]
            or job.location != item["location"]
            or job.company != item["company"]
        ):
            raise RankingEvaluationError(f"Stored text differs from the packet: job {job.job_id}")
    facts = [job for job in all_facts if job.job_id in labels]
    profile = profile_text(connection, target.roles)
    corpus = {
        int(item["job_id"]): f"{item['title']}\n\n{item['description_text']}"
        for item in labelled["items"]
    }
    keyword_all = tfidf_scores(profile, corpus)
    return Prepared(
        facts=facts,
        graph=build_graph(connection, facts),
        target=target,
        profile=profile,
        keyword={job.job_id: keyword_all[job.job_id] for job in facts},
        passed={job.job_id: apply_filters(job, target).passed for job in facts},
        groups={job.job_id: str(items[job.job_id]["company_group_id"]) for job in facts},
        input_sha256=input_fingerprint(connection, labelled, extractor_version),
    )


def _order(
    jobs: Sequence[int], key: Mapping[int, float], passed: Mapping[int, bool] | None
) -> list[int]:
    return sorted(jobs, key=lambda job: (passed is not None and not passed[job], -key[job], job))


def weight_grid() -> list[tuple[float, float, float]]:
    """List (coverage, profile, role) weights in the declared tie-break order."""
    return [
        (coverage, profile, role)
        for coverage in WEIGHT_LEVELS
        for profile in WEIGHT_LEVELS
        for role in WEIGHT_LEVELS
        if coverage or profile or role
    ]


def method_ranking(
    prepared: Prepared, similarities: Similarities, weights: tuple[float, float, float]
) -> list[int]:
    """Rank with the given component weights and the protocol's fixed settings."""
    settings = MatchSettings(
        coverage_weight=weights[0],
        profile_weight=weights[1],
        role_weight=weights[2],
        nice_to_have_weight=NICE_TO_HAVE_WEIGHT,
        related_skill_credit=RELATED_SKILL_CREDIT,
    )
    results = rank_jobs(
        prepared.facts,
        prepared.graph,
        prepared.target,
        settings,
        similarities.profile,
        similarities.role,
    )
    return [result.job_id for result in results]


def baseline_rankings(prepared: Prepared, similarities: Similarities) -> dict[str, list[int]]:
    jobs = [job.job_id for job in prepared.facts]
    zero = dict.fromkeys(jobs, 0.0)
    return {
        "keyword_only": _order(jobs, prepared.keyword, None),
        "embedding_only": _order(jobs, similarities.profile, None),
        "filters_only": _order(jobs, zero, prepared.passed),
        "keyword_with_filters": _order(jobs, prepared.keyword, prepared.passed),
        "embedding_with_filters": _order(jobs, similarities.profile, prepared.passed),
    }


def _implementation() -> dict[str, str]:
    return {
        f"src/jobcopilot/{relative}": hashlib.sha256(
            (SOURCE_ROOT / relative).read_bytes()
        ).hexdigest()
        for relative in IMPLEMENTATION_FILES
    }


def _summary(
    labelled: Mapping[str, Any],
    split: Mapping[str, Any],
    name: str,
    labels: Mapping[int, bool],
    prepared: Prepared,
    target_text: str,
    extractor_version: str,
) -> dict[str, Any]:
    interested = {job for job, value in labels.items() if value}
    return {
        "report_version": REPORT_VERSION,
        "evaluation": "persona job ranking",
        "split": name,
        "packet_id": labelled["packet_id"],
        "split_sha256": _sha(json.dumps(split, sort_keys=True)),
        "labels": {
            "items": len(labels),
            "interested": len(interested),
            "companies": len(set(prepared.groups.values())),
            "provenance": labelled.get("annotation_provenance"),
            "review_status": labelled.get("review_status"),
            "reviewer_id": labelled.get("reviewer_id"),
            "reviewed_at": labelled.get("reviewed_at"),
            "minimum_interested_per_split": (
                1
                if labelled.get("annotation_provenance") == "machine_proposed_for_fictional_persona"
                else MIN_INTERESTED_PER_SPLIT
            ),
        },
        "inputs": {
            "extracted_jobs": sum(job.extracted for job in prepared.facts),
            "requirements_from_scan": sum(
                job.requirement_source == "scan" for job in prepared.facts
            ),
            "extractor_version": extractor_version,
            "input_sha256": prepared.input_sha256,
            "target_settings_sha256": _sha(target_text),
            "persona_evidence": "every stored persona item matched the reference, none was "
            "rejected or withdrawn, and pending items were confirmed in a temporary copy",
        },
        "metric": "NDCG@10 with binary gains (interested = 1) and log2 discount; ties keep job "
        "ID order. Average precision and precision@10 are secondary.",
        "filters": {
            "passing": sum(prepared.passed.values()),
            "interested_failing": sum(not prepared.passed[job] for job in interested),
            "not_interested_passing": sum(
                prepared.passed[job] for job in labels if job not in interested
            ),
        },
        "limitations": (
            [
                "Machine-proposed labels for a fictional persona have not been human reviewed; "
                "these scores measure agreement with the proposing model, not human preferences.",
                "The machine-reference protocol permits sparse positives (at least one per "
                "split). NDCG@10 and model/weight selection can depend on a few judgments; "
                "inspect the positive counts and bootstrap resamples without positives.",
            ]
            + LIMITATIONS[1:]
            if labelled.get("annotation_provenance") == "machine_proposed_for_fictional_persona"
            else LIMITATIONS
        ),
        "implementation_sha256": _implementation(),
    }


def _model_record(similarities: Similarities) -> dict[str, Any]:
    model = similarities.model
    return {
        "name": model.name,
        "digest": model.digest,
        "family": model.family,
        "context": similarities.context,
        "truncated_jobs": similarities.truncated_jobs,
        "profile_truncated": similarities.profile_truncated,
    }


def run_development(
    labelled: Mapping[str, Any],
    split: Mapping[str, Any],
    database: Path,
    target_path: Path,
    models: ModelSettings,
    embedding_models: Sequence[str],
    extractor_version: str,
    cache: EmbeddingCache,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Select the embedding model and weights on development data; return report and items."""
    check_balance(labelled, split)
    labels = split_labels(labelled, split, "development")
    target_text = target_path.read_text(encoding="utf-8")
    target = TargetSettings.model_validate(tomllib.loads(target_text)["target"])
    with evaluation_database(database) as connection:
        prepared = prepare(connection, labelled, labels, target, extractor_version)
    similarities = {
        name: compute_similarities(
            OllamaEmbedder(models, name), cache, prepared.profile, target.roles, prepared.facts
        )
        for name in embedding_models
    }
    grid: list[tuple[str, tuple[float, float, float], dict[str, float | int]]] = []
    for name in embedding_models:
        for candidate in weight_grid():
            ranking = method_ranking(prepared, similarities[name], candidate)
            grid.append((name, candidate, metrics(ranking, labels)))
    best = min(
        range(len(grid)),
        key=lambda index: (
            -grid[index][2]["ndcg@10"],
            -grid[index][2]["average_precision"],
            index,
        ),
    )
    model_name, weights, _ = grid[best]
    chosen = similarities[model_name]
    rankings = {"method": method_ranking(prepared, chosen, weights)}
    rankings |= baseline_rankings(prepared, chosen)
    report = _summary(
        labelled, split, "development", labels, prepared, target_text, extractor_version
    )
    report |= {
        "embedding_models": [_model_record(similarities[name]) for name in embedding_models],
        "selected": {
            "embedding_model": model_name,
            "embedding_digest": chosen.model.digest,
            "weights": {"coverage": weights[0], "profile": weights[1], "role": weights[2]},
            "nice_to_have_weight": NICE_TO_HAVE_WEIGHT,
            "related_skill_credit": RELATED_SKILL_CREDIT,
            "selection": "highest development NDCG@10, then average precision, then grid order",
        },
        "methods": {name: metrics(ranking, labels) for name, ranking in rankings.items()},
        "grid": [
            {"embedding_model": name, "weights": list(candidate), **scores}
            for name, candidate, scores in grid
        ],
        "bootstrap": bootstrap(
            rankings,
            labels,
            prepared.groups,
            [("method", "keyword_only"), ("method", "embedding_only")],
        ),
    }
    positions = {
        name: {job: index for index, job in enumerate(ranking, 1)}
        for name, ranking in rankings.items()
    }
    items = {int(item["job_id"]): item for item in labelled["items"]}
    details = []
    for job in prepared.facts:
        report_filters = apply_filters(job, target)
        details.append(
            {
                "job_id": job.job_id,
                "company": job.company,
                "title": job.title,
                "location": job.location,
                "label": items[job.job_id]["label"],
                "reason": items[job.job_id].get("reason"),
                "ranks": {name: positions[name][job.job_id] for name in rankings},
                "filters": [
                    {"name": result.name, "outcome": result.outcome, "detail": result.detail}
                    for result in report_filters.results
                ],
                "requirement_source": job.requirement_source,
            }
        )
    return report, details


def freeze(development: Mapping[str, Any]) -> dict[str, Any]:
    """Record the selected method and everything a test run must reproduce."""
    selected = development["selected"]
    return {
        "frozen_from": "development report",
        "embedding_model": selected["embedding_model"],
        "embedding_digest": selected["embedding_digest"],
        "weights": selected["weights"],
        "nice_to_have_weight": selected["nice_to_have_weight"],
        "related_skill_credit": selected["related_skill_credit"],
        "extractor_version": development["inputs"]["extractor_version"],
        "input_sha256": development["inputs"]["input_sha256"],
        "annotation_provenance": development["labels"]["provenance"],
        "target_settings_sha256": development["inputs"]["target_settings_sha256"],
        "split_sha256": development["split_sha256"],
        "packet_id": development["packet_id"],
        "implementation_sha256": development["implementation_sha256"],
    }


def check_frozen(frozen: Mapping[str, Any]) -> None:
    """Refuse a test run whose fixed settings or code differ from the frozen method."""
    if (frozen["nice_to_have_weight"], frozen["related_skill_credit"]) != (
        NICE_TO_HAVE_WEIGHT,
        RELATED_SKILL_CREDIT,
    ):
        raise RankingEvaluationError("Fixed ranking settings changed since the method was frozen")
    if frozen["implementation_sha256"] != _implementation():
        raise RankingEvaluationError("Ranking code changed since the method was frozen")


def claim_test_run(marker: Path) -> None:
    """Create the one-time marker; a second test run on the same split is refused."""
    try:
        with marker.open("x", encoding="utf-8") as stream:
            stream.write("The persona ranking test split has been scored.\n")
    except FileExistsError:
        raise RankingEvaluationError("The test split was already scored") from None


def run_test(
    labelled: Mapping[str, Any],
    split: Mapping[str, Any],
    database: Path,
    target_path: Path,
    models: ModelSettings,
    frozen: Mapping[str, Any],
    cache: EmbeddingCache,
    *,
    marker: Path,
) -> dict[str, Any]:
    """Score the frozen method and the baselines on the test split."""
    check_frozen(frozen)
    check_balance(labelled, split)
    labels = split_labels(labelled, split, "test")
    target_text = target_path.read_text(encoding="utf-8")
    if _sha(target_text) != frozen["target_settings_sha256"]:
        raise RankingEvaluationError("Target settings changed since the method was frozen")
    if _sha(json.dumps(split, sort_keys=True)) != frozen["split_sha256"]:
        raise RankingEvaluationError("The split changed since the method was frozen")
    target = TargetSettings.model_validate(tomllib.loads(target_text)["target"])
    extractor_version = str(frozen["extractor_version"])
    with evaluation_database(database) as connection:
        prepared = prepare(connection, labelled, labels, target, extractor_version)
    if prepared.input_sha256 != frozen["input_sha256"]:
        raise RankingEvaluationError("Ranking inputs changed since the method was frozen")
    if labelled.get("annotation_provenance") != frozen["annotation_provenance"]:
        raise RankingEvaluationError("Annotation provenance changed since the method was frozen")
    embedder = OllamaEmbedder(models, str(frozen["embedding_model"]))
    if embedder.describe().digest != frozen["embedding_digest"]:
        raise RankingEvaluationError("The installed embedding model differs from the frozen one")
    similarities = compute_similarities(
        embedder,
        cache,
        prepared.profile,
        target.roles,
        prepared.facts,
        expected_digest=str(frozen["embedding_digest"]),
    )
    weights = frozen["weights"]
    method = method_ranking(
        prepared, similarities, (weights["coverage"], weights["profile"], weights["role"])
    )
    rankings = {"method": method} | baseline_rankings(prepared, similarities)
    # No label-dependent scores are computed before this durable one-time claim.
    claim_test_run(marker)
    report = _summary(labelled, split, "test", labels, prepared, target_text, extractor_version)
    report |= {
        "embedding_models": [_model_record(similarities)],
        "frozen": dict(frozen),
        "methods": {name: metrics(ranking, labels) for name, ranking in rankings.items()},
        "bootstrap": bootstrap(
            rankings,
            labels,
            prepared.groups,
            [("method", "keyword_only"), ("method", "embedding_only")],
        ),
    }
    return report


def _write_new(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8") as stream:
        stream.write(text)


def main(arguments: Sequence[str] | None = None) -> None:
    """Propose the split, run development selection, or score the test split once."""
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    split_command = commands.add_parser("split")
    split_command.add_argument("--packet", type=Path, required=True)
    split_command.add_argument("--out", type=Path, required=True)
    split_command.add_argument("--seed", default=SPLIT_SEED)
    freeze_command = commands.add_parser("freeze")
    freeze_command.add_argument("--development", type=Path, required=True)
    freeze_command.add_argument("--out", type=Path, required=True)
    for name in ("develop", "test"):
        command = commands.add_parser(name)
        command.add_argument("--labels", type=Path, required=True)
        command.add_argument("--split", type=Path, required=True)
        command.add_argument("--database", type=Path, required=True)
        command.add_argument("--target", type=Path, default=PERSONA_ROOT / "target.toml")
        command.add_argument("--endpoint", default="http://127.0.0.1:11435")
        command.add_argument("--cache", type=Path, required=True)
        command.add_argument("--out", type=Path, required=True)
        if name == "develop":
            command.add_argument("--embedding-model", action="append", required=True)
            command.add_argument("--extractor-version", required=True)
            command.add_argument("--items-out", type=Path, required=True)
        else:
            command.add_argument("--frozen", type=Path, required=True)
    options = parser.parse_args(arguments)
    if options.command == "split":
        packet = json.loads(options.packet.read_text(encoding="utf-8"))
        split = propose_split(packet, options.seed)
        validate_split(packet, split)
        _write_new(options.out, json.dumps(split, indent=2) + "\n")
        print(json.dumps(split["counts"]))
        return
    if options.command == "freeze":
        development = json.loads(options.development.read_text(encoding="utf-8"))
        _write_new(options.out, json.dumps(freeze(development), indent=2, sort_keys=True) + "\n")
        return
    labelled = json.loads(options.labels.read_text(encoding="utf-8"))
    split = json.loads(options.split.read_text(encoding="utf-8"))
    models = ModelSettings(backend="ollama", endpoint=options.endpoint, allow_cpu_fallback=True)
    cache = EmbeddingCache(options.cache)
    if options.command == "develop":
        report, details = run_development(
            labelled,
            split,
            options.database,
            options.target,
            models,
            options.embedding_model,
            options.extractor_version,
            cache,
        )
        _write_new(options.items_out, json.dumps(details, ensure_ascii=False, indent=2) + "\n")
    else:
        frozen = json.loads(options.frozen.read_text(encoding="utf-8"))
        check_frozen(frozen)
        marker = options.split.with_name(options.split.name + ".test-scored")
        if marker.exists():
            raise RankingEvaluationError("The test split was already scored")
        if options.out.exists():
            raise RankingEvaluationError("The output report already exists")
        options.out.parent.mkdir(parents=True, exist_ok=True)
        report = run_test(
            labelled,
            split,
            options.database,
            options.target,
            models,
            frozen,
            cache,
            marker=marker,
        )
    _write_new(options.out, json.dumps(report, indent=2, sort_keys=True) + "\n")
    print(json.dumps(report["methods"], indent=2))


if __name__ == "__main__":
    main()
