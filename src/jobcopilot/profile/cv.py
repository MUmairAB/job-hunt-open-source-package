"""Turn a Markdown or plain-text CV into one evidence item per list entry."""

import re
from pathlib import Path

from jobcopilot.ingest.normalize import normalize_text
from jobcopilot.profile.evidence import EvidenceDraft, EvidenceError, content_ref

MAX_CV_BYTES = 1_000_000
HEADING = re.compile(r"^(#{1,6})\s+(.*\S)\s*$")
# Opening headings that name a section rather than the candidate.
SECTION_WORDS = re.compile(
    r"(experience|work|employment|education|skills|projects|publications|summary|profile"
    r"|certifications|awards|research|volunteering)\b",
    re.IGNORECASE,
)
LIST_ITEM = re.compile(r"^\s*(?:[-*+•]|\d+[.)])\s+(.*\S)\s*$")


def parse_cv(text: str) -> list[EvidenceDraft]:
    """Read list entries, each with its heading chain as context.

    A level-1 heading that opens the document before any entry, and does not
    name a common section such as Experience, is the candidate's name; every
    other heading starts a section.
    When the CV has section headings, entries before the first section (such
    as contact lines) are skipped; a CV without headings keeps every entry.
    Indented lines continue an entry. A CV without list entries is refused,
    because its achievements cannot be told apart.
    """
    entries: list[tuple[tuple[str, ...], str]] = []
    headings: dict[int, str] = {}
    current: list[str] = []
    started = False
    has_sections = False

    def flush() -> None:
        if current:
            entries.append(
                (tuple(headings[level] for level in sorted(headings)), " ".join(current))
            )
            current.clear()

    for line in text.splitlines():
        heading = HEADING.match(line)
        item = LIST_ITEM.match(line)
        if heading:
            flush()
            level = len(heading.group(1))
            title = normalize_text(heading.group(2))
            if level == 1 and not started and not SECTION_WORDS.match(title):
                started = True
                continue
            started = True
            has_sections = True
            headings = {key: value for key, value in headings.items() if key < level}
            headings[level] = normalize_text(heading.group(2))
        elif item:
            flush()
            started = True
            current.append(item.group(1))
        elif current and line.startswith((" ", "\t")) and line.strip():
            current.append(line.strip())
        else:
            flush()
    flush()
    drafts: list[EvidenceDraft] = []
    seen: set[str] = set()
    for sections, raw in entries:
        entry = normalize_text(raw)
        if not entry or (has_sections and not sections):
            continue
        context = " > ".join(sections) or None
        reference = content_ref("cv", context or "", entry)
        if reference not in seen:
            seen.add(reference)
            drafts.append(EvidenceDraft("cv", reference, entry, context=context))
    if not drafts:
        raise EvidenceError("No CV entries found; put each achievement on its own '-' line")
    return drafts


def read_cv(path: Path) -> list[EvidenceDraft]:
    """Read a Markdown or text CV file; other formats must be converted first."""
    if path.suffix.lower() not in {".md", ".markdown", ".txt"}:
        raise EvidenceError("Convert the CV to Markdown or plain text before importing it")
    raw = path.read_bytes()
    if len(raw) > MAX_CV_BYTES:
        raise EvidenceError("CV file is larger than 1 MB")
    try:
        return parse_cv(raw.decode("utf-8-sig"))
    except UnicodeDecodeError:
        raise EvidenceError("CV file must be UTF-8 text") from None
