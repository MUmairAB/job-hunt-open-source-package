"""Check the Lever Assisted fill protocol inputs and the saved-form plan offline."""

import hashlib
import json
import re
from pathlib import Path
from typing import Any

import pytest

from jobcopilot.apply.browser import SavedBrowserError, SyntheticUpload
from jobcopilot.apply.forms import _kind
from jobcopilot.apply.handlers.lever import _text
from jobcopilot.apply.handlers.lever_fill import (
    _OBSERVE_PREFIX,
    LeverAssistedSession,
    LeverFillError,
    LeverFillPlan,
    _not_rendered,
    _parse,
    plan_lever_fill,
)
from jobcopilot.attestation import contains_attestation
from jobcopilot.evaluation import lever_assisted

ROOT = Path(__file__).resolve().parents[1]
DATASET = json.loads((ROOT / "eval/datasets/apply-lever-assisted.json").read_text(encoding="utf-8"))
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


POSITIVE = FIXTURES["LEVER-ASSISTED-SYN-001"]
SOURCE = (ROOT / POSITIVE["path"]).read_text(encoding="utf-8")
URL = POSITIVE["logical_url"]
UPLOAD = SyntheticUpload(
    DATASET["upload"]["filename"],
    DATASET["upload"]["content"].encode(),
    DATASET["upload"]["media_type"],
)


class LeverFakePage:
    """Model element state by ID, like the browser observation script."""

    def __init__(self) -> None:
        self.url = "about:blank"
        self.html = ""
        self.operations: list[str] = []
        self.state: dict[str, dict[str, Any]] = {}
        self.hidden_ids: set[str] = set()
        self.force_rendered: set[str] = set()
        self.displayed_override: dict[str, str] = {}

    def block_outbound(self) -> None:
        self.operations.append("block")

    def set_content(self, content: str) -> None:
        assert self.operations == ["block"]
        self.operations.append("set_content")
        self.html = content
        for node in _parse(content).walk():
            identity = node.attrs.get("id")
            if not identity or node.tag not in {"input", "select", "textarea"}:
                continue
            # The browser marks controls without layout boxes in its content snapshot.
            if _not_rendered(node):
                self.hidden_ids.add(identity)
            kind = _kind(node)
            if node.tag == "select":
                options = [
                    (item.attrs.get("label", _text(item)), item.attrs.get("value", _text(item)))
                    for item in node.walk()
                    if item.tag == "option"
                ]
                self.state[identity] = {"kind": "select", "options": options, "index": 0}
            elif kind in {"checkbox", "radio"}:
                self.state[identity] = {
                    "kind": kind,
                    "name": node.attrs.get("name"),
                    "checked": "checked" in node.attrs,
                    "value": node.attrs.get("value", "on"),
                }
            elif kind == "file":
                self.state[identity] = {"kind": "file", "files": []}
            else:
                self.state[identity] = {"kind": "text", "value": node.attrs.get("value", "")}

    def content(self) -> str:
        html = self.html
        for identity in self.hidden_ids - self.force_rendered:
            html = html.replace(f'id="{identity}"', f'id="{identity}" data-jhc-hidden="true"')
        return html

    def fill(self, element_id: str, value: str) -> None:
        self.state[element_id]["value"] = value
        self.operations.append(f"fill:{element_id}")

    def select(self, element_id: str, value: str) -> None:
        entry = self.state[element_id]
        entry["index"] = [token for _, token in entry["options"]].index(value)
        self.operations.append(f"select:{element_id}")

    def check(self, element_id: str, checked: bool) -> None:
        entry = self.state[element_id]
        if entry["kind"] == "radio" and checked:
            for other in self.state.values():
                if other["kind"] == "radio" and other["name"] == entry["name"]:
                    other["checked"] = False
        entry["checked"] = checked
        self.operations.append(f"check:{element_id}")

    def upload(self, element_id: str, upload: SyntheticUpload) -> None:
        self.state[element_id]["files"] = [
            {"filename": upload.filename, "bytes": list(upload.content)}
        ]
        self.operations.append(f"upload:{element_id}")

    def _observe(self, identity: str) -> object:
        entry = self.state.get(identity)
        if entry is None:
            return None
        if entry["kind"] == "select":
            text, token = entry["options"][entry["index"]]
            return {
                "value": token,
                "selected": [[self.displayed_override.get(identity, text), token]],
            }
        if entry["kind"] in {"checkbox", "radio"}:
            return {"checked": entry["checked"], "value": entry["value"]}
        if entry["kind"] == "file":
            return {"files": [dict(item) for item in entry["files"]]}
        return {"value": entry["value"]}

    def evaluate(self, expression: str) -> object:
        if expression.startswith(_OBSERVE_PREFIX):
            ids = json.loads(expression[len(_OBSERVE_PREFIX) : expression.index(";\n")])
            return {identity: self._observe(identity) for identity in ids}
        if expression == "() => window.__jhcSubmitAttempts":
            return 0
        self.operations.append("install_guard")
        return None

    def screenshot(self, path: Path) -> None:
        raise AssertionError("not used")

    def close(self) -> None:
        self.operations.append("close")

    @property
    def writes(self) -> list[str]:
        return [item for item in self.operations if ":" in item]


def plan_for(source: str = SOURCE) -> LeverFillPlan:
    data = source.encode()
    return plan_lever_fill(data, URL, hashlib.sha256(data).hexdigest())


def open_session(plan: LeverFillPlan | None = None) -> tuple[LeverAssistedSession, LeverFakePage]:
    page = LeverFakePage()
    session = LeverAssistedSession(plan or plan_for(), page)
    return session, page


def test_plan_matches_synthetic_expectations_and_binds_disclosures() -> None:
    plan = plan_for()
    expected = POSITIVE["expected_plan"]
    assert len(plan.controls) == expected["questions"]
    assert list(plan.resolved_blockers) == expected["resolved_blockers"]
    legal = [
        question.id
        for question in plan.questions
        if contains_attestation(
            "\n".join((f"{question.context}\n{question.label}", *question.options))
        )
    ]
    assert legal == expected["legal_questions"]
    assert {"customPronounsOption", "customPronounsTextField", "hcaptchaResponseInput"} <= set(
        plan.untouched
    )
    assert plan.captcha_detected is True
    race = next(control for control in plan.controls if control.question.id == "eeo[race]")
    assert race.question.options == ("Group A", "Group B", "Decline to self-identify")
    assert "description of the second group" in race.question.context
    veteran = next(control for control in plan.controls if control.question.id == "eeo[veteran]")
    assert (
        veteran.values[-1] == "Decline " and veteran.question.options[-1] == "I prefer not to say"
    )
    assert "Fictional Robotics Engineer" in plan.form_text
    assert "<script" not in plan.document and "Content-Security-Policy" in plan.document
    assert 'id="jhc-lever-1"' in plan.document and 'id="resume-upload-input"' in plan.document
    assert plan.document_sha256 == hashlib.sha256(plan.document.encode()).hexdigest()


def test_unresolved_structure_refuses_before_any_browser() -> None:
    def no_browser(plan: LeverFillPlan) -> LeverAssistedSession:
        pytest.fail("A refused plan opened a browser")

    data = lever_assisted.load_dataset(repository_root=ROOT)
    record = next(item for item in data["fixtures"] if item["id"].endswith("REFUSE-001"))
    row = lever_assisted.run_fixture(record, UPLOAD, no_browser)
    assert row == {
        "id": "LEVER-ASSISTED-SYN-REFUSE-001",
        "plan_refusal": ["mixed_group_validation_unresolved", "unresolved_group_context"],
        "passed": True,
    }


@pytest.mark.parametrize(
    ("old", "new", "reason"),
    [
        (
            'style="display:none;" id="customPronounsTextField"',
            'id="customPronounsTextField"',
            "mixed_group_validation_unresolved",
        ),
        (
            '"application-answer-alternative">Custom<',
            '"application-answer-alternative">I certify the statements above<',
            "unnamed_attestation_control",
        ),
        ("</form>", '<label>Extra <input name="extra"></label></form>', "unresolved_group_context"),
        ('<div id="signatureSection">', '<div id="jhc-lever-99">', "local_id_conflict"),
        (">Group B</span>", ">Group A</span>", "ambiguous_option_mapping"),
        (
            '<option value="F">Woman</option>',
            '<optgroup label="Synthetic"><option value="F">Woman</option></optgroup>',
            "unsupported_select_options",
        ),
        (
            '<input type="text" name="name" required>',
            '<input type="text" name="name" required>'
            '<input type="text" name="name" style="display:none">',
            "ambiguous_control_identity",
        ),
        ('value="Decline to self-identify"', 'value=""', "ambiguous_option_mapping"),
        (
            '<div id="signatureSection">',
            '<div id="signatureSection"><input type="checkbox" value="yes">',
            "unnamed_control_outside_question",
        ),
        (
            '<input type="text" name="phone" required>',
            '<input type="text" name="phone" id="ph" required>'
            '</div></label></li><li><label for="ph">Synthetic note</label><div><div>',
            "ambiguous_control_label",
        ),
        (
            '<input type="radio" name="eeo[race]" value="Group A">',
            '<input type="radio" name="eeo[race]" value="Group A" id="ga">'
            '<label for="ga">Decline to self-identify</label>',
            "ambiguous_option_mapping",
        ),
        (
            'style="display:none;" id="customPronounsTextField"',
            'aria-hidden="true" id="customPronounsTextField"',
            "unavailable_native_control",
        ),
        (
            '<input type="text" name="org" required>',
            '<input type="text" name="org" required inert>',
            "unavailable_native_control",
        ),
        (
            '<input type="text" name="urls[Portfolio]">',
            '<textarea name="g-recaptcha-response"></textarea>',
            "challenge_control_visible",
        ),
        (
            '<input type="text" name="name" required>',
            '<input type="text" name="name" id="first\tname" required>',
            "unsafe_control_id",
        ),
    ],
)
def test_plan_refuses_structures_outside_version_1(old: str, new: str, reason: str) -> None:
    assert SOURCE.count(old) == 1
    with pytest.raises(LeverFillError) as raised:
        plan_for(SOURCE.replace(old, new))
    assert reason in raised.value.reasons


@pytest.mark.parametrize(
    ("url", "digest", "reason"),
    [
        (URL, "0" * 64, "source_hash_mismatch"),
        ("https://jobs.lever.co.invalid/x/apply", None, "invalid_lever_url"),
    ],
)
def test_plan_requires_exact_capture_binding(url: str, digest: str | None, reason: str) -> None:
    data = SOURCE.encode()
    with pytest.raises(LeverFillError) as raised:
        plan_lever_fill(data, url, digest or hashlib.sha256(data).hexdigest())
    assert raised.value.reasons == (reason,)


def test_synthetic_assisted_case_fills_every_field_with_captcha_handoff() -> None:
    pages: list[LeverFakePage] = []

    def factory(plan: LeverFillPlan) -> LeverAssistedSession:
        pages.append(LeverFakePage())
        return LeverAssistedSession(plan, pages[-1])

    data = lever_assisted.load_dataset(repository_root=ROOT)
    record = next(item for item in data["fixtures"] if item["id"] == "LEVER-ASSISTED-SYN-001")
    row = lever_assisted.run_fixture(record, UPLOAD, factory)
    assert row["passed"] is True, row
    assert row["fields"] == {
        "items": 13,
        "passed": 13,
        "nonblank_items": 11,
        "nonblank_passed": 11,
        "accuracy": 1.0,
    }
    assert row["assisted"]["checklist"] == ["captcha"]
    assert row["auto"] == {"status": "refused", "reasons": ["captcha"]}
    [page] = pages
    untouched = {"customPronounsOption", "customPronounsTextField", "hcaptchaResponseInput"}
    assert not any(write.split(":", 1)[1] in untouched for write in page.writes)
    assert page.operations[-1] == "close"


def test_challenge_requires_an_actual_trusted_handoff() -> None:
    session, page = open_session()
    snapshot = session.open()
    for handoff in (False, 1):
        with pytest.raises(SavedBrowserError, match="^captcha$"):
            session.fill(snapshot, {}, lambda current: None, challenge_handoff=handoff)  # type: ignore[arg-type]
    assert page.writes == []


def complete_fills(plan: LeverFillPlan) -> dict[str, Any]:
    fills, _, _ = lever_assisted.bind_answer_sheet(plan, POSITIVE["answers"], UPLOAD)
    return fills


def test_form_change_or_navigation_before_fill_refuses_without_writes() -> None:
    session, page = open_session()
    snapshot = session.open()
    page.html = page.html.replace("Full name", "Legal name")
    with pytest.raises(SavedBrowserError, match="form_changed"):
        session.fill(
            snapshot, complete_fills(session.plan), lambda current: None, challenge_handoff=True
        )
    page.html = page.html.replace("Legal name", "Full name")
    page.url = "https://other.invalid/"
    with pytest.raises(SavedBrowserError, match="navigation_changed"):
        session.fill(
            snapshot, complete_fills(session.plan), lambda current: None, challenge_handoff=True
        )
    assert page.writes == []


def test_unrendered_answer_control_refuses_open() -> None:
    session, page = open_session()
    page.hidden_ids.add("jhc-lever-1")
    with pytest.raises(SavedBrowserError, match="form_changed"):
        session.open()


def test_untouched_control_change_is_detected_after_fill() -> None:
    session, page = open_session()
    snapshot = session.open()
    original = page.fill

    def fill_and_change(element_id: str, value: str) -> None:
        original(element_id, value)
        page.state["hcaptchaResponseInput"]["value"] = "synthetic-token"

    page.fill = fill_and_change  # type: ignore[method-assign]
    with pytest.raises(SavedBrowserError, match="untouched_control_changed"):
        session.fill(
            snapshot, complete_fills(session.plan), lambda current: None, challenge_handoff=True
        )


def test_select_display_must_match_the_planned_option() -> None:
    session, page = open_session()
    snapshot = session.open()
    page.displayed_override["jhc-lever-15"] = "I am a protected veteran"
    with pytest.raises(SavedBrowserError, match="filled_values_changed"):
        session.fill(
            snapshot, complete_fills(session.plan), lambda current: None, challenge_handoff=True
        )


def test_sheet_marking_a_disclosed_question_non_legal_is_refused_before_writes() -> None:
    answers = [
        item | {"is_legal": False} if item["name"].endswith("[field0]") else item
        for item in POSITIVE["answers"]
    ]
    session, page = open_session()
    outcome = lever_assisted.run_case(session.plan, session, answers, UPLOAD)
    assert outcome["assisted"]["status"] == "refused"
    assert outcome["assisted"]["reason"] == "legal_answer"
    assert page.writes == []


def test_answer_sheet_must_cover_exactly_the_planned_questions() -> None:
    plan = plan_for()
    with pytest.raises(ValueError, match="answer_sheet_membership"):
        lever_assisted.bind_answer_sheet(plan, POSITIVE["answers"][:-1], UPLOAD)
    assert re.fullmatch(
        r"SYNTHETIC-LEVER-\d{3}",
        lever_assisted.bind_answer_sheet(plan, POSITIVE["answers"], UPLOAD)[2][0].id,
    )


ATTESTATION = "I certify under penalty of perjury that my answers are true"


@pytest.mark.parametrize(
    ("old", "new"),
    [
        (
            '<input type="text" name="name" required></div></label></li>',
            f'<input type="text" name="name" required></div></label>'
            f'<p aria-hidden="true">{ATTESTATION}</p></li>',
        ),
        (
            '<input type="text" name="name" required></div></label></li>',
            f'<input type="text" name="name" required></div></label>'
            f"<p inert>{ATTESTATION}</p></li>",
        ),
        (
            'Phone <span class="required">✱</span>',
            f'Phone <span class="required">✱ {ATTESTATION}</span>',
        ),
        (
            'Current company <span class="required">✱</span>',
            f'Current company <img alt="{ATTESTATION}"><span class="required">✱</span>',
        ),
        (
            '<input type="text" name="name" required></div></label></li>',
            f'<input type="text" name="name" required></div></label>'
            f'<input type="button" value="{ATTESTATION}"></li>',
        ),
        (
            '<input type="text" name="name" required></div></label></li>',
            f'<input type="text" name="name" required></div></label>'
            f'<button type="button">{ATTESTATION}</button></li>',
        ),
    ],
)
def test_assistive_hidden_marker_and_attribute_disclosures_stay_bound(old: str, new: str) -> None:
    assert SOURCE.count(old) == 1
    plan = plan_for(SOURCE.replace(old, new))
    bound = [question.id for question in plan.questions if ATTESTATION in question.context]
    assert len(bound) == 1 and ATTESTATION not in plan.form_text
    session, page = open_session(plan)
    outcome = lever_assisted.run_case(plan, session, POSITIVE["answers"], UPLOAD)
    assert outcome["assisted"]["status"] == "refused"
    assert outcome["assisted"]["reason"] == "legal_answer"
    assert page.writes == []


def test_hidden_control_that_renders_in_the_page_refuses_open() -> None:
    plan = plan_for(
        SOURCE.replace(
            'style="display:none;" id="customPronounsTextField"',
            'hidden style="display:inline-block" id="customPronounsTextField"',
        )
    )
    assert "customPronounsTextField" in plan.hidden
    session, page = open_session(plan)
    page.force_rendered.add("customPronounsTextField")
    with pytest.raises(SavedBrowserError, match="form_changed"):
        session.open()
    assert page.writes == []


def test_browser_tree_that_presents_a_different_question_refuses_open() -> None:
    session, page = open_session()
    original = page.set_content

    def reparented(content: str) -> None:
        original(content.replace(">Gender<", ">Synthetic other heading<"))

    page.set_content = reparented  # type: ignore[method-assign]
    with pytest.raises(SavedBrowserError, match="form_changed"):
        session.open()


def test_select_option_label_attribute_is_the_displayed_answer() -> None:
    source = SOURCE.replace(
        '<option value="Decline">I decline to answer</option>',
        '<option value="Decline" label="I decline to answer">Decline</option>',
    )
    session, _ = open_session(plan_for(source))
    snapshot = session.open()
    session.fill(
        snapshot, complete_fills(session.plan), lambda current: None, challenge_handoff=True
    )
    assert session.observed_answers()["eeo[gender]"] == {
        "value": "Decline",
        "displayed": "I decline to answer",
    }


def test_select_reference_requires_displayed_text() -> None:
    reference = [{"name": "eeo[gender]", "kind": "select", "expected": "Decline"}]
    with pytest.raises(ValueError, match="select_reference_without_displayed_text"):
        lever_assisted.score_fields({}, reference, UPLOAD)


def test_case_failure_keeps_every_reference_field_failed() -> None:
    def broken(plan: LeverFillPlan) -> LeverAssistedSession:
        raise RuntimeError("synthetic browser failure")

    plan = plan_for()
    row = lever_assisted.run_scored_case(
        POSITIVE["id"], plan, POSITIVE, POSITIVE["answers"], POSITIVE["reference"], UPLOAD, broken
    )
    assert row["status"] == "ERROR" and row["passed"] is False
    assert row["fields"]["items"] == 13 and row["fields"]["passed"] == 0
    assert not any(field["passed"] for field in row["field_outcomes"])
