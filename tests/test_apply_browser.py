"""Check local browser isolation and fill/capture boundaries without a browser."""

import hashlib
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest

from jobcopilot.apply.browser import (
    FillValue,
    SavedBrowserError,
    SavedFixtureSession,
    SyntheticUpload,
    _PlaywrightPage,
    create_saved_fixture_session,
    harden_saved_html,
)
from jobcopilot.apply.forms import inspect_form_controls
from jobcopilot.apply.schema import FormSnapshot

URL = "https://boards.greenhouse.io/synthetic/jobs/101"
FORM_ROOT = Path(__file__).parent / "fixtures" / "forms"
BASIC = '<form><label for="name">Full name</label><input id="name" name="name" required></form>'


def test_audit_screenshot_preserves_form_structure(tmp_path):
    class ScreenshotPage:
        html = BASIC

        def evaluate(self, expression):
            return self.html

        def screenshot(self, *, path, caret="hide", **kwargs):
            # Chromium's caret-hiding cleanup can leave an empty style attribute.
            if caret == "hide":
                self.html = self.html.replace(" required>", ' required style="">')
            Path(path).write_bytes(b"synthetic screenshot")

    page = _PlaywrightPage(None, None, None, ScreenshotPage())
    prepared = inspect_form_controls(page.content(), URL).snapshot
    page.screenshot(tmp_path / "audit.png")
    assert inspect_form_controls(page.content(), URL).snapshot == prepared


def test_owned_browser_cleanup_does_not_wait_for_context_shutdown():
    closed = []

    def pending_context_close():
        raise AssertionError("Synthetic pending context shutdown")

    page = _PlaywrightPage(
        SimpleNamespace(stop=lambda: closed.append("driver")),
        SimpleNamespace(close=lambda: closed.append("browser")),
        SimpleNamespace(close=pending_context_close),
        None,
    )
    page.close()
    page.close()
    assert closed == ["browser", "driver"]


class FakePage:
    def __init__(self) -> None:
        self.url = "about:blank"
        self.html = ""
        self.operations: list[str] = []
        self.fields: dict[str, object] = {}
        self.captures = 0

    def block_outbound(self) -> None:
        self.operations.append("block")

    def set_content(self, content: str) -> None:
        assert self.operations == ["block"]
        self.operations.append("set_content")
        self.html = content
        for control in inspect_form_controls(content, URL).controls:
            self.fields[control.question.name] = (
                [] if control.question.kind in {"checkbox", "file"} else ""
            )

    def content(self) -> str:
        return self.html

    def _field(self, element_id: str) -> tuple[str, str]:
        for control in inspect_form_controls(self.html, URL).controls:
            if element_id in control.element_ids:
                index = control.element_ids.index(element_id)
                return control.question.name, control.values[index] if control.values else ""
        raise AssertionError("unknown element")

    def fill(self, element_id: str, value: str) -> None:
        name, _ = self._field(element_id)
        self.fields[name] = value
        self.operations.append("fill")

    def select(self, element_id: str, value: str) -> None:
        self.fill(element_id, value)

    def check(self, element_id: str, checked: bool) -> None:
        name, value = self._field(element_id)
        current = self.fields[name]
        if isinstance(current, list):
            if checked and value not in current:
                current.append(value)
            elif not checked and value in current:
                current.remove(value)
        elif checked:
            self.fields[name] = value
        self.operations.append("check")

    def upload(self, element_id: str, upload: SyntheticUpload) -> None:
        name, _ = self._field(element_id)
        self.fields[name] = [{"filename": upload.filename, "bytes": list(upload.content)}]
        self.operations.append("upload")

    def evaluate(self, expression: str) -> object:
        if "async ()" in expression:
            return self.fields.copy()
        if expression == "() => window.__jhcLocalCapture.capture()":
            self.captures += 1
            return self.captures
        self.operations.append("install_capture")
        return None

    def screenshot(self, path: Path) -> None:
        path.write_bytes(b"synthetic PNG placeholder")

    def close(self) -> None:
        self.operations.append("close")


def session_for(tmp_path: Path, source: str = BASIC) -> tuple[SavedFixtureSession, FakePage]:
    path = tmp_path / "form.html"
    path.write_text(source, encoding="utf-8", newline="\n")
    page = FakePage()
    session = SavedFixtureSession(path, URL, hashlib.sha256(path.read_bytes()).hexdigest(), page)
    return session, page


def allow(snapshot: FormSnapshot) -> None:
    assert snapshot.url == URL


def refuse(snapshot: FormSnapshot) -> None:
    raise SavedBrowserError("policy_refused")


def test_hash_checked_before_browser_access(tmp_path: Path) -> None:
    path = tmp_path / "form.html"
    path.write_text(BASIC, encoding="utf-8", newline="\n")
    page = FakePage()
    with pytest.raises(SavedBrowserError, match="fixture_hash_mismatch"):
        SavedFixtureSession(path, URL, "0" * 64, page)
    assert page.operations == []
    # The factory also verifies before importing or launching the optional dependency.
    with pytest.raises(SavedBrowserError, match="fixture_hash_mismatch"):
        create_saved_fixture_session(path, URL, "0" * 64)


def test_imported_scripts_and_handlers_removed_before_page_load() -> None:
    safe = harden_saved_html(
        '<html><head><link rel="dns-prefetch" href="https://other.invalid">'
        '<script>fetch("https://other.invalid")</script></head><body>'
        + BASIC.replace("<form>", '<form onsubmit="fetch(1)">')
        + "</body></html>"
    )
    assert safe.startswith('<!doctype html><head><meta http-equiv="Content-Security-Policy"')
    assert "<script" not in safe
    assert "dns-prefetch" not in safe
    assert "onsubmit" not in safe
    assert "fetch" not in safe
    assert "form-action &#x27;none&#x27;" in safe
    assert "script-src &#x27;none&#x27;" in safe


def test_hardener_preserves_css_combinator_without_accepting_a_raw_text_escape() -> None:
    safe = harden_saved_html("<style>form > input { display: none }</style>" + BASIC)
    assert "form > input { display: none }" in safe
    safe = harden_saved_html("<style></style/><script>unexpected()</script></style>" + BASIC)
    assert "</style/>" not in safe


def test_assisted_fill_stops_with_zero_capture(tmp_path: Path) -> None:
    session, page = session_for(tmp_path)
    snapshot = session.open()
    assert page.operations[:2] == ["block", "set_content"]
    assert session.visible is True
    assert session.fill(snapshot, {"name": "Avery Synthetic"}, allow) == snapshot
    assert session.values() == {"name": "Avery Synthetic"}
    assert page.captures == 0


def test_local_capture_requires_recheck_and_is_one_shot(tmp_path: Path) -> None:
    session, page = session_for(tmp_path)
    snapshot = session.open()
    with pytest.raises(SavedBrowserError, match="capture_not_available"):
        session.capture_local(snapshot, allow)
    session.fill(snapshot, {"name": "Avery Synthetic"}, allow)
    with pytest.raises(SavedBrowserError, match="policy_refused"):
        session.capture_local(snapshot, refuse)
    assert page.captures == 0
    assert session.capture_local(snapshot, allow) == 1
    with pytest.raises(SavedBrowserError, match="capture_not_available"):
        session.capture_local(snapshot, allow)
    assert page.captures == 1


@pytest.mark.parametrize("bindings", [{}, {"name": "Avery", "unknown": "guess"}, {"name": ""}])
def test_invalid_bindings_cause_zero_writes(tmp_path: Path, bindings: dict[str, FillValue]) -> None:
    session, page = session_for(tmp_path)
    snapshot = session.open()
    with pytest.raises(SavedBrowserError):
        session.fill(snapshot, bindings, allow)
    assert "fill" not in page.operations
    assert page.captures == 0


def test_preflight_refusal_causes_zero_writes(tmp_path: Path) -> None:
    session, page = session_for(tmp_path)
    snapshot = session.open()
    with pytest.raises(SavedBrowserError, match="policy_refused"):
        session.fill(snapshot, {"name": "Avery Synthetic"}, refuse)
    assert "fill" not in page.operations


def test_native_aria_required_rejects_blank_before_writes(tmp_path: Path) -> None:
    session, page = session_for(tmp_path, BASIC.replace("required", 'aria-required="true"'))
    snapshot = session.open()
    assert snapshot.questions[0].required is True
    with pytest.raises(SavedBrowserError, match="invalid_answer"):
        session.fill(snapshot, {"name": ""}, allow)
    assert "fill" not in page.operations
    assert page.captures == 0


@pytest.mark.parametrize("stage", ["before_fill", "preflight", "after_fill", "recheck"])
def test_dom_changes_refuse_at_each_action_boundary(tmp_path: Path, stage: str) -> None:
    session, page = session_for(tmp_path)
    snapshot = session.open()

    def change(snapshot: FormSnapshot) -> None:
        page.html = page.html.replace("Full name", "New attestation")

    if stage == "before_fill":
        change(snapshot)
    if stage in {"before_fill", "preflight"}:
        with pytest.raises(SavedBrowserError, match="form_changed"):
            session.fill(
                snapshot, {"name": "Avery Synthetic"}, change if stage == "preflight" else allow
            )
        assert "fill" not in page.operations
    else:
        session.fill(snapshot, {"name": "Avery Synthetic"}, allow)
        if stage == "after_fill":
            change(snapshot)
        with pytest.raises(SavedBrowserError, match="form_changed"):
            session.capture_local(snapshot, change if stage == "recheck" else allow)
    assert page.captures == 0


def test_changed_value_refuses_before_capture(tmp_path: Path) -> None:
    session, page = session_for(tmp_path)
    snapshot = session.open()
    session.fill(snapshot, {"name": "Avery Synthetic"}, allow)
    page.fields["name"] = "Altered"
    with pytest.raises(SavedBrowserError, match="filled_values_changed"):
        session.capture_local(snapshot, allow)
    assert page.captures == 0


def test_navigation_refuses_before_fill(tmp_path: Path) -> None:
    session, page = session_for(tmp_path)
    snapshot = session.open()
    page.url = "https://other.invalid"
    with pytest.raises(SavedBrowserError, match="navigation_changed"):
        session.fill(snapshot, {"name": "Avery Synthetic"}, allow)
    assert "fill" not in page.operations


def test_captcha_refuses_before_writes(tmp_path: Path) -> None:
    session, page = session_for(
        tmp_path, BASIC.replace("</form>", '<div data-captcha="present"></div></form>')
    )
    snapshot = session.open()
    with pytest.raises(SavedBrowserError, match="captcha"):
        session.fill(snapshot, {"name": "Avery Synthetic"}, allow)
    assert "fill" not in page.operations


def test_removed_captcha_script_refuses_before_writes(tmp_path: Path) -> None:
    session, page = session_for(
        tmp_path, '<script src="https://other.invalid/captcha.js"></script>' + BASIC
    )
    snapshot = session.open()
    assert "captcha.js" not in page.content()
    assert snapshot.captcha_detected is True
    with pytest.raises(SavedBrowserError, match="captcha"):
        session.fill(snapshot, {"name": "Avery Synthetic"}, allow)
    assert "fill" not in page.operations


CHALLENGED = BASIC.replace("</form>", '<div class="h-captcha"></div></form>')


@pytest.mark.parametrize("handoff", [1, "true", None])
def test_captcha_handoff_requires_an_actual_true_flag(tmp_path: Path, handoff: object) -> None:
    session, page = session_for(tmp_path, CHALLENGED)
    snapshot = session.open()
    with pytest.raises(SavedBrowserError, match="captcha"):
        session.fill(
            snapshot, {"name": "Avery Synthetic"}, allow, challenge_handoff=cast(bool, handoff)
        )
    assert "fill" not in page.operations


def test_assisted_handoff_fills_without_touching_challenge_and_refuses_capture(
    tmp_path: Path,
) -> None:
    session, page = session_for(tmp_path, CHALLENGED)
    snapshot = session.open()
    assert snapshot.captcha_detected is True
    session.fill(snapshot, {"name": "Avery Synthetic"}, allow, challenge_handoff=True)
    assert page.fields["name"] == "Avery Synthetic"
    assert 'class="h-captcha"' in page.content()
    with pytest.raises(SavedBrowserError, match="^captcha$"):
        session.capture_local(snapshot, allow)
    assert page.captures == 0


def test_removed_challenge_script_still_blocks_capture_after_handoff(tmp_path: Path) -> None:
    session, page = session_for(
        tmp_path, '<script src="https://other.invalid/hcaptcha.js"></script>' + BASIC
    )
    snapshot = session.open()
    assert "hcaptcha.js" not in page.content()
    session.fill(snapshot, {"name": "Avery Synthetic"}, allow, challenge_handoff=True)
    with pytest.raises(SavedBrowserError, match="^captcha$"):
        session.capture_local(snapshot, allow)
    assert page.captures == 0


def test_callback_must_raise_or_return_none(tmp_path: Path) -> None:
    session, page = session_for(tmp_path)
    snapshot = session.open()
    with pytest.raises(SavedBrowserError, match="invalid_preflight_callback"):
        session.fill(snapshot, {"name": "Avery Synthetic"}, lambda snapshot: False)
    assert "fill" not in page.operations


@pytest.mark.parametrize(
    "filename,content,media_type",
    [
        ("../cv.txt", b"synthetic", "text/plain"),
        ("cv.exe", b"synthetic", "application/octet-stream"),
        ("cv.pdf", b"synthetic", "text/plain"),
        ("cv.txt", b"", "text/plain"),
        ("cv.txt", b"x" * 2_000_001, "text/plain"),
    ],
)
def test_uploads_are_bounded_bytes_with_no_source_path(
    filename: str, content: bytes, media_type: str
) -> None:
    with pytest.raises(SavedBrowserError, match="invalid_upload"):
        SyntheticUpload(filename, content, media_type)


def test_all_bindings_validated_before_any_write(tmp_path: Path) -> None:
    source = BASIC.replace(
        "</form>",
        '<label for="cv">Resume</label>'
        '<input id="cv" name="cv" type="file" accept=".pdf" required></form>',
    )
    session, page = session_for(tmp_path, source)
    snapshot = session.open()
    with pytest.raises(SavedBrowserError, match="upload_type_not_accepted"):
        session.fill(
            snapshot, {"name": "Avery", "cv": SyntheticUpload("synthetic.txt", b"synthetic")}, allow
        )
    assert "fill" not in page.operations
    assert "upload" not in page.operations


def test_exact_option_values_used_and_upload_bytes_retained(tmp_path: Path) -> None:
    source = """<form><label for="q">Question</label><select id="q" name="q" required>
    <option value="Remote">Remote</option></select>
    <label for="cv">Resume</label><input id="cv" name="cv" type="file" accept=".txt" required>
    <fieldset data-question-id="contact"><legend>Contact</legend>
    <label for="email"><input id="email" name="contact" type="checkbox"
    value="Email">Email</label>
    </fieldset></form>"""
    session, page = session_for(tmp_path, source)
    snapshot = session.open()
    upload = SyntheticUpload("synthetic.txt", b"Synthetic bytes")
    session.fill(snapshot, {"q": "Remote", "cv": upload, "contact": ("Email",)}, allow)
    assert session.values() == {
        "q": "Remote",
        "cv": [{"filename": "synthetic.txt", "bytes": list(upload.content)}],
        "contact": ["Email"],
    }
    assert session.capture_local(snapshot, allow) == 1
    assert page.captures == 1


def test_optional_blank_upload_remains_empty_at_capture(tmp_path: Path) -> None:
    source = BASIC.replace(
        "</form>", '<label for="cv">Resume</label><input id="cv" name="cv" type="file"></form>'
    )
    session, _ = session_for(tmp_path, source)
    snapshot = session.open()
    session.fill(snapshot, {"name": "Avery Synthetic", "cv": ""}, allow)
    assert session.capture_local(snapshot, allow) == 1


def test_blank_select_without_blank_option_refuses_before_writes(tmp_path: Path) -> None:
    source = BASIC.replace(
        "</form>",
        '<label for="q">Question</label><select id="q" name="q">'
        '<option value="Yes">Yes</option></select></form>',
    )
    session, page = session_for(tmp_path, source)
    snapshot = session.open()
    with pytest.raises(SavedBrowserError, match="no_blank_option"):
        session.fill(snapshot, {"name": "Avery Synthetic", "q": ""}, allow)
    assert "fill" not in page.operations


def test_hardening_adds_local_ids_by_native_control_position() -> None:
    source = (
        '<form><script><input name="ignored"></script><input name="a">'
        '<select name="b"></select><textarea name="c"></textarea></form>'
    )
    hardened = harden_saved_html(source, local_ids={0: "local-a", 2: "local-c"})
    assert '<input name="a" id="local-a">' in hardened
    assert '<select name="b">' in hardened
    assert '<textarea name="c" id="local-c">' in hardened
    with pytest.raises(SavedBrowserError, match="local_id_conflict"):
        harden_saved_html('<input id="existing">', local_ids={0: "local"})


def test_playwright_selector_matches_exact_ids_and_refuses_control_characters() -> None:
    port = _PlaywrightPage(None, None, None, None)
    assert port._selector("nom-é") == '[id="nom-é"]'
    assert port._selector('a"b\\c') == '[id="a\\"b\\\\c"]'
    with pytest.raises(SavedBrowserError, match="unsafe_element_id"):
        port._selector("first\nname")
