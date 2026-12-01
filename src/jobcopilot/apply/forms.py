"""Inspect bounded saved HTML without executing its content."""

import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import Literal, cast
from urllib.parse import urljoin, urlsplit

from jobcopilot.apply.policy import is_permitted_url
from jobcopilot.apply.schema import FormQuestion, FormSnapshot

MAX_HTML_BYTES = 2_000_000
MAX_CONTROLS = 100
_GREENHOUSE_HOSTS = ("boards.greenhouse.io", "job-boards.greenhouse.io")
_GREENHOUSE_SINGLE = "multi_value_single_select"
_GREENHOUSE_MULTIPLE = "multi_value_multi_select"
_GREENHOUSE_CONTROL_KINDS = {
    _GREENHOUSE_SINGLE: {"select", "radio"},
    _GREENHOUSE_MULTIPLE: {"checkbox"},
    "input_text": {"text", "email", "tel", "url"},
    "input_file": {"file"},
    "textarea": {"textarea"},
}
ControlKind = Literal[
    "text", "email", "tel", "url", "textarea", "select", "radio", "checkbox", "file"
]
SUPPORTED_TYPES = {"text", "email", "tel", "url", "textarea", "select", "radio", "checkbox", "file"}
NATIVE_CONTROL_TAGS = {"input", "textarea", "select", "button"}
NATIVE_ROLES = {
    "text": {"textbox"},
    "email": {"textbox"},
    "tel": {"textbox"},
    "url": {"textbox"},
    "textarea": {"textbox"},
    "select": {"combobox", "listbox"},
    "option": {"option"},
    "optgroup": {"group"},
    "checkbox": {"checkbox"},
    "radio": {"radio"},
    "button": {"button"},
    "submit": {"button"},
    "reset": {"button"},
}
PASSIVE_ROLES = set(
    (
        "alert article banner caption cell columnheader complementary contentinfo definition "
        "description document figure form generic group heading img list listitem main navigation "
        "none note paragraph presentation region row rowgroup rowheader search separator status "
        "table term"
    ).split()
)
UNMODELED_WIDGET_ATTRIBUTES = {
    "aria-activedescendant",
    "aria-autocomplete",
    "aria-checked",
    "aria-expanded",
    "aria-haspopup",
    "aria-multiselectable",
    "aria-pressed",
    "aria-selected",
    "aria-valuemax",
    "aria-valuemin",
    "aria-valuenow",
}
DESCRIPTION_ATTRIBUTES = (
    "alt",
    "aria-label",
    "aria-description",
    "aria-valuetext",
    "title",
    "placeholder",
)
DESCRIPTION_REFERENCES = (
    "aria-labelledby",
    "aria-describedby",
    "aria-details",
    "aria-errormessage",
)
VOID_TAGS = {
    "area",
    "base",
    "br",
    "col",
    "embed",
    "hr",
    "img",
    "input",
    "link",
    "meta",
    "param",
    "source",
    "track",
    "wbr",
}


class FormInspectionError(ValueError):
    """Report an unsupported or ambiguous saved form without exposing its text."""


@dataclass(frozen=True)
class _GreenhouseQuestionField:
    name: str
    label: str
    required: bool
    kind: str
    choices: frozenset[tuple[str, str]] = frozenset()


@dataclass(frozen=True)
class GreenhouseOptionContract:
    """Bind verified Job Board question metadata to one saved form."""

    url: str
    form_sha256: str
    _fields: tuple[_GreenhouseQuestionField, ...]

    @classmethod
    def from_verified_questions(
        cls, payload: Mapping[str, object], url: str, form_sha256: str
    ) -> "GreenhouseOptionContract":
        """Validate a response supplied by a caller that verified its provider origin."""
        posting_id = payload.get("id")
        questions = payload.get("questions")
        if (
            not is_permitted_url(url, _GREENHOUSE_HOSTS)
            or payload.get("absolute_url") != url
            or type(posting_id) is not int
            or not 0 < posting_id < 10**30
            or str(posting_id) != urlsplit(url).path.rstrip("/").rsplit("/", 1)[-1]
            or not re.fullmatch(r"[a-f0-9]{64}", form_sha256)
            or not isinstance(questions, list)
            or not 1 <= len(questions) <= MAX_CONTROLS
        ):
            raise FormInspectionError("invalid_option_contract")
        fields = []
        names: set[str] = set()
        for question in questions:
            if not isinstance(question, dict):
                raise FormInspectionError("invalid_option_contract")
            label, required, question_fields = (
                question.get("label"),
                question.get("required"),
                question.get("fields"),
            )
            if (
                not isinstance(label, str)
                or not label.strip()
                or len(label) > 4000
                or type(required) is not bool
                or not isinstance(question_fields, list)
                or len(question_fields) != 1
            ):
                raise FormInspectionError("invalid_option_contract")
            item = question_fields[0]
            if not isinstance(item, dict):
                raise FormInspectionError("invalid_option_contract")
            name, kind = item.get("name"), item.get("type")
            if (
                not isinstance(name, str)
                or not name.strip()
                or len(name) > 200
                or name in names
                or not isinstance(kind, str)
                or kind not in _GREENHOUSE_CONTROL_KINDS
            ):
                raise FormInspectionError("invalid_option_contract")
            names.add(name)
            choices = (
                _greenhouse_options(item.get("values"))
                if kind in {_GREENHOUSE_SINGLE, _GREENHOUSE_MULTIPLE}
                else frozenset()
            )
            fields.append(_GreenhouseQuestionField(name, label, required, kind, choices))
        if not any(item.choices for item in fields):
            raise FormInspectionError("invalid_option_contract")
        return cls(url, form_sha256, tuple(fields))


def _greenhouse_options(values: object) -> frozenset[tuple[str, str]]:
    if not isinstance(values, list) or not 1 <= len(values) <= 200:
        raise FormInspectionError("invalid_option_contract")
    pairs = []
    for item in values:
        if not isinstance(item, dict):
            raise FormInspectionError("invalid_option_contract")
        label, value = item.get("label"), item.get("value")
        if (
            not isinstance(label, str)
            or not label.strip()
            or len(label) > 4000
            or type(value) is not int
            or not 0 <= value < 10**30
        ):
            raise FormInspectionError("invalid_option_contract")
        pairs.append((label, str(value)))
    if len({label for label, _ in pairs}) != len(pairs) or len(
        {value for _, value in pairs}
    ) != len(pairs):
        raise FormInspectionError("invalid_option_contract")
    return frozenset(pairs)


@dataclass(eq=False)
class _Node:
    tag: str
    attrs: dict[str, str]
    parent: "_Node | None" = None
    children: list["_Node | str"] = field(default_factory=list)

    def walk(self) -> list["_Node"]:
        return [
            self,
            *(child for node in self.children if isinstance(node, _Node) for child in node.walk()),
        ]

    def text(self) -> str:
        return _space(
            " ".join(child if isinstance(child, str) else child.text() for child in self.children)
        )

    def ancestor(self, tag: str) -> "_Node | None":
        current = self.parent
        while current is not None:
            if current.tag == tag:
                return current
            current = current.parent
        return None


def _challenge_resource(node: _Node) -> bool:
    """Recognize an embedded frame only by a known challenge provider's resource URL."""
    try:
        resource = urlsplit(node.attrs.get("data" if node.tag == "object" else "src", ""))
        host = (resource.hostname or "").casefold()
    except ValueError:
        return False
    return resource.scheme == "https" and (
        host == "hcaptcha.com"
        or host.endswith(".hcaptcha.com")
        or (
            host in {"google.com", "www.google.com", "recaptcha.net", "www.recaptcha.net"}
            and resource.path.startswith("/recaptcha/")
        )
        or (host == "challenges.cloudflare.com" and resource.path.startswith("/turnstile/"))
    )


def _space(value: str) -> str:
    return " ".join(value.split())


def _kind(node: _Node) -> str:
    return node.attrs.get("type", "text").lower() if node.tag == "input" else node.tag


def _validate_control_semantics(node: _Node) -> None:
    native = node.tag in NATIVE_CONTROL_TAGS
    kind = _kind(node)
    roles = set(node.attrs.get("role", "").casefold().split())
    if native or node.tag in {"option", "optgroup"}:
        allowed_roles = NATIVE_ROLES.get(kind, set())
    else:
        allowed_roles = PASSIVE_ROLES | {"link"} if node.tag == "a" else PASSIVE_ROLES
    if (
        not roles.issubset(allowed_roles)
        or node.attrs.get("contenteditable", "false").strip().casefold() != "false"
        or (not native and "tabindex" in node.attrs)
        or UNMODELED_WIDGET_ATTRIBUTES.intersection(node.attrs)
        or "-" in node.tag
        or "is" in node.attrs
    ):
        raise FormInspectionError("unsupported_custom_control")
    if "aria-required" in node.attrs:
        if not native or kind not in SUPPORTED_TYPES:
            raise FormInspectionError("unsupported_custom_control")
        if node.attrs["aria-required"].strip().casefold() not in {"true", "false"}:
            raise FormInspectionError("invalid_aria_required")


def _description_attributes(node: _Node) -> list[str]:
    attributes = DESCRIPTION_ATTRIBUTES + (("label",) if node.tag in {"option", "optgroup"} else ())
    return [node.attrs[attribute] for attribute in attributes if node.attrs.get(attribute)]


def _description_children(node: _Node) -> str:
    return " ".join(
        child if isinstance(child, str) else _descriptive_text(child) for child in node.children
    )


def _descriptive_text(node: _Node) -> str:
    return _space(" ".join((*_description_attributes(node), _description_children(node))))


def _description_targets(node: _Node, by_id: dict[str, _Node]) -> list[_Node]:
    targets = []
    for attribute in DESCRIPTION_REFERENCES:
        for reference in node.attrs.get(attribute, "").split():
            if reference not in by_id:
                raise FormInspectionError("missing_question_context")
            targets.append(by_id[reference])
    return targets


def _disclosure_text(node: _Node, by_id: dict[str, _Node]) -> str:
    return " ".join(
        (
            _descriptive_text(node),
            *(
                _descriptive_text(target)
                for descendant in node.walk()
                for target in _description_targets(descendant, by_id)
            ),
        )
    )


class _Parser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = _Node("document", {})
        self.stack = [self.root]

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if len({key for key, _ in attrs}) != len(attrs):
            raise FormInspectionError("duplicate_attribute")
        if len(self.stack) > 100:
            raise FormInspectionError("html_nesting_too_deep")
        node = _Node(tag, {key: value or "" for key, value in attrs}, self.stack[-1])
        self.stack[-1].children.append(node)
        if tag not in VOID_TAGS:
            self.stack.append(node)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)
        if tag not in VOID_TAGS:
            self.handle_endtag(tag)

    def handle_endtag(self, tag: str) -> None:
        for index in range(len(self.stack) - 1, 0, -1):
            if self.stack[index].tag == tag:
                del self.stack[index:]
                return

    def handle_data(self, data: str) -> None:
        self.stack[-1].children.append(data)


@dataclass(frozen=True)
class FormControl:
    """Bind one logical question to its exact local DOM controls."""

    question: FormQuestion
    element_ids: tuple[str, ...]
    values: tuple[str, ...] = ()
    accept: tuple[str, ...] = ()
    allows_blank: bool = False
    verified_option_mapping: bool = False


@dataclass(frozen=True)
class InspectedForm:
    snapshot: FormSnapshot
    controls: tuple[FormControl, ...]


def _unavailable(node: _Node) -> bool:
    current: _Node | None = node
    while current is not None:
        style = current.attrs.get("style", "").replace(" ", "").casefold()
        if (
            current.tag in {"template", "noscript"}
            or (current.tag in {"fieldset", "optgroup"} and "disabled" in current.attrs)
            or "hidden" in current.attrs
            or "inert" in current.attrs
            or current.attrs.get("aria-hidden", "").strip().casefold() == "true"
            or current.attrs.get("aria-disabled", "").strip().casefold() == "true"
            or current.attrs.get("aria-readonly", "").strip().casefold() == "true"
            or current.attrs.get("data-jhc-hidden") == "true"
            or "display:none" in style
            or "visibility:hidden" in style
        ):
            return True
        current = current.parent
    return False


def inspect_saved_form(
    html: str, url: str, *, option_contract: GreenhouseOptionContract | None = None
) -> FormSnapshot:
    """Return the current questions, unmapped text and structural fingerprint."""
    return inspect_form_controls(html, url, option_contract=option_contract).snapshot


def inspect_form_controls(
    html: str, url: str, *, option_contract: GreenhouseOptionContract | None = None
) -> InspectedForm:
    """Inspect saved source after verifying any trusted mapping's exact scope."""
    if option_contract is not None and (
        hashlib.sha256(html.encode()).hexdigest() != option_contract.form_sha256
    ):
        raise FormInspectionError("option_contract_scope_mismatch")
    return _inspect_form_controls(html, url, option_contract)


def _inspect_form_controls(
    html: str, url: str, option_contract: GreenhouseOptionContract | None
) -> InspectedForm:
    """Reject structures whose question-to-control mapping is uncertain."""
    if option_contract is not None and option_contract.url != url:
        raise FormInspectionError("option_contract_scope_mismatch")
    if not html or len(html.encode()) > MAX_HTML_BYTES:
        raise FormInspectionError("invalid_html_size")
    parser = _Parser()
    parser.feed(html)
    parser.close()
    nodes = parser.root.walk()
    for node in nodes:
        _validate_control_semantics(node)
    forms = [node for node in nodes if node.tag == "form"]
    if len(forms) != 1:
        raise FormInspectionError("ambiguous_form_count")
    form = forms[0]
    if any(
        node.tag == "base"
        or (node.tag == "meta" and node.attrs.get("http-equiv", "").lower() == "refresh")
        for node in nodes
    ):
        raise FormInspectionError("unsupported_navigation")
    by_id: dict[str, _Node] = {}
    for node in nodes:
        identity = node.attrs.get("id")
        if identity:
            if identity in by_id:
                raise FormInspectionError("duplicate_element_id")
            by_id[identity] = node
    elements = [node for node in nodes if node.tag in NATIVE_CONTROL_TAGS]
    if len(elements) > MAX_CONTROLS:
        raise FormInspectionError("too_many_controls")
    consumed: set[_Node] = set()
    blank_options: list[_Node] = []
    groups: dict[str, list[_Node]] = {}
    action_url = urljoin(url, form.attrs.get("action", ""))
    for node in elements:
        if node.ancestor("form") is not form or "form" in node.attrs:
            raise FormInspectionError("external_form_control")
        kind = _kind(node)
        if node.tag == "button" or kind in {"submit", "button", "reset"}:
            if "formaction" in node.attrs and urljoin(url, node.attrs["formaction"]) != action_url:
                raise FormInspectionError("alternate_submit_action")
            continue
        if (
            kind not in SUPPORTED_TYPES
            or _unavailable(node)
            or "disabled" in node.attrs
            or "readonly" in node.attrs
        ):
            raise FormInspectionError("unsupported_control")
        if not node.attrs.get("id") or not node.attrs.get("name"):
            raise FormInspectionError("missing_control_identity")
        groups.setdefault(node.attrs["name"], []).append(node)
    if not groups:
        raise FormInspectionError("no_questions")
    controls: list[FormControl] = []
    question_ids: set[str] = set()
    contract_fields = (
        {item.name: item for item in option_contract._fields} if option_contract else {}
    )
    for name, group in groups.items():
        node = group[0]
        kind = _kind(node)
        if len(group) > 1 and (
            kind not in {"radio", "checkbox"} or any(_kind(item) != kind for item in group)
        ):
            raise FormInspectionError("ambiguous_control_name")
        required = any(
            "required" in item.attrs
            or item.attrs.get("aria-required", "").strip().casefold() == "true"
            for item in group
        )
        if kind == "checkbox" and len(group) > 1 and required:
            raise FormInspectionError("unsupported_required_checkbox_group")
        fieldset = node.ancestor("fieldset") if kind in {"radio", "checkbox"} else None
        if fieldset is not None and any(
            item.ancestor("fieldset") is not fieldset for item in group
        ):
            raise FormInspectionError("ambiguous_control_group")
        legends = (
            [item for item in fieldset.children if isinstance(item, _Node) and item.tag == "legend"]
            if fieldset
            else []
        )
        labels = [
            item
            for item in nodes
            if item.tag == "label" and item.attrs.get("for") == node.attrs["id"]
        ]
        wrapped = node.ancestor("label")
        if wrapped and wrapped not in labels:
            labels.append(wrapped)
        if (kind == "radio" or len(group) > 1) and len(legends) != 1:
            raise FormInspectionError("ambiguous_group_label")
        if legends:
            if len(legends) != 1:
                raise FormInspectionError("ambiguous_group_label")
            label = legends[0].text()
            consumed.add(legends[0])
        else:
            if len(labels) != 1:
                raise FormInspectionError("ambiguous_control_label")
            label = labels[0].text()
        if not label:
            raise FormInspectionError("missing_control_label")
        identity = fieldset.attrs.get("data-question-id", name) if fieldset else node.attrs["id"]
        if identity in question_ids:
            raise FormInspectionError("duplicate_question_id")
        question_ids.add(identity)
        options: tuple[str, ...] = ()
        values: tuple[str, ...] = ()
        select_blanks: list[_Node] = []
        context_nodes = [*group, *labels, *legends]
        allows_blank = kind != "select"
        if kind == "select":
            if "multiple" in node.attrs:
                raise FormInspectionError("unsupported_multiple_select")
            option_nodes = []
            for item in node.walk():
                if item.tag == "optgroup":
                    context_nodes.append(item)
                if item.tag != "option":
                    continue
                if item.attrs.get("value", item.text()) == "":
                    select_blanks.append(item)
                    allows_blank = True
                else:
                    option_nodes.append(item)
                    context_nodes.append(item)
            if not option_nodes or any(
                "disabled" in item.attrs
                or (
                    (parent_group := item.ancestor("optgroup")) is not None
                    and "disabled" in parent_group.attrs
                )
                for item in option_nodes
            ):
                raise FormInspectionError("unsupported_select_options")
            options = tuple(_space(item.attrs.get("label", item.text())) for item in option_nodes)
            values = tuple(item.attrs.get("value", item.text()) for item in option_nodes)
            blank_options.extend(select_blanks)
        elif kind in {"radio", "checkbox"}:
            option_labels: list[str] = []
            for item in group:
                matches = [
                    candidate
                    for candidate in nodes
                    if candidate.tag == "label" and candidate.attrs.get("for") == item.attrs["id"]
                ]
                parent_label = item.ancestor("label")
                if parent_label and parent_label not in matches:
                    matches.append(parent_label)
                if len(matches) != 1 or not matches[0].text():
                    raise FormInspectionError("ambiguous_option_label")
                option_labels.append(matches[0].text())
                consumed.add(matches[0])
                if matches[0] not in context_nodes:
                    context_nodes.append(matches[0])
            options = tuple(option_labels)
            values = tuple(item.attrs.get("value", "on") for item in group)
        if len(set(options)) != len(options) or len(set(values)) != len(values):
            raise FormInspectionError("ambiguous_options")
        contract_field = contract_fields.pop(name, None)
        if contract_field is not None and (
            kind not in _GREENHOUSE_CONTROL_KINDS[contract_field.kind]
            or contract_field.label != label
            or contract_field.required != required
        ):
            raise FormInspectionError("ambiguous_option_semantics")
        verified_choices = contract_field.choices if contract_field is not None else frozenset()
        if options != values or verified_choices:
            if (
                not verified_choices
                or not all(options)
                or not all(re.fullmatch(r"[0-9]+", value) for value in values)
                or frozenset(zip(options, values, strict=True)) != verified_choices
            ):
                raise FormInspectionError("ambiguous_option_semantics")
            if kind == "select" and (
                len(select_blanks) > 1
                or any(
                    "disabled" in item.attrs or _unavailable(item)
                    for item in (*select_blanks, *option_nodes)
                )
            ):
                raise FormInspectionError("unsupported_select_options")
        context_parts: list[str] = []
        if fieldset is not None:
            context_nodes.append(fieldset)
        for item in dict.fromkeys(context_nodes):
            alternatives = _description_attributes(item)
            descendants: tuple[_Node, ...] = (item,)
            if item.tag in {"label", "legend", "option"}:
                rendered = _space(_description_children(item))
                visible = item.text()
                if item.tag == "option" and "label" in item.attrs:
                    display_label = item.attrs["label"]
                    if display_label in alternatives:
                        alternatives.remove(display_label)
                    visible = _space(display_label)
                if rendered != visible:
                    alternatives.append(rendered)
                descendants = tuple(item.walk())
            for descendant in descendants:
                for target in _description_targets(descendant, by_id):
                    alternatives.append(_descriptive_text(target))
                    consumed.add(target)
            for text in alternatives:
                alternate = _space(text)
                if alternate and alternate != label and alternate not in context_parts:
                    context_parts.append(alternate)
        question = FormQuestion(
            id=identity,
            name=name,
            kind=cast(ControlKind, kind),
            label=label,
            options=options,
            required=required,
            context=_space(" ".join(context_parts)),
        )
        consumed.update(group)
        consumed.update(labels)
        controls.append(
            FormControl(
                question,
                tuple(item.attrs["id"] for item in group),
                values,
                tuple(
                    part.strip().lower()
                    for part in node.attrs.get("accept", "").split(",")
                    if part.strip()
                ),
                allows_blank,
                bool(verified_choices),
            )
        )

    if contract_fields:
        raise FormInspectionError("missing_source_question")

    def remaining(node: _Node) -> str:
        if node.tag == "button":
            return _disclosure_text(node, by_id)
        if node.tag == "input" and _kind(node) in {"submit", "button", "reset"}:
            return f"{node.attrs.get('value', '')} {_disclosure_text(node, by_id)}"
        if node in consumed or node.tag in {
            "head",
            "script",
            "style",
            "template",
        }:
            return ""
        attribute_text = _description_attributes(node)
        attribute_text.extend(
            _descriptive_text(target) for target in _description_targets(node, by_id)
        )
        return " ".join(
            [
                *attribute_text,
                *(child if isinstance(child, str) else remaining(child) for child in node.children),
            ]
        )

    # Empty values do not make the displayed option a question answer.
    blank_disclosures = [_disclosure_text(option, by_id) for option in blank_options]
    form_text = _space(" ".join((remaining(parser.root), *blank_disclosures)))
    captcha_detected = bool(re.search(r"captcha|recaptcha|hcaptcha|turnstile", html, re.I))
    # A challenge word elsewhere must not admit an arbitrary frame into an Assisted fill.
    if any(
        node.tag in {"iframe", "object", "embed"} and not _challenge_resource(node)
        for node in nodes
    ):
        raise FormInspectionError("unsupported_embedded_content")

    def canonical(node: _Node) -> object:
        if node.tag == "script":
            return None
        return [
            node.tag,
            sorted(node.attrs.items()),
            [
                canonical(child) if isinstance(child, _Node) else _space(child)
                for child in node.children
            ],
        ]

    fingerprint = hashlib.sha256(
        json.dumps(
            [url, action_url, canonical(parser.root), form_text],
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode()
    ).hexdigest()
    snapshot = FormSnapshot(
        url=url,
        action_url=action_url,
        questions=tuple(control.question for control in controls),
        form_text=form_text,
        fingerprint=fingerprint,
        captcha_detected=captcha_detected,
    )
    return InspectedForm(snapshot, tuple(controls))
