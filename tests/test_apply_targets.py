"""Exercise source-bound target resolution without external requests."""

import json
import sqlite3
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from jobcopilot.apply.targets import ApplyTargetError, resolve_apply_target
from jobcopilot.db.database import connect_database, migrate_database
from jobcopilot.ingest import ingest_postings
from jobcopilot.sources.boards import parse_ashby, parse_greenhouse, parse_lever
from jobcopilot.sources.models import RawPosting

DATASET = json.loads(
    (Path(__file__).parents[1] / "eval/datasets/apply-targets.json").read_text(encoding="utf-8")
)
NOW = datetime(2026, 11, 27, tzinfo=UTC)
NEXT_DAY = NOW + timedelta(days=1)


@pytest.fixture
def database(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    connection = connect_database(tmp_path / "synthetic.sqlite")
    migrate_database(connection)
    try:
        yield connection
    finally:
        connection.close()


def _posting(source: str, scenario: str = "baseline") -> tuple[RawPosting, str]:
    baseline = DATASET["baselines"][source]
    board = baseline["board"]
    posting_id = baseline["provider_id"]
    job_url, apply_url = baseline["job_url"], baseline["expected_url"]
    if scenario == "greenhouse_modern":
        job_url = apply_url = job_url.replace("boards.greenhouse.io", "job-boards.greenhouse.io")
    if scenario in {"greenhouse_query", "greenhouse_query_conflict"}:
        query_id = posting_id if scenario == "greenhouse_query" else "987000002"
        job_url = apply_url = f"{job_url}?gh_jid={query_id}&utm_source=synthetic"
    if scenario == "lever_eu":
        job_url = job_url.replace("jobs.lever.co", "jobs.eu.lever.co")
        apply_url = apply_url.replace("jobs.lever.co", "jobs.eu.lever.co")

    context = (board, "Example Synthetic Employer", NOW)
    title, description = "Synthetic Test Engineer", "Synthetic test description."
    if source == "greenhouse":
        payload = {
            "id": int(posting_id),
            "absolute_url": job_url,
            "title": title,
            "content": f"<p>{description}</p>",
        }
        postings = parse_greenhouse({"jobs": [payload]}, *context)
    elif source == "lever":
        payload = {
            "id": posting_id,
            "hostedUrl": job_url,
            "applyUrl": apply_url,
            "text": title,
            "description": f"<p>{description}</p>",
        }
        postings = parse_lever([payload], *context)
    else:
        payload = {
            "jobUrl": job_url,
            "applyUrl": apply_url,
            "isListed": True,
            "title": title,
            "descriptionHtml": f"<p>{description}</p>",
        }
        postings = parse_ashby({"jobs": [payload]}, *context)
    return postings[0], apply_url


def _revision(posting: RawPosting, fetched_at: datetime, **changes: Any) -> RawPosting:
    updated = posting.model_dump()
    payload = posting.payload | changes
    if payload.get("applyUrl") is None:
        payload.pop("applyUrl", None)
    updated.update(fetched_at=fetched_at, payload_json=json.dumps(payload))
    return RawPosting.model_validate(updated)


def _record(database: sqlite3.Connection) -> sqlite3.Row:
    return database.execute("SELECT * FROM raw_postings ORDER BY id LIMIT 1").fetchone()


def _edit_record(
    database: sqlite3.Connection,
    *,
    fields: dict[str, Any] | None = None,
    original: dict[str, Any] | None = None,
    envelope: dict[str, Any] | None = None,
    append: bool = False,
) -> None:
    record = _record(database)
    current = dict(record) | (fields or {})
    context = json.loads(record["payload_json"])
    if original is not None:
        payload = json.loads(context["original_payload_json"]) | original
        context["original_payload_json"] = json.dumps(payload)
    for name in ("source", "source_id", "url", "fetched_at"):
        context[name] = current[name]
    context.update(envelope or {})
    values = (
        current["source"],
        current["source_id"],
        current["url"],
        current["fetched_at"],
        current.get("override_json", json.dumps(context)),
    )
    if append:
        inserted = database.execute(
            "INSERT INTO raw_postings (source, source_id, url, fetched_at, payload_json, "
            "content_hash) VALUES (?, ?, ?, ?, ?, 'synthetic revised record')",
            values,
        )
        database.execute(
            "INSERT INTO job_sources (job_id, raw_posting_id) VALUES (1, ?)",
            (inserted.lastrowid,),
        )
    else:
        database.execute(
            "UPDATE raw_postings SET source=?, source_id=?, url=?, fetched_at=?, payload_json=? "
            "WHERE id=?",
            (*values, record["id"]),
        )


def _link_other_job(database: sqlite3.Connection) -> None:
    database.execute(
        "INSERT INTO jobs (company_id, title, url_canonical, description_text, first_seen, "
        "last_seen) SELECT company_id, 'Another Synthetic Role', "
        "'https://example.invalid/other-synthetic-job', description_text, first_seen, last_seen "
        "FROM jobs WHERE id=1"
    )
    database.execute("INSERT INTO job_sources (job_id, raw_posting_id) VALUES (2, 1)")


def _apply_scenario(
    database: sqlite3.Connection,
    posting: RawPosting,
    apply_url: str,
    scenario: str,
) -> str:
    assert posting.url is not None
    if scenario in {"latest_timestamp", "latest_row_id"}:
        expected = apply_url.replace("utm_source=synthetic", "utm_source=newer-synthetic")
        timestamp = NEXT_DAY if scenario == "latest_timestamp" else NOW
        ingest_postings(database, [_revision(posting, timestamp, applyUrl=expected)])
        if scenario == "latest_timestamp":
            late_inserted_older = apply_url.replace(
                "utm_source=synthetic", "utm_source=older-synthetic"
            )
            ingest_postings(database, [_revision(posting, NOW, applyUrl=late_inserted_older)])
        return expected
    if scenario in {"latest_missing_apply", "repeated_immutable_snapshot"}:
        ingest_postings(database, [_revision(posting, NEXT_DAY, applyUrl=None)])
        if scenario == "repeated_immutable_snapshot":
            repeated = _revision(posting, NEXT_DAY + timedelta(days=1))
            summary = ingest_postings(database, [repeated])
            assert summary.raw_inserted == 0 and summary.jobs_updated == 1
        return apply_url

    direct_queries = {
        "closed_job": "UPDATE jobs SET status='closed' WHERE id=1",
        "no_link": "DELETE FROM job_sources WHERE job_id=1",
    }
    if scenario in direct_queries:
        database.execute(direct_queries[scenario])
        return apply_url

    alternate_id = "00000000-0000-4000-8000-000000000077"
    adversarial_urls = {
        "different_tenant": apply_url.replace("/example-synthetic/", "/different-synthetic/"),
        "different_region": apply_url.replace("jobs.lever.co", "jobs.eu.lever.co"),
        "different_posting": apply_url.replace(
            "00000000-0000-4000-8000-000000000022", alternate_id
        ),
        "details_as_application": posting.url,
        "deceptive_host": apply_url.replace("jobs.lever.co", "jobs.lever.co.example.invalid"),
        "linkedin": "https://www.linkedin.com/jobs/synthetic",
        "indeed": "https://uk.indeed.com/jobs/synthetic",
        "http": apply_url.replace("https:", "http:"),
        "redirect_query": f"{apply_url}&next=https://example.invalid/synthetic",
    }
    if scenario in adversarial_urls:
        _edit_record(database, original={"applyUrl": adversarial_urls[scenario]})
        return apply_url

    if scenario == "latest_post_url_changed":
        changed = posting.url.replace("/example-synthetic/", "/different-synthetic/")
        _edit_record(
            database,
            fields={"url": changed, "fetched_at": NEXT_DAY.isoformat()},
            original={"hostedUrl": changed},
            append=True,
        )
    elif scenario == "latest_invalid_json":
        _edit_record(
            database,
            fields={"override_json": "{", "fetched_at": NEXT_DAY.isoformat()},
            append=True,
        )
    elif scenario == "invalid_original_json":
        _edit_record(database, envelope={"original_payload_json": "[]"})
    elif scenario == "duplicate_payload_key":
        duplicated = json.dumps(posting.payload)[:-1] + ', "applyUrl": null}'
        _edit_record(database, envelope={"original_payload_json": duplicated})
    elif scenario == "envelope_conflict":
        _edit_record(database, envelope={"source": "paste"})
    elif scenario == "source_board_conflict":
        _, provider_id = json.loads(posting.source_id)
        source_id = json.dumps(["different-synthetic", provider_id])
        _edit_record(database, fields={"source_id": source_id})
    elif scenario == "payload_id_conflict":
        _edit_record(database, original={"id": alternate_id})
    elif scenario == "source_id_conflict":
        wrong_url = posting.url.rsplit("/", 1)[0] + f"/{alternate_id}"
        source_id = json.dumps(["example-synthetic", wrong_url])
        _edit_record(database, fields={"source_id": source_id})
    elif scenario == "payload_url_conflict":
        _edit_record(database, original={"absolute_url": f"{posting.url}2"})
    elif scenario in {"unlisted", "invalid_visibility"}:
        visibility = False if scenario == "unlisted" else 1
        _edit_record(database, original={"isListed": visibility})
    elif scenario == "paste_only":
        _edit_record(database, fields={"source": "paste"})
    elif scenario == "greenhouse_alias":
        changed = posting.url.replace("boards.greenhouse.io", "job-boards.greenhouse.io")
        _edit_record(
            database,
            fields={"url": changed, "fetched_at": NEXT_DAY.isoformat()},
            original={"absolute_url": changed},
            append=True,
        )
    elif scenario == "different_canonical_link":
        secondary, _ = _posting("ashby")
        ingest_postings(database, [secondary])
        secondary_id = database.execute(
            "SELECT id FROM raw_postings WHERE source='ashby'"
        ).fetchone()[0]
        database.execute("DELETE FROM job_sources WHERE raw_posting_id=?", (secondary_id,))
        database.execute("DELETE FROM jobs WHERE id=2")
        database.execute(
            "INSERT INTO job_sources (job_id, raw_posting_id) VALUES (1, ?)",
            (secondary_id,),
        )
    elif scenario == "identity_on_multiple_jobs":
        _link_other_job(database)
    elif scenario == "duplicate_candidate":
        alternative_format = json.dumps(json.loads(posting.source_id), separators=(",", ":"))
        _edit_record(database, fields={"source_id": alternative_format}, append=True)
    else:
        assert scenario in {
            "baseline",
            "greenhouse_modern",
            "greenhouse_query",
            "greenhouse_query_conflict",
            "lever_eu",
            "unknown_job",
        }
    return apply_url


@pytest.mark.parametrize("case", DATASET["cases"], ids=lambda case: case["id"])
def test_frozen_target_case(database: sqlite3.Connection, case: dict[str, str]) -> None:
    source, scenario, expected = case["source"], case["scenario"], case["expected"]
    posting, apply_url = _posting(source, scenario)
    assert ingest_postings(database, [posting]).jobs_created == 1
    apply_url = _apply_scenario(database, posting, apply_url, scenario)
    database.commit()
    job_id = 42 if scenario == "unknown_job" else 1

    changes = database.total_changes
    if expected == "provider_url":
        assert resolve_apply_target(database, job_id) == apply_url
    else:
        with pytest.raises(ApplyTargetError, match=f"^{expected}$"):
            resolve_apply_target(database, job_id)
    assert not database.in_transaction
    assert database.total_changes == changes


def test_unlinked_newer_observation_blocks_older_link(database: sqlite3.Connection) -> None:
    posting, target_url = _posting("lever")
    ingest_postings(database, [posting])
    assert resolve_apply_target(database, 1) == target_url
    revised = posting.model_dump() | {"fetched_at": NEXT_DAY, "title": None}
    summary = ingest_postings(database, [RawPosting.model_validate(revised)])
    assert summary.raw_inserted == 1 and summary.unnormalized == 1
    assert database.execute("SELECT COUNT(*) FROM job_sources").fetchone()[0] == 1
    with pytest.raises(ApplyTargetError, match="^apply_target_unavailable$"):
        resolve_apply_target(database, 1)


def test_read_only_database_without_named_rows(database: sqlite3.Connection) -> None:
    posting, target_url = _posting("lever")
    ingest_postings(database, [posting])
    database.row_factory = None
    database.execute("PRAGMA query_only = ON")
    assert resolve_apply_target(database, 1) == target_url
