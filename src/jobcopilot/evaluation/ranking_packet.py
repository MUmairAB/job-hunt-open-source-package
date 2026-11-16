"""Prepare blind persona ranking packets and import labels with explicit provenance."""

import argparse
import csv
import hashlib
import json
import re
import sqlite3
from collections import defaultdict, deque
from collections.abc import Sequence
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime
from importlib import resources
from pathlib import Path
from typing import Any

from jobcopilot.db import connect_database

AI_TITLE_PATTERN = re.compile(
    r"\b(machine learning|ML|AI|applied scientist|research scientist|data scientist|"
    r"deep learning|computer vision|research engineer)\b",
    re.IGNORECASE,
)
AI_SHARE = 0.6
LABELS = ("interested", "not")
SELECTION = (
    "60% of items from titles matching AI_TITLE_PATTERN and 40% from other titles; "
    "within each group, employers take turns in sha256 order and each employer's jobs "
    "follow sha256 order of the packet seed and job ID"
)


class RankingPacketError(ValueError):
    """Reject invalid packet requests and malformed label files."""


@dataclass(frozen=True)
class _Job:
    job_id: int
    company: str
    company_key: str
    title: str
    location: str | None
    url: str
    description: str


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _round_robin(jobs: Sequence[_Job], count: int, seed: str) -> list[_Job]:
    """Let employers take turns so no single board dominates the packet."""
    by_company: dict[str, deque[_Job]] = defaultdict(deque)
    for job in sorted(jobs, key=lambda item: _digest(f"{seed}:{item.job_id}")):
        by_company[job.company_key].append(job)
    order = sorted(by_company, key=lambda key: _digest(f"{seed}:{key}"))
    chosen: list[_Job] = []
    while len(chosen) < count and any(by_company[key] for key in order):
        for key in order:
            if by_company[key] and len(chosen) < count:
                chosen.append(by_company[key].popleft())
    return chosen


def select_ranking_jobs(
    connection: sqlite3.Connection, count: int = 150, seed: str = "persona-ranking-v1"
) -> list[_Job]:
    """Choose open jobs deterministically from AI/ML-titled and other postings."""
    if type(count) is not int or not 10 <= count <= 1000:
        raise RankingPacketError("Packet size must be an integer between 10 and 1000")
    rows = connection.execute(
        "SELECT jobs.id, companies.name, companies.normalized_name, jobs.title, "
        "jobs.location, jobs.url_canonical, jobs.description_text FROM jobs "
        "JOIN companies ON companies.id = jobs.company_id WHERE jobs.status = 'open'"
    ).fetchall()
    jobs = [
        _Job(int(row[0]), str(row[1]), str(row[2]), str(row[3]), row[4], str(row[5]), str(row[6]))
        for row in rows
    ]
    ai = [job for job in jobs if AI_TITLE_PATTERN.search(job.title)]
    other = [job for job in jobs if not AI_TITLE_PATTERN.search(job.title)]
    ai_count = round(count * AI_SHARE)
    if len(ai) < ai_count or len(other) < count - ai_count:
        raise RankingPacketError("Too few stored jobs for the requested packet")
    return _round_robin(ai, ai_count, seed) + _round_robin(other, count - ai_count, seed)


def build_packet(
    jobs: Sequence[_Job], brief_path: Path, seed: str = "persona-ranking-v1"
) -> dict[str, Any]:
    """Describe blank items in a shuffled presentation order with source hashes."""
    brief = brief_path.read_text(encoding="utf-8")
    shuffled = sorted(jobs, key=lambda job: _digest(f"{seed}:order:{job.job_id}"))
    items = [
        {
            "item_id": f"ranking-job-{job.job_id}",
            "job_id": job.job_id,
            "company": job.company,
            "company_group_id": "company-sha256:" + _digest(job.company_key),
            "title": job.title,
            "location": job.location,
            "url": job.url,
            "description_text": job.description,
            "description_sha256": _digest(job.description),
            "stratum": "ai_title" if AI_TITLE_PATTERN.search(job.title) else "other_title",
            "label": None,
            "reason": None,
        }
        for job in shuffled
    ]
    identity = json.dumps(
        {"items": items, "brief_sha256": _digest(brief), "seed": seed},
        ensure_ascii=False,
        sort_keys=True,
    )
    return {
        "version": 1,
        "packet_id": "persona-ranking-sha256:" + _digest(identity),
        "status": "DRAFT_NOT_FOR_SCORING",
        "task": "Label each posting interested or not for the fictional persona in the brief.",
        "persona_brief": brief_path.name,
        "persona_brief_sha256": _digest(brief),
        "selection": SELECTION,
        "selection_seed": seed,
        "title_pattern": AI_TITLE_PATTERN.pattern,
        "count": len(items),
        "company_count": len({item["company_group_id"] for item in items}),
        "review_status": "NOT_REVIEWED",
        "split_review_status": "NOT_REVIEWED",
        "items": items,
    }


def render_labelling_page(packet: dict[str, Any]) -> str:
    """Embed the packet as inert JSON; the page renders all posting text as text."""
    public = {
        "packet_id": packet["packet_id"],
        "items": [
            {
                key: item[key]
                for key in (
                    "item_id",
                    "job_id",
                    "company",
                    "title",
                    "location",
                    "url",
                    "description_text",
                )
            }
            for item in packet["items"]
        ],
    }
    embedded = json.dumps(public, ensure_ascii=False)
    # Keep posting text from closing the script element or opening markup.
    embedded = embedded.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    page = (
        resources.files("jobcopilot.evaluation")
        .joinpath("ranking_page.html")
        .read_text(encoding="utf-8")
    )
    return page.replace("__PACKET__", embedded)


def import_labels(
    packet: dict[str, Any],
    rows: Sequence[dict[str, str]],
    reviewer_id: str,
    reviewed_at: str,
    annotation_provenance: str = "human_reviewed",
) -> dict[str, Any]:
    """Validate a complete label file against the packet and return a labelled copy."""
    if annotation_provenance not in {"human_reviewed", "machine_proposed"}:
        raise RankingPacketError("Choose human_reviewed or machine_proposed label provenance")
    if not reviewer_id.strip():
        raise RankingPacketError("Provide a pseudonymous reviewer ID")
    items = {item["item_id"]: item for item in packet["items"]}
    seen: dict[str, tuple[str, str]] = {}
    for row in rows:
        if row.get("packet_id") and row["packet_id"].strip() != packet["packet_id"]:
            raise RankingPacketError("Label file names a different packet")
        item_id = (row.get("item_id") or "").strip()
        label = (row.get("label") or "").strip()
        if item_id not in items:
            raise RankingPacketError(f"Unknown item in label file: {item_id or '(blank)'}")
        if item_id in seen:
            raise RankingPacketError(f"Item labelled twice: {item_id}")
        if str(items[item_id]["job_id"]) != (row.get("job_id") or "").strip():
            raise RankingPacketError(f"Job ID does not match the packet: {item_id}")
        if label not in LABELS:
            raise RankingPacketError(f"Label must be interested or not: {item_id}")
        seen[item_id] = (label, (row.get("reason") or "").strip()[:200])
    missing = sorted(set(items) - set(seen))
    if missing:
        raise RankingPacketError(f"{len(missing)} items have no label, starting with {missing[0]}")
    labelled: dict[str, Any] = json.loads(json.dumps(packet))
    for item in labelled["items"]:
        item["label"], reason = seen[item["item_id"]]
        item["reason"] = reason or None
    if annotation_provenance == "human_reviewed":
        labelled.update(
            status="OWNER_LABELLED_SPLIT_NOT_REVIEWED",
            review_status="HUMAN_REVIEWED",
            annotation_provenance="human_reviewed_for_fictional_persona",
            reviewer_id=reviewer_id.strip(),
            reviewed_at=reviewed_at,
        )
    else:
        labelled.update(
            status="LABELLED_MACHINE_PROPOSED",
            review_status="NOT_REVIEWED",
            annotation_provenance="machine_proposed_for_fictional_persona",
            annotator_id=reviewer_id.strip(),
            annotated_at=reviewed_at,
            reviewer_id=None,
            reviewed_at=None,
        )
    return labelled


def _write_new(path: Path, text: str) -> None:
    """Never overwrite an existing packet or owner label file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8") as stream:
        stream.write(text)


def main(arguments: Sequence[str] | None = None) -> None:
    """Export a blank packet and labelling page, or import a completed label file."""
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    export = commands.add_parser("export")
    export.add_argument("--database", type=Path, required=True)
    export.add_argument("--brief", type=Path, required=True)
    export.add_argument("--out-dir", type=Path, required=True)
    export.add_argument("--count", type=int, default=150)
    imported = commands.add_parser("import")
    imported.add_argument("--packet", type=Path, required=True)
    imported.add_argument("--labels", type=Path, required=True)
    imported.add_argument("--reviewer-id", required=True)
    imported.add_argument(
        "--annotation-provenance",
        choices=("human_reviewed", "machine_proposed"),
        default="human_reviewed",
    )
    imported.add_argument("--out", type=Path, required=True)
    options = parser.parse_args(arguments)
    if options.command == "export":
        with closing(connect_database(options.database, read_only=True)) as connection:
            packet = build_packet(select_ranking_jobs(connection, options.count), options.brief)
        _write_new(
            options.out_dir / "ranking-packet.json",
            json.dumps(packet, ensure_ascii=False, indent=2) + "\n",
        )
        _write_new(options.out_dir / "labelling-page.html", render_labelling_page(packet))
        print(json.dumps({key: packet[key] for key in ("packet_id", "count", "company_count")}))
        return
    packet = json.loads(options.packet.read_text(encoding="utf-8"))
    with options.labels.open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.DictReader(stream))
    labelled = import_labels(
        packet,
        rows,
        options.reviewer_id,
        datetime.now(UTC).date().isoformat(),
        options.annotation_provenance,
    )
    _write_new(options.out, json.dumps(labelled, ensure_ascii=False, indent=2) + "\n")
    counts = {label: sum(item["label"] == label for item in labelled["items"]) for label in LABELS}
    print(json.dumps({"packet_id": labelled["packet_id"], "labels": counts}))


if __name__ == "__main__":
    main()
