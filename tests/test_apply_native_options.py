"""Exercise trusted numeric option mappings on a frozen synthetic form."""

import hashlib
import json
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path

import pytest

from jobcopilot.apply.browser import (
    FillValue,
    SavedBrowserError,
    SavedFixtureSession,
    SyntheticUpload,
    create_saved_fixture_session,
)
from jobcopilot.apply.forms import (
    FormInspectionError,
    GreenhouseOptionContract,
    inspect_form_controls,
)
from jobcopilot.apply.policy import evaluate_application
from jobcopilot.apply.schema import (
    AnswerBankEntry,
    AnswerBinding,
    ApplySettings,
    FormSnapshot,
    KillSwitchSnapshot,
    TrustedApplyContext,
    TrustedLedgerSnapshot,
    TrustedSessionSnapshot,
)

FIXTURE_ROOT = Path(__file__).parent / "fixtures" / "apply-native-options"


@dataclass
class NativeOptionInputs:
    path: Path
    html: str
    url: str
    payload: dict
    answers: tuple[AnswerBinding, ...]
    bank: tuple[AnswerBankEntry, ...]
    selected: dict

    def contract(self, html: str | None = None) -> GreenhouseOptionContract:
        source = self.html if html is None else html
        return GreenhouseOptionContract.from_verified_questions(
            self.payload, self.url, hashlib.sha256(source.encode()).hexdigest()
        )

    def context(self, snapshot: FormSnapshot) -> TrustedApplyContext:
        now = datetime(2026, 11, 27, tzinfo=UTC)
        return TrustedApplyContext(
            job_id=8300,
            settings=ApplySettings(mode="auto", allowed_domains=("boards.greenhouse.io",)),
            form=snapshot,
            bindings=self.answers,
            current_bank=self.bank,
            score=0.9,
            prepared_form_fingerprint=snapshot.fingerprint,
            prepared_source_fingerprint=self.contract().form_sha256,
            current_source_fingerprint=self.contract().form_sha256,
            session=TrustedSessionSnapshot(
                session_id="test",
                confirmed_session_id="test",
                auto_confirmed=True,
                confirmation_source="cli",
            ),
            ledger=TrustedLedgerSnapshot(
                available=True,
                attempts_today=0,
                retry_blocked=False,
                observed_at=now,
                job_id=8300,
                target_identity=self.url,
            ),
            kill_switch=KillSwitchSnapshot(available=True, environment_set=False, file_set=False),
            evaluated_at=now,
        )


@pytest.fixture
def inputs() -> NativeOptionInputs:
    reference = json.loads((FIXTURE_ROOT / "reference.json").read_bytes())
    path = FIXTURE_ROOT / reference["form_file"]
    form = path.read_bytes()
    source = (FIXTURE_ROOT / reference["source_file"]).read_bytes()
    assert hashlib.sha256(form).hexdigest() == reference["form_sha256"]
    assert hashlib.sha256(source).hexdigest() == reference["source_sha256"]
    answers = []
    bank = []
    for row in reference["answer_bank"]:
        question_id = row.pop("question_id")
        if isinstance(row["value"], list):
            row["value"] = tuple(row["value"])
        entry = AnswerBankEntry(**row)
        bank.append(entry)
        answers.append(
            AnswerBinding(
                question_id=question_id, source="answer_bank", source_id=entry.id, value=entry.value
            )
        )
    return NativeOptionInputs(
        path,
        form.decode(),
        reference["logical_url"],
        json.loads(source),
        tuple(answers),
        tuple(bank),
        reference["expected_choices"],
    )


class NativePage:
    """Model DOM readback separately from the parser and provider contract."""

    url = "about:blank"

    def __init__(self) -> None:
        self.html = ""
        self.blocked = False
        self.captures = 0
        self.writes = 0
        self.observations = {
            "question_8301": [
                ["Choose an answer", "", True],
                ["Yes", "208", False],
                ["No", "107", False],
            ],
            "arrangement-remote": [[" Remote", "449", False]],
            "arrangement-hybrid": [[" Hybrid", "335", False]],
            "contact-email": [[" Email", "731", False]],
            "contact-phone": [[" Phone", "629", False]],
        }
        self.raw_override: str | None = None

    def block_outbound(self) -> None:
        self.blocked = True

    def set_content(self, content: str) -> None:
        assert self.blocked
        self.html = content

    def content(self) -> str:
        return self.html

    def select(self, element_id: str, value: str) -> None:
        for row in self.observations[element_id]:
            row[2] = row[1] == value
        self.writes += 1

    def check(self, element_id: str, checked: bool) -> None:
        self.observations[element_id][0][2] = checked
        self.writes += 1

    def fill(self, element_id: str, value: str) -> None:
        pytest.fail("unexpected text input")

    def upload(self, element_id: str, upload: SyntheticUpload) -> None:
        pytest.fail("unexpected upload")

    def screenshot(self, path: Path) -> None:
        pytest.fail("unexpected screenshot")

    def close(self) -> None:
        pass

    def evaluate(self, expression: str) -> object:
        if "Array.from(field.options" in expression:
            return self.observations
        if expression == "() => window.__jhcLocalCapture.capture()":
            self.captures += 1
            return self.captures
        if "const values =" in expression:
            selected = self.selected_choices()
            return {
                "question_8301": self.raw_override
                if self.raw_override is not None
                else next((row["token"] for row in selected["question_8301"]), ""),
                "question_8302": next((row["token"] for row in selected["question_8302"]), ""),
                "question_8303": [row["token"] for row in selected["question_8303"]],
            }
        return None

    def selected_choices(self) -> dict:
        names = {
            "question_8301": ("question_8301",),
            "question_8302": ("arrangement-remote", "arrangement-hybrid"),
            "question_8303": ("contact-email", "contact-phone"),
        }
        return {
            name: [
                {"label": str(label).strip(), "token": token}
                for element_id in element_ids
                for label, token, selected in self.observations[element_id]
                if selected
            ]
            for name, element_ids in names.items()
        }


def test_numeric_choices_present_labels_to_policy_and_raw_tokens_to_browser(
    inputs: NativeOptionInputs,
) -> None:
    contract = inputs.contract()
    page = NativePage()
    session = SavedFixtureSession(
        inputs.path, inputs.url, contract.form_sha256, page, option_contract=contract
    )
    snapshot = session.open()

    def preflight(current: FormSnapshot) -> None:
        decision = evaluate_application(inputs.context(current), "auto")
        assert decision.action == "submit"
        assert decision.candidate_answers == inputs.answers

    bindings: dict[str, FillValue] = {item.question_id: item.value for item in inputs.answers}
    assert session.fill(snapshot, bindings, preflight) == snapshot
    assert page.selected_choices() == inputs.selected
    assert page.writes == 4
    assert page.captures == 0
    assert session.capture_local(snapshot, preflight) == 1
    assert page.captures == 1
    with pytest.raises(SavedBrowserError, match="capture_not_available"):
        session.capture_local(snapshot, preflight)


@pytest.mark.parametrize(
    "change",
    [
        "posting",
        "posting_type",
        "url",
        "question",
        "duplicate_label",
        "duplicate_token",
        "uuid",
        "bool",
    ],
)
def test_invalid_provider_contract_refuses(inputs: NativeOptionInputs, change: str) -> None:
    question = inputs.payload["questions"][0]
    if change == "posting":
        inputs.payload["id"] = 8301
    elif change == "posting_type":
        inputs.payload["id"] = "8300"
    elif change == "url":
        inputs.payload["absolute_url"] += "?changed=1"
    elif change == "question":
        question["required"] = 1
    else:
        choices = question["fields"][0]["values"]
        if change == "duplicate_label":
            choices[0]["label"] = choices[1]["label"]
        elif change == "duplicate_token":
            choices[0]["value"] = choices[1]["value"]
        elif change == "uuid":
            choices[0]["value"] = "f7d2afff-c4f3-48f4-9e54-79a3ce6044cc"
        else:
            choices[0]["value"] = True
    with pytest.raises(FormInspectionError, match="invalid_option_contract"):
        inputs.contract()


@pytest.mark.parametrize("required", [False, True])
def test_provider_legal_textarea_must_be_present_and_exact(
    inputs: NativeOptionInputs, required: bool
) -> None:
    name = "question_8304"
    label = "Describe your current work authorization."
    inputs.payload["questions"].append(
        {"required": required, "label": label, "fields": [{"name": name, "type": "textarea"}]}
    )
    with pytest.raises(FormInspectionError, match="missing_source_question"):
        inspect_form_controls(inputs.html, inputs.url, option_contract=inputs.contract())

    required_attribute = " required" if required else ""
    html = inputs.html.replace(
        "</form>",
        f'<label for="{name}">{label}</label>'
        f'<textarea id="{name}" name="{name}"{required_attribute}></textarea></form>',
    )
    inspected = inspect_form_controls(html, inputs.url, option_contract=inputs.contract(html))
    assert inspected.snapshot.questions[-1].label == label
    assert inspected.snapshot.questions[-1].required is required
    assert inspected.controls[-1].verified_option_mapping is False
    decision = evaluate_application(inputs.context(inspected.snapshot), "auto")
    assert decision.reason == "legal_answer"

    html = html.replace(label, "Optional introduction")
    with pytest.raises(FormInspectionError, match="ambiguous_option_semantics"):
        inspect_form_controls(html, inputs.url, option_contract=inputs.contract(html))


def test_required_upload_alternatives_refuse_unsupported_group(
    inputs: NativeOptionInputs,
) -> None:
    inputs.payload["questions"].append(
        {
            "required": True,
            "label": "Resume",
            "fields": [
                {"name": "resume", "type": "input_file"},
                {"name": "resume_text", "type": "textarea"},
            ],
        }
    )
    with pytest.raises(FormInspectionError, match="invalid_option_contract"):
        inputs.contract()


def test_original_hash_url_and_proof_required_before_browser_access(
    inputs: NativeOptionInputs,
) -> None:
    contract = inputs.contract()
    with pytest.raises(FormInspectionError, match="ambiguous_option_semantics"):
        inspect_form_controls(inputs.html, inputs.url)
    with pytest.raises(FormInspectionError, match="option_contract_scope_mismatch"):
        inspect_form_controls(inputs.html + "\n", inputs.url, option_contract=contract)
    with pytest.raises(FormInspectionError, match="option_contract_scope_mismatch"):
        inspect_form_controls(inputs.html, inputs.url + "?other=1", option_contract=contract)
    wrong = replace(contract, form_sha256="0" * 64)
    with pytest.raises(FormInspectionError, match="option_contract_scope_mismatch"):
        create_saved_fixture_session(
            inputs.path, inputs.url, contract.form_sha256, option_contract=wrong
        )


@pytest.mark.parametrize(
    "search,replacement,error",
    [
        ('value="208">Yes', 'value="0">Yes', "ambiguous_option_semantics"),
        ('value="208">Yes', 'value="449">Yes', "ambiguous_option_semantics"),
        ('value="208">Yes', 'value="No">Yes', "ambiguous_option_semantics"),
        (
            'value="208">Yes',
            'value="f7d2afff-c4f3-48f4-9e54-79a3ce6044cc">Yes',
            "ambiguous_option_semantics",
        ),
        ('value="208">Yes', 'value="208">', "ambiguous_option_semantics"),
        ('value="208">Yes', 'value="208">No', "ambiguous_options"),
        ('value="208">Yes', 'value="107">Yes', "ambiguous_options"),
        ('value="208">Yes', 'value="208" disabled>Yes', "unsupported_select_options"),
        ('value="208">Yes', 'value="208" hidden>Yes', "unsupported_select_options"),
        (
            "</select>",
            '<option value="">Second blank</option></select>',
            "unsupported_select_options",
        ),
        ('name="question_8301" required', 'name="question_8301"', "ambiguous_option_semantics"),
        (
            "Will you require employer sponsorship for this role?",
            "Different question",
            "ambiguous_option_semantics",
        ),
    ],
)
def test_dom_mapping_must_match_documented_full_pairs(
    inputs: NativeOptionInputs, search: str, replacement: str, error: str
) -> None:
    html = inputs.html.replace(search, replacement, 1)
    assert html != inputs.html
    with pytest.raises(FormInspectionError, match=error):
        inspect_form_controls(html, inputs.url, option_contract=inputs.contract(html))


def test_numeric_zero_and_one_use_only_exact_provider_labels(inputs: NativeOptionInputs) -> None:
    html = inputs.html.replace('value="208"', 'value="0"').replace('value="107"', 'value="1"')
    with pytest.raises(FormInspectionError, match="ambiguous_option_semantics"):
        inspect_form_controls(html, inputs.url)
    choices = inputs.payload["questions"][0]["fields"][0]["values"]
    choices[0]["value"] = 1
    choices[1]["value"] = 0
    control = inspect_form_controls(
        html, inputs.url, option_contract=inputs.contract(html)
    ).controls[0]
    assert tuple(zip(control.question.options, control.values, strict=True)) == (
        ("Yes", "0"),
        ("No", "1"),
    )


def test_disclosure_or_inexact_approval_refuses_before_any_browser_write(
    inputs: NativeOptionInputs,
    tmp_path: Path,
) -> None:
    html = inputs.html.replace("Choose an answer", "I authorize a background check")
    path = tmp_path / "disclosure.html"
    path.write_text(html, encoding="utf-8", newline="\n")
    page = NativePage()
    contract = inputs.contract(html)
    session = SavedFixtureSession(
        path, inputs.url, contract.form_sha256, page, option_contract=contract
    )
    snapshot = session.open()
    assert "I authorize a background check" in snapshot.form_text
    assert "I authorize a background check" not in snapshot.questions[0].options

    def guarded(current: FormSnapshot) -> None:
        decision = evaluate_application(inputs.context(current), "auto")
        if decision.action != "submit":
            raise SavedBrowserError(decision.reason)

    bindings: dict[str, FillValue] = {item.question_id: item.value for item in inputs.answers}
    with pytest.raises(SavedBrowserError, match="legal_answer"):
        session.fill(snapshot, bindings, guarded)
    assert page.writes == page.captures == 0

    page = NativePage()
    contract = inputs.contract()
    session = SavedFixtureSession(
        inputs.path, inputs.url, contract.form_sha256, page, option_contract=contract
    )
    snapshot = session.open()
    original = inputs.bank
    for changes in ({"withdrawn": True}, {"question": "Different question"}, {"value": "107"}):
        inputs.bank = (original[0].model_copy(update=changes), *original[1:])
        with pytest.raises(SavedBrowserError, match="legal_answer"):
            session.fill(snapshot, bindings, guarded)
        assert page.writes == page.captures == 0


@pytest.mark.parametrize("after_fill", [False, True])
def test_unselected_mapping_change_before_fill_or_capture(
    inputs: NativeOptionInputs, after_fill: bool
) -> None:
    page = NativePage()
    contract = inputs.contract()
    session = SavedFixtureSession(
        inputs.path, inputs.url, contract.form_sha256, page, option_contract=contract
    )
    snapshot = session.open()
    bindings: dict[str, FillValue] = {item.question_id: item.value for item in inputs.answers}

    def change_markup(current: FormSnapshot) -> None:
        assert current == snapshot
        page.html = page.html.replace('value="208"', 'value="209"')

    if after_fill:
        session.fill(snapshot, bindings, lambda current: None)
        with pytest.raises(FormInspectionError, match="ambiguous_option_semantics"):
            session.capture_local(snapshot, change_markup)
        assert page.writes == 4
    else:
        with pytest.raises(FormInspectionError, match="ambiguous_option_semantics"):
            session.fill(snapshot, bindings, change_markup)
        assert page.writes == 0
    assert page.captures == 0


@pytest.mark.parametrize(
    "mismatch,error",
    [
        ("label", "option_mapping_changed"),
        ("selection", "filled_values_changed"),
        ("raw", "filled_values_changed"),
    ],
)
def test_selected_dom_label_token_and_raw_value_are_rechecked_before_capture(
    inputs: NativeOptionInputs, mismatch: str, error: str
) -> None:
    page = NativePage()
    contract = inputs.contract()
    session = SavedFixtureSession(
        inputs.path, inputs.url, contract.form_sha256, page, option_contract=contract
    )
    snapshot = session.open()
    bindings: dict[str, FillValue] = {item.question_id: item.value for item in inputs.answers}
    session.fill(snapshot, bindings, lambda current: None)

    def change_readback(current: FormSnapshot) -> None:
        assert current == snapshot
        if mismatch == "label":
            page.observations["question_8301"][2][0] = "Yes"
        elif mismatch == "selection":
            page.observations["question_8301"][2][2] = False
            page.observations["question_8301"][1][2] = True
        else:
            page.raw_override = "208"

    with pytest.raises(SavedBrowserError, match=error):
        session.capture_local(snapshot, change_readback)
    assert page.captures == 0
