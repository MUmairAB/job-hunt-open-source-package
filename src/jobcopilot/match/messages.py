"""Draft a short referral request that the user reviews and sends themselves.

Every statement about the candidate is the verbatim text, or a shortened
prefix, of a confirmed evidence item, so the draft makes no claim the
evidence does not.
"""

import re
from dataclasses import dataclass

from jobcopilot.match.referrals import Referrer
from jobcopilot.match.scorer import MatchResult

MAX_POINT_CHARACTERS = 220
MAX_POINTS = 2


@dataclass(frozen=True)
class Citation:
    evidence_id: str
    skills: tuple[str, ...]


@dataclass(frozen=True)
class ReferralDraft:
    text: str
    citations: tuple[Citation, ...]
    warnings: tuple[str, ...]


def shorten(text: str, limit: int = MAX_POINT_CHARACTERS) -> str:
    """Keep whole sentences within the limit, or cut at a word and mark the cut."""
    if len(text) <= limit:
        return text
    sentences = re.split(r"(?<=[.!?])\s+", text)
    kept = ""
    for sentence in sentences:
        candidate = f"{kept} {sentence}".strip()
        if len(candidate) > limit:
            break
        kept = candidate
    if kept:
        return kept
    return text[:limit].rsplit(" ", 1)[0].rstrip(",;:") + "…"


def choose_evidence(match: MatchResult) -> list[Citation]:
    """Pick up to two directly matched evidence items covering the most must-haves."""
    skills: dict[str, list[str]] = {}
    must: dict[str, int] = {}
    for item in match.matched:
        if item.via is not None:
            continue
        for evidence_id in item.evidence_ids:
            skills.setdefault(evidence_id, []).append(item.skill)
            must[evidence_id] = must.get(evidence_id, 0) + (item.level == "must")
    chosen: list[Citation] = []
    covered: set[str] = set()
    while len(chosen) < MAX_POINTS:
        candidates = [
            (len(set(names) - covered), must[evidence_id], evidence_id)
            for evidence_id, names in skills.items()
            if evidence_id not in {citation.evidence_id for citation in chosen}
        ]
        candidates = [candidate for candidate in candidates if candidate[0] > 0]
        if not candidates:
            break
        _, _, best = max(candidates, key=lambda item: (item[0], item[1], -len(item[2]), item[2]))
        chosen.append(Citation(best, tuple(skills[best])))
        covered.update(skills[best])
    return chosen


def draft_referral(
    match: MatchResult, referrer: Referrer, evidence_text: dict[str, str]
) -> ReferralDraft:
    """Write the message, citing the evidence behind each statement about the candidate."""
    first_name = referrer.name.split()[0] if referrer.name.split() else referrer.name
    citations = choose_evidence(match)
    lines = [
        f"Hi {first_name},",
        "",
        f"I'm applying for the {match.title} role at {match.company} and saw that you work there.",
    ]
    if citations:
        lines.append("A few things from my background that fit the role:")
        lines += [f"- {shorten(evidence_text[citation.evidence_id])}" for citation in citations]
    lines += [
        "",
        "Would you be open to referring me, or to a short chat about the team? "
        "I'm happy to share my CV.",
        "",
        "Thanks,",
        "[your name]",
    ]
    warnings = ["Nothing is sent: review the draft, then send it yourself."]
    if referrer.confidence != "exact":
        # A variant can name a different employer ("Ada" for Ada Health).
        warnings.append(f"Confirm that {referrer.name} works at {match.company} first.")
    if not citations:
        warnings.append("No confirmed evidence matched this job's requirements.")
    return ReferralDraft("\n".join(lines), tuple(citations), tuple(warnings))
