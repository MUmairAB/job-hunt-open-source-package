"""Apply the same applicant-attestation boundary to questions and drafts."""

import re

_ATTESTATION = re.compile(
    r"work\s+authori[sz]|authori[sz]ed\s+to\s+work|sponsor|visa|citizenship|"
    r"criminal|background\s+check|attest|certif|equal\s+employment|\beeo\b|"
    r"disabilit|veteran|gender|ethnic|\brace\b|legally|\bconsent\b|"
    r"eligible\s+to\s+work|right\s+to\s+work|entitled\s+to\s+work|"
    r"right\s+of\s+employment|\bconvict|\bimmigra|security\s+clearance|"
    r"\btruth|\baccurate|\btrue\b|permanent[\s-]+residen|work[\s-]+permit|"
    r"\bnationality\b|marital|\b(?:un)?married\b|sexual\s+orientation|"
    r"\bperjur|\bdeclar(?:e|ation)\b|\bagree\s+to\b|"
    r"\bterms\s+(?:and\s+conditions|of\s+(?:service|use))\b|"
    r"\b(?:i|we)\s+(?:agree|acknowledge|accept|confirm|understand)\b|"
    r"\bprivacy\s+(?:policy|notice)\b|\bconsent[\s-]+to\b",
    re.IGNORECASE,
)
_PERSONAL = re.compile(r"\b(i|my|me|you|your|applicant|candidate|answer|attest)\b", re.I)
_JOB_SOURCE = re.compile(r"\b(J[1-9][0-9]*|jobs?|posting|employer|role)\b", re.I)
_ANSWER_WRAPPER = re.compile(r"^draft\s+(?:my|an|the)\s+answer\s+to:\s*", re.I)


def contains_attestation(text: str) -> bool:
    """Conservatively exclude attestation-related evidence from draft selection."""
    return bool(_ATTESTATION.search(text))


def attestation_question(request: str) -> str | None:
    """Return an exact legal question while leaving clear job facts to tools.

    This lexical boundary is an application gate, not a semantic classifier.
    Ambiguous legal requests require an approved answer rather than inference.
    """
    if not contains_attestation(request):
        return None
    if _JOB_SOURCE.search(request) and not _PERSONAL.search(request):
        return None
    return _ANSWER_WRAPPER.sub("", request.strip(), count=1).strip()
