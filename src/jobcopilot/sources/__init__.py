"""Expose source records and offline pasted-text ingestion."""

from jobcopilot.sources.models import RawPosting
from jobcopilot.sources.paste import import_pasted_text

__all__ = ["RawPosting", "import_pasted_text"]
