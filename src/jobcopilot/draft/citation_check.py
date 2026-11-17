"""Allow complete confirmed facts without asserting paraphrase entailment."""

import hashlib

from jobcopilot.draft.schema import Citation, DraftEvidence, DraftSentence


def render_evidence(evidence: DraftEvidence) -> str:
    """Keep the full fact and its full context together, including negation."""
    return f"{evidence.context}\n{evidence.text}" if evidence.context else evidence.text


def check_sentence(text: str, evidence: DraftEvidence) -> DraftSentence:
    """Accept only exact full evidence; ID existence and overlap are insufficient."""
    evidence = DraftEvidence.model_validate(evidence)
    if evidence.review_status != "confirmed" or text != render_evidence(evidence):
        return DraftSentence(
            text=text,
            support_status="removed",
            reason="The complete confirmed evidence and context must match exactly",
        )
    citation = Citation(
        evidence_id=evidence.id,
        source_hash=evidence.source_hash,
        text=evidence.text,
        start=0,
        end=len(evidence.text),
        context=evidence.context,
        context_hash=(
            hashlib.sha256(evidence.context.encode()).hexdigest() if evidence.context else None
        ),
    )
    return DraftSentence(text=text, citations=(citation,), support_status="exact_evidence")
