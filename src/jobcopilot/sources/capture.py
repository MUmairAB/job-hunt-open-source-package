"""Read posting fields from a page the user captured in the browser extension.

The extension sends what the open tab already shows: its address, title,
structured data, selected text and visible text. Nothing here fetches the page,
and every value is treated as untrusted data.
"""

import json
import re
import unicodedata
from dataclasses import dataclass
from html import unescape
from typing import Annotated, Literal
from urllib.parse import unquote, urlsplit, urlunsplit

from pydantic import BaseModel, ConfigDict, Field

from jobcopilot.sources.models import RawPosting, validate_reference_url
from jobcopilot.sources.paste import import_pasted_text

MAX_PAGE_TEXT = 200_000
MAX_STRUCTURED_BLOCKS = 10
MIN_POSTING_TEXT = 50
# Structured data deeper than this is not a posting this reader understands.
MAX_STRUCTURED_DEPTH = 8
# A LinkedIn or Indeed label followed by another label: linkedin.com, ca.indeed.com,
# indeed.co.uk, and proxy hosts such as www-linkedin-com.translate.goog. The
# extension uses the same two patterns.
BLOCKED_HOST = re.compile(r"(?:^|[.-])(?:linkedin|indeed)[.-]|(?:^|[.-])lnkd[.-]in(?:[.-]|$)")
# A LinkedIn or Indeed address inside the path or query, as in archived copies.
BLOCKED_REFERENCE = re.compile(r"(?<![a-z0-9])(?:linkedin|indeed|lnkd)\.[a-z]{2}")
BLOCK_TAGS = frozenset(
    {"p", "div", "br", "li", "ul", "ol", "h1", "h2", "h3", "h4", "h5", "h6"}
    | {"section", "article", "blockquote", "tr", "td", "th", "hr"}
)
HIDDEN_TAGS = frozenset({"script", "style"})
TAG_NAME = re.compile(r"/?([A-Za-z][A-Za-z0-9]*)")


class CaptureError(ValueError):
    """Report a captured page that cannot become a posting; the message is safe to show."""


class CapturedPage(BaseModel):
    """Hold what the extension read from one open tab."""

    model_config = ConfigDict(extra="forbid", strict=True)

    url: str = Field(min_length=1, max_length=2048)
    title: str = Field(default="", max_length=1000)
    site_name: str = Field(default="", max_length=300)
    meta_title: str = Field(default="", max_length=300)
    heading: str = Field(default="", max_length=300)
    selection: str = Field(default="", max_length=MAX_PAGE_TEXT)
    section_text: str = Field(default="", max_length=MAX_PAGE_TEXT)
    text: str = Field(default="", max_length=MAX_PAGE_TEXT)
    json_ld: list[Annotated[str, Field(max_length=MAX_PAGE_TEXT)]] = Field(
        default_factory=list, max_length=MAX_STRUCTURED_BLOCKS
    )


class ReviewedPosting(BaseModel):
    """Hold the fields the user reviewed in the extension before saving."""

    model_config = ConfigDict(extra="forbid", strict=True)

    url: str = Field(min_length=1, max_length=2048)
    title: str = Field(min_length=1, max_length=300)
    company: str = Field(min_length=1, max_length=300)
    location: str = Field(default="", max_length=300)
    text: str = Field(min_length=1, max_length=MAX_PAGE_TEXT)


@dataclass(frozen=True)
class PostingPreview:
    """Describe the posting fields offered to the user for review before saving."""

    url: str
    title: str | None
    company: str | None
    location: str | None
    text: str
    text_source: Literal["structured_data", "selection", "page"]
    structured_data: bool


def is_blocked_host(host: str) -> bool:
    """Return whether a host belongs to, or proxies, LinkedIn or Indeed."""
    host = unicodedata.normalize("NFKC", host)
    for dot in ("\u3002", "\uff0e", "\uff61"):
        host = host.replace(dot, ".")
    return BLOCKED_HOST.search(host.casefold().rstrip(".")) is not None


def _carries_blocked_address(path_and_query: str) -> bool:
    lowered = path_and_query.casefold()
    return any(BLOCKED_REFERENCE.search(form) is not None for form in (lowered, unquote(lowered)))


def posting_url(url: str) -> str:
    """Return an http(s) page address without its fragment, refusing blocked hosts."""
    try:
        parts = urlsplit(url.strip())
        host = parts.hostname
    except ValueError:
        raise CaptureError("Open a job posting page served over http or https.") from None
    if parts.scheme not in {"http", "https"} or not host or parts.username or parts.password:
        raise CaptureError("Open a job posting page served over http or https.")
    if is_blocked_host(host) or _carries_blocked_address(f"{parts.path}?{parts.query}"):
        raise CaptureError(
            "Job-Hunt Copilot does not read LinkedIn or Indeed pages; paste the text instead."
        )
    return urlunsplit((parts.scheme, parts.netloc, parts.path or "/", parts.query, ""))


def _clean_line(value: object, maximum: int) -> str | None:
    if not isinstance(value, str):
        return None
    text = re.sub(r"\s+", " ", unescape(value)).strip()
    return text[:maximum] or None


def _clean_text(value: str) -> str:
    lines = [re.sub(r"[^\S\n]+", " ", line).strip() for line in value.splitlines()]
    text = "\n".join(lines)
    return re.sub(r"\n{3,}", "\n\n", text).strip()[:MAX_PAGE_TEXT]


def _is_posting(node: dict[str, object]) -> bool:
    kind = node.get("@type")
    kinds = kind if isinstance(kind, list) else [kind]
    return any(isinstance(item, str) and item.rsplit("/", 1)[-1] == "JobPosting" for item in kinds)


def _postings(value: object, depth: int = 0) -> list[dict[str, object]]:
    """Find JobPosting objects in one JSON-LD document, including @graph lists."""
    if depth > MAX_STRUCTURED_DEPTH:
        return []
    if isinstance(value, list):
        return [found for item in value for found in _postings(item, depth + 1)]
    if not isinstance(value, dict):
        return []
    if _is_posting(value):
        return [value]
    return _postings(value.get("@graph"), depth + 1)


def _organization(value: object) -> str | None:
    if isinstance(value, list):
        value = value[0] if value else None
    if isinstance(value, dict):
        value = value.get("name")
    return _clean_line(value, 300)


def _place(value: object) -> str | None:
    if not isinstance(value, dict):
        return None
    address = value.get("address")
    if isinstance(address, str):
        return _clean_line(address, 200)
    if not isinstance(address, dict):
        return _clean_line(value.get("name"), 200)
    country = address.get("addressCountry")
    if isinstance(country, dict):
        country = country.get("name")
    parts = [_clean_line(address.get(key), 100) for key in ("addressLocality", "addressRegion")] + [
        _clean_line(country, 100)
    ]
    return ", ".join(part for part in parts if part) or None


def _location(posting: dict[str, object]) -> str | None:
    places = posting.get("jobLocation")
    places = places if isinstance(places, list) else [places]
    named = [place for item in places[:10] if (place := _place(item))]
    remote = posting.get("jobLocationType")
    if isinstance(remote, str) and remote.upper() == "TELECOMMUTE":
        named.append("Remote")
    return "; ".join(dict.fromkeys(named)) or None


def markup_text(value: str) -> str:
    """Turn description markup into text in a single pass.

    Hostile markup must not stall the local server, so this reads the string
    once instead of using a full HTML parser. Block elements start new lines;
    scripts, styles, comments and declarations are dropped.
    """
    lowered = value.lower()
    parts: list[str] = []
    index, closing, length = 0, -1, len(value)
    while index < length:
        start = value.find("<", index)
        if start < 0:
            parts.append(value[index:])
            break
        parts.append(value[index:start])
        if value.startswith("<!--", start):
            end = value.find("-->", start + 4)
            if end < 0:
                break
            index = end + 3
            continue
        if closing < start:
            closing = value.find(">", start + 1)
        if closing < 0:
            # No tag can end after this point, so the rest is text.
            parts.append(value[start:])
            break
        name = TAG_NAME.match(value, start + 1)
        if name is None and value[start + 1 : start + 2] not in {"!", "?"}:
            parts.append("<")
            index = start + 1
            continue
        index = closing + 1
        if name is None:
            continue
        tag = name.group(1).lower()
        if tag in HIDDEN_TAGS and not name.group(0).startswith("/"):
            end = lowered.find("</" + tag, index)
            if end < 0:
                break
            end = value.find(">", end)
            index = length if end < 0 else end + 1
        elif tag in BLOCK_TAGS:
            parts.append("\n")
    return unescape("".join(parts))


def _description(posting: dict[str, object]) -> str:
    value = posting.get("description")
    if not isinstance(value, str):
        return ""
    # Some boards entity-encode the description HTML; decode one layer first.
    if "<" not in value and "&lt;" in value:
        value = unescape(value)
    lines = (re.sub(r"[^\S\n]+", " ", line).strip() for line in markup_text(value).splitlines())
    return _clean_text("\n".join(line for line in lines if line))


def _employer_in_page_title(page_title: str, title: str | None) -> str | None:
    """Read the employer from a tab title such as "Applications for Analyst at Acme"."""
    if not title:
        return None
    found = re.search(re.escape(title) + r"\s+at\s+(.+)$", page_title, re.IGNORECASE)
    if found is None:
        return None
    return _clean_line(re.split(r"\s+[|\-\u2013\u2014]\s+", found.group(1))[0], 300)


def read_captured_page(page: CapturedPage) -> PostingPreview:
    """Turn a captured tab into reviewable posting fields, preferring structured data."""
    url = posting_url(page.url)
    posting: dict[str, object] | None = None
    for block in page.json_ld:
        try:
            found = _postings(json.loads(block))
        except (ValueError, RecursionError):
            continue
        if found:
            posting = found[0]
            break
    title = company = location = None
    description = ""
    if posting is not None:
        title = _clean_line(posting.get("title"), 300) or _clean_line(posting.get("name"), 300)
        company = _organization(posting.get("hiringOrganization"))
        location = _location(posting)
        description = _description(posting)
    text_source: Literal["structured_data", "selection", "page"]
    # A selection is the user's own choice, so it wins over hidden structured text.
    if len(selection := _clean_text(page.selection)) >= MIN_POSTING_TEXT:
        text, text_source = selection, "selection"
    elif len(description) >= MIN_POSTING_TEXT:
        text, text_source = description, "structured_data"
    elif len(section := _clean_text(page.section_text)) >= MIN_POSTING_TEXT:
        text, text_source = section, "page"
    else:
        text, text_source = _clean_text(page.text), "page"
    if len(text) < MIN_POSTING_TEXT:
        raise CaptureError("No posting text found; select the posting text or paste it.")
    # A selected posting usually starts with the role, which beats a generic tab title.
    first_line, _, rest = text.partition("\n") if text_source == "selection" else ("", "", "")
    title = (
        title
        or _clean_line(page.meta_title, 300)
        or _clean_line(page.heading, 300)
        or (_clean_line(first_line, 300) if rest and len(first_line) <= 120 else None)
        or _clean_line(page.title, 300)
    )
    company = (
        company or _clean_line(page.site_name, 300) or _employer_in_page_title(page.title, title)
    )
    return PostingPreview(
        url=url,
        title=title,
        company=company,
        location=location,
        text=text,
        text_source=text_source,
        structured_data=posting is not None,
    )


def reviewed_raw_posting(fields: ReviewedPosting) -> RawPosting:
    """Build a pasted-text posting from reviewed fields; the address is never fetched.

    A LinkedIn or Indeed address is accepted here only as a reference typed or
    pasted by the user, as with `jhc import-text`.
    """
    try:
        url = validate_reference_url(fields.url.strip())
        parts = urlsplit(url)
    except ValueError:
        raise CaptureError("Saving needs the posting's https address.") from None
    url = urlunsplit((parts.scheme, parts.netloc, parts.path or "/", parts.query, ""))
    title = _clean_line(fields.title, 300)
    company = _clean_line(fields.company, 300)
    if not title or not company:
        raise CaptureError("Enter the job title and the employer.")
    text = _clean_text(fields.text)
    if len(text) < MIN_POSTING_TEXT:
        raise CaptureError("Add the posting text; it is too short to save.")
    return import_pasted_text(
        text, url=url, title=title, company=company, location=_clean_line(fields.location, 300)
    )
