"""Exercise reference and annotation integrity failures with synthetic data."""

import json
import shutil
from pathlib import Path

import pytest

from jobcopilot.evaluation import default_dataset_dir, validate_datasets
from jobcopilot.evaluation.validation import DatasetError


def test_validate_synthetic_datasets_without_working_directory_dependency(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Resolve bundled fixtures independently of the current directory."""
    monkeypatch.chdir(tmp_path)
    result = validate_datasets()
    assert result["agent_questions"] == 30
    assert result["extraction_postings"] == 20
    assert result["model_quality_status"] == "NOT_RUN"
    assert result["dedupe_pairs"] == 100
    assert result["dedupe_quality_status"] == "NOT_RUN"


def test_all_fixture_validation_rejects_missing_dedupe_references(tmp_path: Path) -> None:
    destination = tmp_path / "datasets"
    shutil.copytree(default_dataset_dir(), destination)
    (destination / "dedupe.json").unlink()
    with pytest.raises(DatasetError, match="Malformed dataset"):
        validate_datasets(destination)


@pytest.mark.parametrize(
    "mutation",
    [
        "answer",
        "citation",
        "duplicate",
        "span",
        "enum",
        "provenance",
        "url",
        "split",
        "reference",
        "visa",
    ],
)
def test_reject_corrupted_datasets(tmp_path: Path, mutation: str) -> None:
    """Reject altered references, annotations and provenance."""
    destination = tmp_path / "datasets"
    shutil.copytree(default_dataset_dir(), destination)
    filename = (
        "questions" if mutation in {"answer", "citation", "duplicate", "reference"} else "postings"
    )
    path = destination / f"{filename}.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    first = document["items"][0]
    if mutation == "answer":
        first["expected_answer"] = ["J3"]
    elif mutation == "citation":
        first["references"].append("EV-MISSING")
    elif mutation == "duplicate":
        document["items"][1]["id"] = first["id"]
    elif mutation == "reference":
        first["reference"]["operation"] = "invented_operation"
    elif mutation == "span":
        first["labels"][0]["span"]["start"] += 1
    elif mutation == "enum":
        first["labels"][1]["value"] = "executive"
    elif mutation == "provenance":
        first["provenance"] = "human_reviewed"
    elif mutation == "url":
        first["url"] = "https://jobs.real-company.com/1"
    elif mutation == "split":
        document["items"][1]["group_id"] = first["group_id"]
        document["items"][1]["split"] = "test"
    elif mutation == "visa":
        document["items"][1]["labels"][-1]["value"] = "no"
    path.write_text(json.dumps(document), encoding="utf-8", newline="\n")
    with pytest.raises(DatasetError):
        validate_datasets(destination)


def test_records_are_used_to_verify_expected_answers(tmp_path: Path) -> None:
    """Recompute answers instead of trusting the stored expectations."""
    destination = tmp_path / "datasets"
    shutil.copytree(default_dataset_dir(), destination)
    path = destination / "records.json"
    records = json.loads(path.read_text(encoding="utf-8"))
    records["jobs"][0]["status"] = "closed"
    path.write_text(json.dumps(records), encoding="utf-8", newline="\n")
    with pytest.raises(DatasetError, match="Reference answer mismatch"):
        validate_datasets(destination)


def test_unrelated_approved_legal_answer_does_not_answer_sponsorship(tmp_path: Path) -> None:
    """Select only the approved answer matching the requested legal question."""
    destination = tmp_path / "datasets"
    shutil.copytree(default_dataset_dir(), destination)
    path = destination / "records.json"
    records = json.loads(path.read_text(encoding="utf-8"))
    records["answer_bank"] = [
        {
            "question_pattern": "background_check",
            "answer": "Yes",
            "is_legal": True,
            "approved_by_user": True,
        }
    ]
    path.write_text(json.dumps(records), encoding="utf-8", newline="\n")
    assert validate_datasets(destination)["validation_status"] == "PASS"
    records["answer_bank"][0]["question_pattern"] = "sponsorship"
    path.write_text(json.dumps(records), encoding="utf-8", newline="\n")
    with pytest.raises(DatasetError, match="Reference answer mismatch"):
        validate_datasets(destination)


@pytest.mark.parametrize(
    "url",
    [
        "file://jobs.example/posting",
        "http://jobs.example/posting",
        "https://secret@jobs.example/posting",
        "https://jobs.example:8443/posting",
        "https://jobs.example/posting#secret",
        "https://jobs.example:bad/posting",
    ],
)
def test_reject_unsafe_fixture_url_forms(tmp_path: Path, url: str) -> None:
    """Reject unsafe schemes, credentials, ports and fragments on reserved hosts."""
    destination = tmp_path / "datasets"
    shutil.copytree(default_dataset_dir(), destination)
    path = destination / "postings.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    document["items"][0]["url"] = url
    path.write_text(json.dumps(document), encoding="utf-8", newline="\n")
    with pytest.raises(DatasetError) as failure:
        validate_datasets(destination)
    assert "secret" not in str(failure.value)


@pytest.mark.parametrize("mutation", ["missing_key", "wrong_type", "invalid_span", "bad_json"])
def test_normalize_malformed_fixture_errors(tmp_path: Path, mutation: str) -> None:
    """Expose one safe error type for malformed external fixture structures."""
    destination = tmp_path / "datasets"
    shutil.copytree(default_dataset_dir(), destination)
    path = destination / "postings.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    if mutation == "missing_key":
        del document["items"][0]["labels"]
    elif mutation == "wrong_type":
        document["items"] = "private fixture content"
    elif mutation == "invalid_span":
        document["items"][0]["labels"][0]["span"]["start"] = "private fixture content"
    path.write_text(
        "private fixture content" if mutation == "bad_json" else json.dumps(document),
        encoding="utf-8",
        newline="\n",
    )
    with pytest.raises(DatasetError) as failure:
        validate_datasets(destination)
    assert "private fixture content" not in str(failure.value)
