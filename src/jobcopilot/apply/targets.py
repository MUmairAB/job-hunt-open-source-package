"""Resolve hosted application targets from persisted provider observations."""

import json
import sqlite3
from urllib.parse import parse_qsl, urlsplit

from jobcopilot.apply.policy import is_permitted_url
from jobcopilot.ingest.normalize import TRACKING_PARAMETERS, canonicalize_url

_GREENHOUSE_HOSTS = ("boards.greenhouse.io", "job-boards.greenhouse.io")
_LEVER_HOSTS = ("jobs.lever.co", "jobs.eu.lever.co")
_ASHBY_HOSTS = ("jobs.ashbyhq.com",)

# Start with linked source identities and read their newest observations, including
# raw-only observations that failed normalization. Query job and provenance together.
_TARGET_ROWS = """
WITH linked_identities AS (
    SELECT DISTINCT raw.source, raw.source_id
      FROM raw_postings raw JOIN job_sources linked ON linked.raw_posting_id = raw.id
     WHERE linked.job_id = ?1 AND raw.source IN ('greenhouse', 'lever', 'ashby')
), latest AS (
    SELECT raw.id, raw.source, raw.source_id, raw.url, raw.fetched_at, raw.payload_json
      FROM linked_identities ids JOIN raw_postings raw ON raw.id = (
          SELECT observed.id
            FROM raw_postings observed
           WHERE observed.source = ids.source AND observed.source_id = ids.source_id
           ORDER BY observed.fetched_at DESC, observed.id DESC
           LIMIT 1
      )
)
SELECT jobs.url_canonical, jobs.status, latest.source, latest.source_id, latest.url,
       latest.fetched_at, latest.payload_json,
       EXISTS (
           SELECT 1 FROM job_sources link
            WHERE link.job_id = jobs.id AND link.raw_posting_id = latest.id
       ),
       EXISTS (
           SELECT 1 FROM raw_postings other JOIN job_sources link ON link.raw_posting_id = other.id
            WHERE other.source = latest.source AND other.source_id = latest.source_id
              AND link.job_id != jobs.id
       )
  FROM jobs LEFT JOIN latest ON TRUE
 WHERE jobs.id = ?1
"""


class ApplyTargetError(ValueError):
    """Report a stable target refusal code without exposing provider payloads."""


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ApplyTargetError("invalid_apply_provenance")
        result[key] = value
    return result


def _reject_constant(value: str) -> None:
    raise ApplyTargetError("invalid_apply_provenance")


def _read_json(value: object) -> object:
    if not isinstance(value, str):
        raise ApplyTargetError("invalid_apply_provenance")
    try:
        return json.loads(value, object_pairs_hook=_unique_object, parse_constant=_reject_constant)
    except (ValueError, RecursionError):
        raise ApplyTargetError("invalid_apply_provenance") from None


def _source_record(
    source: str,
    source_id: str,
    url: str,
    fetched_at: str,
    envelope_json: str,
) -> tuple[str, str, dict[str, object]]:
    envelope = _read_json(envelope_json)
    identity = _read_json(source_id)
    if (
        not isinstance(envelope, dict)
        or type(envelope.get("version")) is not int
        or envelope["version"] != 1
        or envelope.get("source") != source
        or envelope.get("source_id") != source_id
        or envelope.get("url") != url
        or envelope.get("fetched_at") != fetched_at
        or not isinstance(identity, list)
        or len(identity) != 2
        or not isinstance(identity[0], str)
        or not isinstance(identity[1], str)
    ):
        raise ApplyTargetError("invalid_apply_provenance")
    original = envelope.get("original_payload_json")
    if not isinstance(original, str) or not isinstance(payload := _read_json(original), dict):
        raise ApplyTargetError("invalid_apply_provenance")
    return identity[0], identity[1], payload


def _safe_query(url: str, provider_fields: dict[str, str | None]) -> bool:
    try:
        fields = parse_qsl(
            urlsplit(url).query,
            keep_blank_values=True,
            strict_parsing=True,
            errors="strict",
            max_num_fields=16,
        )
    except ValueError:
        return False
    seen: set[str] = set()
    for name, value in fields:
        if name in seen or any(
            character in "&;" or ord(character) < 32 or ord(character) == 127 for character in value
        ):
            return False
        if name in provider_fields:
            expected = provider_fields[name]
            if expected is not None and value != expected:
                return False
        elif name not in TRACKING_PARAMETERS:
            return False
        seen.add(name)
    return True


def _resolve_record(
    source: str,
    source_id: str,
    url: str,
    fetched_at: str,
    envelope_json: str,
) -> str:
    board, posting_id, payload = _source_record(source, source_id, url, fetched_at, envelope_json)
    reference = urlsplit(url)
    path = reference.path.rstrip("/")
    if source == "greenhouse":
        provider_id = payload.get("id")
        if (
            type(provider_id) is not int
            or str(provider_id) != posting_id
            or payload.get("absolute_url") != url
            or path != f"/{board}/jobs/{posting_id}"
        ):
            raise ApplyTargetError("invalid_apply_provenance")
        if not is_permitted_url(url, _GREENHOUSE_HOSTS) or not _safe_query(
            url, {"gh_jid": posting_id, "gh_src": None}
        ):
            raise ApplyTargetError("invalid_apply_target")
        return url

    if source == "lever":
        if payload.get("id") != posting_id or payload.get("hostedUrl") != url:
            raise ApplyTargetError("invalid_apply_provenance")
        hosts: tuple[str, ...] = _LEVER_HOSTS
        provider_query: dict[str, str | None] = {"lever-source": None}
        expected_job_path = f"/{board}/{posting_id}"
        application_suffix = "apply"
    else:
        listed = payload.get("isListed")
        if type(listed) is not bool or payload.get("jobUrl") != url or posting_id != url:
            raise ApplyTargetError("invalid_apply_provenance")
        if not listed:
            raise ApplyTargetError("apply_target_unavailable")
        hosts = _ASHBY_HOSTS
        provider_query = {}
        expected_job_path = f"/{board}/{path.rsplit('/', 1)[-1]}"
        application_suffix = "application"
    if path != expected_job_path:
        raise ApplyTargetError("invalid_apply_provenance")
    application_url = payload.get("applyUrl")
    if application_url is None or application_url == "":
        raise ApplyTargetError("apply_target_unavailable")
    if not isinstance(application_url, str) or not is_permitted_url(application_url, hosts):
        raise ApplyTargetError("invalid_apply_target")
    target = urlsplit(application_url)
    if (
        target.hostname != reference.hostname
        or target.path.rstrip("/").rsplit("/", 1) != [path, application_suffix]
        or not _safe_query(url, provider_query)
        or not _safe_query(application_url, provider_query)
    ):
        raise ApplyTargetError("invalid_apply_target")
    return application_url


def resolve_apply_target(connection: sqlite3.Connection, job_id: int) -> str:
    """Read one source-provided application URL for the current open canonical job."""
    if type(job_id) is not int or not 0 < job_id <= 2**63 - 1:
        raise ApplyTargetError("apply_job_unavailable")
    rows = connection.execute(_TARGET_ROWS, (job_id,)).fetchall()
    if not rows or rows[0][1] != "open":
        raise ApplyTargetError("apply_job_unavailable")
    matches = []
    for canonical, _, source, source_id, url, fetched_at, envelope, linked, shared in rows:
        if not source or not isinstance(url, str) or not is_permitted_url(url, (), manual=True):
            continue
        if canonicalize_url(url) == canonical:
            matches.append((source, source_id, url, fetched_at, envelope, linked, shared))
    if not matches:
        raise ApplyTargetError("apply_target_unavailable")
    if len(matches) != 1 or matches[0][-1]:
        raise ApplyTargetError("ambiguous_apply_target")
    source, source_id, url, fetched_at, envelope, linked, _ = matches[0]
    if not linked:
        raise ApplyTargetError("apply_target_unavailable")
    return _resolve_record(source, source_id, url, fetched_at, envelope)
