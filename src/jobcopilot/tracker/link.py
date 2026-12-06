"""Link an application email to a known job by employer and title.

The employer must be named in the sender, subject or body, or be the sender's
domain. Among that employer's jobs, the longest title stated in the email
wins; a parenthetical in a title also counts on its own, so a French title
with an English gloss matches either form. A compatible title is required.
Anything else is left unlinked, for the thread or the user to decide.
"""

import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass

from jobcopilot.ingest.normalize import company_match_key
from jobcopilot.tracker.mbox import MailMessage

ROLE_WORDS = re.compile(
    r"\b(engineer|scientist|analyst|developer|accountant|manager|designer|specialist"
    r"|architect|researcher|consultant|technician|ingenieur|ingenieure)\b"
)
SUBJECT_PATTERNS = (
    re.compile(r"^indeed application: (.+)$", re.IGNORECASE),
    re.compile(r"application received: (.+)$", re.IGNORECASE),
)
# "for the X position" also matches "for applying to the X position", so its
# capture keeps only the role named after the last determiner.
SENTENCE_PATTERN = re.compile(
    r"\bfor (?:the )?((?:(?!\bfor\b)[^.\n]){2,100}?) (?:position|role|opening)\b", re.IGNORECASE
)
DETERMINER = re.compile(r"\b(?:the|our|a|an)\s+", re.IGNORECASE)
ABBREVIATIONS = {"ml": "machine learning", "ai": "artificial intelligence", "sr": "senior"}


@dataclass(frozen=True)
class JobRef:
    key: str
    company: str
    title: str


def _words(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text.casefold())
    plain = "".join(char for char in decomposed if not unicodedata.combining(char))
    words = re.findall(r"[a-z0-9]+", plain)
    return " " + " ".join(ABBREVIATIONS.get(word, word) for word in words) + " "


def _title_forms(title: str) -> list[str]:
    forms = [title, re.sub(r"\([^)]*\)", " ", title)]
    forms += [item for item in re.findall(r"\(([^)]*)\)", title) if ROLE_WORDS.search(_words(item))]
    return [form for form in (_words(item) for item in forms) if form.strip()]


def _role_phrase(text: str) -> str | None:
    """Drop lead-in words such as "applying to the"; keep only text naming a role."""
    starts = [0, *(match.end() for match in DETERMINER.finditer(text))]
    for start in reversed(starts):
        if ROLE_WORDS.search(_words(text[start:])):
            return text[start:]
    return None


def stated_title(message: MailMessage) -> str | None:
    """Extract a role explicitly named by the email."""
    for pattern in (*SUBJECT_PATTERNS, SENTENCE_PATTERN):
        found = pattern.search(message.subject) or pattern.search(message.body_text[:2000])
        if found:
            title = " ".join(found.group(1).split())[:160]
            return title if pattern is not SENTENCE_PATTERN else _role_phrase(title)
    return None


def compatible_titles(left: str, right: str) -> bool:
    """Require a complete normalized role, allowing translated role aliases."""
    return bool(set(_title_forms(left)) & set(_title_forms(right)))


def _company_found(company: str, text: str, domain: str) -> bool:
    key = _words(company_match_key(company))
    compact = key.replace(" ", "")
    return key in text or (
        len(compact) >= 5 and compact in domain.replace(".", "").replace("-", "")
    )


def link_message(message: MailMessage, jobs: Sequence[JobRef]) -> JobRef | None:
    """Return the job an email is about, or None when the email does not say clearly."""
    text = _words(f"{message.sender_name}\n{message.subject}\n{message.body_text}")
    domain = message.sender_address.rpartition("@")[2].casefold()
    companies = {job.company for job in jobs if _company_found(job.company, text, domain)}
    if len(companies) > 1:
        # Prefer an employer named by the sender or the subject over one mentioned in passing.
        header = _words(f"{message.sender_name}\n{message.subject}")
        named = {company for company in companies if _company_found(company, header, domain)}
        companies = named if len(named) == 1 else companies
    if len(companies) != 1:
        return None
    (company,) = companies
    candidates = [job for job in jobs if job.company == company]
    explicit = stated_title(message)
    if explicit is not None:
        compatible = [job for job in candidates if compatible_titles(explicit, job.title)]
        return compatible[0] if len(compatible) == 1 else None
    stated = [
        (max(len(form) for form in _title_forms(job.title) if form in text), job)
        for job in candidates
        if any(form in text for form in _title_forms(job.title))
    ]
    if stated:
        stated.sort(key=lambda item: -item[0])
        if len(stated) == 1 or stated[0][0] > stated[1][0]:
            return stated[0][1]
        return None
    return None
