"""Score the email tracker on the synthetic persona mailbox.

Each dataset email is rendered as a real message (with Message-ID,
In-Reply-To and References headers) and read back through the mbox parser,
so threading follows the same path as an imported mailbox. Labels and job
keys are evaluator-only. Development emails may guide rule changes; the test
split is scored only with a frozen classifier. Reports describe implementation
validation, not a fresh confirmatory result after a split has been used.
Both stored-job linking and no-job reconstruction use the runtime importer;
identical message/context classifier requests are reused across these passes.
"""

import hashlib
import json
import mailbox
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from contextlib import closing
from dataclasses import asdict, dataclass, field
from datetime import datetime
from email.message import EmailMessage
from email.utils import format_datetime
from pathlib import Path
from typing import Any, cast

from jobcopilot.db import connect_database, migrate_database
from jobcopilot.evaluation.validation import default_dataset_dir
from jobcopilot.tracker.link import JobRef
from jobcopilot.tracker.mbox import MailMessage, parse_message
from jobcopilot.tracker.rules import (
    LABELS,
    Classification,
    Label,
    classify,
)
from jobcopilot.tracker.store import import_messages

DATASET_NAME = "email-tracker.json"
REPORT_VERSION = "2.0"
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
            if parent == email["message_id"] or parent in chain:
                raise TrackerDatasetError("Reply references must not contain cycles")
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


@dataclass
class _ClassifierCache:
    classifier: Classifier
    cache: dict[tuple[MailMessage, frozenset[str]], Classification | None] = field(
        default_factory=dict
    )
    failures: set[tuple[MailMessage, frozenset[str]]] = field(default_factory=set)
    calls: int = 0
    hits: int = 0

    def __call__(self, message: MailMessage, known: frozenset[str]) -> Classification | None:
        # Context affects classification, so only identical requests may share a decision.
        key = (message, known)
        if key in self.cache:
            self.hits += 1
            return self.cache[key]
        self.calls += 1
        try:
            decision = self.classifier(message, known)
            if decision is not None and (
                not isinstance(decision, Classification)
                or decision.label not in LABELS
                or not isinstance(decision.rule, str)
            ):
                raise ValueError("Invalid classifier decision")
        except (ValueError, TypeError, OSError):
            self.failures.add(key)
            decision = None
        self.cache[key] = decision
        return decision


@dataclass
class _StoredRun:
    predictions: list[tuple[Label, str, str | None]]
    placed: dict[str, int]
    summary: dict[str, Any]


def _import_predictions(
    pairs: Sequence[tuple[Mapping[str, Any], MailMessage]],
    jobs: Sequence[JobRef],
    classifier: _ClassifierCache,
) -> _StoredRun:
    """Collect actual stored labels, application membership and final job links."""
    decisions: dict[str, str] = {}

    def capture(message: MailMessage, known: frozenset[str]) -> Classification | None:
        decision = classifier(message, known)
        decisions[message.message_id] = (
            "error"
            if (message, known) in classifier.failures
            else decision.rule
            if decision is not None
            else "undecided"
        )
        return decision

    with closing(connect_database(Path(":memory:"))) as connection:
        migrate_database(connection)
        job_keys: dict[int, str] = {}
        companies: dict[str, int] = {}
        for index, job in enumerate(jobs, start=1):
            if job.company not in companies:
                cursor = connection.execute(
                    "INSERT INTO companies (name, normalized_name) VALUES (?, ?)",
                    (job.company, job.company),
                )
                companies[job.company] = int(cursor.lastrowid or 0)
            connection.execute(
                "INSERT INTO jobs (id, company_id, title, url_canonical, description_text, "
                "first_seen, last_seen) VALUES (?, ?, ?, ?, '', 'evaluation', 'evaluation')",
                (index, companies[job.company], job.title, f"https://evaluation.invalid/{index}"),
            )
            job_keys[index] = job.key
        summary = import_messages(
            connection, [message for _, message in pairs], "evaluation", capture
        )
        stored = {
            str(row[0]): (str(row[1]), row[2], row[3])
            for row in connection.execute(
                "SELECT emails.message_id, emails.class, application_events.application_id, "
                "applications.job_id FROM emails LEFT JOIN application_events "
                "ON application_events.email_id = emails.id LEFT JOIN applications "
                "ON applications.id = application_events.application_id"
            )
        }
    predictions: list[tuple[Label, str, str | None]] = []
    placed: dict[str, int] = {}
    for _, message in pairs:
        row = stored.get(message.message_id)
        if row is None:
            predictions.append(("other", "not job-related", None))
            continue
        label, application_id, job_id = row
        if application_id is not None:
            placed[message.message_id] = int(application_id)
        predictions.append(
            (cast(Label, label), decisions[message.message_id], job_keys.get(job_id))
        )
    return _StoredRun(predictions, placed, asdict(summary))


def predict(
    pairs: Sequence[tuple[Mapping[str, Any], MailMessage]],
    jobs: Sequence[JobRef],
    classifier: Classifier = classify,
) -> list[tuple[Label, str, str | None]]:
    """Return predictions from the runtime importer, including unresolved thread links."""
    return _import_predictions(pairs, jobs, _ClassifierCache(classifier)).predictions


def _reconstruction(
    pairs: Sequence[tuple[Mapping[str, Any], MailMessage]], placed: Mapping[str, int]
) -> dict[str, Any]:
    gold: dict[str, set[str]] = {}
    actual: dict[int, set[str]] = {}
    for email, _ in pairs:
        if email["job_key"] is not None:
            gold.setdefault(email["job_key"], set()).add(email["message_id"])
    for message_id, application_id in placed.items():
        actual.setdefault(application_id, set()).add(message_id)
    exact = sum(members in actual.values() for members in gold.values())
    return {
        "gold_applications": len(gold),
        "reconstructed_exactly": exact,
        "tracked_applications": len(actual),
    }


def reconstruct_applications(
    pairs: Sequence[tuple[Mapping[str, Any], MailMessage]], classifier: Classifier = classify
) -> dict[str, Any]:
    """Require every gold message in one application with no extra event members."""
    stored = _import_predictions(pairs, [], _ClassifierCache(classifier))
    return _reconstruction(pairs, stored.placed)


def _implementation_hashes() -> dict[str, str]:
    source = Path(__file__).resolve()
    paths = [source, *sorted((source.parent.parent / "tracker").glob("*.py"))]
    return {
        path.relative_to(source.parent.parent).as_posix(): hashlib.sha256(
            path.read_bytes()
        ).hexdigest()
        for path in paths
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
    cached = _ClassifierCache(classifier)
    stored = _import_predictions(pairs, jobs, cached)
    predictions = stored.predictions
    reconstructed = _import_predictions(pairs, [], cached)
    confusion = {gold: dict.fromkeys((*LABELS, "error"), 0) for gold in LABELS}
    correct = linked = link_total = undecided = kept = applications = 0
    errors = []
    for (email, _), (label, rule, job) in zip(pairs, predictions, strict=True):
        gold = email["label"]
        confusion[gold]["error" if rule == "error" else label] += 1
        correct += gold == label and rule != "error"
        undecided += rule == "undecided"
        if gold != "other":
            applications += 1
            kept += rule != "not job-related"
            link_total += 1
            linked += job == email["job_key"]
        if rule == "error" or gold != label or (gold != "other" and job != email["job_key"]):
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
        "evaluation_scope": "implementation_validation",
        "dataset_sha256": hashlib.sha256(
            (dataset or default_dataset_dir() / DATASET_NAME).read_bytes()
        ).hexdigest(),
        "implementation_sha256": _implementation_hashes(),
        "prediction_failures": sum(rule == "error" for _, rule, _ in predictions),
        "runtime_import": stored.summary,
        "classifier_calls": cached.calls,
        "classifier_cache_hits": cached.hits,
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
        "applications_without_stored_jobs": _reconstruction(pairs, reconstructed.placed),
        "per_label": per_label,
        "confusion": confusion,
        "label_counts": dict(Counter(email["label"] for email, _ in pairs)),
        "errors": errors if split == "development" else len(errors),
    }
