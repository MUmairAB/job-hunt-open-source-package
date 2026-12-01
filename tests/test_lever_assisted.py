"""Check the Lever Assisted fill protocol inputs and the saved-form plan offline."""

import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATASET = json.loads((ROOT / "eval/datasets/apply-lever-assisted.json").read_text())
FIXTURES = {record["id"]: record for record in DATASET["fixtures"]}


def test_frozen_fixture_hashes_and_answer_reference_membership() -> None:
    assert DATASET["version"] == 1
    assert DATASET["review_status"] == "NOT_REVIEWED" and DATASET["reviewer_id"] is None
    for record in DATASET["fixtures"]:
        assert hashlib.sha256((ROOT / record["path"]).read_bytes()).hexdigest() == record["sha256"]
    positive = FIXTURES["LEVER-ASSISTED-SYN-001"]
    answers = [item["name"] for item in positive["answers"]]
    reference = [item["name"] for item in positive["reference"]]
    assert answers == reference and len(set(answers)) == len(answers)
    plan = positive["expected_plan"]
    blank = [item for item in positive["reference"] if item["expected"] in ("", [])]
    assert plan["questions"] == len(reference) == plan["nonblank"] + plan["blank"]
    assert plan["blank"] == len(blank)
    assert set(plan["legal_questions"]) <= {
        item["name"] for item in positive["answers"] if item["is_legal"]
    }
    [real] = DATASET["real_copies"]
    assert real["questions"] == real["nonblank"] + real["blank"] == 20
