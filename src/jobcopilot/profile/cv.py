"""Turn a Markdown or plain-text CV into one evidence item per list entry."""

import re
from pathlib import Path

from jobcopilot.ingest.normalize import normalize_text
from jobcopilot.profile.evidence import EvidenceDraft, EvidenceError, content_ref

MAX_CV_BYTES = 1_000_000
HEADING = re.compile(r"^(#{1,6})\s+(.*\S)\s*$")
LIST_ITEM = re.compile(r"^\s*(?:[-*+•]|\d+[.)])\s+(.*\S)\s*$")


def parse_cv(text: str) -> list[EvidenceDraft]:
    """Read list entries under section headings; text before the first section is skipped.

    The first top-level heading is treated as the candidate's name. Each entry
    keeps its heading chain as context. Indented lines continue the entry.
    """
    drafts: list[EvidenceDraft] = []
    headings: dict[int, str] = {}
    current: list[str] = []
    seen: set[str] = set()

    def flush() -> None:
        if not current:
            return
        item = normalize_text(" ".join(current))
        current.clear()
        sections = [headings[level] for level in sorted(headings) if level >= 2]
        if not item or not sections:
            return
        context = " > ".join(sections)
        reference = content_ref("cv", context, item)
        if reference not in seen:
            seen.add(reference)
            drafts.append(EvidenceDraft("cv", reference, item, context=context))

    for line in text.splitlines():
        heading = HEADING.match(line)
        item = LIST_ITEM.match(line)
        if heading:
            flush()
            level = len(heading.group(1))
            headings = {key: value for key, value in headings.items() if key < level}
            headings[level] = normalize_text(heading.group(2))
        elif item:
            flush()
            current.append(item.group(1))
        elif current and line.startswith((" ", "\t")) and line.strip():
            current.append(line.strip())
        else:
            flush()
    flush()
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
