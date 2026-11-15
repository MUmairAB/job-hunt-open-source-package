"""Turn owner-written Markdown notes into evidence items."""

from pathlib import Path

from jobcopilot.ingest.normalize import normalize_text
from jobcopilot.profile.cv import HEADING, LIST_ITEM, MAX_CV_BYTES
from jobcopilot.profile.evidence import EvidenceDraft, EvidenceError, content_ref

MIN_PARAGRAPH_CHARACTERS = 20


def parse_note(name: str, text: str) -> list[EvidenceDraft]:
    """Use list entries as items, or paragraphs when a note has no list.

    The first heading, or the file name, becomes the context.
    """
    lines = text.splitlines()
    title = next((match.group(2) for line in lines if (match := HEADING.match(line))), None)
    context = normalize_text(title) if title else Path(name).stem
    entries = [match.group(1) for line in lines if (match := LIST_ITEM.match(line))]
    if not entries:
        paragraphs, current = [], []
        for line in lines + [""]:
            if line.strip() and not HEADING.match(line):
                current.append(line.strip())
            elif current:
                paragraphs.append(" ".join(current))
                current = []
        entries = [item for item in paragraphs if len(item) >= MIN_PARAGRAPH_CHARACTERS]
    drafts: list[EvidenceDraft] = []
    seen: set[str] = set()
    for entry in entries:
        item = normalize_text(entry)
        reference = content_ref(f"note:{name}", item)
        if item and reference not in seen:
            seen.add(reference)
            drafts.append(EvidenceDraft("note", reference, item, context=context))
    return drafts


def read_notes(directory: Path) -> list[EvidenceDraft]:
    """Read every Markdown note in a directory, in file-name order."""
    if not directory.is_dir():
        raise EvidenceError("Notes path must be a directory")
    drafts: list[EvidenceDraft] = []
    for path in sorted(directory.glob("*.md")):
        raw = path.read_bytes()
        if len(raw) > MAX_CV_BYTES:
            raise EvidenceError(f"Note is larger than 1 MB: {path.name}")
        try:
            drafts.extend(parse_note(path.name, raw.decode("utf-8-sig")))
        except UnicodeDecodeError:
            raise EvidenceError(f"Note must be UTF-8 text: {path.name}") from None
    return drafts
