"""Check matching evaluation accounting and evaluator-only label handling."""

import json
from collections import Counter
from pathlib import Path
from typing import Any

import pytest

from jobcopilot.evaluation.dedupe import default_dataset_dir
from jobcopilot.evaluation.matching_runner import main, run_matching_dedupe


def test_development_report_accounts_for_every_pair() -> None:
    report = run_matching_dedupe("development")
    assert report["pairs_evaluated"] == 60
    assert report["primary_policy"] == "confirmed_only"
    for scores in (report["metrics"], report["ablation_without_requisition_ids"]):
        for score in scores.values():
            assert score["total"] == 60
            assert score["missing_predictions"] == score["invalid_predictions"] == 0
            counted = sum(
                score[key]
                for key in ("true_positive", "false_positive", "true_negative", "false_negative")
            )
            assert counted == 60
    assert sum(item["pairs"] for item in report["outcomes_by_scenario"]) == 60
    assert "group_id" not in report["method_inputs"]


def test_labels_change_scores_but_never_decisions(tmp_path: Path) -> None:
    dataset = json.loads((default_dataset_dir() / "dedupe.json").read_text(encoding="utf-8"))
    for pair in dataset["pairs"]:
        pair["duplicate"] = not pair["duplicate"]
        pair["scenario"] = "hidden"
        pair["rationale"] = "hidden"
    flipped = tmp_path / "dedupe.json"
    flipped.write_text(json.dumps(dataset), encoding="utf-8", newline="\n")
    original = run_matching_dedupe("development")
    changed = run_matching_dedupe("development", flipped)
    for policy, score in original["metrics"].items():
        other = changed["metrics"][policy]
        # Flipping labels swaps positives with false positives and negatives with misses.
        assert score["true_positive"] == other["false_positive"]
        assert score["false_positive"] == other["true_positive"]
        assert score["true_negative"] == other["false_negative"]
        assert score["false_negative"] == other["true_negative"]

    def totals(report: dict[str, Any]) -> Counter[str]:
        counts: Counter[str] = Counter()
        for item in report["outcomes_by_scenario"]:
            counts[item["decision"]] += item["pairs"]
        return counts

    assert totals(original) == totals(changed)


def test_command_writes_only_the_requested_split(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    written: list[Path] = []

    def record_write(self: Path, text: str, encoding: str) -> int:
        written.append(self)
        return len(text)

    monkeypatch.setattr(Path, "write_text", record_write)
    monkeypatch.setattr(Path, "mkdir", lambda self, parents, exist_ok: None)
    main(["--split", "development"])
    assert [path.name for path in written] == ["dedupe-matching-development.json"]
    with pytest.raises(SystemExit):
        main(["--split", "holdout"])
