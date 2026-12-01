"""Check per-item distillation scores against the existing extraction scorer."""

import pytest

from jobcopilot.evaluation.distillation import parse_generation
from jobcopilot.evaluation.distillation_scores import aggregate, paired_bootstrap, score_item
from jobcopilot.evaluation.extraction import ExtractionReference, score_extractions
from jobcopilot.evaluation.owner_extraction import prediction_values

TEXT = "Senior Data Engineer. Strong Python and SQL skills required. Rust is a plus. Remote."
REFERENCE = ExtractionReference(
    "ITEM-1", TEXT, ("Python", "sql"), ("Rust",), "senior", "remote", "unknown"
)
OUTPUT = """{"seniority": {"value": "senior", "span": {"quote": "Senior Data Engineer."}},
"remote_type": {"value": "hybrid", "span": {"quote": "Remote."}},
"must_have_skills": [
{"value": "Python", "span": {"quote": "Strong Python and SQL skills required."}},
{"value": "Spark", "span": {"quote": "Strong Python and SQL skills required."}}],
"nice_to_have_skills": [{"value": "rust", "span": {"quote": "Rust is a plus."}}]}"""


def test_item_scores_match_existing_scorer_including_failures() -> None:
    extraction = parse_generation(TEXT, OUTPUT)
    values = prediction_values({"ITEM-1": extraction})["ITEM-1"]
    second = ExtractionReference("ITEM-2", TEXT, ("Python",), (), "senior", "remote", "unknown")
    items = [score_item(REFERENCE, values), score_item(second, None)]
    expected = score_extractions([REFERENCE, second], {"ITEM-1": extraction, "ITEM-2": None})
    actual = aggregate(items)
    for key in (
        "failed_items",
        "skill_true_positive",
        "skill_false_positive",
        "skill_false_negative",
    ):
        assert actual[key] == expected[key]
    assert actual["skill_f1"] == pytest.approx(expected["skill_f1"])
    assert actual["categorical_correct"] == {
        name: value["correct"] for name, value in expected["categorical_exact_match"].items()
    }


def test_paired_bootstrap_requires_aligned_items_and_is_deterministic() -> None:
    better = [
        score_item(
            REFERENCE,
            {
                "must_have_skills": ["Python", "SQL"],
                "nice_to_have_skills": ["Rust"],
                "seniority": "senior",
                "remote_type": "remote",
                "visa_sponsorship": "unknown",
            },
        )
    ]
    worse = [score_item(REFERENCE, None)]
    result = paired_bootstrap(worse, better, resamples=50)
    assert result == paired_bootstrap(worse, better, resamples=50)
    assert result["difference"] == pytest.approx(1.0)
    with pytest.raises(ValueError):
        paired_bootstrap(
            worse, [score_item(ExtractionReference("X", TEXT, (), (), "", "", ""), None)]
        )
