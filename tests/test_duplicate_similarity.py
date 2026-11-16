"""Check fresh synthetic description proposals without model or dataset access."""

import json
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from jobcopilot.db import connect_database, migrate_database
from jobcopilot.ingest.repository import ingest_postings
from jobcopilot.ingest.similarity import (
    DescriptionCandidate,
    SimilarityScanError,
    current_similarity_fingerprint,
    load_similarity_records,
    scan_description_candidates,
)
from jobcopilot.llm.embeddings import Embedding, EmbeddingModel, OllamaEmbedder
from jobcopilot.match.similarity import EmbeddingCache
from jobcopilot.sources import import_pasted_text


class FakeEmbedder(OllamaEmbedder):
    def __init__(self) -> None:
        self.model = EmbeddingModel("synthetic-embedding:v1", "a" * 64, "nomic-bert", 8192, 2)
        self.inputs: list[str] = []
        self.after_embed: Any = None

    def describe(self) -> EmbeddingModel:
        return self.model

    @property
    def context(self) -> int:
        return 8192

    def embed_all(self, texts: Any, expected_digest: str | None = None) -> list[Embedding]:
        assert expected_digest == self.model.digest
        self.inputs.extend(texts)
        if self.after_embed is not None:
            self.after_embed()
        return [Embedding((1.0, 0.0), 12, False) for _ in texts]


@pytest.fixture
def database(tmp_path: Path) -> Any:
    with closing(connect_database(tmp_path / "jobs.sqlite3")) as connection:
        migrate_database(connection)
        for index, (company, text) in enumerate(
            [
                ("Synthetic Company", "Build Python services."),
                ("Synthetic Company", "Implement Python applications."),
                ("Other Employer", "Build Python services."),
            ],
            1,
        ):
            ingest_postings(
                connection,
                [
                    import_pasted_text(
                        text,
                        url=f"https://jobs.example/{index}",
                        title=f"Engineer {index}",
                        company=company,
                        location="Toronto",
                        fetched_at=datetime(2026, 1, 1, tzinfo=UTC),
                    )
                ],
            )
        yield connection


def test_scan_blocks_employers_and_preserves_model_content_provenance(
    database: sqlite3.Connection,
    tmp_path: Path,
) -> None:
    embedder = FakeEmbedder()
    cache = EmbeddingCache(tmp_path / "embeddings.sqlite3")
    before = database.total_changes
    result = scan_description_candidates(database, embedder, cache)
    assert (result.jobs_scanned, result.pairs_considered, result.pairs_scored) == (3, 1, 1)
    assert result.pairs_vetoed == 0 and len(result.proposals) == 1
    proposal = result.proposals[0]
    assert (proposal.job_id, proposal.other_job_id) == (1, 2)
    assert proposal.score == pytest.approx(1)
    assert proposal.model_revision == "a" * 64 and proposal.embedding_context == 8192
    assert proposal.left_fingerprint == current_similarity_fingerprint(database, 1)
    assert proposal.right_fingerprint == current_similarity_fingerprint(database, 2)
    assert result.threshold_status == "UNMEASURED"
    assert embedder.inputs == [
        "search_document: Build Python services.",
        "search_document: Implement Python applications.",
    ]
    assert database.total_changes == before
    assert not database.in_transaction
    repeat = scan_description_candidates(database, embedder, cache)
    assert repeat == result
    assert len(embedder.inputs) == 2


def test_provider_conflicts_veto_without_embedding(
    database: sqlite3.Connection, tmp_path: Path
) -> None:
    database.execute("UPDATE raw_postings SET source='greenhouse'")
    database.commit()
    embedder = FakeEmbedder()
    result = scan_description_candidates(database, embedder, EmbeddingCache(tmp_path / "cache"))
    assert result.proposals == ()
    assert result.pairs_vetoed == 1 and result.model_revision is None
    assert embedder.inputs == []


def test_employer_requisition_conflicts_veto_cross_provider_sources(
    database: sqlite3.Connection,
    tmp_path: Path,
) -> None:
    # Two board sources are permitted to provide separate employer requisitions.
    for raw_id, requisition in ((1, "REQ-100"), (2, "REQ-200")):
        raw = database.execute(
            "SELECT payload_json FROM raw_postings WHERE id=?", (raw_id,)
        ).fetchone()
        payload = json.loads(raw[0])
        payload["original_payload_json"] = json.dumps({"requisition_id": requisition})
        database.execute(
            "UPDATE raw_postings SET source='greenhouse', source_id=?, payload_json=? WHERE id=?",
            (f"board-{raw_id}", json.dumps(payload), raw_id),
        )
    database.commit()
    result = scan_description_candidates(
        database, FakeEmbedder(), EmbeddingCache(tmp_path / "cache")
    )
    assert result.proposals == () and result.pairs_vetoed == 1


@pytest.mark.parametrize("options", [{"max_jobs": 2}, {"max_pairs": 1, "job_ids": [1, 2, 3]}])
def test_job_budget_fails_closed_before_model(
    database: sqlite3.Connection,
    tmp_path: Path,
    options: dict[str, Any],
) -> None:
    if "max_pairs" in options:
        database.execute("UPDATE jobs SET company_id=(SELECT company_id FROM jobs WHERE id=1)")
        database.commit()
    embedder = FakeEmbedder()
    with pytest.raises(SimilarityScanError, match="limit"):
        scan_description_candidates(
            database, embedder, EmbeddingCache(tmp_path / "cache"), **options
        )
    assert embedder.inputs == []


def test_explicit_bounded_selection_and_missing_ids(
    database: sqlite3.Connection, tmp_path: Path
) -> None:
    result = scan_description_candidates(
        database, FakeEmbedder(), EmbeddingCache(tmp_path / "cache"), job_ids=[2, 1], max_jobs=2
    )
    assert result.jobs_scanned == 2 and len(result.proposals) == 1
    for job_ids in ([1, 999], [1, 1], [], [True]):
        with pytest.raises(SimilarityScanError):
            scan_description_candidates(
                database, FakeEmbedder(), EmbeddingCache(tmp_path / "cache"), job_ids=job_ids
            )


def test_changed_model_digest_discards_all_proposals(
    database: sqlite3.Connection, tmp_path: Path
) -> None:
    embedder = FakeEmbedder()
    embedder.after_embed = lambda: setattr(
        embedder, "model", EmbeddingModel("synthetic-embedding:v1", "b" * 64, "nomic-bert", 8192, 2)
    )
    with pytest.raises(SimilarityScanError, match="changed"):
        scan_description_candidates(database, embedder, EmbeddingCache(tmp_path / "cache"))


def test_changed_source_discards_all_proposals(
    database: sqlite3.Connection, tmp_path: Path
) -> None:
    embedder = FakeEmbedder()

    def change_source() -> None:
        database.execute("UPDATE jobs SET description_text='Changed source' WHERE id=1")
        database.commit()

    embedder.after_embed = change_source
    with pytest.raises(SimilarityScanError, match="changed"):
        scan_description_candidates(database, embedder, EmbeddingCache(tmp_path / "cache"))


class InvalidCache(EmbeddingCache):
    def __init__(self, embedding: Embedding) -> None:
        self.embedding = embedding

    def embed(self, embedder: Any, texts: Any, expected_digest: Any = None) -> list[Embedding]:
        return [self.embedding for _ in texts]


@pytest.mark.parametrize(
    "embedding",
    [
        Embedding((float("nan"), 0.0), 1, False),
        Embedding((float("inf"), 0.0), 1, False),
        Embedding((0.0, 0.0), 1, False),
        Embedding((True, 0.0), 1, False),
        Embedding((1.0,), 1, False),
        Embedding((1.0, 0.0), 8191, True),
        Embedding((1.0, 0.0), True, False),
    ],
)
def test_invalid_cached_vectors_and_truncation_fail_closed(
    database: sqlite3.Connection,
    embedding: Embedding,
) -> None:
    with pytest.raises(SimilarityScanError, match="embedding failed"):
        scan_description_candidates(database, FakeEmbedder(), InvalidCache(embedding))


@pytest.mark.parametrize(
    "options",
    [
        {"threshold": True},
        {"threshold": float("nan")},
        {"threshold": 1.01},
        {"max_jobs": True},
        {"max_jobs": 5001},
        {"max_pairs": 0},
        {"max_pairs": True},
    ],
)
def test_invalid_scan_limits_fail_without_cache_or_model(
    database: sqlite3.Connection,
    options: dict[str, Any],
    tmp_path: Path,
) -> None:
    embedder = FakeEmbedder()
    with pytest.raises(SimilarityScanError):
        scan_description_candidates(
            database, embedder, EmbeddingCache(tmp_path / "unused"), **options
        )
    assert not (tmp_path / "unused").exists() and embedder.inputs == []


def test_snapshot_helpers_change_with_source_identity_and_preserve_outer_transaction(
    database: sqlite3.Connection,
    tmp_path: Path,
) -> None:
    before = current_similarity_fingerprint(database, 1)
    assert load_similarity_records(database, 1)[0].source == "paste"
    database.execute("BEGIN")
    database.execute("UPDATE raw_postings SET content_hash='new identity evidence' WHERE id=1")
    assert current_similarity_fingerprint(database, 1) != before
    scan_description_candidates(database, FakeEmbedder(), EmbeddingCache(tmp_path / "cache"))
    assert database.in_transaction
    database.rollback()
    assert current_similarity_fingerprint(database, 1) == before


def test_proposal_boundary_rejects_invalid_scores_and_unordered_pairs() -> None:
    values = dict(
        job_id=1,
        other_job_id=2,
        left_fingerprint="a" * 64,
        right_fingerprint="b" * 64,
        score=0.96,
        threshold=0.95,
        model_name="synthetic",
        model_revision="c" * 64,
        embedding_context=8192,
    )
    for changes in (
        {"score": 0.94},
        {"score": True},
        {"other_job_id": 1},
        {"embedding_context": True},
        {"model_revision": "unknown"},
    ):
        with pytest.raises(ValidationError):
            DescriptionCandidate(**(values | changes))


def test_mutating_source_payload_without_rehashing_still_changes_fingerprint(
    database: sqlite3.Connection,
) -> None:
    before = current_similarity_fingerprint(database, 1)
    value = json.loads(
        database.execute("SELECT payload_json FROM raw_postings WHERE id=1").fetchone()[0]
    )
    value["original_payload_json"] = '{"requisition_id":"CHANGED-123"}'
    database.execute("UPDATE raw_postings SET payload_json=? WHERE id=1", (json.dumps(value),))
    database.commit()
    assert current_similarity_fingerprint(database, 1) != before


def test_cache_failure_is_redacted(database: sqlite3.Connection) -> None:
    class FailedCache(EmbeddingCache):
        def __init__(self) -> None:
            pass

        def embed(self, embedder: Any, texts: Any, expected_digest: Any = None) -> list[Embedding]:
            raise RuntimeError("PRIVATE SOURCE DESCRIPTION")

    with pytest.raises(SimilarityScanError) as error:
        scan_description_candidates(database, FakeEmbedder(), FailedCache())
    assert "PRIVATE" not in str(error.value)
    assert error.value.__cause__ is None


def test_low_similarity_does_not_emit_text_only_candidates(database: sqlite3.Connection) -> None:
    class DifferentCache(InvalidCache):
        def __init__(self) -> None:
            pass

        def embed(self, embedder: Any, texts: Any, expected_digest: Any = None) -> list[Embedding]:
            return [Embedding((1.0, 0.0), 1, False), Embedding((0.0, 1.0), 1, False)]

    result = scan_description_candidates(database, FakeEmbedder(), DifferentCache())
    assert result.proposals == () and result.pairs_scored == 1


def test_job_without_source_links_is_refused(database: sqlite3.Connection, tmp_path: Path) -> None:
    database.execute("DELETE FROM job_sources WHERE job_id=1")
    database.commit()
    with pytest.raises(SimilarityScanError, match="source provenance"):
        scan_description_candidates(database, FakeEmbedder(), EmbeddingCache(tmp_path / "cache"))


def test_no_employer_pairs_does_not_touch_model_or_cache(
    database: sqlite3.Connection, tmp_path: Path
) -> None:
    embedder = FakeEmbedder()
    result = scan_description_candidates(
        database, embedder, EmbeddingCache(tmp_path / "cache"), job_ids=[1, 3]
    )
    assert result.pairs_considered == 0 and result.proposals == ()
    assert result.model_revision is None
    assert not (tmp_path / "cache").exists() and embedder.inputs == []
