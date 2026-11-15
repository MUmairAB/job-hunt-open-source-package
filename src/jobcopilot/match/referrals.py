"""Match connections' employers to the job directory and rank possible referrers."""

import re
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Literal
from uuid import uuid4

from jobcopilot.ingest.normalize import company_match_key, normalize_text

Confidence = Literal["exact", "variant", "possible", "none"]
CONFIDENT = frozenset({"exact", "variant"})
# Words that commonly follow a brand in an employer name without changing the employer.
DESCRIPTORS = frozenset(
    {
        "ai",
        "analytics",
        "ca",
        "canada",
        "co",
        "company",
        "financial",
        "finance",
        "group",
        "health",
        "holdings",
        "labs",
        "markets",
        "media",
        "software",
        "systems",
        "tech",
        "technologies",
        "technology",
        "tv",
        "usa",
    }
)
RANK = {"exact": 3, "variant": 2, "possible": 1, "none": 0}
ML_TERMS = re.compile(
    r"\b(machine learning|ml|ai|data scien\w*|applied scien\w*|research scien\w*|mlops)\b",
    re.IGNORECASE,
)
RECRUITING_TERMS = re.compile(r"\b(recruit\w*|talent|sourcer|people partner)\b", re.IGNORECASE)
ENGINEERING_TERMS = re.compile(r"\b(engineer\w*|developer|architect)\b", re.IGNORECASE)


class ReferralError(ValueError):
    """Reject unknown jobs and employers."""


@dataclass(frozen=True)
class CompanyMatch:
    """Describe the best directory employer for one company field.

    `candidates` lists every employer tied for the best confidence. The
    employer is named only when exactly one leads.
    """

    company_id: int | None
    company: str | None
    confidence: Confidence
    reason: str
    candidates: tuple[int, ...] = ()


def _tokens(name: str) -> list[str]:
    return company_match_key(name).split()


def _compare(left: list[str], right: list[str]) -> tuple[Confidence, str]:
    """Classify a company field's words against one directory employer's words."""
    if not left or not right:
        return "none", "empty"
    if left == right:
        return "exact", "same name after removing legal forms and punctuation"
    if len(left) < len(right) and right[: len(left)] == left:
        if all(token in DESCRIPTORS for token in right[len(left) :]):
            return "variant", "brand part of the directory name"
    if len(right) < len(left) and left[: len(right)] == right:
        if all(token in DESCRIPTORS for token in left[len(right) :]):
            return "possible", "directory name followed by a descriptor; confirm the employer"
    return "none", "no name match"


class EmployerDirectory:
    """Match company fields against a fixed list of directory employers."""

    def __init__(self, companies: Sequence[tuple[int, str]]) -> None:
        self._entries = [(company_id, name, _tokens(name)) for company_id, name in companies]

    def match(self, company_raw: str | None) -> CompanyMatch:
        """Find the employer a company field most likely names.

        The text outside a parenthetical is tried as well; an exact match there
        counts as a variant. Several equally good employers make the result
        possible rather than confident.
        """
        raw = normalize_text(company_raw or "")
        if not raw:
            return CompanyMatch(None, None, "none", "no company given")
        forms = [(_tokens(raw), False)]
        outside = normalize_text(re.sub(r"\([^)]*\)", " ", raw))
        if outside and outside != raw:
            forms.append((_tokens(outside), True))
        best: dict[int, tuple[str, Confidence, str]] = {}
        for company_id, name, tokens in self._entries:
            for words, is_outside in forms:
                confidence, reason = _compare(words, tokens)
                if confidence == "exact" and is_outside:
                    confidence, reason = "variant", "name outside the parenthetical"
                current = best.get(company_id)
                if confidence != "none" and (
                    current is None or RANK[confidence] > RANK[current[1]]
                ):
                    best[company_id] = (name, confidence, reason)
        if not best:
            return CompanyMatch(None, None, "none", "no directory employer matched")
        top = max(RANK[item[1]] for item in best.values())
        leaders = tuple(sorted(key for key, item in best.items() if RANK[item[1]] == top))
        if len(leaders) > 1:
            names = ", ".join(sorted(best[key][0] for key in leaders))
            return CompanyMatch(
                None, None, "possible", f"several employers match: {names}", leaders
            )
        name, confidence, reason = best[leaders[0]]
        return CompanyMatch(leaders[0], name, confidence, reason, leaders)


def match_company(company_raw: str | None, companies: Sequence[tuple[int, str]]) -> CompanyMatch:
    """Match one company field against a directory given as (ID, name) pairs."""
    return EmployerDirectory(companies).match(company_raw)


def role_relevance(position: str | None) -> float:
    """Score how useful a connection's role is for an ML or AI application."""
    text = position or ""
    if ML_TERMS.search(text):
        return 3.0
    if RECRUITING_TERMS.search(text):
        return 2.0
    if ENGINEERING_TERMS.search(text):
        return 1.0
    return 0.5


@dataclass(frozen=True)
class Referrer:
    connection_id: int
    name: str
    position: str | None
    company_raw: str | None
    confidence: Confidence
    reason: str
    relevance: float


def _connected(value: str | None) -> datetime:
    try:
        return datetime.strptime(value or "", "%d %b %Y")
    except ValueError:
        return datetime.min


def load_directory(connection: sqlite3.Connection) -> EmployerDirectory:
    """Build the employer directory from every stored company."""
    rows = connection.execute("SELECT id, name FROM companies ORDER BY id").fetchall()
    return EmployerDirectory([(int(row[0]), str(row[1])) for row in rows])


def match_connections(connection: sqlite3.Connection) -> dict[str, int]:
    """Store confident employer matches on connections and count every outcome.

    Possible matches need the user's confirmation, so they are counted but not
    stored. Run again after the directory gains employers.
    """
    savepoint = f"connection_matches_{uuid4().hex}"
    connection.execute(f"SAVEPOINT {savepoint}")
    try:
        directory = load_directory(connection)
        counts = {"exact": 0, "variant": 0, "possible": 0, "none": 0}
        rows = connection.execute("SELECT id, company_raw FROM connections ORDER BY id").fetchall()
        updates = []
        for connection_id, company_raw in rows:
            found = directory.match(company_raw)
            counts[found.confidence] += 1
            stored = found.company_id if found.confidence in CONFIDENT else None
            updates.append((stored, connection_id))
        connection.executemany("UPDATE connections SET company_id = ? WHERE id = ?", updates)
        connection.execute(f"RELEASE SAVEPOINT {savepoint}")
    except BaseException:
        connection.execute(f"ROLLBACK TO SAVEPOINT {savepoint}")
        connection.execute(f"RELEASE SAVEPOINT {savepoint}")
        raise
    return counts


def company_for_job(connection: sqlite3.Connection, job_id: int) -> tuple[int, str]:
    """Return the employer ID and name of a stored job."""
    row = connection.execute(
        "SELECT companies.id, companies.name FROM jobs "
        "JOIN companies ON companies.id = jobs.company_id WHERE jobs.id = ?",
        (job_id,),
    ).fetchone()
    if row is None:
        raise ReferralError(f"Unknown job ID: {job_id}")
    return int(row[0]), str(row[1])


def referrers_for_company(
    connection: sqlite3.Connection, company_id: int, include_possible: bool = False
) -> list[Referrer]:
    """Rank connections at one employer by role relevance, confidence and recency.

    Each connection is matched against the whole directory, so a connection
    that names another employer more closely is never offered for this one.
    Possible matches, including ties between employers, appear only on request.
    """
    if connection.execute("SELECT 1 FROM companies WHERE id = ?", (company_id,)).fetchone() is None:
        raise ReferralError(f"Unknown company ID: {company_id}")
    directory = load_directory(connection)
    found: list[tuple[Referrer, datetime]] = []
    for connection_id, name, company_raw, position, connected_on in connection.execute(
        "SELECT id, name, company_raw, position, connected_on FROM connections ORDER BY id"
    ):
        match = directory.match(company_raw)
        if match.confidence in CONFIDENT:
            keep = match.company_id == company_id
        else:
            keep = (
                include_possible
                and match.confidence == "possible"
                and company_id in match.candidates
            )
        if not keep:
            continue
        referrer = Referrer(
            int(connection_id),
            str(name),
            position,
            company_raw,
            match.confidence,
            match.reason,
            role_relevance(position),
        )
        found.append((referrer, _connected(connected_on)))
    found.sort(
        key=lambda pair: (
            -pair[0].relevance,
            -RANK[pair[0].confidence],
            -pair[1].toordinal(),
            pair[0].name,
        )
    )
    return [referrer for referrer, _ in found]
