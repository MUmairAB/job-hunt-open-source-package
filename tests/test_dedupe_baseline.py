"""Check exact identity semantics without reading evaluation labels."""

from dataclasses import FrozenInstanceError

import pytest

from jobcopilot.ingest.dedupe import DedupeInput, are_duplicates


def test_same_canonical_url_and_normalized_company_are_duplicates() -> None:
    left = DedupeInput("  Synthetic  Company ", "https://JOBS.EXAMPLE:443/1?utm_source=one")
    right = DedupeInput("synthetic company", "https://jobs.example/1?utm_campaign=two")
    assert are_duplicates(left, right)
    assert are_duplicates(right, left)


@pytest.mark.parametrize(
    "right",
    [
        DedupeInput("Other Company", "https://jobs.example/1", "REQ-1"),
        DedupeInput("Synthetic Company Inc", "https://jobs.example/1", "REQ-1"),
        DedupeInput("Synthetic Company", "https://jobs.example/1", "REQ-2"),
        DedupeInput("Synthetic Company", "https://jobs.example/2", "REQ-1"),
        DedupeInput("Synthetic Company", "https://jobs.example/1?req=2", "REQ-1"),
    ],
)
def test_known_identity_conflicts_and_different_urls_remain_separate(right: DedupeInput) -> None:
    left = DedupeInput("Synthetic Company", "https://jobs.example/1", "REQ-1")
    assert not are_duplicates(left, right)
    assert not are_duplicates(right, left)


def test_missing_requisition_is_unknown() -> None:
    left = DedupeInput("Synthetic Company", "https://jobs.example/1")
    right = DedupeInput("Synthetic Company", "https://jobs.example/1", "REQ-1")
    assert are_duplicates(left, right)


def test_unicode_company_normalization_preserves_identity() -> None:
    assert are_duplicates(
        DedupeInput("Café", "https://jobs.example/1"),
        DedupeInput("CAFE\u0301", "https://jobs.example/1"),
    )


def test_query_encoding_is_preserved() -> None:
    assert not are_duplicates(
        DedupeInput("Synthetic", "https://jobs.example/1?req=%FF"),
        DedupeInput("Synthetic", "https://jobs.example/1?req=%FE"),
    )


def test_identity_input_is_immutable() -> None:
    identity = DedupeInput("Synthetic", "https://jobs.example/1")
    with pytest.raises(FrozenInstanceError):
        identity.company = "Changed"


@pytest.mark.parametrize(
    "company,url,requisition",
    [
        ("", "https://jobs.example/1", None),
        ("Synthetic", "http://jobs.example/1", None),
        ("Synthetic", "https://jobs.example/1", ""),
    ],
)
def test_incomplete_identity_is_rejected(company: str, url: str, requisition: str | None) -> None:
    with pytest.raises(ValueError):
        DedupeInput(company, url, requisition)


def test_development_runner_excludes_holdout_inputs_and_annotations(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    from jobcopilot.evaluation import dedupe_runner

    class ExcludedRecord:
        record_id = "excluded"

        def __getattr__(self, name: str) -> object:
            raise AssertionError(f"Excluded input field accessed: {name}")

    pairs = [
        SimpleNamespace(
            split="development",
            pair_id=f"pair-{index}",
            left_record_id="left",
            right_record_id="right",
        )
        for index in range(60)
    ]
    pairs.append(SimpleNamespace(split="test"))
    dataset = SimpleNamespace(
        version="1.0",
        pairs=pairs,
        records=[
            SimpleNamespace(
                record_id=name,
                company="Synthetic",
                url="https://jobs.example/1",
                requisition_id=None,
            )
            for name in ("left", "right")
        ]
        + [ExcludedRecord()],
    )
    monkeypatch.setattr(dedupe_runner, "load_dedupe_dataset", lambda path: dataset)
    calls = []

    def compare(left: DedupeInput, right: DedupeInput) -> bool:
        assert set(left.__dataclass_fields__) == {"company", "url", "requisition_id"}
        calls.append((left, right))
        return True

    def score(selected: object, predictions: dict[str, object], *, split: str) -> object:
        assert selected is dataset and split == "development"
        assert len(predictions) == 60
        return SimpleNamespace(
            missing_predictions=0, invalid_predictions=0, model_dump=lambda: {"total": 60}
        )

    monkeypatch.setattr(dedupe_runner, "are_duplicates", compare)
    monkeypatch.setattr(dedupe_runner, "evaluate_dedupe", score)
    report = dedupe_runner.run_development_dedupe()
    assert len(calls) == 60
    assert report["split_counts"] == {"development_evaluated": 60, "test_evaluated": 0}
