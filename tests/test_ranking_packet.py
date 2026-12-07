"""Check persona ranking packets, the labelling page and label import offline."""

import csv
import json
import re
import sqlite3
from collections import Counter
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from jobcopilot.db import connect_database, migrate_database
from jobcopilot.evaluation.ranking_packet import (
    RankingPacketError,
    build_packet,
    import_labels,
    main,
    render_labelling_page,
    select_ranking_jobs,
)

HOSTILE = "Python </script><script>alert(1)</script> & <b>bold</b>"


@pytest.fixture
def storage(tmp_path: Path) -> Iterator[tuple[Path, sqlite3.Connection]]:
    path = tmp_path / "jobs.sqlite3"
    with closing(connect_database(path)) as connection:
        migrate_database(connection)
        for company in range(6):
            connection.execute(
                "INSERT INTO companies (name, normalized_name) VALUES (?, ?)",
                (f"Company {company}", f"company {company}"),
            )
        job = 0
        for company in range(1, 7):
            for title in ("ML Engineer", "Applied Scientist", "Account Executive", "Designer"):
                for copy in range(3):
                    job += 1
                    connection.execute(
                        "INSERT INTO jobs (company_id, title, location, url_canonical, "
                        "description_text, first_seen, last_seen) VALUES (?, ?, ?, ?, ?, ?, ?)",
                        (
                            company,
                            title,
                            "Toronto",
                            f"https://jobs.example/{job}",
                            HOSTILE if job == 1 else f"Description {job} {copy}",
                            "2026-01-01",
                            "2026-01-01",
                        ),
                    )
        connection.commit()
        yield path, connection


def brief(tmp_path: Path) -> Path:
    path = tmp_path / "brief.md"
    path.write_text("# Fictional persona\n", encoding="utf-8", newline="\n")
    return path


def test_selection_is_deterministic_stratified_and_spread_across_employers(
    storage: tuple[Path, sqlite3.Connection],
) -> None:
    _, connection = storage
    jobs = select_ranking_jobs(connection, 20)
    assert jobs == select_ranking_jobs(connection, 20)
    strata = Counter(
        "ai" if job.title in {"ML Engineer", "Applied Scientist"} else "other" for job in jobs
    )
    assert strata == {"ai": 12, "other": 8}
    ai_companies = Counter(job.company_key for job in jobs[:12])
    assert max(ai_companies.values()) - min(ai_companies.values()) <= 1
    assert len({job.job_id for job in jobs}) == 20
    assert select_ranking_jobs(connection, 20, seed="other") != jobs


@pytest.mark.parametrize("count", [9, 1001, True])
def test_invalid_packet_sizes_are_refused(
    storage: tuple[Path, sqlite3.Connection], count: Any
) -> None:
    with pytest.raises(RankingPacketError):
        select_ranking_jobs(storage[1], count)


def test_too_small_a_pool_is_refused(storage: tuple[Path, sqlite3.Connection]) -> None:
    with pytest.raises(RankingPacketError, match="Too few"):
        select_ranking_jobs(storage[1], 70)


def test_packet_records_hashes_and_blank_labels_in_shuffled_order(
    storage: tuple[Path, sqlite3.Connection], tmp_path: Path
) -> None:
    jobs = select_ranking_jobs(storage[1], 20)
    packet = build_packet(jobs, brief(tmp_path))
    assert packet == build_packet(jobs, brief(tmp_path))
    assert packet["count"] == 20 and packet["status"] == "DRAFT_NOT_FOR_SCORING"
    assert len(packet["persona_brief_sha256"]) == 64
    assert all(item["label"] is None and item["reason"] is None for item in packet["items"])
    assert [item["job_id"] for item in packet["items"]] != [job.job_id for job in jobs]
    assert {item["stratum"] for item in packet["items"]} == {"ai_title", "other_title"}


def test_labelling_page_keeps_posting_text_inert(
    storage: tuple[Path, sqlite3.Connection], tmp_path: Path
) -> None:
    packet = build_packet(select_ranking_jobs(storage[1], 20), brief(tmp_path))
    packet["items"][0]["description_text"] = HOSTILE
    page = render_labelling_page(packet)
    assert page.count("</script>") == 2
    assert "<script>alert" not in page and "<b>bold" not in page
    embedded = re.search(r'id="packet">(.*?)</script>', page, re.S)
    assert embedded is not None
    data = json.loads(embedded.group(1))
    assert data["items"][0]["description_text"] == HOSTILE
    assert "label" not in data["items"][0] and "stratum" not in data["items"][0]
    assert "textContent" in page and "innerHTML" not in page


def labelled_rows(packet: dict[str, Any]) -> list[dict[str, str]]:
    return [
        {
            "item_id": item["item_id"],
            "job_id": str(item["job_id"]),
            "label": "interested" if position % 3 == 0 else "not",
            "reason": "too senior" if position % 3 else "",
        }
        for position, item in enumerate(packet["items"])
    ]


def test_complete_labels_import_with_reviewer_provenance(
    storage: tuple[Path, sqlite3.Connection], tmp_path: Path
) -> None:
    packet = build_packet(select_ranking_jobs(storage[1], 20), brief(tmp_path))
    labelled = import_labels(packet, labelled_rows(packet), "owner", "2026-11-15")
    assert labelled["review_status"] == "HUMAN_REVIEWED"
    assert labelled["annotation_provenance"] == "human_reviewed_for_fictional_persona"
    assert labelled["packet_id"] == packet["packet_id"]
    assert Counter(item["label"] for item in labelled["items"]) == {"interested": 7, "not": 13}
    assert packet["items"][0]["label"] is None


def test_machine_labels_keep_human_review_absent(
    storage: tuple[Path, sqlite3.Connection], tmp_path: Path
) -> None:
    packet = build_packet(select_ranking_jobs(storage[1], 20), brief(tmp_path))
    rows = labelled_rows(packet)
    for row in rows:
        row["packet_id"] = packet["packet_id"]
    labelled = import_labels(
        packet, rows, "local-reference-model", "2026-11-15", "machine_proposed"
    )
    assert labelled["status"] == "LABELLED_MACHINE_PROPOSED"
    assert labelled["review_status"] == "NOT_REVIEWED"
    assert labelled["annotation_provenance"] == "machine_proposed_for_fictional_persona"
    assert labelled["reviewer_id"] is None and labelled["reviewed_at"] is None
    assert labelled["annotator_id"] == "local-reference-model"
    assert labelled["annotated_at"] == "2026-11-15"
    assert all(item["label"] in {"interested", "not"} for item in labelled["items"])
    rows[0]["packet_id"] = "another-packet"
    with pytest.raises(RankingPacketError, match="different packet"):
        import_labels(packet, rows, "local-reference-model", "2026-11-15", "machine_proposed")
    with pytest.raises(RankingPacketError, match="provenance"):
        import_labels(packet, labelled_rows(packet), "owner", "2026-11-15", "unknown")


@pytest.mark.parametrize("problem", ["unknown", "duplicate", "job", "label", "missing", "reviewer"])
def test_invalid_label_files_are_refused(
    storage: tuple[Path, sqlite3.Connection], tmp_path: Path, problem: str
) -> None:
    packet = build_packet(select_ranking_jobs(storage[1], 20), brief(tmp_path))
    rows = labelled_rows(packet)
    reviewer = "owner"
    if problem == "unknown":
        rows[0]["item_id"] = "ranking-job-999999"
    elif problem == "duplicate":
        rows[1] = dict(rows[0])
    elif problem == "job":
        rows[0]["job_id"] = "999999"
    elif problem == "label":
        rows[0]["label"] = "maybe"
    elif problem == "missing":
        rows.pop()
    else:
        reviewer = " "
    with pytest.raises(RankingPacketError):
        import_labels(packet, rows, reviewer, "2026-11-15")


@pytest.mark.parametrize("provenance", ["human_reviewed", "machine_proposed"])
def test_command_exports_once_and_imports_a_csv(
    storage: tuple[Path, sqlite3.Connection], tmp_path: Path, provenance: str
) -> None:
    database, _ = storage
    out = tmp_path / "packet"
    main(
        [
            "export",
            "--database",
            str(database),
            "--brief",
            str(brief(tmp_path)),
            "--out-dir",
            str(out),
            "--count",
            "20",
        ]
    )
    assert (out / "ranking-packet.json").exists() and (out / "labelling-page.html").exists()
    with pytest.raises(FileExistsError):
        main(
            [
                "export",
                "--database",
                str(database),
                "--brief",
                str(brief(tmp_path)),
                "--out-dir",
                str(out),
                "--count",
                "20",
            ]
        )
    packet = json.loads((out / "ranking-packet.json").read_text(encoding="utf-8"))
    labels = tmp_path / "labels.csv"
    with labels.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=["item_id", "job_id", "label", "reason"])
        writer.writeheader()
        writer.writerows(labelled_rows(packet))
    main(
        [
            "import",
            "--packet",
            str(out / "ranking-packet.json"),
            "--labels",
            str(labels),
            "--reviewer-id",
            "owner",
            "--annotation-provenance",
            provenance,
            "--out",
            str(out / "labelled.json"),
        ]
    )
    labelled = json.loads((out / "labelled.json").read_text(encoding="utf-8"))
    expected_status = "HUMAN_REVIEWED" if provenance == "human_reviewed" else "NOT_REVIEWED"
    assert labelled["review_status"] == expected_status
    with pytest.raises(FileExistsError):
        main(
            [
                "import",
                "--packet",
                str(out / "ranking-packet.json"),
                "--labels",
                str(labels),
                "--reviewer-id",
                "owner",
                "--out",
                str(out / "labelled.json"),
            ]
        )
