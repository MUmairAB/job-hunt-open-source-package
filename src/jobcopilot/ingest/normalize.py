"""Normalize display facts and conservatively canonicalize posting references."""

import unicodedata
from urllib.parse import unquote_plus, urlsplit, urlunsplit

from jobcopilot.sources.models import validate_reference_url

TRACKING_PARAMETERS = frozenset(
    {"utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content", "gclid", "fbclid"}
)


def normalize_text(value: str) -> str:
    """Normalize Unicode and repeated whitespace without changing word case."""
    return " ".join(unicodedata.normalize("NFC", value).split())


def normalize_company_name(value: str) -> str:
    """Build an exact name key without removing meaningful company words."""
    return normalize_text(value).casefold()


def canonicalize_url(value: str) -> str:
    """Remove only known tracking keys, preserving requisition paths and queries.

    Keep fragments, parameter order, duplicate parameters and trailing slashes;
    these may identify distinct resources. Preserve query values byte-for-byte;
    decode only keys to identify tracking parameters. Never fetch the URL.
    """
    validate_reference_url(value)
    parsed = urlsplit(value)
    hostname = parsed.hostname
    assert hostname is not None
    host = hostname.lower()
    if ":" in host:
        host = f"[{host}]"
    netloc = host if parsed.port in {None, 443} else f"{host}:{parsed.port}"
    segments: list[str] = []
    for segment in parsed.query.split("&"):
        raw_key = segment.partition("=")[0]
        try:
            key = unquote_plus(raw_key, encoding="utf-8", errors="strict")
        except UnicodeError:
            segments.append(segment)
            continue
        if key.casefold() not in TRACKING_PARAMETERS:
            segments.append(segment)
    query = "&".join(segments)
    return urlunsplit(("https", netloc, parsed.path, query, parsed.fragment))
