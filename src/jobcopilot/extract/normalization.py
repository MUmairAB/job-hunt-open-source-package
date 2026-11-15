"""Normalize extracted skill names and queue unknown skills for owner review."""

import sqlite3
from functools import cache
from importlib import resources
from typing import Literal, Self
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, model_validator

from jobcopilot.extract.schema import Extraction
from jobcopilot.extract.skills import primary_skill_key, skill_keys
from jobcopilot.ingest.normalize import normalize_text

ReviewStatus = Literal["approved", "pending", "rejected"]
SKILL_CATEGORIES = frozenset(
    {
        "language",
        "machine_learning",
        "method",
        "framework",
        "data",
        "cloud",
        "infrastructure",
        "web",
    }
)


def _word_keys(value: str) -> list[str]:
    """Keep comparison keys that contain at least one letter or digit."""
    return sorted(key for key in skill_keys(value) if any(char.isalnum() for char in key))


class SkillReviewError(ValueError):
    """Reject unknown, ambiguous or disallowed skill review actions."""


class SeedSkill(BaseModel):
    """Describe one curated skill with its category and equivalent names."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    name: str = Field(min_length=1, max_length=100)
    category: str
    aliases: tuple[str, ...] = ()

    @model_validator(mode="after")
    def check_seed(self) -> Self:
        if self.name != normalize_text(self.name) or self.category not in SKILL_CATEGORIES:
            raise ValueError("Seed skills need a normalized name and a known category")
        if any(not _word_keys(value) for value in (self.name, *self.aliases)):
            raise ValueError("Every seed name and alias needs a comparison key")
        return self

    def keys(self) -> frozenset[str]:
        return frozenset(key for value in (self.name, *self.aliases) for key in _word_keys(value))


class SeedFile(BaseModel):
    """Reject duplicate seed names and comparison keys shared by two skills."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    schema_version: Literal[1]
    skills: tuple[SeedSkill, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def check_unique(self) -> Self:
        owners: dict[str, str] = {}
        names = [skill.name.casefold() for skill in self.skills]
        if len(set(names)) != len(names):
            raise ValueError("Seed skill names must be unique")
        for skill in self.skills:
            for key in skill.keys():
                if owners.setdefault(key, skill.name) != skill.name:
                    raise ValueError("A comparison key belongs to two seed skills")
        return self


class SkillReviewItem(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True)

    skill_id: int
    name: str
    category: str | None
    review_status: ReviewStatus
    jobs: int
    aliases: tuple[str, ...]


@cache
def load_seed_skills() -> tuple[SeedSkill, ...]:
    """Load the curated skill list shipped with the package."""
    text = (
        resources.files("jobcopilot.extract")
        .joinpath("skill_seeds.json")
        .read_text(encoding="utf-8")
    )
    return SeedFile.model_validate_json(text).skills


def ensure_seed_skills(connection: sqlite3.Connection) -> None:
    """Insert curated skills and aliases without overriding owner decisions.

    A pending skill whose name matches a seed becomes approved, because the seed
    list is a curated decision. Rejected skills and moved aliases are kept.
    """
    for seed in load_seed_skills():
        connection.execute(
            "INSERT OR IGNORE INTO skills (canonical_name, category, review_status) "
            "VALUES (?, ?, 'approved')",
            (seed.name, seed.category),
        )
        connection.execute(
            "UPDATE skills SET review_status = 'approved', category = COALESCE(category, ?) "
            "WHERE canonical_name = ? AND review_status = 'pending'",
            (seed.category, seed.name),
        )
        skill_id = connection.execute(
            "SELECT id FROM skills WHERE canonical_name = ?", (seed.name,)
        ).fetchone()[0]
        connection.executemany(
            "INSERT OR IGNORE INTO skill_aliases (alias, skill_id) VALUES (?, ?)",
            [(key, skill_id) for key in sorted(seed.keys())],
        )


def _alias_owner(connection: sqlite3.Connection, value: str) -> int | None:
    """Return the skill owning the whole name's key, as set by review decisions."""
    key = primary_skill_key(value)
    if not any(character.isalnum() for character in key):
        return None
    row = connection.execute(
        "SELECT skill_id FROM skill_aliases WHERE alias = ?", (key,)
    ).fetchone()
    return None if row is None else int(row[0])


def resolve_skill(connection: sqlite3.Connection, value: str) -> tuple[int, bool] | None:
    """Return the skill for an extracted name and whether a pending skill was created.

    An exact canonical name wins, then the skill owning the whole name's key
    (so a folded alias stays folded), then a single skill matching any key. A
    name with no match, or matching several skills, becomes a pending skill for
    review; keys already owned by other skills stay with them. A name without a
    letter or digit is not stored.
    """
    keys = _word_keys(value)
    if not keys:
        return None
    name = normalize_text(value)
    exact = connection.execute("SELECT id FROM skills WHERE canonical_name = ?", (name,)).fetchone()
    if exact is not None:
        return int(exact[0]), False
    owner = _alias_owner(connection, value)
    if owner is not None:
        return owner, False
    placeholders = ",".join("?" for _ in keys)
    matches = {
        int(row[0])
        for row in connection.execute(
            f"SELECT DISTINCT skill_id FROM skill_aliases WHERE alias IN ({placeholders})", keys
        )
    }
    if len(matches) == 1:
        return matches.pop(), False
    cursor = connection.execute(
        "INSERT INTO skills (canonical_name, review_status) VALUES (?, 'pending')", (name,)
    )
    assert cursor.lastrowid is not None
    skill_id = cursor.lastrowid
    connection.executemany(
        "INSERT OR IGNORE INTO skill_aliases (alias, skill_id) VALUES (?, ?)",
        [(key, skill_id) for key in keys],
    )
    return skill_id, True


def persist_job_skills(
    connection: sqlite3.Connection, job_id: int, extraction: Extraction, extractor_version: str
) -> tuple[int, int]:
    """Replace one version's normalized skills; return links and pending skills created.

    The caller provides the transaction and an extraction already validated
    against the job's current description.
    """
    ensure_seed_skills(connection)
    connection.execute(
        "DELETE FROM job_skills WHERE job_id = ? AND extractor_version = ?",
        (job_id, extractor_version),
    )
    linked = created = 0
    for level, items in (
        ("must", extraction.must_have_skills),
        ("nice", extraction.nice_to_have_skills),
    ):
        for item in items:
            if item.span is None:
                continue
            resolved = resolve_skill(connection, item.value)
            if resolved is None:
                continue
            skill_id, new = resolved
            if new:
                created += 1
            cursor = connection.execute(
                "INSERT OR IGNORE INTO job_skills "
                "(job_id, skill_id, level, span_start, span_end, extractor_version) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (job_id, skill_id, level, item.span.start, item.span.end, extractor_version),
            )
            linked += cursor.rowcount
    return linked, created


def _item(connection: sqlite3.Connection, skill_id: int) -> SkillReviewItem:
    row = connection.execute(
        "SELECT skills.id, skills.canonical_name, skills.category, skills.review_status, "
        "(SELECT COUNT(DISTINCT job_id) FROM job_skills WHERE skill_id = skills.id) "
        "FROM skills WHERE skills.id = ?",
        (skill_id,),
    ).fetchone()
    aliases = tuple(
        str(alias[0])
        for alias in connection.execute(
            "SELECT alias FROM skill_aliases WHERE skill_id = ? ORDER BY alias", (skill_id,)
        )
    )
    return SkillReviewItem(
        skill_id=int(row[0]),
        name=str(row[1]),
        category=None if row[2] is None else str(row[2]),
        review_status=row[3],
        jobs=int(row[4]),
        aliases=aliases,
    )


def list_skills(
    connection: sqlite3.Connection, status: ReviewStatus = "pending", limit: int = 100
) -> list[SkillReviewItem]:
    """List skills by review status, most frequently linked first."""
    if status not in {"approved", "pending", "rejected"}:
        raise SkillReviewError("Unknown skill review status")
    if type(limit) is not int or not 1 <= limit <= 1000:
        raise SkillReviewError("Skill limit must be between 1 and 1000")
    rows = connection.execute(
        "SELECT skills.id FROM skills LEFT JOIN job_skills ON job_skills.skill_id = skills.id "
        "WHERE skills.review_status = ? GROUP BY skills.id "
        "ORDER BY COUNT(DISTINCT job_skills.job_id) DESC, skills.canonical_name LIMIT ?",
        (status, limit),
    ).fetchall()
    return [_item(connection, int(row[0])) for row in rows]


def find_skill(connection: sqlite3.Connection, name: str) -> int:
    """Find one skill by exact canonical name or by a unique comparison key."""
    if not isinstance(name, str) or not name.strip():
        raise SkillReviewError("Provide a skill name")
    exact = connection.execute(
        "SELECT id FROM skills WHERE canonical_name = ?", (normalize_text(name),)
    ).fetchone()
    if exact is not None:
        return int(exact[0])
    owner = _alias_owner(connection, name)
    if owner is not None:
        return owner
    keys = _word_keys(name)
    matches: set[int] = set()
    if keys:
        placeholders = ",".join("?" for _ in keys)
        matches = {
            int(row[0])
            for row in connection.execute(
                f"SELECT DISTINCT skill_id FROM skill_aliases WHERE alias IN ({placeholders})",
                keys,
            )
        }
    if len(matches) != 1:
        raise SkillReviewError("Skill name is unknown or ambiguous")
    return matches.pop()


def set_skill_status(
    connection: sqlite3.Connection, name: str, status: Literal["approved", "rejected"]
) -> SkillReviewItem:
    """Approve or reject a skill; rejected skills stay linked but are marked."""
    if status not in {"approved", "rejected"}:
        raise SkillReviewError("Choose approved or rejected")
    skill_id = find_skill(connection, name)
    savepoint = f"skill_{uuid4().hex}"
    connection.execute(f"SAVEPOINT {savepoint}")
    try:
        connection.execute("UPDATE skills SET review_status = ? WHERE id = ?", (status, skill_id))
        connection.execute(f"RELEASE SAVEPOINT {savepoint}")
    except BaseException:
        connection.execute(f"ROLLBACK TO SAVEPOINT {savepoint}")
        connection.execute(f"RELEASE SAVEPOINT {savepoint}")
        raise
    return _item(connection, skill_id)


def alias_skill(connection: sqlite3.Connection, name: str, target: str) -> SkillReviewItem:
    """Fold a pending skill into an approved one, moving its links and aliases.

    Only pending skills can be folded, so curated and approved skills are never
    deleted. The pending skill's comparison keys become aliases of the target.
    """
    source_id, target_id = find_skill(connection, name), find_skill(connection, target)
    statuses = dict(
        connection.execute(
            "SELECT id, review_status FROM skills WHERE id IN (?, ?)", (source_id, target_id)
        ).fetchall()
    )
    if source_id == target_id or statuses[source_id] != "pending":
        raise SkillReviewError("Only a different pending skill can become an alias")
    if statuses[target_id] != "approved":
        raise SkillReviewError("The alias target must be an approved skill")
    savepoint = f"skill_{uuid4().hex}"
    connection.execute(f"SAVEPOINT {savepoint}")
    try:
        for table, columns in (
            ("job_skills", "job_id, level, span_start, span_end, extractor_version"),
            ("evidence_skills", "evidence_id"),
        ):
            connection.execute(
                f"INSERT OR IGNORE INTO {table} (skill_id, {columns}) "
                f"SELECT ?, {columns} FROM {table} WHERE skill_id = ?",
                (target_id, source_id),
            )
            connection.execute(f"DELETE FROM {table} WHERE skill_id = ?", (source_id,))
        connection.execute(
            "UPDATE skill_aliases SET skill_id = ? WHERE skill_id = ?", (target_id, source_id)
        )
        connection.execute("DELETE FROM skills WHERE id = ?", (source_id,))
        connection.execute(f"RELEASE SAVEPOINT {savepoint}")
    except BaseException:
        connection.execute(f"ROLLBACK TO SAVEPOINT {savepoint}")
        connection.execute(f"RELEASE SAVEPOINT {savepoint}")
        raise
    return _item(connection, target_id)
