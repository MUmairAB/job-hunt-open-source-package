"""Normalize skill names for comparison without changing stored evidence."""

import re
from collections.abc import Callable, Sequence

from jobcopilot.ingest.normalize import normalize_text

# Widely used equivalent names; keys and values are already case-folded.
SKILL_ALIASES = {
    "ml": "machine learning",
    "dl": "deep learning",
    "nlp": "natural language processing",
    "cv": "computer vision",
    "llm": "large language models",
    "llms": "large language models",
    "large language model": "large language models",
    "genai": "generative ai",
    "gen ai": "generative ai",
    "k8s": "kubernetes",
    "sklearn": "scikit-learn",
    "scikit learn": "scikit-learn",
    "amazon web services": "aws",
    "google cloud platform": "gcp",
    "google cloud": "gcp",
    "microsoft azure": "azure",
    "golang": "go",
    "js": "javascript",
    "ts": "typescript",
    "node": "node.js",
    "nodejs": "node.js",
    "postgres": "postgresql",
    "restful": "rest",
    "restful apis": "rest",
    "rest apis": "rest",
    "ci/cd pipelines": "ci/cd",
    "a/b tests": "a/b testing",
}
LEADING_PHRASES = (
    "practical experience applying ",
    "practical experience with ",
    "hands-on experience with ",
    "experience building ",
    "experience using ",
    "experience with ",
    "experience in ",
    "solid grounding in ",
    "proficiency with ",
    "proficiency in ",
    "familiarity with ",
    "knowledge of ",
    "expertise in ",
    "fluency with ",
    "fluency in ",
    "strong ",
)
TRAILING_WORDS = ("skills", "experience", "practices", "infrastructure")
ABBREVIATED = re.compile(r"(.+?)\s*\(([^()]+)\)")


def _clean(text: str) -> str:
    text = text.strip(" .,;:")
    changed = True
    while changed:
        changed = False
        for phrase in LEADING_PHRASES:
            if text.startswith(phrase) and len(text) > len(phrase):
                text, changed = text[len(phrase) :].strip(), True
        words = text.split()
        if len(words) > 1 and words[-1] in TRAILING_WORDS:
            text, changed = " ".join(words[:-1]), True
    return SKILL_ALIASES.get(text, text)


def primary_skill_key(value: str) -> str:
    """Return the comparison key of the whole name, before splitting abbreviations."""
    return _clean(normalize_text(value).casefold())


def skill_keys(value: str) -> frozenset[str]:
    """Return comparison keys for one skill name.

    A trailing parenthetical abbreviation yields keys for both forms, so
    "Natural Language Processing (NLP)" matches "NLP". Leading experience
    phrases and a few trailing generic words are removed before aliasing.
    """
    text = normalize_text(value).casefold()
    candidates = [text]
    match = ABBREVIATED.fullmatch(text)
    if match:
        candidates += [match.group(1), match.group(2)]
    return frozenset(key for key in (_clean(candidate) for candidate in candidates) if key)


def strict_skill_keys(value: str) -> frozenset[str]:
    """Match only after Unicode, whitespace and case normalization."""
    return frozenset({normalize_text(value).casefold()})


def count_skill_matches(
    truth: Sequence[str],
    predicted: Sequence[str],
    keys: Callable[[str], frozenset[str]] = skill_keys,
) -> tuple[int, int, int]:
    """Return one-to-one matches as true positives, false positives and misses."""
    truth_keys = list(dict.fromkeys(keys(value) for value in truth))
    predicted_keys = list(dict.fromkeys(keys(value) for value in predicted))
    owner: dict[int, int] = {}

    def assign(index: int, seen: set[int]) -> bool:
        for candidate, candidate_keys in enumerate(predicted_keys):
            if candidate in seen or not candidate_keys & truth_keys[index]:
                continue
            seen.add(candidate)
            if candidate not in owner or assign(owner[candidate], seen):
                owner[candidate] = index
                return True
        return False

    matched = sum(assign(index, set()) for index in range(len(truth_keys)))
    return matched, len(predicted_keys) - matched, len(truth_keys) - matched
