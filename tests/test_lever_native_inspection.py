"""Check read-only inspection of original synthetic Lever form patterns."""

import hashlib
from pathlib import Path

import pytest

from jobcopilot.apply.handlers.lever import LeverInspectionError, inspect_lever_native_controls

URL = "https://jobs.lever.co/synthetic-ceramics/01234567-89ab-cdef-0123-456789abcdef/apply"
FIXTURE = Path(__file__).parent / "fixtures" / "lever-native" / "wrapped-controls.html"
FIXTURE_SHA256 = "306d2385010a62f0b7437267151a3af6230fef13ac9fbd446b9fb5c4f7b9e0b4"


def inspect_markup(markup: str, url: str = URL):
    source = markup.encode("utf-8")
    return inspect_lever_native_controls(source, url, hashlib.sha256(source).hexdigest())


def test_private_capture_patterns_are_represented_without_normalizing_source():
    source = FIXTURE.read_bytes()
    result = inspect_lever_native_controls(source, URL, FIXTURE_SHA256)
    assert FIXTURE.read_bytes() == source
    assert result.source_sha256 == FIXTURE_SHA256
    assert result.logical_url == URL
    assert result.form_count == 1
    assert result.form_id == "workshop-application"
    assert result.hidden_control_count == 2
    assert "synthetic-hidden-value" not in repr(result)

    workshop, email = result.controls[:2]
    assert (workshop.name, workshop.kind, workshop.occurrence) == ("workshop_name", "text", 1)
    assert (workshop.original_id, workshop.label, workshop.required_attribute) == (
        None,
        "Workshop name",
        True,
    )
    assert (email.original_id, email.label, email.kind) == (
        "reply-address",
        "Reply address",
        "email",
    )

    kiln = [control for control in result.controls if control.name == "kiln"]
    assert [
        (control.kind, control.occurrence, control.label, control.value) for control in kiln
    ] == [
        ("radio", 1, "Early firing", "early"),
        ("radio", 2, "Late firing", "late"),
    ]
    assert {control.group_label for control in kiln} == {"Preferred kiln session"}
    sharing = [control for control in result.controls if control.name == "sharing"]
    assert {control.group_label for control in sharing} == {"Display and share your sample?"}
    assert {control.context for control in sharing} == {
        ("The studio can photograph your sample if you consent.",)
    }
    assert not any(control.required_attribute for control in sharing)

    materials = [
        (control.kind, control.occurrence, control.label)
        for control in result.controls
        if control.name == "materials"
    ]
    assert materials == [
        ("checkbox", 1, "Porcelain"),
        ("checkbox", 2, "Stoneware"),
        ("text", 1, "Other clay"),
    ]
    tools = [control for control in result.controls if control.name == "tools"]
    assert [control.value for control in tools] == ["wire", "sponge"]
    assert {control.group_label for control in tools} == {"Workshop tools"}
    select = next(control for control in result.controls if control.name == "activity")
    assert select.kind == "select" and select.label == "Activity"
    assert select.context == ("This selection is for the workshop schedule.",)
    assert [(option.label, option.value) for option in select.options] == [
        ("Choose an activity", ""),
        ("Glazing & firing", "glaze A"),
    ]
    assert {"mixed_group_validation_unresolved", "captcha_indicated"} <= set(result.blockers)
    assert "missing_control_identity" not in result.blockers
    assert result.challenge_state == "indicated"


def test_absent_marker_leaves_challenge_unknown_and_retains_exact_attribute_value():
    result = inspect_markup(
        "<form><fieldset><legend>Choose samples</legend>"
        '<label><input type=checkbox name=sample value="  amber  "> Amber &amp; sand</label>'
        "</fieldset></form>",
        URL.replace("jobs.lever.co", "jobs.eu.lever.co"),
    )
    (control,) = result.controls
    assert (control.label, control.value, control.group_label) == (
        "Amber & sand",
        "  amber  ",
        "Choose samples",
    )
    assert result.challenge_state == "unknown"
    assert "captcha_indicated" not in result.blockers


def test_inline_label_markup_preserves_text_node_boundaries():
    result = inspect_markup(
        "<form><label>Reply<span>*</span><input name=reply></label>"
        "<label><span>Sample </span><span> title</span><input name=sample></label></form>"
    )
    assert [control.label for control in result.controls] == ["Reply*", "Sample title"]


def test_empty_explicit_for_does_not_associate_wrapped_control():
    result = inspect_markup('<form><label for="">Name <input name=person></label></form>')
    assert result.controls[0].label is None
    assert "missing_control_label" in result.blockers


def test_select_preserves_explicit_empty_option_label():
    result = inspect_markup(
        '<form><label>Sample <select name=sample><option label="" value=v>Visible text</option>'
        "</select></label></form>"
    )
    assert [(option.label, option.value) for option in result.controls[0].options] == [("", "v")]
    assert "ambiguous_option_mapping" in result.blockers


@pytest.mark.parametrize(
    "options",
    [
        "<option value=a>Alpha<option value=b>Beta",
        "<optgroup label=One><option value=a>Alpha<optgroup label=Two><option value=b>Beta",
    ],
)
def test_select_option_labels_respect_implied_ends(options):
    result = inspect_markup(
        f"<form><label>Choose <select name=choice>{options}</select></label></form>"
    )
    assert [(option.label, option.value) for option in result.controls[0].options] == [
        ("Alpha", "a"),
        ("Beta", "b"),
    ]


def test_textarea_markup_remains_inert_text():
    result = inspect_markup(
        "<form><label>Essay "
        "<textarea name=essay><input name=phantom value=opaque></textarea></label>"
        "<label>Email <input name=email type=email></label></form>"
    )
    assert [control.name for control in result.controls] == ["essay", "email"]
    assert result.form_control_count == 2 and "opaque" not in repr(result)


def test_nested_fieldset_preserves_outer_disclosure():
    result = inspect_markup(
        "<form><fieldset><legend>Permission to contact my employer</legend>"
        "<fieldset><legend>Preference</legend>"
        "<label>Yes<input name=contact type=radio value=yes></label>"
        "<label>No<input name=contact type=radio value=no></label></fieldset></fieldset></form>"
    )
    assert {control.group_label for control in result.controls} == {"Preference"}
    assert {control.context for control in result.controls} == {
        ("Permission to contact my employer",)
    }
    assert "unresolved_group_context" in result.blockers


def test_descriptive_control_attributes_preserve_exact_text_with_html_label():
    result = inspect_markup(
        '<form><label>Name <input name=person aria-label="I consent to a background check" '
        'aria-description=" Details &amp; limits " title="Employer reference" '
        'placeholder="Full name"></label></form>'
    )
    (control,) = result.controls
    assert control.label == "Name"
    assert set(control.context) == {
        "I consent to a background check",
        " Details & limits ",
        "Employer reference",
        "Full name",
    }


def test_nested_implicit_label_associates_only_its_first_labelable_descendant():
    result = inspect_markup(
        "<form><label>Outer <label>First <input name=first></label>"
        "<label>Second <input name=second></label></label></form>"
    )
    assert [control.label for control in result.controls] == [None, "Second"]
    assert "ambiguous_control_label" in result.blockers


def test_hidden_control_values_options_and_context_are_not_exposed():
    result = inspect_markup(
        '<form><label style="display: none !important">Token '
        "<input name=token value=secret1></label>"
        '<label>Token <input name=token style="visibility:hidden" value=secret2></label>'
        '<div aria-hidden="true"><label>Token <input name=token value=secret3></label></div>'
        "<div inert><label>Token <input name=token value=secret4></label></div>"
        "<label aria-describedby=private-help>Sample "
        "<select name=sample aria-describedby=private-help>"
        "<option value=visible>Visible choice</option>"
        "<option hidden value=secret5>Private choice</option></select></label>"
        "<p id=private-help hidden>secret6</p></form>"
    )
    assert result.hidden_control_count == 4
    (control,) = result.controls
    assert control.name == "sample"
    assert [(option.label, option.value) for option in control.options] == [
        ("Visible choice", "visible")
    ]
    assert control.context == ()
    assert "secret" not in repr(result)
    assert "ambiguous_option_mapping" in result.blockers
    assert "unresolved_control_context" in result.blockers


def test_hidden_mixed_group_member_keeps_validation_blocker():
    result = inspect_markup(
        "<form><fieldset><legend>Material</legend>"
        "<label>Glaze<input name=material type=checkbox value=glaze></label>"
        '<label style="display:none">Other<input name=material type=text value=opaque></label>'
        "</fieldset></form>"
    )
    assert [(control.kind, control.value) for control in result.controls] == [("checkbox", "glaze")]
    assert result.hidden_control_count == 1 and "opaque" not in repr(result)
    assert "mixed_group_validation_unresolved" in result.blockers


def test_hcaptcha_resource_outside_form_is_preserved_without_running_it():
    result = inspect_markup(
        '<script src="https://js.hcaptcha.com/1/api.js"></script>'
        "<form><label>Name <input name=display_name></label></form>"
    )
    assert result.challenge_state == "indicated"
    assert "captcha_indicated" in result.blockers


@pytest.mark.parametrize(
    ("markup", "blocker"),
    [
        (
            "<label>First<input name=alias></label><label>Second<input name=alias></label>",
            "ambiguous_control_identity",
        ),
        (
            "<fieldset><legend>Pick a glaze</legend>"
            "<label>First<input name=glaze type=radio value=x></label>"
            "<label>Second<input name=glaze type=radio value=x></label></fieldset>",
            "ambiguous_option_mapping",
        ),
        (
            "<label for=contact>Some text</label>"
            "<label>Different text<input id=contact name=contact></label>",
            "ambiguous_control_label",
        ),
        (
            "<label>Unnamed<input type=checkbox value=x></label>",
            "missing_control_identity",
        ),
        (
            "<label>Other form<input form=elsewhere name=external></label>",
            "external_form_association",
        ),
    ],
)
def test_unproved_native_identity_or_mapping_is_reported_as_blocked(markup, blocker):
    result = inspect_markup(f'<form id="scope">{markup}</form>')
    assert blocker in result.blockers


@pytest.mark.parametrize("markup", ["<p>No form</p>", "<form></form><form></form>"])
def test_ambiguous_form_scope_keeps_count_and_refuses_control_attribution(markup):
    result = inspect_markup(markup)
    assert result.form_count in {0, 2}
    assert result.form_id is None and result.controls == ()
    assert "ambiguous_form_count" in result.blockers


@pytest.mark.parametrize(
    "target",
    [
        URL.replace("https:", "http:"),
        URL.replace("jobs.lever.co", "jobs.lever.co.example.invalid"),
        URL.replace("jobs.lever.co", "boards.greenhouse.io"),
        URL.replace("/apply", "/application"),
        URL.replace("synthetic-ceramics", "synthetic%2fceramics"),
    ],
)
def test_nonlever_or_nonapplication_url_is_refused(target):
    with pytest.raises(LeverInspectionError, match="invalid_lever_url"):
        inspect_markup('<form><label>Label <input name="name"></label></form>', target)


def test_hash_and_markup_integrity():
    with pytest.raises(LeverInspectionError, match="source_hash_mismatch"):
        inspect_lever_native_controls(FIXTURE.read_bytes() + b" ", URL, FIXTURE_SHA256)
    with pytest.raises(LeverInspectionError, match="duplicate_attribute"):
        inspect_markup('<form><input name="one" name="other"></form>')
