"""Plan and perform Assisted fills of saved Lever pages through native control positions.

The plan reads unchanged saved bytes and never executes provider JavaScript. It
resolves a fixed set of inventory blockers and refuses everything else. The
session writes through planned local IDs, stops before Submit and has no
capture or submission path.
"""

import hashlib
import importlib
import json
import re
from collections import defaultdict
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from typing import Any, cast
from urllib.parse import urljoin

from pydantic import ValidationError

from jobcopilot.apply.browser import (
    FillValue,
    SavedBrowserError,
    SavedPagePort,
    SyntheticUpload,
    TrustedCheck,
    _PlaywrightPage,
    harden_saved_html,
    validate_fill_value,
)
from jobcopilot.apply.forms import (
    NATIVE_CONTROL_TAGS,
    SUPPORTED_TYPES,
    ControlKind,
    FormControl,
    FormInspectionError,
    _kind,
    _Node,
    _unavailable,
)
from jobcopilot.apply.handlers.lever import (
    CHALLENGE_RESPONSES,
    CHALLENGE_WIDGETS,
    HIDDEN_STYLE,
    LeverInspectionError,
    _classes,
    _context,
    _is_hidden,
    _LeverParser,
    inspect_lever_native_controls,
)
from jobcopilot.apply.schema import FormQuestion, FormSnapshot
from jobcopilot.attestation import contains_attestation

ADAPTER_VERSION = "lever-native-fill-v1"
# Version 1 resolves only these inventory blockers; eval/apply-lever-assisted.md explains each.
RESOLVED_BLOCKERS = frozenset(
    {
        "ambiguous_control_label",
        "ambiguous_option_mapping",
        "captcha_indicated",
        "checkbox_group_validation_unverified",
        "missing_control_identity",
        "mixed_group_validation_unresolved",
    }
)
LOCAL_ID_PREFIX = "jhc-lever-"
QUESTION_CLASS = "application-question"
HEADING_CLASS = "application-label"
ANSWER_TEXT_CLASS = "application-answer-alternative"
CHOICE_KINDS = {"radio", "checkbox"}
# Text in these subtrees is never shown as page text or is a control's own value.
UNSHOWN_TAGS = {"script", "style"}
CONTROL_CONTENT_TAGS = {"select", "textarea"}
BUTTON_KINDS = {"button", "submit", "reset"}
TEXT_ATTRIBUTES = ("alt", "aria-label", "aria-description", "title", "placeholder")
LABEL_EXCLUSIONS = frozenset({"description", "required"})
HARDENING_REMOVED_ATTRIBUTES = {"srcdoc", "autofocus"}
LIVE_ONLY_ATTRIBUTES = {"data-jhc-hidden"}
SAFE_ID = re.compile(r"[^\s\x00-\x1f\x7f]+")

_INSTALL_SUBMIT_GUARD = """() => {
  let attempts = 0;
  const refuse = { value() { attempts += 1; }, writable: false, configurable: false };
  Object.defineProperty(HTMLFormElement.prototype, 'submit', refuse);
  Object.defineProperty(HTMLFormElement.prototype, 'requestSubmit', refuse);
  document.addEventListener('submit', event => {
    attempts += 1;
    event.preventDefault();
    event.stopImmediatePropagation();
  }, true);
  Object.defineProperty(window, '__jhcSubmitAttempts', { get() { return attempts; } });
}"""
_OBSERVE_PREFIX = "async () => { const ids = "
_OBSERVE_BODY = """;
  const observed = {};
  for (const id of ids) {
    const field = document.getElementById(id);
    if (!field) { observed[id] = null; continue; }
    if (field.tagName === 'SELECT') {
      observed[id] = { value: field.value,
        selected: Array.from(field.selectedOptions, option => [option.label, option.value]) };
    } else if (field.type === 'checkbox' || field.type === 'radio') {
      observed[id] = { checked: field.checked, value: field.value };
    } else if (field.type === 'file') {
      observed[id] = { files: await Promise.all(Array.from(field.files, async file =>
        ({ filename: file.name, bytes: Array.from(new Uint8Array(await file.arrayBuffer())) }))) };
    } else {
      observed[id] = { value: field.value };
    }
  }
  return observed;
}"""


class LeverFillError(ValueError):
    """Refuse a fill plan with stable reason codes and no page text."""

    def __init__(self, reasons: Iterable[str]) -> None:
        self.reasons = tuple(sorted(set(reasons)))
        super().__init__(",".join(self.reasons))


@dataclass(frozen=True)
class LeverFillPlan:
    """Bind logical questions to local IDs in one hardened saved Lever document."""

    source_sha256: str
    logical_url: str
    action_url: str
    document: str
    document_sha256: str
    controls: tuple[FormControl, ...]
    untouched: tuple[str, ...]
    hidden: tuple[str, ...]
    expected_attributes: tuple[tuple[str, str, tuple[tuple[str, str], ...]], ...]
    form_text: str
    captcha_detected: bool | None
    resolved_blockers: tuple[str, ...]
    unverified_validation: tuple[str, ...]
    adapter_version: str = ADAPTER_VERSION

    @property
    def questions(self) -> tuple[FormQuestion, ...]:
        return tuple(control.question for control in self.controls)


@dataclass(frozen=True)
class _View:
    """Describe one question as a page tree presents it."""

    container: _Node
    label: str
    options: tuple[str, ...]
    values: tuple[str, ...]
    displays: tuple[_Node, ...]
    allows_blank: bool


def _space(value: str) -> str:
    return " ".join(value.split())


def _parse(source: str) -> _Node:
    parser = _LeverParser()
    parser.feed(source)
    parser.close()
    return parser.root


def _all_text(node: _Node, excluded_classes: frozenset[str] = frozenset()) -> str:
    """Read every text piece a page may show, including assistive-hidden text."""

    def pieces(current: _Node) -> Iterator[str]:
        for item in current.children:
            if isinstance(item, str):
                yield item
            elif item.tag == "br":
                yield " "
            elif item.tag not in UNSHOWN_TAGS and not _classes(item) & excluded_classes:
                yield from pieces(item)

    return _space("".join(pieces(node)))


def _not_rendered(node: _Node) -> bool:
    """Recognize static declarations that keep a control from rendering."""
    current: _Node | None = node
    while current is not None:
        if (
            _kind(current) == "hidden"
            or "hidden" in current.attrs
            or HIDDEN_STYLE.search(current.attrs.get("style", ""))
            or current.tag in {"template", "noscript"}
        ):
            return True
        current = current.parent
    return False


def _challenge_control(node: _Node) -> bool:
    if node.attrs.get("name", "").casefold() in CHALLENGE_RESPONSES:
        return True
    current: _Node | None = node
    while current is not None:
        if _classes(current) & CHALLENGE_WIDGETS:
            return True
        current = current.parent
    return False


def _container(members: Iterable[_Node], form: _Node) -> _Node | None:
    """Return the one Lever question container that holds every member, if any."""
    found: dict[int, _Node] = {}
    for member in members:
        current = member.parent
        while (
            current is not None and current is not form and QUESTION_CLASS not in _classes(current)
        ):
            current = current.parent
        if current is None or current is form:
            return None
        found[id(current)] = current
    if len(found) != 1:
        return None
    container = next(iter(found.values()))
    outer = container.parent
    while outer is not None and outer is not form:
        if QUESTION_CLASS in _classes(outer):
            return None
        outer = outer.parent
    return container if outer is form else None


def _within(node: _Node, ancestor: _Node) -> bool:
    current: _Node | None = node
    while current is not None:
        if current is ancestor:
            return True
        current = current.parent
    return False


def _labelable_count(node: _Node) -> int:
    return sum(
        item.tag in NATIVE_CONTROL_TAGS and _kind(item) != "hidden" for item in node.walk()[1:]
    )


def _option_label(member: _Node, explicit: Mapping[str, list[_Node]]) -> _Node | None:
    """Use the one label of a choice; a label wrapping several controls is a group wrapper."""
    labels = list(explicit.get(member.attrs.get("id", ""), ()))
    current = member.parent
    while current is not None:
        if current.tag == "label" and _labelable_count(current) == 1:
            labels.append(current)
        current = current.parent
    unique = {id(label): label for label in labels}
    return next(iter(unique.values())) if len(unique) == 1 else None


def _attributes(node: _Node, removed: set[str]) -> tuple[tuple[str, str], ...]:
    return tuple(
        sorted(
            (key, value)
            for key, value in node.attrs.items()
            if key not in removed and not key.startswith("on")
        )
    )


def _describe(
    kind: str, members: list[_Node], form: _Node, explicit: Mapping[str, list[_Node]]
) -> _View | str:
    """Derive one question's label, options and tokens, or return a refusal reason."""
    container = _container(members, form)
    headings = (
        [item for item in container.walk() if HEADING_CLASS in _classes(item)]
        if container is not None
        else []
    )
    if container is None or len(headings) != 1:
        return "unresolved_group_context"
    label = _all_text(headings[0], LABEL_EXCLUSIONS)
    if not label:
        return "missing_control_label"
    options: list[str] = []
    values: list[str] = []
    displays: list[_Node] = []
    allows_blank = True
    if kind in CHOICE_KINDS:
        for member in members:
            option_label = _option_label(member, explicit)
            value = member.attrs.get("value", "")
            if option_label is None or not value or not _within(option_label, container):
                return "ambiguous_option_mapping"
            answers = [item for item in option_label.walk() if ANSWER_TEXT_CLASS in _classes(item)]
            display = answers[0] if len(answers) == 1 else option_label
            options.append(_all_text(display))
            values.append(value)
            displays.append(display)
    elif kind == "select":
        select = members[0]
        declared = [item for item in select.walk() if item.tag == "option"]
        if (
            "multiple" in select.attrs
            or any(item.tag == "optgroup" for item in select.walk())
            or any("disabled" in item.attrs or _is_hidden(item) for item in declared)
        ):
            return "unsupported_select_options"
        blanks = [item for item in declared if item.attrs.get("value", _all_text(item)) == ""]
        for item in declared:
            if item not in blanks:
                options.append(item.attrs["label"] if "label" in item.attrs else _all_text(item))
                values.append(item.attrs.get("value", _all_text(item)))
        if len(blanks) > 1 or not options:
            return "ambiguous_option_mapping"
        allows_blank = bool(blanks)
    if kind in CHOICE_KINDS | {"select"} and (
        not all(options) or len(set(options)) != len(options) or len(set(values)) != len(values)
    ):
        return "ambiguous_option_mapping"
    return _View(container, label, tuple(options), tuple(values), tuple(displays), allows_blank)


def _map_text(
    root: _Node, form: _Node, views: list[_View], members: set[int]
) -> tuple[dict[int, list[str]], dict[int, list[str]], list[str]]:
    """Assign shown text to its question, the next question, or the unmapped page.

    Only script and style text and editable control values are left out.
    Assistive-hidden, statically hidden and required-marker text, text attributes
    and button captions stay bound to a question or to the unmapped page. Text
    generated by CSS is not visible in static markup and remains unmapped.
    """
    containers = {id(view.container): index for index, view in enumerate(views)}
    headings = {
        id(item)
        for view in views
        for item in view.container.walk()
        if HEADING_CLASS in _classes(item)
    }
    displays = {id(node) for view in views for node in view.displays}
    preceding: dict[int, list[str]] = defaultdict(list)
    inside: dict[int, list[str]] = defaultdict(list)
    pending: list[str] = []
    unmapped: list[str] = []

    def emit(text: str, target: int | None, in_form: bool) -> None:
        if target is not None:
            inside[target].append(text)
        elif in_form:
            pending.append(text)
        else:
            unmapped.append(text)

    def walk(node: _Node, target: int | None, in_form: bool, label_text: bool, text: bool) -> None:
        for child in node.children:
            if isinstance(child, str):
                if text and not label_text:
                    emit(child, target, in_form)
                continue
            if child.tag in UNSHOWN_TAGS:
                continue
            # Planned answer controls add their own attributes through their context.
            if id(child) not in members:
                for attribute in TEXT_ATTRIBUTES:
                    if child.attrs.get(attribute):
                        emit(child.attrs[attribute], target, in_form)
                if (
                    child.tag == "input"
                    and _kind(child) in BUTTON_KINDS
                    and child.attrs.get("value")
                ):
                    emit(child.attrs["value"], target, in_form)
            if child.tag in CONTROL_CONTENT_TAGS:
                continue
            if id(child) in containers:
                index = containers[id(child)]
                preceding[index].extend(pending)
                pending.clear()
                walk(child, index, True, False, True)
                continue
            # A heading's own text is the label; its descriptions and markers are context.
            heading = label_text or (target is not None and id(child) in headings)
            if _classes(child) & LABEL_EXCLUSIONS:
                heading = False
            shown = text and id(child) not in displays
            walk(child, target, in_form or child is form, heading, shown)

    walk(root, None, False, False, True)
    unmapped.extend(pending)
    return preceding, inside, unmapped


def plan_lever_fill(source: bytes, logical_url: str, expected_sha256: str) -> LeverFillPlan:
    """Build a plan for unchanged saved bytes, or refuse with every unresolved reason."""
    try:
        inventory = inspect_lever_native_controls(source, logical_url, expected_sha256)
    except LeverInspectionError as error:
        raise LeverFillError((str(error),)) from None
    reasons = set(inventory.blockers) - RESOLVED_BLOCKERS
    if inventory.form_count != 1:
        raise LeverFillError(reasons)
    text = source.decode("utf-8")
    root = _parse(text)
    nodes = root.walk()
    form = next(node for node in nodes if node.tag == "form")
    controls = [node for node in nodes if node.tag in NATIVE_CONTROL_TAGS]
    ordinals = {id(node): index for index, node in enumerate(controls)}
    by_id: dict[str, list[_Node]] = defaultdict(list)
    explicit: dict[str, list[_Node]] = defaultdict(list)
    for node in nodes:
        if node.attrs.get("id"):
            by_id[node.attrs["id"]].append(node)
        if node.tag == "label" and node.attrs.get("for"):
            explicit[node.attrs["for"]].append(node)
    if any(identity.startswith(LOCAL_ID_PREFIX) for identity in by_id):
        reasons.add("local_id_conflict")
    local_ids: dict[int, str] = {}

    def identify(node: _Node) -> str:
        if node.attrs.get("id"):
            # The browser port addresses elements by this exact attribute value.
            if not SAFE_ID.fullmatch(node.attrs["id"]):
                reasons.add("unsafe_control_id")
            return node.attrs["id"]
        local = f"{LOCAL_ID_PREFIX}{ordinals[id(node)]}"
        local_ids[ordinals[id(node)]] = local
        return local

    groups: dict[str, list[_Node]] = {}
    hidden_kinds: dict[str, set[str]] = defaultdict(set)
    hidden: list[_Node] = []
    unnamed: list[_Node] = []
    for node in controls:
        kind = _kind(node)
        if node.ancestor("form") is not form or "form" in node.attrs:
            continue
        if node.tag == "button" or kind in {"submit", "button", "reset", "image"}:
            continue
        name = node.attrs.get("name") or None
        if _is_hidden(node) and not _not_rendered(node):
            # Assistive hiding or inert state leaves a control visible but unusable.
            reasons.add("unavailable_native_control")
            continue
        if _not_rendered(node):
            hidden.append(node)
            if name is not None:
                hidden_kinds[name].add(kind)
            continue
        if _challenge_control(node):
            reasons.add("challenge_control_visible")
            continue
        if name is None:
            unnamed.append(node)
            continue
        groups.setdefault(name, []).append(node)

    views: list[_View] = []
    names: list[str] = []
    kinds: list[str] = []
    for name, members in groups.items():
        member_kinds = {_kind(member) for member in members}
        kind = next(iter(member_kinds))
        if len(member_kinds) != 1:
            reasons.add("mixed_group_validation_unresolved")
            continue
        if kind not in SUPPORTED_TYPES:
            reasons.add("unsupported_native_control")
            continue
        if (len(members) > 1 and kind not in CHOICE_KINDS) or kind in hidden_kinds[name]:
            reasons.add("ambiguous_control_identity")
            continue
        if any(
            _unavailable(item) or {"disabled", "readonly"} & item.attrs.keys() for item in members
        ):
            reasons.add("unavailable_native_control")
            continue
        view = _describe(kind, members, form, explicit)
        if isinstance(view, str):
            reasons.add(view)
            continue
        views.append(view)
        names.append(name)
        kinds.append(kind)
    if len({id(view.container) for view in views}) != len(views):
        reasons.add("unresolved_group_context")
    planned_containers = {id(view.container): view.container for view in views}
    # An unnamed control is never written, so its question's approval must cover its text.
    for node in unnamed:
        container = _container((node,), form)
        if container is None or id(container) not in planned_containers:
            reasons.add("unnamed_control_outside_question")
            continue
        described = " ".join(
            (
                *(_all_text(label) for label in explicit.get(node.attrs.get("id", ""), ())),
                _all_text(container),
                *_context(node, by_id, reasons),
            )
        )
        if contains_attestation(described):
            reasons.add("unnamed_attestation_control")
    # A label naming a planned or unnamed control must sit inside that control's question.
    members_by_id = {
        member.attrs["id"]: view.container
        for view, name in zip(views, names, strict=True)
        for member in groups[name]
        if member.attrs.get("id")
    }
    for node in unnamed:
        container = _container((node,), form)
        if node.attrs.get("id") and container is not None:
            members_by_id[node.attrs["id"]] = container
    for target, labels in explicit.items():
        if target in members_by_id and any(
            not _within(label, members_by_id[target]) for label in labels
        ):
            reasons.add("ambiguous_control_label")
    if reasons:
        raise LeverFillError(reasons)

    member_nodes = {id(member) for name in names for member in groups[name]}
    preceding, inside, unmapped = _map_text(root, form, views, member_nodes)
    planned: list[FormControl] = []
    unverified: list[str] = []
    try:
        for index, (view, name, kind) in enumerate(zip(views, names, kinds, strict=True)):
            members = groups[name]
            attribute_context = [
                value for member in members for value in _context(member, by_id, reasons)
            ]
            context = _space(
                " ".join((*preceding[index], *inside[index], *dict.fromkeys(attribute_context)))
            )
            planned.append(
                FormControl(
                    FormQuestion(
                        id=name,
                        name=name,
                        kind=cast(ControlKind, kind),
                        label=view.label,
                        options=view.options,
                        required=any(
                            "required" in item.attrs
                            or item.attrs.get("aria-required", "").strip().casefold() == "true"
                            for item in members
                        ),
                        context=context,
                    ),
                    tuple(identify(item) for item in members),
                    view.values,
                    tuple(
                        part.strip().lower()
                        for part in members[0].attrs.get("accept", "").split(",")
                        if part.strip()
                    ),
                    view.allows_blank,
                )
            )
            if kind == "checkbox" and len(members) > 1:
                unverified.append(name)
    except ValidationError:
        raise LeverFillError(("question_text_too_long",)) from None
    hidden_ids = tuple(identify(node) for node in hidden)
    untouched_ids = (*hidden_ids, *(identify(node) for node in unnamed))
    if reasons:
        raise LeverFillError(reasons)

    try:
        document = harden_saved_html(text, local_ids=local_ids)
        hardened = [node for node in _parse(document).walk() if node.tag in NATIVE_CONTROL_TAGS]
    except (SavedBrowserError, FormInspectionError):
        raise LeverFillError(("document_mismatch",)) from None
    # The hardened copy must hold the same controls in order, differing only by local IDs.
    if len(hardened) != len(controls) or any(
        after.tag != before.tag
        or _attributes(after, HARDENING_REMOVED_ATTRIBUTES | {"id"})
        != _attributes(before, HARDENING_REMOVED_ATTRIBUTES | {"id"})
        or after.attrs.get("id") != (before.attrs.get("id") or local_ids.get(index))
        for index, (before, after) in enumerate(zip(controls, hardened, strict=False))
    ):
        raise LeverFillError(("document_mismatch",))
    tracked = {*untouched_ids, *(item for control in planned for item in control.element_ids)}
    expected_attributes = tuple(
        sorted(
            (node.attrs["id"], node.tag, _attributes(node, set()))
            for node in hardened
            if node.attrs.get("id") in tracked
        )
    )
    if len(expected_attributes) != len(tracked):
        raise LeverFillError(("document_mismatch",))
    return LeverFillPlan(
        source_sha256=inventory.source_sha256,
        logical_url=logical_url,
        action_url=urljoin(logical_url, form.attrs.get("action", "")),
        document=document,
        document_sha256=hashlib.sha256(document.encode("utf-8")).hexdigest(),
        controls=tuple(planned),
        untouched=tuple(untouched_ids),
        hidden=hidden_ids,
        expected_attributes=expected_attributes,
        form_text=_space(" ".join(unmapped)),
        captcha_detected=True if inventory.challenge_state == "indicated" else None,
        resolved_blockers=tuple(sorted(set(inventory.blockers) & RESOLVED_BLOCKERS)),
        unverified_validation=tuple(unverified),
    )


def _canonical(node: _Node) -> object:
    if node.tag in {"script", "style"}:
        return None
    return [
        node.tag,
        sorted(node.attrs.items()),
        [
            _canonical(child) if isinstance(child, _Node) else _space(child)
            for child in node.children
        ],
    ]


class LeverAssistedSession:
    """Fill one planned saved Lever document in an isolated page and stop before Submit."""

    def __init__(self, plan: LeverFillPlan, page: SavedPagePort, *, visible: bool = True) -> None:
        if hashlib.sha256(plan.document.encode("utf-8")).hexdigest() != plan.document_sha256:
            raise SavedBrowserError("fixture_hash_mismatch")
        self.plan = plan
        self.page = page
        self.visible = visible
        self._opened = False
        self._fingerprint: str | None = None
        self._initial: dict[str, object] = {}
        self._answer_ids = tuple(item for control in plan.controls for item in control.element_ids)

    def open(self) -> FormSnapshot:
        if self._opened:
            raise SavedBrowserError("session_already_open")
        self.page.block_outbound()
        if self.page.url != "about:blank":
            raise SavedBrowserError("nonlocal_page")
        self.page.set_content(self.plan.document)
        if self.page.url != "about:blank":
            raise SavedBrowserError("navigation_changed")
        self.page.evaluate(_INSTALL_SUBMIT_GUARD)
        self._opened = True
        self._fingerprint = self._live_fingerprint()
        self._initial = self._observe((*self._answer_ids, *self.plan.untouched))
        return self.inspect()

    def inspect(self) -> FormSnapshot:
        if not self._opened or self.page.url != "about:blank":
            raise SavedBrowserError("navigation_changed")
        fingerprint = self._live_fingerprint()
        if fingerprint != self._fingerprint:
            raise SavedBrowserError("form_changed")
        return FormSnapshot(
            url=self.plan.logical_url,
            action_url=self.plan.action_url,
            questions=self.plan.questions,
            form_text=self.plan.form_text,
            fingerprint=fingerprint,
            captcha_detected=self.plan.captcha_detected,
        )

    def _live_fingerprint(self) -> str:
        try:
            nodes = _parse(self.page.content()).walk()
        except FormInspectionError:
            raise SavedBrowserError("form_changed") from None
        forms = [node for node in nodes if node.tag == "form"]
        by_id: dict[str, list[_Node]] = defaultdict(list)
        explicit: dict[str, list[_Node]] = defaultdict(list)
        for node in nodes:
            if node.attrs.get("id"):
                by_id[node.attrs["id"]].append(node)
            if node.tag == "label" and node.attrs.get("for"):
                explicit[node.attrs["for"]].append(node)
        answers = set(self._answer_ids)
        hidden = set(self.plan.hidden)
        for identity, tag, attributes in self.plan.expected_attributes:
            found = by_id.get(identity, [])
            rendered = len(found) == 1 and found[0].attrs.get("data-jhc-hidden") != "true"
            if (
                len(found) != 1
                or found[0].tag != tag
                or _attributes(found[0], LIVE_ONLY_ATTRIBUTES) != attributes
                or (identity in answers and not rendered)
                or (identity in hidden and rendered)
            ):
                raise SavedBrowserError("form_changed")
        if len(forms) != 1:
            raise SavedBrowserError("form_changed")
        # The browser's own tree must present each question exactly as the plan read it.
        for control in self.plan.controls:
            members = [by_id[item][0] for item in control.element_ids]
            view = _describe(control.question.kind, members, forms[0], explicit)
            if (
                isinstance(view, str)
                or view.label != control.question.label
                or view.options != control.question.options
                or view.values != control.values
                or view.allows_blank != control.allows_blank
            ):
                raise SavedBrowserError("form_changed")
        content = [ADAPTER_VERSION, self.plan.document_sha256, _canonical(forms[0])]
        return hashlib.sha256(
            json.dumps(content, ensure_ascii=False, separators=(",", ":")).encode()
        ).hexdigest()

    def _observe(self, ids: Iterable[str]) -> dict[str, object]:
        result = self.page.evaluate(_OBSERVE_PREFIX + json.dumps(list(ids)) + _OBSERVE_BODY)
        if not isinstance(result, dict) or any(value is None for value in result.values()):
            raise SavedBrowserError("invalid_observed_values")
        return cast(dict[str, object], result)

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
        current = self.inspect()
        if current != expected:
            raise SavedBrowserError("form_changed")
        if current.captcha_detected is None or (
            current.captcha_detected and challenge_handoff is not True
        ):
            raise SavedBrowserError("captcha")
        if set(bindings) != {control.question.id for control in self.plan.controls}:
            raise SavedBrowserError("unknown_question")
        initial = self._observe(self._answer_ids)
        for control in self.plan.controls:
            value = bindings[control.question.id]
            if (
                control.question.kind == "radio"
                and value == ""
                and any(
                    cast(dict[str, Any], initial[item])["checked"] for item in control.element_ids
                )
            ):
                raise SavedBrowserError("preselected_radio_conflict")
            validate_fill_value(control, value)
        if preflight(current) is not None:
            raise SavedBrowserError("invalid_preflight_callback")
        if self.inspect() != expected:
            raise SavedBrowserError("form_changed")
        for control in self.plan.controls:
            value = bindings[control.question.id]
            kind = control.question.kind
            if kind == "file":
                if isinstance(value, SyntheticUpload):
                    self.page.upload(control.element_ids[0], value)
            elif kind in CHOICE_KINDS:
                choices = (value,) if isinstance(value, str) else cast(tuple[str, ...], value)
                for element_id, option in zip(
                    control.element_ids, control.question.options, strict=True
                ):
                    if kind == "checkbox" or option in choices:
                        self.page.check(element_id, option in choices)
            elif kind == "select":
                assert isinstance(value, str)
                token = control.values[control.question.options.index(value)] if value else ""
                self.page.select(control.element_ids[0], token)
            else:
                assert isinstance(value, str)
                self.page.fill(control.element_ids[0], value)
        after = self.inspect()
        if after != expected:
            raise SavedBrowserError("form_changed")
        self._verify(bindings)
        return after

    def _verify(self, bindings: Mapping[str, FillValue]) -> None:
        observed = self._observe((*self._answer_ids, *self.plan.untouched))
        if any(observed[item] != self._initial[item] for item in self.plan.untouched):
            raise SavedBrowserError("untouched_control_changed")
        for control in self.plan.controls:
            value = bindings[control.question.id]
            states = [cast(dict[str, Any], observed[item]) for item in control.element_ids]
            kind = control.question.kind
            if kind == "file":
                expected_files = (
                    [{"filename": value.filename, "bytes": list(value.content)}]
                    if isinstance(value, SyntheticUpload)
                    else []
                )
                correct = states[0].get("files") == expected_files
            elif kind in CHOICE_KINDS:
                choices = (value,) if isinstance(value, str) else cast(tuple[str, ...], value)
                correct = all(
                    state.get("checked") is (option in choices) and state.get("value") == token
                    for state, option, token in zip(
                        states, control.question.options, control.values, strict=True
                    )
                )
            elif kind == "select":
                assert isinstance(value, str)
                token = control.values[control.question.options.index(value)] if value else ""
                selected = states[0].get("selected")
                correct = (
                    states[0].get("value") == token
                    and isinstance(selected, list)
                    and len(selected) == 1
                    and selected[0][1] == token
                    and (not value or _space(str(selected[0][0])) == value)
                )
            else:
                correct = states[0].get("value") == value
            if not correct:
                raise SavedBrowserError("filled_values_changed")

    def observed_answers(self) -> dict[str, object]:
        """Return submitted tokens per question, and displayed text for selects."""
        observed = self._observe(self._answer_ids)
        answers: dict[str, object] = {}
        for control in self.plan.controls:
            states = [cast(dict[str, Any], observed[item]) for item in control.element_ids]
            kind = control.question.kind
            if kind == "file":
                answers[control.question.id] = states[0].get("files")
            elif kind == "checkbox":
                answers[control.question.id] = [
                    state.get("value") for state in states if state.get("checked") is True
                ]
            elif kind == "radio":
                checked = [state.get("value") for state in states if state.get("checked") is True]
                answers[control.question.id] = (
                    checked[0] if len(checked) == 1 else ("" if not checked else checked)
                )
            elif kind == "select":
                selected = states[0].get("selected") or [["", ""]]
                answers[control.question.id] = {
                    "value": states[0].get("value"),
                    "displayed": _space(str(selected[0][0])) if selected else "",
                }
            else:
                answers[control.question.id] = states[0].get("value")
        return answers

    def submit_attempts(self) -> int:
        count = self.page.evaluate("() => window.__jhcSubmitAttempts")
        if type(count) is not int or count < 0:
            raise SavedBrowserError("invalid_submit_count")
        return count

    def close(self) -> None:
        self.page.close()
        self._opened = False


def create_lever_assisted_session(
    plan: LeverFillPlan, *, visible: bool = True, executable_path: str | None = None
) -> LeverAssistedSession:
    """Lazily launch a fresh browser with no persistent profile or live provider URL."""
    try:
        module = importlib.import_module("playwright.sync_api")
    except ModuleNotFoundError as error:
        raise SavedBrowserError("optional_browser_dependency_missing") from error
    playwright = module.sync_playwright().start()
    try:
        browser = playwright.chromium.launch(headless=not visible, executable_path=executable_path)
        context = browser.new_context(service_workers="block", accept_downloads=False)
        page = context.new_page()
        return LeverAssistedSession(
            plan, _PlaywrightPage(playwright, browser, context, page), visible=visible
        )
    except Exception:
        playwright.stop()
        raise
