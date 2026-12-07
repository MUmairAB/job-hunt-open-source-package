"""Check tracker metrics on newly invented mailbox scenarios."""

import hashlib
import json
from pathlib import Path
from typing import Any, cast

import pytest

from jobcopilot.evaluation.tracker import (
    TrackerDatasetError,
    messages,
    predict,
    reconstruct_applications,
    run_tracker_evaluation,
)
from jobcopilot.tracker.link import JobRef
from jobcopilot.tracker.mbox import MailMessage
from jobcopilot.tracker.rules import Classification, Label


def _email(
    number: int,
    subject: str,
    body: str,
    *,
    label: str = "received",
    job: str | None = "harbor-forecast",
    parent: str | None = None,
) -> dict[str, Any]:
    return {
        "message_id": f"<harbor-{number}@synthetic.invalid>",
        "thread_id": "harbor-thread",
        "from_name": "Sand Harbor Recruiting",
        "from_address": "hiring@sandharbor.invalid",
        "to_address": "fictional-applicant@synthetic.invalid",
        "date": f"2026-04-{number:02d}T12:00:00+00:00",
        "subject": subject,
        "body_text": body,
        "body_html": None,
        "label": label,
        "job_key": job,
        "in_reply_to": parent,
    }


def _dataset(emails: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "review_status": "NOT_REVIEWED",
        "threads": [
            {"thread_id": "harbor-thread", "job_key": "harbor-forecast", "split": "development"}
        ],
        "jobs": [
            {"job_key": "harbor-forecast", "company": "Sand Harbor", "title": "Forecast Engineer"}
        ],
        "emails": emails,
    }


def _write_dataset(tmp_path: Path, data: dict[str, Any]) -> Path:
    path = tmp_path / "invented-mailbox.json"
    path.write_text(json.dumps(data), encoding="utf-8", newline="\n")
    return path


def test_predictions_use_runtime_ambiguous_thread_refusal() -> None:
    first = _email(
        1, "Application received", "Sand Harbor received your application for Forecast Engineer."
    )
    second = _email(
        2,
        "Application received",
        "Sand Harbor received your application for Storage Engineer.",
        parent=first["message_id"],
    )
    third = _email(
        3,
        "Interview scheduling",
        "Please schedule your interview.",
        label="interview",
        parent=first["message_id"],
    )
    predictions = predict(
        messages(_dataset([first, second, third])),
        [
            JobRef("harbor-forecast", "Sand Harbor", "Forecast Engineer"),
            JobRef("harbor-storage", "Sand Harbor", "Storage Engineer"),
        ],
    )
    assert [prediction[2] for prediction in predictions] == [
        "harbor-forecast",
        "harbor-storage",
        None,
    ]
    assert predictions[2][0] == "interview"


def test_exact_reconstruction_requires_every_gold_message() -> None:
    first = _email(
        1, "Application received: Forecast Engineer", "Thanks for applying to Sand Harbor."
    )
    second = _email(2, "Application update", "A second message.", parent=first["message_id"])

    def classifier(message: MailMessage, known: frozenset[str]) -> Classification:
        return Classification(
            "received" if message.message_id == first["message_id"] else "other", "fake"
        )

    result = reconstruct_applications(messages(_dataset([first, second])), classifier)
    assert result == {
        "gold_applications": 1,
        "reconstructed_exactly": 0,
        "tracked_applications": 1,
    }


def test_exact_reconstruction_rejects_unrelated_contamination() -> None:
    first = _email(
        1, "Application received: Forecast Engineer", "Thanks for applying to Sand Harbor."
    )
    unrelated = _email(
        2, "Job newsletter", "A newsletter.", label="other", job=None, parent=first["message_id"]
    )

    def classifier(message: MailMessage, known: frozenset[str]) -> Classification:
        return Classification("received", "fake")

    result = reconstruct_applications(messages(_dataset([first, unrelated])), classifier)
    assert result["reconstructed_exactly"] == 0
    assert result["tracked_applications"] == 1
    false_application = reconstruct_applications(messages(_dataset([unrelated])), classifier)
    assert false_application == {
        "gold_applications": 0,
        "reconstructed_exactly": 0,
        "tracked_applications": 1,
    }


def test_runtime_does_not_promote_undecided_email_to_context(tmp_path: Path) -> None:
    first = _email(1, "Application update", "An unclear update.")
    second = _email(2, "Hello", "An ordinary note.", parent=None)
    called: list[str] = []

    def classifier(message: MailMessage, known: frozenset[str]) -> None:
        called.append(message.message_id)
        return None

    path = _write_dataset(tmp_path, _dataset([first, second]))
    report = run_tracker_evaluation(dataset=path, classifier=classifier)
    assert report["items"] == 2
    assert report["correct"] == 0
    assert report["undecided_counted_as_other"] == 1
    assert report["prefilter_kept_application_email"] == "1/2"
    assert report["linked_correctly"] == "0/2"
    assert report["runtime_import"]["not_job_related"] == 1
    assert called == [first["message_id"]]
    assert report["classifier_calls"] == 1
    assert report["classifier_cache_hits"] == 1


@pytest.mark.parametrize("failure", ["invalid", "raises"])
def test_invalid_predictions_stay_in_failure_denominator(tmp_path: Path, failure: str) -> None:
    data = _dataset([_email(1, "Job digest", "A digest.", label="other", job=None)])

    def classifier(message: MailMessage, known: frozenset[str]) -> Classification:
        if failure == "raises":
            raise ValueError("Synthetic malformed model answer")
        return Classification(cast(Label, "invented"), "fake")

    path = _write_dataset(tmp_path, data)
    report = run_tracker_evaluation(dataset=path, classifier=classifier)
    assert report["items"] == 1
    assert report["correct"] == 0
    assert report["accuracy"] == 0
    assert report["prediction_failures"] == 1
    assert report["confusion"]["other"]["error"] == 1
    assert report["per_label"]["other"]["recall"] == 0
    assert report["per_label"]["other"]["support"] == 1
    assert report["errors"][0]["rule"] == "error"
    assert report["classifier_calls"] == 1


def test_report_hashes_inputs_and_implementation_and_reuses_decisions(tmp_path: Path) -> None:
    first = _email(
        1, "Application received: Forecast Engineer", "Thanks for applying to Sand Harbor."
    )
    second = _email(
        2,
        "Interview invitation",
        "Please schedule an interview.",
        label="interview",
        parent=first["message_id"],
    )
    calls: list[str] = []

    def classifier(message: MailMessage, known: frozenset[str]) -> Classification:
        calls.append(message.message_id)
        return Classification(
            "received" if message.message_id == first["message_id"] else "interview", "fake"
        )

    path = _write_dataset(tmp_path, _dataset([first, second]))
    report = run_tracker_evaluation(dataset=path, classifier=classifier)
    assert report["report_version"] == "2.0"
    assert report["evaluation_scope"] == "implementation_validation"
    assert report["dataset_sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
    assert report["linked_correctly"] == "2/2"
    assert report["applications_without_stored_jobs"]["reconstructed_exactly"] == 1
    assert calls == [first["message_id"], second["message_id"]]
    assert report["classifier_cache_hits"] == 2
    assert {"evaluation/tracker.py", "tracker/store.py", "tracker/link.py"} <= set(
        report["implementation_sha256"]
    )
    for relative, digest in report["implementation_sha256"].items():
        source = Path(__file__).parents[1] / "src/jobcopilot" / relative
        assert digest == hashlib.sha256(source.read_bytes()).hexdigest()


def test_reply_cycle_is_rejected_instead_of_hanging() -> None:
    first = _email(1, "Application", "Synthetic note.", parent="<harbor-2@synthetic.invalid>")
    second = _email(2, "Application", "Synthetic note.", parent=first["message_id"])
    with pytest.raises(TrackerDatasetError, match="cycles"):
        messages(_dataset([first, second]))


def test_report_counts_unresolved_thread_links_in_full_denominator(tmp_path: Path) -> None:
    first = _email(
        1, "Application received", "Sand Harbor received your application for Forecast Engineer."
    )
    second = _email(
        2,
        "Application received",
        "Sand Harbor received your application for Storage Engineer.",
        job="harbor-storage",
        parent=first["message_id"],
    )
    second["thread_id"] = "storage-thread"
    third = _email(
        3,
        "Interview scheduling",
        "Please schedule your interview.",
        label="interview",
        parent=first["message_id"],
    )
    data = _dataset([first, second, third])
    data["jobs"].append(
        {"job_key": "harbor-storage", "company": "Sand Harbor", "title": "Storage Engineer"}
    )
    data["threads"].append(
        {"thread_id": "storage-thread", "job_key": "harbor-storage", "split": "development"}
    )
    report = run_tracker_evaluation(dataset=_write_dataset(tmp_path, data))
    assert report["correct"] == 3
    assert report["linked_correctly"] == "2/3"
    assert report["link_accuracy"] == 0.6667
    assert report["runtime_import"]["unresolved_links"] == 1
    assert report["errors"][0]["predicted_job"] is None
