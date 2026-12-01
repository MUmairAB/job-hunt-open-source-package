"""Fill hardened saved-form reproductions with no submission transport."""

import hashlib
import html
import importlib
import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Protocol, cast

from jobcopilot.apply.forms import (
    MAX_HTML_BYTES,
    FormControl,
    GreenhouseOptionContract,
    InspectedForm,
    _inspect_form_controls,
    inspect_form_controls,
)
from jobcopilot.apply.schema import FormSnapshot

LOCAL_CSP = (
    "default-src 'none'; script-src 'none'; style-src 'unsafe-inline'; "
    "connect-src 'none'; form-action 'none'; base-uri 'none'; "
    "object-src 'none'; frame-src 'none'"
)
MAX_UPLOAD_BYTES = 2_000_000


class SavedBrowserError(ValueError):
    """Refuse a local browser operation without recording applicant content."""


@dataclass(frozen=True)
class SyntheticUpload:
    """Carry caller-provided upload bytes without reading a filesystem path."""

    filename: str
    content: bytes
    media_type: str = "text/plain"

    def __post_init__(self) -> None:
        extension = Path(self.filename).suffix.lower()
        if (
            not self.filename
            or "/" in self.filename
            or "\\" in self.filename
            or extension not in {".txt", ".pdf"}
            or not self.content
            or len(self.content) > MAX_UPLOAD_BYTES
            or self.media_type != {".txt": "text/plain", ".pdf": "application/pdf"}.get(extension)
        ):
            raise SavedBrowserError("invalid_upload")


FillValue = str | tuple[str, ...] | SyntheticUpload
TrustedCheck = Callable[[FormSnapshot], object]


class SavedPagePort(Protocol):
    """Expose only isolated page operations needed by the saved-form driver."""

    @property
    def url(self) -> str: ...
    def block_outbound(self) -> None: ...
    def set_content(self, content: str) -> None: ...
    def content(self) -> str: ...
    def fill(self, element_id: str, value: str) -> None: ...
    def select(self, element_id: str, value: str) -> None: ...
    def check(self, element_id: str, checked: bool) -> None: ...
    def upload(self, element_id: str, upload: SyntheticUpload) -> None: ...
    def evaluate(self, expression: str) -> object: ...
    def screenshot(self, path: Path) -> None: ...
    def close(self) -> None: ...


class _HardenHTML(HTMLParser):
    def __init__(self, local_ids: Mapping[int, str] | None = None) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.script_depth = 0
        self.in_style = False
        self.local_ids = dict(local_ids or {})
        self.control_ordinal = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "script":
            self.script_depth += 1
        if self.script_depth:
            return
        if tag in {"input", "select", "textarea", "button"}:
            local_id = self.local_ids.get(self.control_ordinal)
            self.control_ordinal += 1
            if local_id is not None:
                if any(key == "id" for key, _ in attrs):
                    raise SavedBrowserError("local_id_conflict")
                attrs = [*attrs, ("id", local_id)]
        if tag == "link":
            return
        if tag == "meta" and any(
            key == "http-equiv" and (value or "").strip().lower() == "content-security-policy"
            for key, value in attrs
        ):
            return
        if tag == "style":
            self.in_style = True
        safe_attrs = [
            (key, value)
            for key, value in attrs
            if not key.startswith("on") and key not in {"srcdoc", "autofocus"}
        ]
        self.parts.append(
            "<"
            + tag
            + "".join(
                " "
                + key
                + ('="' + html.escape(value, quote=True) + '"' if value is not None else "")
                for key, value in safe_attrs
            )
            + ">"
        )

    def handle_endtag(self, tag: str) -> None:
        if tag == "script":
            self.script_depth = max(0, self.script_depth - 1)
            return
        if not self.script_depth:
            if tag == "style":
                self.in_style = False
            self.parts.append(f"</{tag}>")

    def handle_data(self, data: str) -> None:
        if not self.script_depth:
            if self.in_style:
                # The browser accepts more raw-text end-tag spellings than HTMLParser.
                self.parts.append(re.sub(r"</style(?=[\s/>])", r"<\\/style", data, flags=re.I))
            else:
                self.parts.append(html.escape(data))


def harden_saved_html(source: str, *, local_ids: Mapping[int, str] | None = None) -> str:
    """Remove scripts and event handlers and put the blocking CSP first in the head.

    `local_ids` adds an ID to the native control at each zero-based document position.
    """
    parser = _HardenHTML(local_ids)
    parser.feed(source)
    parser.close()
    return (
        '<!doctype html><head><meta http-equiv="Content-Security-Policy" content="'
        + html.escape(LOCAL_CSP, quote=True)
        + '"></head>'
        + "".join(parser.parts)
    )


_INSTALL_CAPTURE = """() => {
  const form = document.querySelector('form');
  let localEvent;
  let count = 0;
  let entries = [];
  // Native submit() skips the submit event, even when the listener prevents every event.
  Object.defineProperty(HTMLFormElement.prototype, 'submit', {
    value() {}, writable: false, configurable: false
  });
  document.addEventListener('submit', event => {
    event.preventDefault();
    event.stopImmediatePropagation();
    if (event !== localEvent || event.target !== form) return;
    count += 1;
    entries = Array.from(new FormData(form).entries(), ([k,v]) =>
      [k, typeof v === 'string' ? v : v.name]);
  }, true);
  Object.defineProperty(window, '__jhcLocalCapture', {value: Object.freeze({
    get count() { return count; },
    get entries() { return entries.map(entry => entry.slice()); },
    capture() {
      if (count || document.querySelector('form') !== form ||
          !HTMLFormElement.prototype.checkValidity.call(form))
        throw new Error('invalid_local_form');
      localEvent = new Event('submit', {bubbles: true, cancelable: true});
      try {
        const accepted = EventTarget.prototype.dispatchEvent.call(form, localEvent);
        if (accepted || !localEvent.defaultPrevented) throw new Error('capture_not_prevented');
        return count;
      } finally {
        localEvent = undefined;
      }
    }
  })});
  return null;
}"""

_OBSERVE_OPTIONS = """() => {
  const choices = [];
  const available = node => {
    const style = getComputedStyle(node);
    return !node.matches(':disabled') && !node.closest('[hidden],[inert]') &&
      style.visibility === 'visible' && style.display !== 'none';
  };
  for (const field of document.querySelector('form').elements) {
    if (field instanceof HTMLSelectElement) {
      choices.push([field.id, Array.from(field.options, option => {
        const group = option.closest('optgroup');
        const visible = available(option) && (!group || available(group));
        return [visible ? option.label : '', option.value, option.selected];
      })]);
    } else if (field instanceof HTMLInputElement && ['radio','checkbox'].includes(field.type)) {
      const label = field.labels.length === 1 ? field.labels[0] : null;
      const visible = label && label.getClientRects().length && available(label);
      choices.push([field.id, [[visible ? label.innerText : '', field.value, field.checked]]]);
    }
  }
  return Object.fromEntries(choices);
}"""


class SavedFixtureSession:
    """Map one verified local file to a logical URL inside an isolated page.

    The logical URL is metadata. This class never navigates to it. Imported
    scripts are removed; local capture uses an independent prevented listener.
    This measures a hardened reproduction, not a provider's live JavaScript.
    """

    def __init__(
        self,
        html_path: Path,
        logical_url: str,
        expected_sha256: str,
        page: SavedPagePort,
        *,
        visible: bool = True,
        option_contract: GreenhouseOptionContract | None = None,
    ) -> None:
        source = html_path.read_bytes()
        if len(source) > MAX_HTML_BYTES or hashlib.sha256(source).hexdigest() != expected_sha256:
            raise SavedBrowserError("fixture_hash_mismatch")
        self._source = source.decode("utf-8")
        self.logical_url = logical_url
        self.page = page
        self.visible = visible
        self._opened = False
        self._captured = False
        self._filled: dict[str, FillValue] | None = None
        # Inspect the source before its markup reaches a browser.
        self._source_captcha = inspect_form_controls(
            self._source, logical_url, option_contract=option_contract
        ).snapshot.captcha_detected
        self._option_contract = option_contract

    def open(self) -> FormSnapshot:
        if self._opened:
            raise SavedBrowserError("session_already_open")
        self.page.block_outbound()
        if self.page.url != "about:blank":
            raise SavedBrowserError("nonlocal_page")
        self.page.set_content(harden_saved_html(self._source))
        if self.page.url != "about:blank":
            raise SavedBrowserError("navigation_changed")
        self.page.evaluate(_INSTALL_CAPTURE)
        self._opened = True
        return self.inspect()

    def inspect(self) -> FormSnapshot:
        self._require_local()
        return self._inspect_page().snapshot

    def _require_local(self) -> None:
        if not self._opened or self.page.url != "about:blank":
            raise SavedBrowserError("navigation_changed")

    def _inspect_page(self, bindings: Mapping[str, FillValue] | None = None) -> InspectedForm:
        inspected = _inspect_form_controls(
            self.page.content(), self.logical_url, self._option_contract
        )
        self._assert_observed_options(inspected.controls, bindings)
        # A removed script can be the only signal of a challenge in the saved source.
        if self._source_captcha and not inspected.snapshot.captcha_detected:
            snapshot = inspected.snapshot.model_copy(update={"captcha_detected": True})
            return InspectedForm(snapshot, inspected.controls)
        return inspected

    def _current(
        self, expected: FormSnapshot, bindings: Mapping[str, FillValue] | None = None
    ) -> tuple[FormSnapshot, tuple[FormControl, ...]]:
        self._require_local()
        inspected = self._inspect_page(bindings)
        if inspected.snapshot != expected:
            raise SavedBrowserError("form_changed")
        return inspected.snapshot, inspected.controls

    def _assert_observed_options(
        self, controls: tuple[FormControl, ...], bindings: Mapping[str, FillValue] | None
    ) -> None:
        mapped = [control for control in controls if control.verified_option_mapping]
        if not mapped:
            return
        result = self.page.evaluate(_OBSERVE_OPTIONS)
        if not isinstance(result, dict):
            raise SavedBrowserError("option_mapping_changed")
        for control in mapped:
            expected_pairs = list(zip(control.question.options, control.values, strict=True))
            select = control.question.kind == "select"
            selected: list[tuple[str, str]] = []
            for index, element_id in enumerate(control.element_ids):
                observed = result.get(element_id)
                if not isinstance(observed, list) or any(
                    not isinstance(item, list)
                    or len(item) != 3
                    or not isinstance(item[0], str)
                    or not isinstance(item[1], str)
                    or type(item[2]) is not bool
                    for item in observed
                ):
                    raise SavedBrowserError("option_mapping_changed")
                pairs = [(" ".join(label.split()), token) for label, token, _ in observed if token]
                if select:
                    correct = pairs == expected_pairs and (
                        len(observed) == len(pairs) + int(control.allows_blank)
                    )
                else:
                    correct = len(observed) == 1 and pairs == [expected_pairs[index]]
                if not correct:
                    raise SavedBrowserError("option_mapping_changed")
                selected.extend(
                    (" ".join(label.split()), token)
                    for label, token, chosen in observed
                    if token and chosen
                )
            if bindings is not None:
                binding = bindings.get(control.question.id)
                choices = binding if isinstance(binding, tuple) else (binding,)
                if selected != [pair for pair in expected_pairs if pair[0] in choices]:
                    raise SavedBrowserError("filled_values_changed")

    def fill(
        self,
        expected: FormSnapshot,
        bindings: Mapping[str, FillValue],
        preflight: TrustedCheck,
        *,
        challenge_handoff: bool = False,
    ) -> FormSnapshot:
        """Write validated answers; a detected challenge needs explicit Assisted handoff."""
        bindings = dict(bindings)
        current, controls = self._current(expected)
        # The challenge itself is never written, removed or solved; the user completes it.
        if current.captcha_detected is None or (
            current.captcha_detected and challenge_handoff is not True
        ):
            raise SavedBrowserError("captcha")
        if set(bindings) != {control.question.id for control in controls}:
            raise SavedBrowserError("unknown_question")
        # Validate every binding before the first browser write.
        initial_values = self.values()
        for control in controls:
            if (
                control.question.kind == "radio"
                and bindings[control.question.id] == ""
                and initial_values.get(control.question.name)
            ):
                raise SavedBrowserError("preselected_radio_conflict")
            self._validate_value(control, bindings[control.question.id])
        if preflight(current) is not None:
            raise SavedBrowserError("invalid_preflight_callback")
        self._current(expected)
        self._filled = None
        for control in controls:
            value = bindings[control.question.id]
            kind = control.question.kind
            if kind == "file":
                if isinstance(value, SyntheticUpload):
                    self.page.upload(control.element_ids[0], value)
            elif kind in {"checkbox", "radio"}:
                assert isinstance(value, (str, tuple))
                choices = (value,) if isinstance(value, str) else value
                for element_id, option in zip(
                    control.element_ids, control.question.options, strict=True
                ):
                    if kind == "checkbox" or option in choices:
                        self.page.check(element_id, option in choices)
            elif kind == "select":
                assert isinstance(value, str)
                selected = control.values[control.question.options.index(value)] if value else ""
                self.page.select(control.element_ids[0], selected)
            else:
                assert isinstance(value, str)
                self.page.fill(control.element_ids[0], value)
        current, controls = self._current(expected, bindings)
        self._assert_filled_values(controls, bindings)
        self._filled = dict(bindings)
        return current

    @staticmethod
    def _validate_value(control: FormControl, value: FillValue) -> None:
        question = control.question
        if question.kind == "file":
            if not isinstance(value, SyntheticUpload):
                if value == "" and not question.required:
                    return
                raise SavedBrowserError("missing_upload")
            if control.accept and not any(
                item in {Path(value.filename).suffix.lower(), value.media_type}
                for item in control.accept
            ):
                raise SavedBrowserError("upload_type_not_accepted")
        elif question.kind == "checkbox":
            if (
                not isinstance(value, tuple)
                or any(not isinstance(item, str) for item in value)
                or len(set(value)) != len(value)
                or not set(value).issubset(question.options)
                or (question.required and not value)
            ):
                raise SavedBrowserError("invalid_checkbox_answer")
        elif not isinstance(value, str) or (question.required and not value.strip()):
            raise SavedBrowserError("invalid_answer")
        elif question.kind == "select" and not value and not control.allows_blank:
            raise SavedBrowserError("no_blank_option")
        elif question.kind in {"select", "radio"} and value and value not in question.options:
            raise SavedBrowserError("unknown_option")

    def capture_local(self, expected: FormSnapshot, recheck: TrustedCheck) -> int:
        if self._captured or self._filled is None:
            raise SavedBrowserError("capture_not_available")
        current, controls = self._current(expected, self._filled)
        # Assisted handoff can fill a challenged form; no automatic effect may follow it.
        if current.captcha_detected is not False:
            raise SavedBrowserError("captcha")
        self._assert_filled_values(controls, self._filled)
        if recheck(current) is not None:
            raise SavedBrowserError("invalid_preflight_callback")
        _, controls = self._current(expected, self._filled)
        self._assert_filled_values(controls, self._filled)
        # Set the one-shot flag before dispatch: uncertain outcomes cannot retry.
        self._captured = True
        result = self.page.evaluate("() => window.__jhcLocalCapture.capture()")
        if type(result) is not int or result != 1:
            raise SavedBrowserError("unexpected_local_capture_count")
        return result

    def values(self) -> dict[str, object]:
        self._require_local()
        result = self.page.evaluate("""async () => {
          const values = {};
          for (const field of document.querySelector('form').elements) {
            if (!field.name || ['submit','button','reset'].includes(field.type)) continue;
            if (field.type === 'checkbox') {
              values[field.name] ??= [];
              if (field.checked) values[field.name].push(field.value);
            } else if (field.type === 'radio') {
              values[field.name] ??= '';
              if (field.checked) values[field.name] = field.value;
            } else if (field.type === 'file') {
              values[field.name] = await Promise.all(Array.from(field.files, async file =>
                ({filename:file.name,
                  bytes:Array.from(new Uint8Array(await file.arrayBuffer()))})));
            } else values[field.name] = field.value;
          }
          return values;
        }""")
        if not isinstance(result, dict) or any(not isinstance(key, str) for key in result):
            raise SavedBrowserError("invalid_observed_values")
        return cast(dict[str, object], result)

    def _assert_filled_values(
        self, controls: tuple[FormControl, ...], bindings: Mapping[str, FillValue]
    ) -> None:
        actual = self.values()
        for control in controls:
            expected = bindings[control.question.id]
            observed = actual.get(control.question.name)
            if isinstance(expected, SyntheticUpload):
                correct = observed == [
                    {"filename": expected.filename, "bytes": list(expected.content)}
                ]
            elif control.question.kind == "file" and expected == "":
                correct = observed == []
            elif control.question.kind in {"checkbox", "radio", "select"}:
                choices = (
                    expected if isinstance(expected, tuple) else ((expected,) if expected else ())
                )
                mapped = [
                    value
                    for option, value in zip(control.question.options, control.values, strict=True)
                    if option in choices
                ]
                correct = (
                    sorted(observed) == sorted(mapped)
                    if isinstance(observed, list)
                    else observed == (mapped[0] if mapped else "")
                )
            else:
                correct = observed == expected
            if not correct:
                raise SavedBrowserError("filled_values_changed")

    def save_private_artifacts(self, directory: Path) -> tuple[Path, Path]:
        self._require_local()
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        html_path, screenshot_path = directory / "form.html", directory / "form.png"
        html_path.write_text(self.page.content(), encoding="utf-8")
        html_path.chmod(0o600)
        self.page.screenshot(screenshot_path)
        screenshot_path.chmod(0o600)
        return html_path, screenshot_path

    def close(self) -> None:
        self.page.close()
        self._opened = False


# Provider handlers validate planned answers with the same rules before any write.
validate_fill_value = SavedFixtureSession._validate_value


class _PlaywrightPage:
    def __init__(self, playwright: Any, browser: Any, context: Any, page: Any) -> None:
        self._closed = False
        self._playwright, self._browser, self._context, self._page = (
            playwright,
            browser,
            context,
            page,
        )

    @property
    def url(self) -> str:
        return cast(str, self._page.url)

    def block_outbound(self) -> None:
        self._context.route("**/*", lambda route: route.abort())
        self._context.route_web_socket("**/*", lambda websocket: websocket.close())

    def set_content(self, content: str) -> None:
        self._page.set_content(content, wait_until="domcontentloaded", timeout=10000)

    def content(self) -> str:
        # Record computed-hidden controls on a clone, leaving the live DOM intact.
        return cast(
            str,
            self._page.evaluate("""() => {
          const clone = document.documentElement.cloneNode(true);
          const originals = document.querySelectorAll('input,select,textarea');
          const copies = clone.querySelectorAll('input,select,textarea');
          originals.forEach((node, i) => {
            const style = getComputedStyle(node);
            if (!node.getClientRects().length || style.visibility === 'hidden' ||
                style.display === 'none')
              copies[i].setAttribute('data-jhc-hidden','true');
          });
          return clone.outerHTML;
        }"""),
        )

    def _selector(self, element_id: str) -> str:
        # JSON quote and backslash escapes match CSS; control characters would not.
        if any(ord(character) < 32 or ord(character) == 127 for character in element_id):
            raise SavedBrowserError("unsafe_element_id")
        return "[id=" + json.dumps(element_id, ensure_ascii=False) + "]"

    def fill(self, element_id: str, value: str) -> None:
        self._page.locator(self._selector(element_id)).fill(value, timeout=5000)

    def select(self, element_id: str, value: str) -> None:
        self._page.locator(self._selector(element_id)).select_option(value=value, timeout=5000)

    def check(self, element_id: str, checked: bool) -> None:
        self._page.locator(self._selector(element_id)).set_checked(checked, timeout=5000)

    def upload(self, element_id: str, upload: SyntheticUpload) -> None:
        self._page.locator(self._selector(element_id)).set_input_files(
            {"name": upload.filename, "mimeType": upload.media_type, "buffer": upload.content},
            timeout=5000,
        )

    def evaluate(self, expression: str) -> object:
        return self._page.evaluate(expression)

    def screenshot(self, path: Path) -> None:
        # Caret hiding can leave empty inline styles and change the form fingerprint.
        self._page.screenshot(path=str(path), full_page=True, timeout=5000, caret="initial")

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            # This browser owns every context; stop it without waiting on pending context work.
            self._browser.close()
        finally:
            self._playwright.stop()


def create_saved_fixture_session(
    html_path: Path,
    logical_url: str,
    expected_sha256: str,
    *,
    visible: bool = True,
    executable_path: str | None = None,
    option_contract: GreenhouseOptionContract | None = None,
) -> SavedFixtureSession:
    """Lazily launch a fresh browser with no persistent user profile or live URL."""
    # Verify before importing or launching the optional browser dependency.
    source = html_path.read_bytes()
    if len(source) > MAX_HTML_BYTES or hashlib.sha256(source).hexdigest() != expected_sha256:
        raise SavedBrowserError("fixture_hash_mismatch")
    inspect_form_controls(source.decode("utf-8"), logical_url, option_contract=option_contract)
    try:
        module = importlib.import_module("playwright.sync_api")
    except ModuleNotFoundError as error:
        raise SavedBrowserError("optional_browser_dependency_missing") from error
    playwright = module.sync_playwright().start()
    try:
        browser = playwright.chromium.launch(headless=not visible, executable_path=executable_path)
        context = browser.new_context(service_workers="block", accept_downloads=False)
        page = context.new_page()
        port = _PlaywrightPage(playwright, browser, context, page)
        return SavedFixtureSession(
            html_path,
            logical_url,
            expected_sha256,
            port,
            visible=visible,
            option_contract=option_contract,
        )
    except Exception:
        playwright.stop()
        raise
