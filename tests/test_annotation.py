"""Verify blind review export using synthetic SQLite source snapshots only."""

import hashlib
import json
import sqlite3
from datetime import UTC, datetime

import pytest

from jobcopilot.db.database import migrate_database
from jobcopilot.evaluation.annotation import AnnotationPreparationError, prepare_extraction_review
from jobcopilot.ingest.repository import ingest_postings
from jobcopilot.sources.models import RawPosting


def synthetic_database(companies: tuple[int, ...] = (4, 2, 1)) -> sqlite3.Connection:
    connection = sqlite3.connect(":memory:")
    connection.execute("PRAGMA foreign_keys = ON")
    migrate_database(connection)
    postings = []
    for company_index, size in enumerate(companies):
        company = f"Synthetic Company {company_index}"
        for index in range(size):
            postings.append(
                RawPosting(
                    source="paste",
                    source_id=f"company-{company_index}-posting-{index}",
                    url=f"https://example.org/company-{company_index}/posting-{index}",
                    fetched_at=datetime(2026, 1, 1, tzinfo=UTC),
                    title=f"Synthetic role {index}",
                    company=company,
                    description_text=f"  Montréal 🤖\nPython & SQL {company_index}-{index}\n  ",
                    payload_json=json.dumps(
                        {"synthetic": True, "company": company, "index": index}
                    ),
                )
            )
    ingest_postings(connection, postings)
    return connection


def test_round_robin_selection_is_reproducible_and_company_diverse() -> None:
    with synthetic_database() as connection:
        first = prepare_extraction_review(connection, count=5)
        second = prepare_extraction_review(connection, count=5)
        assert first == second
        assert first["status"] == "DRAFT_NOT_FOR_SCORING"
        assert first["count"] == 5 and first["company_count"] == 3
        items = first["items"]
        assert isinstance(items, list)
        assert [item["company"] for item in items] == [
            "Synthetic Company 0",
            "Synthetic Company 1",
            "Synthetic Company 2",
            "Synthetic Company 0",
            "Synthetic Company 1",
        ]
        assert items[0]["company_group_id"] == items[3]["company_group_id"]
        assert items[1]["company_group_id"] != items[0]["company_group_id"]
        assert first["split_review_status"] == "NOT_REVIEWED"
        assert all(item["split"] == "UNASSIGNED" for item in items)


def test_packet_retains_exact_unicode_text_and_raw_source_provenance() -> None:
    with synthetic_database((1,)) as connection:
        packet = prepare_extraction_review(connection, 1)
        items = packet["items"]
        assert isinstance(items, list)
        item = items[0]
        row = connection.execute(
            "SELECT id, source, source_id, url, content_hash, payload_json FROM raw_postings"
        ).fetchone()
        original = json.loads(row[5])["description_text"]
        assert item["source_text"] == original
        assert original.startswith("  Montréal 🤖\n") and original.endswith("\n  ")
        assert item["source_text_sha256"] == hashlib.sha256(original.encode("utf-8")).hexdigest()
        assert item["raw_snapshot_id"] == row[0]
        assert item["source"] == row[1] and item["source_id"] == row[2]
        assert item["source_url"] == row[3]
        assert item["raw_snapshot_content_hash"] == row[4]
        assert item["labels"] == dict.fromkeys(
            [
                "title",
                "seniority",
                "locations",
                "remote_type",
                "visa_sponsorship",
                "years_experience",
                "must_have_skills",
                "nice_to_have_skills",
                "salary",
            ]
        )
        assert item["reviewer_id"] is None and item["reviewed_at"] is None
        assert item["annotation_provenance"] is None
        assert item["review_status"] == "NOT_REVIEWED"
        assert item["field_notes"] == {}


def test_exporter_cannot_read_predictions_existing_labels_or_other_private_tables() -> None:
    with synthetic_database() as connection:
        connection.execute(
            "INSERT INTO job_fields "
            "(job_id, field, value, span_start, span_end, extractor_version) "
            "VALUES (1, 'seniority', 'PREDICTION_MUST_NOT_APPEAR', 0, 1, 'synthetic')"
        )
        connection.execute(
            "INSERT INTO user_labels VALUES (1, 'interested', 'OWNER_LABEL_SECRET', '2026')"
        )
        forbidden = {
            "job_fields",
            "job_skills",
            "skills",
            "user_labels",
            "evidence",
            "emails",
            "agent_runs",
            "tool_calls",
        }
        reads: set[str] = set()

        def authorize(
            action: int,
            table: str | None,
            column: str | None,
            database: str | None,
            trigger: str | None,
        ) -> int:
            if action == sqlite3.SQLITE_READ:
                assert table is not None
                reads.add(table)
                if table in forbidden:
                    return sqlite3.SQLITE_DENY
                if table == "jobs" and column in {"remote_type", "title", "location"}:
                    return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK

        connection.set_authorizer(authorize)
        packet = prepare_extraction_review(connection, 3)
        serialized = json.dumps(packet)
        assert "PREDICTION_MUST_NOT_APPEAR" not in serialized
        assert "OWNER_LABEL_SECRET" not in serialized
        assert reads == {"jobs", "companies", "job_sources", "raw_postings"}


def test_export_is_read_only_and_does_not_commit_caller_changes() -> None:
    with synthetic_database() as connection:
        connection.execute("UPDATE jobs SET remote_type = 'synthetic-prediction' WHERE id = 1")
        assert connection.in_transaction
        before = connection.total_changes
        prepare_extraction_review(connection, 2)
        assert connection.total_changes == before
        assert connection.in_transaction
        connection.rollback()
        assert connection.execute("SELECT remote_type FROM jobs WHERE id=1").fetchone()[0] is None


def test_latest_matching_snapshot_is_selected_instead_of_obsolete_text() -> None:
    with synthetic_database((1,)) as connection:
        posting = RawPosting(
            source="paste",
            source_id="company-0-posting-0",
            url="https://example.org/company-0/posting-0",
            fetched_at=datetime(2026, 1, 2, tzinfo=UTC),
            title="Synthetic role 0",
            company="Synthetic Company 0",
            description_text="Updated Montréal 🤖",
            payload_json='{"synthetic":true}',
        )
        ingest_postings(connection, [posting])
        packet = prepare_extraction_review(connection, 1)
        items = packet["items"]
        assert isinstance(items, list)
        assert items[0]["source_text"] == "Updated Montréal 🤖"
        assert items[0]["raw_snapshot_id"] == 2
        assert items[0]["snapshot_fetched_at"] == posting.fetched_at.isoformat()


@pytest.mark.parametrize("count", [0, -1, True, 1.5, "1", None, 1001])
def test_invalid_count_is_rejected(count: object) -> None:
    with synthetic_database() as connection, pytest.raises(AnnotationPreparationError):
        prepare_extraction_review(connection, count)  # type: ignore[arg-type]


def test_insufficient_jobs_is_explicit_including_empty_database() -> None:
    with (
        synthetic_database((1,)) as connection,
        pytest.raises(AnnotationPreparationError, match="Insufficient"),
    ):
        prepare_extraction_review(connection, 2)
    with (
        synthetic_database(()) as connection,
        pytest.raises(AnnotationPreparationError, match="Insufficient"),
    ):
        prepare_extraction_review(connection, 1)


@pytest.mark.parametrize(
    "change",
    [
        {"version": 2},
        {"description_text": "tampered"},
        {"source_id": "tampered"},
        {"url": "https://example.org/tampered"},
        {"fetched_at": "2020-01-01T00:00:00+00:00"},
    ],
)
def test_tampered_snapshot_envelope_is_rejected_without_leaking_text(
    change: dict[str, object],
) -> None:
    with synthetic_database((1,)) as connection:
        raw = connection.execute("SELECT payload_json FROM raw_postings WHERE id=1").fetchone()[0]
        envelope = json.loads(raw) | change
        connection.execute(
            "UPDATE raw_postings SET payload_json=? WHERE id=1", (json.dumps(envelope),)
        )
        with pytest.raises(AnnotationPreparationError) as error:
            prepare_extraction_review(connection, 1)
        assert "tampered" not in str(error.value)


def test_current_text_without_a_matching_snapshot_is_rejected() -> None:
    with synthetic_database((1,)) as connection:
        connection.execute("UPDATE jobs SET description_text='unbacked current text'")
        with pytest.raises(AnnotationPreparationError, match="matching immutable"):
            prepare_extraction_review(connection, 1)


def test_changed_source_hash_is_rejected() -> None:
    with synthetic_database((1,)) as connection:
        connection.execute("UPDATE raw_postings SET content_hash=?", ("b" * 64,))
        with pytest.raises(AnnotationPreparationError, match="provenance"):
            prepare_extraction_review(connection, 1)


def test_missing_schema_has_a_clean_error() -> None:
    with (
        sqlite3.connect(":memory:") as connection,
        pytest.raises(AnnotationPreparationError, match="unavailable"),
    ):
        prepare_extraction_review(connection, 1)


def test_default_packet_has_sixty_blank_records() -> None:
    with synthetic_database((20, 20, 20, 20)) as connection:
        packet = prepare_extraction_review(connection)
        assert packet["count"] == 60
        assert packet["company_count"] == 4
        items = packet["items"]
        assert isinstance(items, list)
        assert len({item["item_id"] for item in items}) == 60
        assert all(item["review_status"] == "NOT_REVIEWED" for item in items)


def test_explicit_cohort_is_filtered_before_round_robin_selection() -> None:
    with synthetic_database() as connection:
        subset = [2, 3, 5, 7]
        packet = prepare_extraction_review(connection, 3, job_ids=subset)
        items = packet["items"]
        assert isinstance(items, list)
        assert [item["job_id"] for item in items] == [2, 5, 7]
        assert packet["selection_filter"] == {
            "mode": "explicit_job_ids",
            "requested_job_ids": subset,
            "source_backed_candidate_count": 4,
        }
        assert prepare_extraction_review(connection, 3, job_ids=list(reversed(subset))) == packet
        assert prepare_extraction_review(connection, 3, job_ids=set(subset)) == packet
        assert all(item["review_status"] == "NOT_REVIEWED" for item in items)
        assert all(item["labels"]["title"] is None for item in items)


@pytest.mark.parametrize(
    "job_ids",
    [
        [0],
        [-1],
        [True],
        [1.5],
        ["1"],
        [1, 1],
        [1, None],
        [2**63],
        "1",
        1,
    ],
)
def test_invalid_cohort_ids_fail_before_database_reads(job_ids: object) -> None:
    with synthetic_database() as connection:
        statements: list[str] = []
        connection.set_trace_callback(statements.append)
        with pytest.raises(AnnotationPreparationError, match="Job IDs"):
            prepare_extraction_review(connection, 1, job_ids=job_ids)  # type: ignore[arg-type]
        assert not statements


def test_unknown_or_unbacked_cohort_id_is_rejected() -> None:
    with synthetic_database() as connection:
        with pytest.raises(AnnotationPreparationError, match="source-backed"):
            prepare_extraction_review(connection, 1, job_ids=[1, 999])
        connection.execute("DELETE FROM job_sources WHERE job_id=2")
        with pytest.raises(AnnotationPreparationError, match="source-backed"):
            prepare_extraction_review(connection, 1, job_ids=[1, 2])


def test_empty_or_too_small_cohort_never_uses_other_jobs_to_fill_quota() -> None:
    with synthetic_database() as connection:
        with pytest.raises(AnnotationPreparationError, match="Insufficient"):
            prepare_extraction_review(connection, 2, job_ids=[1])
        with pytest.raises(AnnotationPreparationError, match="Insufficient"):
            prepare_extraction_review(connection, 1, job_ids=[])


def test_cohort_query_does_not_read_unselected_source_material_or_predictions() -> None:
    with synthetic_database() as connection:
        connection.execute(
            "UPDATE raw_postings SET payload_json='OUTSIDE_COHORT_SECRET' WHERE id<>2"
        )
        statements: list[str] = []
        connection.set_trace_callback(statements.append)
        packet = prepare_extraction_review(connection, 1, job_ids=[2])
        assert len(statements) == 1
        assert "WHERE j.id IN (2)" in statements[0]
        assert "job_fields" not in statements[0] and "user_labels" not in statements[0]
        assert "OUTSIDE_COHORT_SECRET" not in json.dumps(packet)
        items = packet["items"]
        assert isinstance(items, list)
        assert items[0]["job_id"] == 2


def test_unfiltered_selection_metadata_makes_no_eligibility_claim() -> None:
    with synthetic_database() as connection:
        packet = prepare_extraction_review(connection, 1)
        assert packet["selection_filter"] == {
            "mode": "all_source_backed_jobs",
            "requested_job_ids": None,
            "source_backed_candidate_count": 7,
        }
