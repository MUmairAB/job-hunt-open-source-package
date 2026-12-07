"""Check distillation pool leakage rules and prompt parity without models."""

import hashlib
import json
import sqlite3
from pathlib import Path

import pytest

from jobcopilot.evaluation import distillation
from jobcopilot.extract.extractor import ExtractionError, extract_description


def posting(topic: str) -> str:
    return f"Fictional {topic} role. " + " ".join(f"{topic}{index}" for index in range(120))


def write_packet(path: Path, items: list[dict[str, object]], status: str = "APPROVED") -> None:
    packet_items = []
    for item in items:
        text = str(item["text"])
        packet_items.append(
            {
                "job_id": item["job_id"],
                "company": item["company"],
                "split": item["split"],
                "source_text": text,
                "source_text_sha256": hashlib.sha256(text.encode()).hexdigest(),
                "labels": {"must_have_skills": ["Owner label that must stay unread"]},
            }
        )
    path.write_text(
        json.dumps({"split_review_status": status, "items": packet_items}),
        encoding="utf-8",
        newline="\n",
    )


def write_database(path: Path, jobs: list[tuple[int, str, str, str]]) -> None:
    connection = sqlite3.connect(path)
    connection.execute("CREATE TABLE companies (id INTEGER PRIMARY KEY, name TEXT)")
    connection.execute(
        "CREATE TABLE jobs (id INTEGER PRIMARY KEY, company_id INTEGER, title TEXT, "
        "description_text TEXT)"
    )
    companies: dict[str, int] = {}
    for job_id, company, title, text in jobs:
        company_id = companies.setdefault(company, len(companies) + 1)
        connection.execute("INSERT OR IGNORE INTO companies VALUES (?, ?)", (company_id, company))
        connection.execute(
            "INSERT INTO jobs VALUES (?, ?, ?, ?)", (job_id, company_id, title, text)
        )
    connection.commit()
    connection.close()


def test_prompt_matches_the_text_local_extraction_sends() -> None:
    sent: list[str] = []

    class Recorder:
        def generate(self, request: object) -> object:
            sent.append(request.text)  # type: ignore[attr-defined]
            raise RuntimeError("synthetic stop")

    with pytest.raises(ExtractionError):
        extract_description("Fictional description text.", Recorder(), "synthetic-model")  # type: ignore[arg-type]
    assert sent == [distillation.render_extraction_prompt("Fictional description text.")]


def test_pool_excludes_held_out_test_companies_and_duplicates(tmp_path: Path) -> None:
    dev_text, test_text = posting("devheld"), posting("testheld")
    near = dev_text.replace("devheld119", "changedword")
    jobs = [
        (1, "Dev Company Inc.", "ML Engineer", dev_text),
        (2, "Test Company", "Scientist", test_text),
        (3, "Test Company", "Other role", posting("othertest")),
        (4, "Dev Company", "Different role", posting("kept")),
        (5, "Another Co", "Copy", dev_text + " "),
        (6, "Dev Company", "ML Engineer", posting("repost")),
        (7, "Third Co", "Near copy", near),
        (8, "Third Co", "Short", "Too short."),
        (9, "Third Co", "Kept too", posting("alsokept")),
    ]
    database = tmp_path / "jobs.sqlite3"
    write_database(database, jobs)
    packet = tmp_path / "packet.json"
    write_packet(
        packet,
        [
            {"job_id": 1, "company": "Dev Company", "split": "development", "text": dev_text},
            {"job_id": 2, "company": "Test Company", "split": "test", "text": test_text},
        ],
    )
    held = distillation.load_held_out(packet)
    assert all(not hasattr(item, "labels") for item in held)
    records, manifest = distillation.build_pool(database, held)
    assert [record.job_id for record in records] == [4, 9]
    assert manifest["excluded"] == {
        "description_length": 1,
        "duplicate_text": 1,
        "held_out_job": 2,
        "near_duplicate_text": 1,
        "same_company_title": 1,
        "test_company": 1,
    }
    assert "Owner label" not in json.dumps([record.__dict__ for record in records])


@pytest.mark.parametrize("change", ["hash", "status", "split"])
def test_held_out_packet_must_be_approved_and_intact(tmp_path: Path, change: str) -> None:
    packet = tmp_path / "packet.json"
    write_packet(
        packet,
        [{"job_id": 1, "company": "Dev", "split": "development", "text": posting("held")}],
        status="PENDING" if change == "status" else "APPROVED",
    )
    data = json.loads(packet.read_text(encoding="utf-8"))
    if change == "hash":
        data["items"][0]["source_text"] += " altered"
    if change == "split":
        data["items"][0]["split"] = "train"
    packet.write_text(json.dumps(data), encoding="utf-8", newline="\n")
    with pytest.raises(ValueError):
        distillation.load_held_out(packet)


def test_validation_subset_is_deterministic_and_small() -> None:
    subsets = [distillation._subset(job_id) for job_id in range(1, 4001)]
    assert subsets == [distillation._subset(job_id) for job_id in range(1, 4001)]
    assert 120 <= subsets.count("validation") <= 280


DESCRIPTION = "Senior Data Engineer. Strong Python and SQL skills required. Hybrid in Toronto."


def teacher_text(**changes: object) -> str:
    output: dict[str, object] = {
        "title": {"value": "Senior Data Engineer", "span": {"quote": "Senior Data Engineer."}},
        "seniority": {"value": "senior", "span": {"quote": "Senior Data Engineer."}},
        "remote_type": {"value": "hybrid", "span": {"quote": "Hybrid in Toronto."}},
        "visa_sponsorship": {"value": "unknown", "span": None},
        "must_have_skills": [
            {"value": "Python", "span": {"quote": "Strong Python and SQL skills required."}},
            {"value": "SQL", "span": {"quote": "Strong Python and SQL skills required."}},
        ],
    }
    output.update(changes)
    return json.dumps(output)


def test_teacher_target_round_trips_through_live_validation() -> None:
    target, reason, rejected = distillation.teacher_target(DESCRIPTION, teacher_text(), "stop")
    assert reason is None and rejected == 0 and target is not None
    parsed = json.loads(target)
    assert parsed["must_have_skills"][0] == {
        "value": "Python",
        "span": {"quote": "Strong Python and SQL skills required."},
    }
    assert "start" not in target
    assert distillation.parse_generation(DESCRIPTION, target) == distillation.parse_generation(
        DESCRIPTION, teacher_text()
    )


@pytest.mark.parametrize(
    ("text", "finish", "reason"),
    [
        (teacher_text(), "length", "unfinished_output"),
        ('{"title": 1, "title": 2}', "stop", "invalid_output"),
        (teacher_text(title={"value": "Invented", "span": {"quote": "Not in text"}}), "stop", None),
        (teacher_text(seniority={"value": "principal"}), "stop", "invalid_output"),
    ],
)
def test_teacher_outputs_are_excluded_or_cleaned_like_live_extraction(
    text: str, finish: str, reason: str | None
) -> None:
    target, excluded, rejected = distillation.teacher_target(DESCRIPTION, text, finish)
    assert excluded == reason
    if reason is None:
        # An unverifiable quote is dropped, as live extraction drops it.
        assert target is not None and "Invented" not in target and rejected == 1
