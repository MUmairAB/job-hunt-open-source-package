"""Expose conservative local ingestion and read-only job search."""

from jobcopilot.ingest.repository import (
    IngestionError,
    IngestionSummary,
    JobRecord,
    ingest_postings,
    search_jobs,
)

__all__ = ["IngestionError", "IngestionSummary", "JobRecord", "ingest_postings", "search_jobs"]
