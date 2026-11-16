"""Describe public GitHub repositories as evidence, from the API or saved fixtures."""

import base64
import binascii
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from jobcopilot.ingest.normalize import normalize_text
from jobcopilot.profile.evidence import EvidenceDraft, EvidenceError
from jobcopilot.sources.transport import SourceResponse

API = "https://api.github.com"
USERNAME = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})")
FULL_NAME = re.compile(r"[A-Za-z0-9-]{1,39}/[A-Za-z0-9._-]{1,100}")
MAX_REPOSITORIES = 20
README_CHARACTERS = 600


class GitHubTransport(Protocol):
    def get(self, url: str, allowed_statuses: frozenset[int] = ...) -> SourceResponse: ...


@dataclass(frozen=True)
class GitHubRepository:
    full_name: str
    html_url: str
    description: str | None
    topics: tuple[str, ...]
    languages: tuple[str, ...]
    fork: bool
    archived: bool
    pushed_at: str | None
    readme: str | None


def readme_summary(markdown: str | None) -> str | None:
    """Return the first prose paragraph, without headings, code, images or badges."""
    if not markdown:
        return None
    paragraph: list[str] = []
    in_code = False
    for line in markdown.splitlines() + [""]:
        stripped = line.strip()
        if stripped.startswith("```"):
            in_code = not in_code
            continue
        prose = (
            stripped
            and not in_code
            and not stripped.startswith(("#", "!", "<", "|", "-", "*", ">"))
            and not re.match(r"\d+[.)]\s", stripped)
        )
        if prose:
            paragraph.append(stripped)
        elif paragraph:
            break
    text = " ".join(paragraph)
    text = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", text)
    text = normalize_text(text.replace("`", "").replace("**", "").replace("__", ""))
    if not text:
        return None
    if len(text) > README_CHARACTERS:
        text = text[:README_CHARACTERS].rsplit(" ", 1)[0] + "…"
    return text


def _sentence(text: str) -> str:
    text = normalize_text(text)
    return text if text.endswith((".", "!", "?", "…")) else text + "."


def repository_drafts(repositories: list[GitHubRepository]) -> list[EvidenceDraft]:
    """Make one item per non-fork repository that has a description or README prose."""
    drafts = []
    for repository in repositories:
        if repository.fork:
            continue
        parts = [
            _sentence(part)
            for part in (repository.description, readme_summary(repository.readme))
            if part and part.strip()
        ]
        if not parts:
            continue
        name = repository.full_name.split("/", 1)[1]
        text = f"{name}: " + " ".join(parts)
        if repository.languages:
            text += f" Languages: {', '.join(repository.languages)}."
        if repository.topics:
            text += f" Topics: {', '.join(repository.topics)}."
        drafts.append(
            EvidenceDraft(
                "github",
                f"github:{repository.full_name}",
                normalize_text(text),
                context="GitHub repository" + (" (archived)" if repository.archived else ""),
                url=repository.html_url,
                date=repository.pushed_at[:10] if repository.pushed_at else None,
            )
        )
    return drafts


def _repository(payload: Any, readme: str | None, languages: Any) -> GitHubRepository:
    """Validate one repository object and its language byte counts."""
    try:
        full_name = payload["full_name"]
        if not isinstance(full_name, str) or not FULL_NAME.fullmatch(full_name):
            raise ValueError
        topics = payload.get("topics") or []
        if not isinstance(topics, list) or not all(isinstance(topic, str) for topic in topics):
            raise ValueError
        ranked = sorted(
            ((name, size) for name, size in (languages or {}).items()),
            key=lambda pair: (-int(pair[1]), pair[0]),
        )
        description = payload.get("description")
        pushed_at = payload.get("pushed_at")
        return GitHubRepository(
            full_name=full_name,
            html_url=str(payload["html_url"]),
            description=description if isinstance(description, str) else None,
            topics=tuple(topics),
            languages=tuple(str(name) for name, _ in ranked),
            fork=bool(payload.get("fork", False)),
            archived=bool(payload.get("archived", False)),
            pushed_at=pushed_at if isinstance(pushed_at, str) else None,
            readme=readme,
        )
    except (KeyError, TypeError, ValueError, AttributeError):
        raise EvidenceError("GitHub repository data is malformed") from None


def read_github_fixtures(directory: Path) -> list[GitHubRepository]:
    """Read saved API responses: repos.json plus readmes/NAME.md and languages/NAME.json."""
    try:
        payloads = json.loads((directory / "repos.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        raise EvidenceError("GitHub fixtures need a readable repos.json") from None
    if not isinstance(payloads, list):
        raise EvidenceError("GitHub repos.json must hold a list")
    repositories = []
    root = directory.resolve()
    for payload in payloads:
        if not isinstance(payload, dict):
            raise EvidenceError("GitHub repository data is malformed")
        name = payload.get("name")
        full_name = payload.get("full_name")
        if (
            not isinstance(name, str)
            or not re.fullmatch(r"[A-Za-z0-9._-]{1,100}", name)
            or name in {".", ".."}
            or not isinstance(full_name, str)
            or not FULL_NAME.fullmatch(full_name)
            or full_name.rsplit("/", 1)[1] != name
        ):
            raise EvidenceError("GitHub repository data is malformed")
        try:
            readme_path = (root / "readmes" / f"{name}.md").resolve()
            languages_path = (root / "languages" / f"{name}.json").resolve()
            if not readme_path.is_relative_to(root) or not languages_path.is_relative_to(root):
                raise EvidenceError("GitHub fixture paths must stay inside the fixture directory")
            readme = readme_path.read_text(encoding="utf-8") if readme_path.is_file() else None
            languages = (
                json.loads(languages_path.read_text(encoding="utf-8"))
                if languages_path.is_file()
                else {}
            )
        except (OSError, RuntimeError, UnicodeDecodeError, json.JSONDecodeError):
            raise EvidenceError("GitHub fixture content is unreadable or malformed") from None
        repositories.append(_repository(payload, readme, languages))
    return repositories


def _json(response: SourceResponse) -> Any:
    try:
        return json.loads(response.body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise EvidenceError("GitHub returned malformed JSON") from None


def _readme_text(response: SourceResponse) -> str | None:
    """Accept a JSON object with base64 content, or raw README text."""
    if response.status == 404:
        return None
    try:
        text = response.body.decode("utf-8")
    except UnicodeDecodeError:
        return None
    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        return text
    if isinstance(payload, dict) and payload.get("encoding") == "base64":
        try:
            return base64.b64decode(str(payload.get("content", "")), validate=False).decode("utf-8")
        except (binascii.Error, UnicodeDecodeError):
            return None
    return None


def fetch_github(
    username: str, transport: GitHubTransport, max_repositories: int = MAX_REPOSITORIES
) -> list[GitHubRepository]:
    """Read a user's most recently pushed public repositories through the guarded transport.

    Uses at most 1 + 2 * max_repositories unauthenticated requests. A missing
    README (404) is allowed; any other failure stops the import.
    """
    if not isinstance(username, str) or not USERNAME.fullmatch(username):
        raise EvidenceError("Invalid GitHub username")
    if type(max_repositories) is not int or not 1 <= max_repositories <= 29:
        raise EvidenceError("Repository limit must be between 1 and 29")
    listing = _json(
        transport.get(f"{API}/users/{username}/repos?type=owner&sort=pushed&per_page=100")
    )
    if not isinstance(listing, list):
        raise EvidenceError("GitHub returned an unexpected repository list")
    owned = [item for item in listing if isinstance(item, dict) and not item.get("fork")]
    owned.sort(key=lambda item: str(item.get("pushed_at") or ""), reverse=True)
    repositories = []
    for payload in owned[:max_repositories]:
        full_name = payload.get("full_name")
        if not isinstance(full_name, str) or not FULL_NAME.fullmatch(full_name):
            raise EvidenceError("GitHub repository data is malformed")
        languages = _json(transport.get(f"{API}/repos/{full_name}/languages"))
        readme = _readme_text(
            transport.get(f"{API}/repos/{full_name}/readme", allowed_statuses=frozenset({404}))
        )
        repositories.append(_repository(payload, readme, languages))
    return repositories
