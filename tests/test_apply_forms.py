"""Check saved HTML inspection against synthetic fields and refusal boundaries."""

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from jobcopilot.apply.forms import FormInspectionError, inspect_form_controls, inspect_saved_form
from jobcopilot.apply.policy import evaluate_application
from jobcopilot.apply.schema import (
    AnswerBankEntry,
    AnswerBinding,
    ApplyDecision,
    ApplySettings,
    KillSwitchSnapshot,
    TrustedApplyContext,
    TrustedLedgerSnapshot,
    TrustedSessionSnapshot,
)

FORM_ROOT = Path(__file__).parent / "fixtures" / "forms"
URL = "https://boards.greenhouse.io/synthetic/jobs/101"
BASIC = '<form><label for="name">Full name</label><input id="name" name="name" required></form>'


@pytest.mark.parametrize("filename", ["greenhouse.html", "lever.html", "ashby.html"])
def test_inspector_preserves_frozen_logical_questions(filename: str) -> None:
    dataset = json.loads(
        (FORM_ROOT.parents[2] / "eval" / "datasets" / "apply.json").read_text(encoding="utf-8")
    )
    reference = next(form for form in dataset["forms"] if form["path"].endswith(filename))
    snapshot = inspect_saved_form((FORM_ROOT / filename).read_text(encoding="utf-8"), URL)
    assert snapshot.captcha_detected is False
    assert len(snapshot.questions) == len(reference["fields"])
    for question, expected in zip(snapshot.questions, reference["fields"], strict=True):
        assert (question.id, question.label, question.kind, question.required) == (
            expected["id"],
            expected["question"],
            expected["type"],
            expected["required"],
        )
        assert question.label not in snapshot.form_text
    assert "sponsorship" not in snapshot.form_text
    assert snapshot.action_url == URL


def test_choice_labels_and_values_must_match() -> None:
    source = """<form><fieldset data-question-id="colour"><legend>Preferred colour</legend>
    <label for="a">Blue<input id="a" name="colour" type="radio" value="blue-01"></label>
    <label for="b">Green<input id="b" name="colour" type="radio" value="green-02"></label>
    </fieldset></form>"""
    with pytest.raises(FormInspectionError, match="ambiguous_option_semantics"):
        inspect_form_controls(source, URL)


def test_bound_help_and_unbound_attestation_are_preserved() -> None:
    source = BASIC.replace('name="name"', 'name="name" aria-describedby="help"').replace(
        "</form>",
        '<p id="help">Use your legal name.</p><output>I certify my eligibility.</output></form>',
    )
    snapshot = inspect_saved_form(source, URL)
    assert snapshot.questions[0].context == "Use your legal name."
    assert snapshot.form_text == "I certify my eligibility."


@pytest.mark.parametrize(
    "filename,questions,captcha",
    [
        ("unknown-question.html", 12, False),
        ("captcha.html", 9, True),
        ("changed-form.html", 11, False),
    ],
)
def test_special_forms_expose_refusal_conditions(
    filename: str, questions: int, captcha: bool
) -> None:
    snapshot = inspect_saved_form((FORM_ROOT / filename).read_text(encoding="utf-8"), URL)
    assert len(snapshot.questions) == questions
    assert snapshot.captcha_detected is captcha


@pytest.mark.parametrize(
    "modified",
    [
        BASIC.replace("Full name", "Legal name"),
        BASIC.replace("<form>", '<form action="/changed">'),
        BASIC.replace("</form>", "<p>I certify my eligibility.</p></form>"),
        BASIC.replace("required", 'required class="new-control"'),
        "<style>label {color:red}</style>" + BASIC,
    ],
)
def test_fingerprint_changes_with_meaningful_dom(modified: str) -> None:
    assert (
        inspect_saved_form(modified, URL).fingerprint != inspect_saved_form(BASIC, URL).fingerprint
    )


@pytest.mark.parametrize(
    "source,reason",
    [
        (BASIC + BASIC, "ambiguous_form_count"),
        (BASIC.replace('id="name" name=', 'id="name" id="other" name='), "duplicate_attribute"),
        (BASIC.replace("</form>", '<input id="name" name="other"></form>'), "duplicate_element_id"),
        (
            BASIC.replace(
                "</form>", '<label for="other">Other</label><input id="other" name="name"></form>'
            ),
            "ambiguous_control_name",
        ),
        (BASIC.replace("required", 'type="hidden" required'), "unsupported_control"),
        (BASIC.replace("required", 'style="display:none" required'), "unsupported_control"),
        (BASIC.replace("required", "disabled required"), "unsupported_control"),
        (
            BASIC.replace("<form>", "<form><fieldset disabled>").replace(
                "</form>", "</fieldset></form>"
            ),
            "unsupported_control",
        ),
        (BASIC.replace("required", "readonly required"), "unsupported_control"),
        (BASIC.replace("required", 'type="date" required'), "unsupported_control"),
        (BASIC.replace('id="name" ', ""), "missing_control_identity"),
        (BASIC.replace('<label for="name">Full name</label>', ""), "ambiguous_control_label"),
        (
            BASIC.replace("required", 'aria-describedby="missing" required'),
            "missing_question_context",
        ),
        (
            BASIC.replace(
                "</form>", '<button formaction="https://other.invalid">Go</button></form>'
            ),
            "alternate_submit_action",
        ),
        (BASIC + '<input id="external" name="external" form="f">', "external_form_control"),
        (BASIC + '<iframe src="https://other.invalid"></iframe>', "unsupported_embedded_content"),
        (
            BASIC + '<iframe class="no-captcha" src="https://other.invalid"></iframe>',
            "unsupported_embedded_content",
        ),
        (
            BASIC
            + '<div class="h-captcha"></div><iframe src="https://other.invalid/hcaptcha"></iframe>',
            "unsupported_embedded_content",
        ),
        (
            BASIC + '<object data="http://hcaptcha.com/checkbox"></object>',
            "unsupported_embedded_content",
        ),
        (BASIC + '<div role="combobox">Custom question</div>', "unsupported_custom_control"),
        (BASIC + "<div contenteditable>Custom question</div>", "unsupported_custom_control"),
        (
            BASIC + '<meta http-equiv="refresh" content="0;url=https://other.invalid">',
            "unsupported_navigation",
        ),
        (BASIC + '<base href="https://other.invalid">', "unsupported_navigation"),
        ("<form><button>Go</button></form>", "no_questions"),
    ],
)
def test_unsupported_or_ambiguous_html_refuses(source: str, reason: str) -> None:
    with pytest.raises(FormInspectionError, match=reason):
        inspect_saved_form(source, URL)


def test_duplicate_option_values_refuse() -> None:
    source = """<form><label for="q">Question</label><select id="q" name="q">
    <option value="same">Yes</option><option value="same">No</option></select></form>"""
    with pytest.raises(FormInspectionError, match="ambiguous_options"):
        inspect_saved_form(source, URL)


def test_excessive_nesting_refuses_before_recursion() -> None:
    with pytest.raises(FormInspectionError, match="html_nesting_too_deep"):
        inspect_saved_form("<div>" * 102 + BASIC + "</div>" * 102, URL)


def test_submit_wording_and_accessible_disclosures_remain_unmapped() -> None:
    source = BASIC.replace(
        "</form>",
        '<button type="submit">By submitting I certify eligibility.</button>'
        '<input type="submit" value="I attest to this">'
        '<div aria-label="I consent to screening"></div></form>',
    )
    snapshot = inspect_saved_form(source, URL)
    assert "By submitting I certify eligibility." in snapshot.form_text
    assert "I attest to this" in snapshot.form_text
    assert "I consent to screening" in snapshot.form_text


def test_accessible_name_and_placeholder_cannot_hide_legal_context() -> None:
    source = BASIC.replace(
        "required", 'required aria-label="Work authorization" placeholder="Current visa status"'
    )
    snapshot = inspect_saved_form(source, URL)
    assert snapshot.questions[0].label == "Full name"
    assert snapshot.questions[0].context == "Work authorization Current visa status"


def test_template_controls_refuse_before_partial_fill() -> None:
    with pytest.raises(FormInspectionError, match="unsupported_control"):
        inspect_saved_form(
            BASIC.replace("<input", "<template><input").replace("</form>", "</template></form>"),
            URL,
        )


@pytest.mark.parametrize("kind", ["select", "radio", "checkbox"])
def test_inverted_legal_option_tokens_refuse(kind: str) -> None:
    if kind == "select":
        field = (
            '<label for="q">Sponsorship?</label><select id="q" name="q">'
            '<option value="No">Yes</option></select>'
        )
    else:
        field = (
            '<fieldset><legend>Sponsorship?</legend><label for="q">'
            f'<input id="q" name="q" type="{kind}" value="No">Yes</label></fieldset>'
        )
    with pytest.raises(FormInspectionError, match="ambiguous_option_semantics"):
        inspect_saved_form(f"<form>{field}</form>", URL)


def test_option_display_label_attribute_cannot_invert_legal_answer() -> None:
    source = (
        '<form><label for="q">Sponsorship?</label><select id="q" name="q">'
        '<option label="No" value="Yes">Yes</option></select></form>'
    )
    with pytest.raises(FormInspectionError, match="ambiguous_option_semantics"):
        inspect_saved_form(source, URL)


def test_optgroup_legal_context_is_retained() -> None:
    source = (
        '<form><label for="q">Question</label><select id="q" name="q">'
        '<optgroup label="Work authorization"><option value="Yes">Yes</option>'
        "</optgroup></select></form>"
    )
    assert inspect_saved_form(source, URL).questions[0].context == "Work authorization"


def test_second_radio_label_legal_context_is_retained() -> None:
    source = """<form><fieldset><legend>Question</legend>
    <label for="a">Yes<input id="a" name="q" type="radio" value="Yes"></label>
    <label for="b" title="Work authorization">No
    <input id="b" name="q" type="radio" value="No"></label></fieldset></form>"""
    assert inspect_saved_form(source, URL).questions[0].context == "Work authorization"


@pytest.mark.parametrize(
    "widget",
    [
        '<div role="slider" aria-required="true"></div>',
        '<div role="future-role SPINBUTTON" aria-required="TRUE"></div>',
        '<div role="presentation\tCoMbObOx"></div>',
        '<div role="menuitemcheckbox"></div>',
        '<div role="radiogroup"></div>',
        '<div role="treegrid"></div>',
        '<div aria-required="false"></div>',
        '<div tabindex="0"></div>',
        '<div aria-valuenow="1"></div>',
        '<div contenteditable="plaintext-only"></div>',
        "<my-widget></my-widget>",
        '<button type="button" aria-pressed="false">Toggle</button>',
    ],
)
def test_unmodeled_widgets_refuse_even_with_known_native_questions(widget: str) -> None:
    with pytest.raises(FormInspectionError, match="unsupported_custom_control"):
        inspect_saved_form(BASIC.replace("</form>", f"{widget}</form>"), URL)


@pytest.mark.parametrize(
    "attributes,reason",
    [
        ('role="textbox slider"', "unsupported_custom_control"),
        ('role="sPiNbUtToN textbox"', "unsupported_custom_control"),
        ('aria-required=""', "invalid_aria_required"),
        ("aria-required", "invalid_aria_required"),
        ('aria-required=" true false "', "invalid_aria_required"),
        ('aria-required="yes"', "invalid_aria_required"),
    ],
)
def test_invalid_native_control_aria_refuses(attributes: str, reason: str) -> None:
    with pytest.raises(FormInspectionError, match=reason):
        inspect_saved_form(BASIC.replace("required", attributes), URL)


@pytest.mark.parametrize(
    "attributes,required",
    [
        ('role="TEXTBOX textbox" aria-required=" TRUE "', True),
        ('role="textbox" aria-required="false"', False),
        ('required aria-required="false"', True),
    ],
)
def test_native_aria_required_is_respected(attributes: str, required: bool) -> None:
    snapshot = inspect_saved_form(BASIC.replace("required", attributes), URL)
    assert snapshot.questions[0].required is required


def test_individual_required_checkbox_cannot_be_treated_as_any_group_choice() -> None:
    source = """<form><fieldset><legend>Contact methods</legend>
    <label for="a">Email<input id="a" name="contact" type="checkbox" value="Email"
    aria-required="true"></label>
    <label for="b">Phone<input id="b" name="contact" type="checkbox" value="Phone"></label>
    </fieldset></form>"""
    with pytest.raises(FormInspectionError, match="unsupported_required_checkbox_group"):
        inspect_saved_form(source, URL)


@pytest.mark.parametrize(
    "blank_option,trigger",
    [
        (
            '<option value="">Choose one</option>',
            '<button><img alt="I authorize a background check"></button>',
        ),
        (
            '<option value="">Choose one</option>',
            '<button><span aria-label="I authorize a background check"></span></button>',
        ),
        (
            '<option value="">Choose one</option>',
            '<button>I authorize a background <img alt="check"></button>',
        ),
        ('<option value="">I authorize a background check</option>', ""),
        ('<option value="" label="I authorize a background check">Choose one</option>', ""),
    ],
)
def test_unmapped_visual_attestation_refuses_auto_despite_approved_blank_answer(
    blank_option: str, trigger: str
) -> None:
    def decision(option: str, button: str) -> ApplyDecision:
        source = (
            '<form><label for="contact">Preferred contact method</label>'
            f'<select id="contact" name="contact">{option}'
            f'<option value="Phone">Phone</option></select>{button}</form>'
        )
        snapshot = inspect_saved_form(source, URL)
        now = datetime(2026, 11, 26, tzinfo=UTC)
        context = TrustedApplyContext(
            job_id=1,
            settings=ApplySettings(mode="auto", allowed_domains=("boards.greenhouse.io",)),
            form=snapshot,
            bindings=(
                AnswerBinding(
                    question_id="contact", source="answer_bank", source_id="AB-CONTACT", value=""
                ),
            ),
            current_bank=(
                AnswerBankEntry(
                    id="AB-CONTACT",
                    question="Preferred contact method",
                    value="",
                    is_legal=False,
                    approved_by_user=True,
                ),
            ),
            score=0.9,
            prepared_form_fingerprint=snapshot.fingerprint,
            current_source_fingerprint=snapshot.fingerprint,
            prepared_source_fingerprint=snapshot.fingerprint,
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
                job_id=1,
                target_identity=URL,
            ),
            kill_switch=KillSwitchSnapshot(available=True, environment_set=False, file_set=False),
            evaluated_at=now,
        )
        return evaluate_application(context, "auto")

    assert decision('<option value="">Choose one</option>', "").status == "auto_ready"
    assert decision(blank_option, trigger).reason == "legal_answer"


@pytest.mark.parametrize(
    "frame",
    [
        '<iframe src="https://newassets.hcaptcha.com/captcha/v1/static/hcaptcha.html"></iframe>',
        '<iframe src="https://www.google.com/recaptcha/api2/anchor"></iframe>',
        '<iframe src="https://challenges.cloudflare.com/turnstile/v0/frame"></iframe>',
    ],
)
def test_only_known_challenge_frames_are_exempt_and_still_detected(frame: str) -> None:
    snapshot = inspect_saved_form(BASIC + frame, URL)
    assert snapshot.captcha_detected is True
