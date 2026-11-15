"""Measure connection-to-employer matching on the persona's fictional connections."""

import json
from collections import Counter
from pathlib import Path
from typing import Any

from jobcopilot.evaluation.persona_evidence import PERSONA_ROOT
from jobcopilot.match.referrals import EmployerDirectory
from jobcopilot.profile.linkedin_export import read_linkedin_export

DIRECTORY = Path(__file__).resolve().parents[3] / "config" / "source-boards.json"


def run_referral_matching(
    persona_root: Path = PERSONA_ROOT, directory: Path = DIRECTORY
) -> dict[str, Any]:
    """Compare matched employers with the reference, strictly and leniently.

    Strict counts only exact and variant matches as predictions; lenient also
    counts possible matches. Unmatched references must produce no employer.
    """
    reference = json.loads((persona_root / "referral-reference.json").read_text(encoding="utf-8"))
    boards = json.loads(directory.read_text(encoding="utf-8"))["boards"]
    directory_index = EmployerDirectory(
        [(index, str(board["company"])) for index, board in enumerate(boards, start=1)]
    )
    connections = read_linkedin_export(persona_root / "linkedin").connections
    if len(connections) != len(reference["items"]):
        raise ValueError("Connections and reference items differ in number")
    totals = {"strict": 0, "lenient": 0}
    confidences: Counter[str] = Counter()
    by_case: dict[str, Counter[str]] = {}
    errors = []
    for record, expected in zip(connections, reference["items"], strict=True):
        if (record.company_raw or "") != expected["company_raw"]:
            raise ValueError("Connection order does not match the reference")
        found = directory_index.match(record.company_raw)
        confidences[found.confidence] += 1
        strict = found.company if found.confidence in {"exact", "variant"} else None
        lenient = found.company if found.confidence != "none" else None
        target = expected["expected_company"]
        case = by_case.setdefault(
            expected["case"], Counter({"items": 0, "strict_correct": 0, "lenient_correct": 0})
        )
        case["items"] += 1
        for policy, predicted in (("strict", strict), ("lenient", lenient)):
            if predicted == target:
                totals[policy] += 1
                case[f"{policy}_correct"] += 1
        if strict != target or lenient != target:
            errors.append(
                {
                    "row": expected["row"],
                    "company_raw": expected["company_raw"],
                    "expected": target,
                    "matched": found.company,
                    "confidence": found.confidence,
                }
            )
    count = len(connections)
    return {
        "report_version": "1.0",
        "provenance": "synthetic",
        "reference": "demo/persona/referral-reference.json, assigned with the connections",
        "items": count,
        "accuracy": {policy: correct / count for policy, correct in totals.items()},
        "correct": totals,
        "primary_policy": "strict",
        "confidence_counts": dict(sorted(confidences.items())),
        "by_case": {case: dict(counts) for case, counts in sorted(by_case.items())},
        "errors": errors,
        "limitations": [
            "Fictional connections; one developer wrote both the reference and the matcher.",
            "Employer names come from a 60-employer directory; larger directories add ambiguity.",
        ],
    }
