"""Read employer-issued requisition identities from preserved source payloads."""

import json

MIN_REQUISITION_CHARACTERS = 3
MAX_REQUISITION_CHARACTERS = 100


def _usable_requisition(value: object) -> str | None:
    """Ignore codes too short or digit-free to be useful, such as placeholders.

    A usable code is not necessarily vacancy-specific: employers reuse one
    requisition for several postings, for example in different locations.
    """
    if not isinstance(value, str):
        return None
    text = " ".join(value.split())
    if not MIN_REQUISITION_CHARACTERS <= len(text) <= MAX_REQUISITION_CHARACTERS:
        return None
    if not any(character.isdigit() for character in text):
        return None
    return text


def employer_requisition_id(source: str, original_payload_json: str) -> str | None:
    """Return the employer's requisition code when the source provides one.

    Only Greenhouse job board payloads carry ``requisition_id``; the public
    Lever and Ashby payloads have no employer requisition field. Greenhouse's
    ``internal_job_id`` is the provider's own job identifier, not an employer
    requisition, so it is not used. Malformed payloads yield None.
    """
    if source != "greenhouse":
        return None
    try:
        payload = json.loads(original_payload_json)
    except (json.JSONDecodeError, RecursionError):
        return None
    if not isinstance(payload, dict):
        return None
    return _usable_requisition(payload.get("requisition_id"))
