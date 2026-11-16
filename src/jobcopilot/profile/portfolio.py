"""Extract evidence paragraphs from portfolio pages the owner lists."""

import ipaddress
from html.parser import HTMLParser
from pathlib import Path
from typing import Protocol
from urllib.parse import urlsplit

from jobcopilot.ingest.normalize import normalize_text
from jobcopilot.profile.evidence import EvidenceDraft, EvidenceError, content_ref
from jobcopilot.sources.models import validate_reference_url
from jobcopilot.sources.transport import SourceResponse

MIN_PARAGRAPH_CHARACTERS = 40
MAX_PAGE_BYTES = 2_000_000
SKIPPED = frozenset(
    {"script", "style", "nav", "footer", "header", "noscript", "template", "svg", "form"}
)
BLOCKS = frozenset({"p", "li"})
HEADINGS = frozenset({"h1", "h2", "h3", "h4"})
VOID = frozenset(
    {"br", "img", "hr", "meta", "link", "input", "source", "wbr", "area", "base", "col"}
)


class PageTransport(Protocol):
    def get(self, url: str) -> SourceResponse: ...


class _Paragraphs(HTMLParser):
    """Collect paragraph and list text with the nearest heading as context."""

    def __init__(self, main_only: bool) -> None:
        super().__init__(convert_charrefs=True)
        self.main_only = main_only
        self.stack: list[str] = []
        self.heading: str | None = None
        self.capture: list[str] | None = None
        self.capture_kind: str | None = None
        self.found: list[tuple[str | None, str]] = []

    def _active(self) -> bool:
        return not any(tag in SKIPPED for tag in self.stack) and (
            not self.main_only or "main" in self.stack
        )

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in VOID:
            return
        self.stack.append(tag)
        if self.capture is None and self._active() and (tag in BLOCKS or tag in HEADINGS):
            self.capture, self.capture_kind = [], tag

    def handle_endtag(self, tag: str) -> None:
        if tag in VOID or tag not in self.stack:
            return
        while self.stack:
            closed = self.stack.pop()
            if closed == self.capture_kind and self.capture is not None:
                text = normalize_text(" ".join(self.capture))
                if closed in HEADINGS:
                    self.heading = text or self.heading
                elif text:
                    self.found.append((self.heading, text))
                self.capture, self.capture_kind = None, None
            if closed == tag:
                break

    def handle_data(self, data: str) -> None:
        if self.capture is not None and self._active():
            self.capture.append(data)


def parse_portfolio(html: str, page: str) -> list[EvidenceDraft]:
    """Return paragraphs of at least 40 characters, restricted to <main> when present."""
    parser = _Paragraphs(main_only="<main" in html.casefold())
    parser.feed(html)
    parser.close()
    url = page if page.startswith("https://") else None
    drafts: list[EvidenceDraft] = []
    seen: set[str] = set()
    for context, text in parser.found:
        if len(text) < MIN_PARAGRAPH_CHARACTERS:
            continue
        reference = content_ref(f"portfolio:{page}", text)
        if reference not in seen:
            seen.add(reference)
            drafts.append(EvidenceDraft("portfolio", reference, text, context=context, url=url))
    return drafts


def read_portfolio_file(path: Path) -> list[EvidenceDraft]:
    """Read a saved portfolio page from disk."""
    raw = path.read_bytes()
    if len(raw) > MAX_PAGE_BYTES:
        raise EvidenceError("Portfolio page is larger than 2 MB")
    # The folder keeps saved pages such as about/index.html and projects/index.html apart.
    return parse_portfolio(raw.decode("utf-8", errors="replace"), f"{path.parent.name}/{path.name}")


def portfolio_host(url: str) -> str:
    """Validate a listed portfolio URL and return the only host it may use."""
    try:
        validate_reference_url(url)
    except ValueError:
        raise EvidenceError("Portfolio URLs must be public HTTPS addresses") from None
    parsed = urlsplit(url)
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "https" or not host:
        raise EvidenceError("Portfolio URLs must be public HTTPS addresses")
    if host == "localhost" or host.endswith((".localhost", ".local", ".internal")):
        raise EvidenceError("Portfolio URLs must be public HTTPS addresses")
    try:
        literal = ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        literal = None
    if literal is not None and not literal.is_global:
        raise EvidenceError("Portfolio URLs must be public HTTPS addresses")
    return host


def fetch_portfolio_page(url: str, transport: PageTransport) -> list[EvidenceDraft]:
    """Fetch one listed page through a transport restricted to its exact host."""
    portfolio_host(url)
    response = transport.get(url)
    if len(response.body) > MAX_PAGE_BYTES:
        raise EvidenceError("Portfolio page is larger than 2 MB")
    return parse_portfolio(response.body.decode("utf-8", errors="replace"), url)
