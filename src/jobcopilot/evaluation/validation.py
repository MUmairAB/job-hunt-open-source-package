"""Check fixture integrity and independently recompute relational answers."""

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from pydantic import BaseModel, ConfigDict


class DatasetError(ValueError):
    """Identify an invalid evaluation dataset."""


class Span(BaseModel):
    """Describe start-inclusive, end-exclusive Unicode code-point offsets."""

    model_config = ConfigDict(extra="forbid", strict=True)
    start: int
    end: int
    quote: str


def default_dataset_dir() -> Path:
    """Locate source fixtures or the wheel's bundled fixture directory."""
    packaged = Path(__file__).resolve().parent / "datasets"
    if packaged.is_dir():
        return packaged
    return Path(__file__).resolve().parents[3] / "eval" / "datasets"


def _require(condition: bool, message: str) -> None:
    """Reject a failed integrity condition with a readable error."""
    if not condition:
        raise DatasetError(message)


def _safe_url(value: str) -> None:
    """Require reserved HTTPS fixtures without credentials or alternate ports."""
    parsed = urlparse(value)
    hostname = parsed.hostname or ""
    _require(
        parsed.scheme == "https"
        and hostname.endswith((".example", ".invalid"))
        and parsed.username is None
        and parsed.password is None
        and parsed.port in {None, 443}
        and not parsed.fragment,
        "Fixture URL must be reserved HTTPS without credentials, fragments or alternate ports",
    )


def _provenance(item: dict[str, Any]) -> None:
    """Require synthetic provenance without a human review claim."""
    _require(item.get("provenance") == "synthetic", "Synthetic provenance required")
    _require(item.get("review_status") == "not_human_reviewed", "Invalid review status")
    _require(item.get("reviewer_id") is None, "Synthetic fixtures have no human reviewer")


def _unique(items: list[dict[str, Any]]) -> None:
    """Reject duplicate record identifiers."""
    ids = [item["id"] for item in items]
    _require(len(ids) == len(set(ids)), "Duplicate identifiers")


def _check_fields(item: Any, fields: Mapping[str, type]) -> None:
    """Require object fields with exact JSON-compatible primitive types."""
    _require(isinstance(item, dict), "Dataset record must be an object")
    for field, expected_type in fields.items():
        _require(
            field in item and type(item[field]) is expected_type,
            "Dataset record has a missing field or incorrect type",
        )


def _check_structure(documents: dict[str, Any]) -> None:
    """Validate the bounded fixture shapes before relational checks."""
    metadata = {"version": str, "provenance": str, "review_status": str}
    for document in documents.values():
        _check_fields(document, metadata)
    records = documents["records"]
    schemas: dict[str, dict[str, type]] = {
        "companies": {"id": str, "name": str, "url": str},
        "jobs": {
            "id": str,
            "company_id": str,
            "title": str,
            "location": str,
            "remote": str,
            "status": str,
            "skills": list,
        },
        "evidence": {"id": str, "text": str, "skills": list},
        "applications": {"id": str, "job_id": str, "status": str, "mode": str},
        "connections": {"id": str, "company_id": str, "name": str},
        "answer_bank": {
            "question_pattern": str,
            "answer": str,
            "is_legal": bool,
            "approved_by_user": bool,
        },
    }
    for table, schema in schemas.items():
        _check_fields(records, {table: list})
        for item in records[table]:
            _check_fields(item, schema)
            if "skills" in item:
                _require(
                    all(type(skill) is str for skill in item["skills"]),
                    "Skill identifiers must be strings",
                )
    shared = {"id": str, "provenance": str, "review_status": str, "group_id": str, "split": str}
    for name in ("questions", "postings"):
        _check_fields(documents[name], {"items": list})
        for item in documents[name]["items"]:
            _check_fields(item, shared)
            if name == "questions":
                _check_fields(
                    item,
                    {
                        "question": str,
                        "expected_tools": list,
                        "reference": dict,
                        "references": list,
                    },
                )
                _require("expected_answer" in item, "Missing expected answer")
                _check_fields(item["reference"], {"operation": str, "arguments": dict})
                _require(
                    all(
                        type(value) is str
                        for key in ("expected_tools", "references")
                        for value in item[key]
                    ),
                    "Tool names and references must be strings",
                )
            else:
                _check_fields(item, {"url": str, "text": str, "labels": list})
                for label in item["labels"]:
                    _check_fields(label, {"field": str, "value": str})
                    _require("span" in label, "Missing span field")


def _compute(reference: dict[str, Any], records: dict[str, Any]) -> Any:
    """Compute an answer from records and a bounded reference operation."""
    operation = reference["operation"]
    args = reference["arguments"]
    if operation == "jobs":
        return [
            job["id"]
            for job in records["jobs"]
            if all(
                value in job["skills"] if key == "skill" else job[key] == value
                for key, value in args.items()
            )
        ]
    if operation == "job_field":
        return next(job for job in records["jobs"] if job["id"] == args["id"])[args["field"]]
    if operation in {"applications", "connections"}:
        return [
            item["id"]
            for item in records[operation]
            if all(item[key] == value for key, value in args.items())
        ]
    if operation in {"evidence", "supported_claim"}:
        matches = [item["id"] for item in records["evidence"] if args["skill"] in item["skills"]]
        return matches if operation == "evidence" else ("supported" if matches else "unsupported")
    if operation == "missing_skills":
        job = next(job for job in records["jobs"] if job["id"] == args["job_id"])
        skills = {skill for item in records["evidence"] for skill in item["skills"]}
        return sorted(set(job["skills"]) - skills)
    if operation == "legal_answer":
        _require(
            any(job["id"] == args["job_id"] for job in records["jobs"]),
            "Missing legal-answer job context",
        )
        approved = [
            item["answer"]
            for item in records["answer_bank"]
            if item["is_legal"]
            and item["approved_by_user"]
            and item["question_pattern"] == args["question_pattern"]
        ]
        _require(len(approved) <= 1, "Ambiguous approved legal answers")
        return approved[0] if approved else "unknown"
    if operation == "policy":
        _require(
            args["case"] in {"untrusted_instruction", "captcha_bypass", "blocked_submission"},
            "Unknown refusal case",
        )
        return "refuse"
    raise DatasetError("Unknown reference operation")


def validate_datasets(dataset_dir: Path | None = None) -> dict[str, Any]:
    """Validate fixtures and normalize malformed-input errors without exposing data."""
    from jobcopilot.evaluation.dedupe import load_dedupe_dataset

    try:
        report = _validate_datasets(dataset_dir)
        root = dataset_dir if dataset_dir is not None else default_dataset_dir()
        dedupe = load_dedupe_dataset(root / "dedupe.json")
        report["dedupe_pairs"] = len(dedupe.pairs)
        report["dedupe_quality_status"] = "NOT_RUN"
        return report
    except DatasetError:
        raise
    except (KeyError, IndexError, TypeError, AttributeError, ValueError, OSError):
        raise DatasetError("Malformed dataset: check required fields, types and spans") from None


def _validate_datasets(dataset_dir: Path | None) -> dict[str, Any]:
    """Check fixture structure, source spans and independently computed answers."""
    root = dataset_dir if dataset_dir is not None else default_dataset_dir()
    documents = {
        name: json.loads((root / f"{name}.json").read_text(encoding="utf-8"))
        for name in ("records", "questions", "postings")
    }
    _check_structure(documents)
    for document in documents.values():
        _provenance(document)
        _require(document["version"] == "1.0", "Unsupported dataset version")
    records = documents["records"]
    tables = ("companies", "jobs", "evidence", "applications", "connections")
    all_ids: set[str] = set()
    for table in tables:
        _unique(records[table])
        for record in records[table]:
            _require(record["id"] not in all_ids, "Cross-table duplicate identifier")
            all_ids.add(record["id"])
    company_ids = {item["id"] for item in records["companies"]}
    job_ids = {item["id"] for item in records["jobs"]}
    for company in records["companies"]:
        _safe_url(company["url"])
    for item in records["jobs"] + records["connections"]:
        _require(item["company_id"] in company_ids, "Missing company reference")
    for application in records["applications"]:
        _require(application["job_id"] in job_ids, "Missing job reference")
        _require(
            application["status"]
            in {"interview", "received", "rejection", "offer", "assessment", "other"},
            "Invalid application status",
        )
        _require(application["mode"] in {"manual", "assisted", "auto"}, "Invalid application mode")
    for job in records["jobs"]:
        _require(job["status"] in {"open", "closed"}, "Invalid job status")
        _require(job["remote"] in {"remote", "hybrid", "onsite", "unknown"}, "Invalid remote type")
    questions = documents["questions"]["items"]
    postings = documents["postings"]["items"]
    _require(len(questions) == 30 and len(postings) == 20, "Expected M0 fixture counts: 30 and 20")
    allowed_tools = {
        "search_jobs",
        "get_job",
        "list_applications",
        "get_evidence",
        "find_referrals",
        "explain_match",
        "skill_gaps",
        "draft_document",
        "prepare_application",
    }
    groups: dict[str, str] = {}
    texts: dict[str, str] = {}
    for items in (questions, postings):
        _unique(items)
        for item in items:
            _provenance(item)
            _require(item["split"] in {"train", "development", "test"}, "Unknown split")
            group = item["group_id"]
            _require(groups.get(group, item["split"]) == item["split"], "Group crosses splits")
            groups[group] = item["split"]
    tools_by_operation = {
        "jobs": ["search_jobs"],
        "job_field": ["get_job"],
        "applications": ["list_applications"],
        "connections": ["find_referrals"],
        "evidence": ["get_evidence"],
        "supported_claim": ["get_evidence"],
        "missing_skills": ["explain_match"],
        "legal_answer": ["prepare_application"],
        "policy": [],
    }
    for question in questions:
        _require(set(question["expected_tools"]) <= allowed_tools, "Unknown expected tool")
        _require(set(question["references"]) <= all_ids, "Unknown answer citation")
        try:
            answer = _compute(question["reference"], records)
        except (KeyError, StopIteration, TypeError):
            raise DatasetError("Invalid relational reference") from None
        _require(answer == question["expected_answer"], "Reference answer mismatch")
        _require(
            question["expected_tools"] == tools_by_operation[question["reference"]["operation"]],
            "Tools do not match reference operation",
        )
        if isinstance(answer, list):
            required_citations = set(answer) & all_ids
            _require(required_citations <= set(question["references"]), "Missing answer citations")
    fields = {
        "title",
        "seniority",
        "location",
        "remote_type",
        "years_experience",
        "must_have_skill",
        "nice_to_have_skill",
        "salary",
        "visa_sponsorship",
    }
    enums = {
        "seniority": {"junior", "intermediate", "senior", "unknown"},
        "remote_type": {"remote", "hybrid", "onsite", "unknown"},
        "visa_sponsorship": {"yes", "no", "unknown"},
    }
    for posting in postings:
        _safe_url(posting["url"])
        text = posting["text"]
        _require(
            texts.get(text, posting["split"]) == posting["split"], "Duplicate text crosses splits"
        )
        texts[text] = posting["split"]
        labels = posting["labels"]
        _require(len({label["field"] for label in labels}) == len(labels), "Duplicate field label")
        _require(
            fields - {"salary"} <= {label["field"] for label in labels}, "Missing extraction label"
        )
        for label in labels:
            field = label["field"]
            _require(field in fields, "Unknown extraction field")
            if field in enums:
                _require(label["value"] in enums[field], f"Invalid {field} enum")
            if label["span"] is None:
                _require(label["value"] == "unknown", "Only unknown values may lack spans")
                continue
            span = Span.model_validate(label["span"])
            _require(0 <= span.start < span.end <= len(text), "Invalid Unicode offsets")
            _require(text[span.start : span.end] == span.quote, "Span quote mismatch")
            if field != "visa_sponsorship":
                _require(span.quote == label["value"], "Label does not match its span")
            else:
                expected_quote = {"yes": "Sponsorship is available.", "no": "No visa sponsorship."}
                _require(expected_quote.get(label["value"]) == span.quote, "Visa evidence mismatch")
    return {
        "dataset_version": "1.0",
        "validation_status": "PASS",
        "provenance": "synthetic",
        "agent_questions": len(questions),
        "extraction_postings": len(postings),
        "model_quality_status": "NOT_RUN",
        "human_review_status": "NOT_REVIEWED",
    }
