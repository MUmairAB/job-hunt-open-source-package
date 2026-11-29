"""Describe native controls in one saved Lever application without executing it."""

import hashlib
import re
from collections import Counter, defaultdict
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Literal, cast
from urllib.parse import urlsplit

from jobcopilot.apply.forms import (
    DESCRIPTION_ATTRIBUTES,
    MAX_CONTROLS,
    MAX_HTML_BYTES,
    NATIVE_CONTROL_TAGS,
    SUPPORTED_TYPES,
    ControlKind,
    FormInspectionError,
    _kind,
    _Node,
    _Parser,
    _unavailable,
    _validate_control_semantics,
)
from jobcopilot.apply.policy import is_permitted_url

LEVER_HOSTS = ("jobs.lever.co", "jobs.eu.lever.co")
CHOICES = {"checkbox", "radio"}
CHALLENGE_WIDGETS = {"h-captcha", "g-recaptcha", "cf-turnstile"}
CHALLENGE_RESPONSES = {f"{widget}-response" for widget in CHALLENGE_WIDGETS}
TEXT_EXCLUSIONS = NATIVE_CONTROL_TAGS | {"script", "style", "template", "noscript", "title"}
RAW_TEXT_TAGS = ("textarea", "title")
LABELABLE_TAGS = NATIVE_CONTROL_TAGS | {"meter", "output", "progress"}
HIDDEN_STYLE = re.compile(
    r"(?:^|;)\s*(?:display\s*:\s*none|visibility\s*:\s*hidden)"
    r"\s*(?:!\s*important\s*)?(?:;|$)",
    re.IGNORECASE,
)


class LeverInspectionError(ValueError):
    """Report an invalid capture without revealing saved page text."""


class _LeverParser(_Parser):
    """Handle native select boundaries and keep textarea markup inert."""

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in {"option", "optgroup"} and self.stack[-1].tag == "option":
            self.handle_endtag("option")
        if tag == "optgroup" and self.stack[-1].tag == "optgroup":
            self.handle_endtag("optgroup")
        super().handle_starttag(tag, attrs)
        if tag in RAW_TEXT_TAGS and not getattr(self, "RCDATA_CONTENT_ELEMENTS", ()):
            # Python 3.12 HTMLParser does not identify these native text scopes.
            self.set_cdata_mode(tag)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in RAW_TEXT_TAGS:
            raise FormInspectionError("ambiguous_raw_text_scope")
        super().handle_startendtag(tag, attrs)


@dataclass(frozen=True)
class LeverOption:
    """Preserve a declared option label and value."""

    label: str
    value: str | None


@dataclass(frozen=True)
class LeverNativeControl:
    """Record source coordinates and native attributes for one control."""

    name: str | None
    kind: ControlKind
    occurrence: int
    original_id: str | None
    label: str | None
    value: str | None
    group_label: str | None
    context: tuple[str, ...]
    required_attribute: bool
    options: tuple[LeverOption, ...] = ()


@dataclass(frozen=True)
class LeverNativeInspection:
    """Describe a partial static inventory and the reasons it remains unresolved."""

    source_sha256: str
    logical_url: str
    form_count: int
    form_id: str | None
    form_control_count: int
    hidden_control_count: int
    controls: tuple[LeverNativeControl, ...]
    blockers: tuple[str, ...]
    challenge_state: Literal["indicated", "unknown"]
    challenge_indicators: tuple[str, ...]


def _classes(node: _Node) -> set[str]:
    return set(node.attrs.get("class", "").split())


def _text(node: _Node, excluded_classes: frozenset[str] = frozenset()) -> str:
    """Read static text, excluding nested controls, choices and scripts."""
    if node.tag in TEXT_EXCLUSIONS or _is_hidden(node):
        return ""

    def pieces(current: _Node) -> Iterator[str]:
        for item in current.children:
            if isinstance(item, str):
                yield item
            elif item.tag == "br" and not _is_hidden(item):
                yield " "
            elif (
                item.tag not in TEXT_EXCLUSIONS
                and not _is_hidden(item)
                and not _classes(item).intersection(excluded_classes)
            ):
                yield from pieces(item)

    return " ".join("".join(pieces(node)).split())


def _challenge_indicators(nodes: list[_Node]) -> tuple[str, ...]:
    indications: set[str] = set()
    for node in nodes:
        if _classes(node).intersection(CHALLENGE_WIDGETS):
            indications.add("widget")
        if node.attrs.get("name", "").casefold() in CHALLENGE_RESPONSES:
            indications.add("response_control")
        if node.tag not in {"script", "iframe"}:
            continue
        try:
            resource = urlsplit(node.attrs.get("src", ""))
            host = resource.hostname or ""
        except ValueError:
            continue
        if (
            host == "hcaptcha.com"
            or host.endswith(".hcaptcha.com")
            or (
                host in {"google.com", "www.google.com", "www.recaptcha.net", "recaptcha.net"}
                and resource.path.startswith("/recaptcha/")
            )
            or (host == "challenges.cloudflare.com" and resource.path.startswith("/turnstile/"))
        ):
            indications.add("provider_resource")
    return tuple(sorted(indications))


def _is_hidden(node: _Node) -> bool:
    current: _Node | None = node
    while current is not None:
        if (
            _kind(current) == "hidden"
            or "hidden" in current.attrs
            or "inert" in current.attrs
            or current.attrs.get("aria-hidden", "").strip().casefold() == "true"
            or HIDDEN_STYLE.search(current.attrs.get("style", ""))
            or current.tag in {"template", "noscript"}
        ):
            return True
        current = current.parent
    return False


def _labelable(node: _Node) -> bool:
    return (
        node.tag in LABELABLE_TAGS and _kind(node) != "hidden" and node.ancestor("template") is None
    )


def _associated_labels(nodes: list[_Node], by_id: dict[str, list[_Node]]) -> dict[int, list[_Node]]:
    labels: dict[int, list[_Node]] = defaultdict(list)
    for label in (node for node in nodes if node.tag == "label"):
        if "for" in label.attrs:
            reference = label.attrs["for"]
            targets = by_id.get(reference, ())
            target = targets[0] if reference and targets and _labelable(targets[0]) else None
        else:
            target = next((item for item in label.walk() if _labelable(item)), None)
        if target is not None:
            labels[id(target)].append(label)
    return labels


def _label(node: _Node, labels: dict[int, list[_Node]], blockers: set[str]) -> str | None:
    associated = labels.get(id(node), ())
    if any(_is_hidden(item) for item in associated):
        blockers.add("unresolved_control_context")
    names = {_text(item) for item in associated}
    names.discard("")
    if len(names) > 1:
        blockers.add("ambiguous_control_label")
        return None
    if not names:
        blockers.add("missing_control_label")
        return None
    return names.pop()


def _legends(fieldset: _Node) -> list[_Node]:
    return [item for item in fieldset.children if isinstance(item, _Node) and item.tag == "legend"]


def _group(
    node: _Node, form: _Node, blockers: set[str]
) -> tuple[_Node | None, str | None, tuple[str, ...]]:
    scope = node.parent
    while scope is not None and scope is not form:
        if scope.tag == "fieldset":
            headings = _legends(scope)
            break
        if "application-question" in _classes(scope):
            headings = [item for item in scope.walk() if "application-label" in _classes(item)]
            break
        scope = scope.parent
    else:
        return None, None, ()
    enclosing = scope.ancestor("fieldset")
    outer_context: list[str] = []
    while enclosing is not None and enclosing.ancestor("form") is form:
        blockers.add("unresolved_group_context")
        outer_context.extend(value for legend in _legends(enclosing) if (value := _text(legend)))
        enclosing = enclosing.ancestor("fieldset")
    if len(headings) != 1:
        blockers.add("unresolved_group_context")
        return scope, None, tuple(outer_context)
    heading = headings[0]
    context = tuple(
        value
        for item in heading.walk()
        if "description" in _classes(item) and (value := _text(item))
    )
    label = _text(heading, frozenset({"description", "required"}))
    if not label:
        blockers.add("unresolved_group_context")
    return scope, label or None, (*outer_context, *context)


def _context(node: _Node, by_id: dict[str, list[_Node]], blockers: set[str]) -> tuple[str, ...]:
    values = [node.attrs[name] for name in DESCRIPTION_ATTRIBUTES if node.attrs.get(name)]
    for attribute in ("aria-describedby", "aria-details", "aria-errormessage", "aria-labelledby"):
        for reference in node.attrs.get(attribute, "").split():
            targets = by_id.get(reference, ())
            if len(targets) != 1 or targets[0].tag in TEXT_EXCLUSIONS or _is_hidden(targets[0]):
                blockers.add("unresolved_control_context")
                continue
            value = _text(targets[0])
            if value:
                values.append(value)
    return tuple(dict.fromkeys(values))


def _options(node: _Node, blockers: set[str]) -> tuple[LeverOption, ...]:
    declared = [item for item in node.walk() if item.tag == "option"]
    options = tuple(
        LeverOption(
            item.attrs["label"] if "label" in item.attrs else _text(item), item.attrs.get("value")
        )
        for item in declared
        if not _is_hidden(item)
    )
    if (
        not options
        or len(options) != len(declared)
        or any(not option.label or option.value is None for option in options)
        or len({option.label for option in options}) != len(options)
        or len({option.value for option in options}) != len(options)
    ):
        blockers.add("ambiguous_option_mapping")
    return options


def _check_groups(
    groups: dict[str, list[tuple[LeverNativeControl, _Node | None]]],
    declared_groups: dict[str, Counter[str]],
    blockers: set[str],
) -> None:
    for declarations in declared_groups.values():
        kinds = set(declarations)
        if (kinds & CHOICES) and kinds - CHOICES:
            blockers.add("mixed_group_validation_unresolved")
        if any(declarations[kind] > 1 for kind in kinds - CHOICES) or CHOICES <= kinds:
            blockers.add("ambiguous_control_identity")
        if "checkbox" in kinds and declarations.total() > 1:
            blockers.add("checkbox_group_validation_unverified")
    for group in groups.values():
        controls = [control for control, _ in group]
        choice_kinds = {control.kind for control in controls}
        for kind in choice_kinds & CHOICES:
            alternatives = [control for control in controls if control.kind == kind]
            if (
                any(not control.label or control.value is None for control in alternatives)
                or len({control.label for control in alternatives}) != len(alternatives)
                or len({control.value for control in alternatives}) != len(alternatives)
            ):
                blockers.add("ambiguous_option_mapping")
        if len(group) == 1:
            continue
        if len({id(scope) for _, scope in group}) != 1 or not choice_kinds & CHOICES:
            blockers.add("ambiguous_control_identity")
        if any(scope is None or not control.group_label for control, scope in group):
            blockers.add("unresolved_group_context")


def inspect_lever_native_controls(
    source: bytes, logical_url: str, expected_sha256: str
) -> LeverNativeInspection:
    """Inspect the supplied capture, without deriving provenance or permissions."""
    if not is_permitted_url(logical_url, LEVER_HOSTS):
        raise LeverInspectionError("invalid_lever_url")
    if not source or len(source) > MAX_HTML_BYTES:
        raise LeverInspectionError("invalid_html_size")
    source_sha256 = hashlib.sha256(source).hexdigest()
    if source_sha256 != expected_sha256:
        raise LeverInspectionError("source_hash_mismatch")
    parser = _LeverParser()
    try:
        parser.feed(source.decode("utf-8"))
        parser.close()
        if any(node.tag in RAW_TEXT_TAGS for node in parser.stack):
            raise FormInspectionError("ambiguous_raw_text_scope")
    except UnicodeDecodeError:
        raise LeverInspectionError("invalid_utf8") from None
    except FormInspectionError as error:
        raise LeverInspectionError(str(error)) from None
    nodes = parser.root.walk()
    forms = [node for node in nodes if node.tag == "form"]
    indications = _challenge_indicators(nodes)
    challenge_state: Literal["indicated", "unknown"] = "indicated" if indications else "unknown"
    blockers = {"captcha_indicated"} if indications else set()
    if len(forms) != 1:
        blockers.add("ambiguous_form_count")
        return LeverNativeInspection(
            source_sha256,
            logical_url,
            len(forms),
            None,
            0,
            0,
            (),
            tuple(sorted(blockers)),
            challenge_state,
            indications,
        )
    form = forms[0]
    elements = [node for node in nodes if node.tag in NATIVE_CONTROL_TAGS]
    if len(elements) > MAX_CONTROLS:
        raise LeverInspectionError("too_many_controls")
    by_id: dict[str, list[_Node]] = defaultdict(list)
    for node in nodes:
        if node.attrs.get("id"):
            by_id[node.attrs["id"]].append(node)
    labels = _associated_labels(nodes, by_id)
    if any(len(items) > 1 for items in by_id.values()):
        blockers.add("ambiguous_control_identity")
    occurrences: Counter[tuple[str | None, str]] = Counter()
    groups: dict[str, list[tuple[LeverNativeControl, _Node | None]]] = defaultdict(list)
    declared_groups: dict[str, Counter[str]] = defaultdict(Counter)
    controls = []
    hidden = 0
    scoped = 0
    for node in elements:
        in_form = node.ancestor("form") is form
        if "form" in node.attrs:
            blockers.add("external_form_association")
            continue
        if not in_form:
            continue
        scoped += 1
        kind = _kind(node)
        name = node.attrs.get("name") or None
        if kind in SUPPORTED_TYPES:
            occurrences[name, kind] += 1
            if name is not None:
                declared_groups[name][kind] += 1
        if _is_hidden(node):
            hidden += 1
            continue
        if node.tag == "button" or kind in {"submit", "button", "reset"}:
            continue
        if kind not in SUPPORTED_TYPES:
            blockers.add("unsupported_native_control")
            continue
        try:
            _validate_control_semantics(node)
        except FormInspectionError:
            blockers.add("unsupported_native_control")
        if _unavailable(node) or {"disabled", "readonly"}.intersection(node.attrs):
            blockers.add("unavailable_native_control")
        if name is None:
            blockers.add("missing_control_identity")
        scope, group_label, context = _group(node, form, blockers)
        control = LeverNativeControl(
            name=name,
            kind=cast(ControlKind, kind),
            occurrence=occurrences[name, kind],
            original_id=node.attrs.get("id") or None,
            label=_label(node, labels, blockers),
            value=node.attrs.get("value"),
            group_label=group_label,
            context=tuple(dict.fromkeys((*context, *_context(node, by_id, blockers)))),
            required_attribute="required" in node.attrs,
            options=_options(node, blockers) if kind == "select" else (),
        )
        controls.append(control)
        if name is not None:
            groups[name].append((control, scope))
    _check_groups(groups, declared_groups, blockers)
    return LeverNativeInspection(
        source_sha256,
        logical_url,
        1,
        form.attrs.get("id"),
        scoped,
        hidden,
        tuple(controls),
        tuple(sorted(blockers)),
        challenge_state,
        indications,
    )
