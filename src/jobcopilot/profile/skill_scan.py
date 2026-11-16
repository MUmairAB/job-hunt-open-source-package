"""Find curated or approved skill names stated in evidence text."""

import re
import sqlite3
from dataclasses import dataclass

from jobcopilot.extract.normalization import ensure_seed_skills, load_seed_skills
from jobcopilot.ingest.normalize import normalize_text

# Aliases that usually mean something else in profile text ("CV" is the résumé).
BLOCKED_FORMS = frozenset({"cv", "node"})
# Skill names that are also everyday words match only in their own casing.
CASE_SENSITIVE_NAMES = frozenset(
    {"Bash", "Flask", "Git", "Go", "Looker", "R", "Ray", "React", "Rust", "Snowflake", "Spark"}
)
BEFORE = r"(?<![A-Za-z0-9_+#])"
AFTER = r"(?![A-Za-z0-9_+#])"


@dataclass(frozen=True)
class SkillPattern:
    skill: str
    pattern: re.Pattern[str]


def skill_pattern(form: str, *, alias: bool) -> re.Pattern[str] | None:
    """Compile one surface form with casing rules that avoid everyday-word matches.

    Short lowercase aliases such as "ml" or "nlp" match their uppercase forms.
    Short names, all-uppercase acronyms and listed everyday words match only as
    written; other forms ignore case. The single letter R must stand alone.
    """
    if form.casefold() in BLOCKED_FORMS:
        return None
    if form == "R":
        return re.compile(r"(?<![A-Za-z0-9_&/+.-])R(?![A-Za-z0-9_&/+-])")
    flags = 0
    text = form
    if alias and len(form) <= 3 and form.isalpha() and form.islower():
        text = form.upper()
    elif not (len(form) <= 3 or form.isupper() or form in CASE_SENSITIVE_NAMES):
        flags = re.IGNORECASE
    return re.compile(BEFORE + re.escape(text) + AFTER, flags)


def build_patterns(
    connection: sqlite3.Connection, *, write_seeds: bool = True
) -> list[SkillPattern]:
    """Collect seed names and aliases plus owner-approved skill names.

    Seeding writes the curated skills to storage; pass write_seeds=False on a
    read-only connection to storage that has been seeded before.
    """
    if write_seeds:
        ensure_seed_skills(connection)
    forms: list[tuple[str, str, bool]] = []
    for seed in load_seed_skills():
        forms.append((seed.name, seed.name, False))
        forms.extend((seed.name, alias, True) for alias in seed.aliases)
    seed_names = {seed.name for seed in load_seed_skills()}
    for (name,) in connection.execute(
        "SELECT canonical_name FROM skills WHERE review_status = 'approved'"
    ):
        if name not in seed_names:
            forms.append((str(name), str(name), False))
    patterns = []
    for skill, form, alias in forms:
        compiled = skill_pattern(form, alias=alias)
        if compiled is not None:
            patterns.append(SkillPattern(skill, compiled))
    return patterns


def detect_skills(text: str, patterns: list[SkillPattern]) -> set[str]:
    """Return canonical names of skills whose surface forms appear in the text."""
    normalized = normalize_text(text)
    return {item.skill for item in patterns if item.pattern.search(normalized)}
