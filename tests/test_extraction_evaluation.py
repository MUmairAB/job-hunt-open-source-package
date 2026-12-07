"""Check skill counts, failure denominators and separation of reference labels."""

import json
from pathlib import Path

import pytest

from jobcopilot.evaluation.extraction import ExtractionReference, score_extractions
from jobcopilot.extract.schema import validate_extraction
from jobcopilot.runtime import Device, DeviceSelection, GenerationRequest, GenerationResult

TEXT = "junior hybrid Python SQL"


def reference(identifier: str) -> ExtractionReference:
    return ExtractionReference(
        identifier, TEXT, ("Python",), ("SQL",), "junior", "hybrid", "unknown"
    )


def prediction() -> object:
    def value(text: str) -> dict[str, object]:
        start = TEXT.index(text)
        return {"value": text, "span": {"start": start, "end": start + len(text), "quote": text}}

    return validate_extraction(
        TEXT,
        {
            "seniority": value("junior"),
            "remote_type": value("hybrid"),
            "must_have_skills": [value("Python")],
            "nice_to_have_skills": [value("SQL")],
        },
    )


def test_missing_cases_remain_in_skill_and_category_denominators() -> None:
    metrics = score_extractions([reference("one"), reference("two")], {"one": prediction()})
    assert metrics["items"] == 2 and metrics["failed_items"] == 1
    assert metrics["skill_true_positive"] == 2 and metrics["skill_false_negative"] == 2
    assert metrics["skill_precision"] == 1.0 and metrics["skill_recall"] == 0.5
    for field in metrics["categorical_exact_match"].values():
        assert field == {"correct": 1, "total": 2, "accuracy": 0.5}


def test_empty_but_valid_results_are_measured_as_missed_skills() -> None:
    empty = validate_extraction(TEXT, {})
    metrics = score_extractions([reference("one")], {"one": empty})
    assert metrics["failed_items"] == 0
    assert metrics["skill_false_negative"] == 2 and metrics["skill_f1"] == 0
    assert metrics["categorical_exact_match"]["seniority"]["accuracy"] == 0


@pytest.mark.parametrize("predictions", [{"one": "invalid"}, {}])
def test_failed_outputs_do_not_score_unknown_as_correct(predictions: dict[str, object]) -> None:
    metrics = score_extractions([reference("one")], predictions)
    assert metrics["failed_items"] == 1
    assert metrics["categorical_exact_match"]["visa_sponsorship"]["correct"] == 0


def test_unknown_or_duplicate_references_fail() -> None:
    with pytest.raises(ValueError):
        score_extractions([reference("one")], {"other": prediction()})
    with pytest.raises(ValueError):
        score_extractions([reference("one"), reference("one")], {})


def test_development_runner_sends_only_source_text_to_generation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from jobcopilot.evaluation import extraction

    sentinel = "EVALUATOR_ONLY_LABEL"
    monkeypatch.setattr(
        extraction,
        "load_synthetic_development",
        lambda: [
            ExtractionReference("one", "Python", (sentinel,), (), "unknown", "unknown", "unknown")
        ],
    )

    class Generator:
        validated_model_digest = "a" * 64

        def __init__(self, settings: object) -> None:
            pass

        def generate(self, request: GenerationRequest) -> GenerationResult:
            assert sentinel not in request.text
            return GenerationResult("{}", request.model, DeviceSelection(Device.AUTO, None))

    config = tmp_path / "config.toml"
    config.write_text('[models]\nmodel="synthetic:small"\n', encoding="utf-8", newline="\n")
    output = tmp_path / "report.json"
    monkeypatch.setattr(extraction, "OllamaGenerator", Generator)
    monkeypatch.setattr(
        "sys.argv", ["extraction", "--live", "--config", str(config), "--output", str(output)]
    )
    extraction.main()
    report = json.loads(output.read_text(encoding="utf-8"))
    assert report["metrics"]["skill_false_negative"] == 1
    assert report["human_review_status"] == "NOT_REVIEWED"


@pytest.mark.parametrize("mode", ["changed", "unknown", "same"])
def test_revision_checks_include_failed_extractions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    from jobcopilot.evaluation import extraction
    from jobcopilot.extract.extractor import ExtractionError

    monkeypatch.setattr(
        extraction, "load_synthetic_development", lambda: [reference("one"), reference("two")]
    )

    class Generator:
        validated_model_digest: str | None = None
        calls = 0

        def __init__(self, settings: object) -> None:
            pass

    def run(text: str, generator: Generator, model: str, **kwargs: object) -> object:
        generator.calls += 1
        if generator.calls == 1:
            generator.validated_model_digest = None if mode == "unknown" else "a" * 64
            raise ExtractionError("Invalid source evidence")
        generator.validated_model_digest = "b" * 64 if mode != "same" else "a" * 64
        return validate_extraction(text, {})

    monkeypatch.setattr(extraction, "OllamaGenerator", Generator)
    monkeypatch.setattr(extraction, "extract_description", run)
    config = tmp_path / "config.toml"
    config.write_text('[models]\nmodel="synthetic:small"\n', encoding="utf-8", newline="\n")
    output = tmp_path / "report.json"
    monkeypatch.setattr(
        "sys.argv", ["extraction", "--live", "--config", str(config), "--output", str(output)]
    )
    if mode == "changed":
        with pytest.raises(RuntimeError, match="revision changed"):
            extraction.main()
        assert not output.exists()
    else:
        extraction.main()
        report = json.loads(output.read_text(encoding="utf-8"))
        assert report["metrics"]["failed_items"] == 1
        assert report["model_digest"] == ("a" * 64 if mode == "same" else None)
        assert report["unverified_revision_failures"] == (0 if mode == "same" else 1)
