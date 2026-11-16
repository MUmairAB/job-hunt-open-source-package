"""Score the email tracker on the synthetic persona mailbox.

Each dataset email is rendered as a real message (with Message-ID,
In-Reply-To and References headers) and read back through the mbox parser,
so threading follows the same path as an imported mailbox. Labels and job
keys are evaluator-only. Development emails may guide rule changes; the test
split is scored only with a frozen classifier.
"""

import json
import mailbox
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from contextlib import closing
from datetime import datetime
from email.message import EmailMessage
from email.utils import format_datetime
from pathlib import Path
from typing import Any

from jobcopilot.db import connect_database, migrate_database
from jobcopilot.evaluation.validation import default_dataset_dir
from jobcopilot.tracker.link import JobRef, link_message
from jobcopilot.tracker.mbox import MailMessage, parse_message
from jobcopilot.tracker.rules import (
    LABELS,
    Classification,
    Label,
    classify,
    context_keys,
    is_job_related,
)
from jobcopilot.tracker.store import import_messages

DATASET_NAME = "email-tracker.json"
REPORT_VERSION = "1.0"
Classifier = Callable[[MailMessage, frozenset[str]], Classification | None]


class TrackerDatasetError(ValueError):
    """Reject a malformed mailbox dataset."""


def load_mailbox(path: Path | None = None) -> dict[str, Any]:
    """Load and check the dataset: unique IDs, known threads and jobs, grouped splits."""
    location = path or default_dataset_dir() / DATASET_NAME
    data: dict[str, Any] = json.loads(location.read_text(encoding="utf-8"))
    threads = {thread["thread_id"]: thread for thread in data["threads"]}
    jobs = {job["job_key"]: job for job in data["jobs"]}
    ids = [email["message_id"] for email in data["emails"]]
    if len(set(ids)) != len(ids):
        raise TrackerDatasetError("Message IDs must be unique")
    employer_splits: dict[str, set[str]] = {}
    for email in data["emails"]:
        thread = threads.get(email["thread_id"])
        if thread is None or email["label"] not in LABELS:
            raise TrackerDatasetError(f"Invalid thread or label: {email['message_id']}")
        if (email["label"] == "other") != (email["job_key"] is None):
            raise TrackerDatasetError(f"Only application email names a job: {email['message_id']}")
        if email["job_key"] is not None:
            if email["job_key"] not in jobs or email["job_key"] != thread["job_key"]:
                raise TrackerDatasetError(f"Job does not match its thread: {email['message_id']}")
            company = jobs[email["job_key"]]["company"]
            employer_splits.setdefault(company, set()).add(thread["split"])
    if any(len(splits) > 1 for splits in employer_splits.values()):
        raise TrackerDatasetError("An employer appears in both splits")
    return data


def render(email: Mapping[str, Any], references: Sequence[str]) -> bytes:
    """Write one dataset email as raw message bytes."""
    message = EmailMessage()
    message["From"] = f'"{email["from_name"]}" <{email["from_address"]}>'
    message["To"] = email["to_address"]
    message["Subject"] = email["subject"]
    message["Date"] = format_datetime(datetime.fromisoformat(email["date"]))
    message["Message-ID"] = email["message_id"]
    if email.get("in_reply_to"):
        message["In-Reply-To"] = email["in_reply_to"]
        message["References"] = " ".join(references)
    message["X-Synthetic"] = "true"
    if email.get("body_text"):
        message.set_content(email["body_text"])
        if email.get("body_html"):
            message.add_alternative(email["body_html"], subtype="html")
    else:
        message.set_content(email.get("body_html") or "", subtype="html")
    return message.as_bytes()


def _raw_messages(data: Mapping[str, Any]) -> list[tuple[Mapping[str, Any], bytes]]:
    by_id = {email["message_id"]: email for email in data["emails"]}
    rendered = []
    for email in data["emails"]:
        chain: list[str] = []
        parent = email.get("in_reply_to")
        while parent:
            chain.insert(0, parent)
            parent = by_id[parent].get("in_reply_to") if parent in by_id else None
        rendered.append((email, render(email, chain)))
    return rendered


def write_mbox(data: Mapping[str, Any], path: Path) -> int:
    """Write every dataset email to a new mbox file, in dataset order."""
    if path.exists():
        raise TrackerDatasetError("Refusing to overwrite an existing mailbox")
    box = mailbox.mbox(path, create=True)
    try:
        for _, raw in _raw_messages(data):
            box.add(raw)
        box.flush()
    finally:
        box.close()
    return len(data["emails"])


def messages(data: Mapping[str, Any]) -> list[tuple[Mapping[str, Any], MailMessage]]:
    """Render and parse every email, in date order, keeping each one's dataset record."""
    parsed = []
    for email, raw in _raw_messages(data):
        message = parse_message(raw)
        if message is None:
            raise TrackerDatasetError(f"Email could not be parsed: {email['message_id']}")
        parsed.append((email, message))
    return sorted(parsed, key=lambda pair: (pair[1].date, pair[1].message_id))


def predict(
    pairs: Sequence[tuple[Mapping[str, Any], MailMessage]],
    jobs: Sequence[JobRef],
    classifier: Classifier = classify,
) -> list[tuple[Label, str, str | None]]:
    """Classify and link each message; undecided messages become other.

    An unlinked application email inherits the job of an earlier email in
    its thread.
    """
    thread_jobs: dict[str, str] = {}
    known: set[str] = set()
    results: list[tuple[Label, str, str | None]] = []
    for _, message in pairs:
        if not is_job_related(message, frozenset(known)):
            results.append(("other", "not job-related", None))
            continue
        decision = classifier(message, frozenset(known))
        if decision is None or decision.label != "other":
            # Only application email marks its thread and employer domain as job-related.
            known |= context_keys(message)
        label: Label = decision.label if decision is not None else "other"
        rule = decision.rule if decision is not None else "undecided"
        job: str | None = None
        if label != "other":
            linked = link_message(message, jobs)
            job = linked.key if linked is not None else thread_jobs.get(message.thread_key)
            if job is not None:
                thread_jobs.setdefault(message.thread_key, job)
        results.append((label, rule, job))
    return results


def reconstruct_applications(
    pairs: Sequence[tuple[Mapping[str, Any], MailMessage]], classifier: Classifier = classify
) -> dict[str, Any]:
    """Import the messages into empty storage with no stored jobs and compare applications.

    A gold application is reconstructed exactly when all its emails stored as
    application email share one tracked application and nothing else does.
    """
    with closing(connect_database(Path(":memory:"))) as connection:
        migrate_database(connection)
        import_messages(connection, [message for _, message in pairs], "evaluation", classifier)
        placed = {
            str(row[0]): int(row[1])
            for row in connection.execute(
                "SELECT emails.message_id, application_events.application_id FROM emails "
                "JOIN application_events ON application_events.email_id = emails.id"
            )
        }
    gold: dict[str, set[int]] = {}
    members: dict[int, set[str]] = {}
    for email, _ in pairs:
        if email["job_key"] is None or email["message_id"] not in placed:
            continue
        application = placed[email["message_id"]]
        gold.setdefault(email["job_key"], set()).add(application)
        members.setdefault(application, set()).add(email["job_key"])
    exact = sum(
        len(applications) == 1 and members[next(iter(applications))] == {job}
        for job, applications in gold.items()
    )
    applications = {email["job_key"] for email, _ in pairs if email["job_key"] is not None}
    return {
        "gold_applications": len(applications),
        "reconstructed_exactly": exact,
        "tracked_applications": len(members),
    }


def run_tracker_evaluation(
    split: str = "development",
    dataset: Path | None = None,
    classifier: Classifier = classify,
    method: str = "rules-v1",
) -> dict[str, Any]:
    """Report label accuracy, a confusion matrix and job-link accuracy for one split."""
    if split not in {"development", "test"}:
        raise TrackerDatasetError("Choose the development or test split")
    data = load_mailbox(dataset)
    threads = {thread["thread_id"]: thread for thread in data["threads"]}
    jobs = [JobRef(job["job_key"], job["company"], job["title"]) for job in data["jobs"]]
    pairs = [pair for pair in messages(data) if threads[pair[0]["thread_id"]]["split"] == split]
    predictions = predict(pairs, jobs, classifier)
    confusion = {gold: dict.fromkeys(LABELS, 0) for gold in LABELS}
    correct = linked = link_total = undecided = kept = applications = 0
    errors = []
    for (email, _), (label, rule, job) in zip(pairs, predictions, strict=True):
        gold = email["label"]
        confusion[gold][label] += 1
        correct += gold == label
        undecided += rule == "undecided"
        if gold != "other":
            applications += 1
            kept += rule != "not job-related"
            link_total += 1
            linked += job == email["job_key"]
        if gold != label or (gold != "other" and job != email["job_key"]):
            errors.append(
                {
                    "message_id": email["message_id"],
                    "gold": gold,
                    "predicted": label,
                    "rule": rule,
                    "gold_job": email["job_key"],
                    "predicted_job": job,
                }
            )
    per_label = {}
    for name in LABELS:
        predicted = sum(confusion[gold][name] for gold in LABELS)
        actual = sum(confusion[name].values())
        hits = confusion[name][name]
        per_label[name] = {
            "precision": round(hits / predicted, 4) if predicted else 0.0,
            "recall": round(hits / actual, 4) if actual else 0.0,
            "support": actual,
        }
    return {
        "report_version": REPORT_VERSION,
        "evaluation": "email tracker on the synthetic persona mailbox",
        "provenance": "synthetic",
        "review_status": data.get("review_status"),
        "split": split,
        "method": method,
        "items": len(pairs),
        "accuracy": round(correct / len(pairs), 4) if pairs else 0.0,
        "correct": correct,
        "undecided_counted_as_other": undecided,
        "prefilter_kept_application_email": f"{kept}/{applications}",
        "link_accuracy": round(linked / link_total, 4) if link_total else 0.0,
        "linked_correctly": f"{linked}/{link_total}",
        "applications_without_stored_jobs": reconstruct_applications(pairs, classifier),
        "per_label": per_label,
        "confusion": confusion,
        "label_counts": dict(Counter(email["label"] for email, _ in pairs)),
        "errors": errors if split == "development" else len(errors),
    }
