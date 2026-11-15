"""Check comparison-only skill normalization and one-to-one matching."""

import pytest

from jobcopilot.extract.skills import count_skill_matches, skill_keys, strict_skill_keys


@pytest.mark.parametrize(
    "left,right",
    [
        ("Natural Language Processing (NLP)", "NLP"),
        ("Experience with Go", "Go"),
        ("Practical experience applying ML", "Machine learning"),
        ("AWS infrastructure", "AWS"),
        ("LLMs", "Large Language Models"),
        ("sklearn", "scikit-learn"),
        ("  python  ", "PYTHON"),
    ],
)
def test_equivalent_names_share_a_key(left: str, right: str) -> None:
    assert skill_keys(left) & skill_keys(right)


@pytest.mark.parametrize(
    "left,right",
    [("Java", "JavaScript"), ("Decision modeling", "Statistical modeling"), ("Go", "Google")],
)
def test_different_skills_stay_distinct(left: str, right: str) -> None:
    assert not skill_keys(left) & skill_keys(right)


def test_generic_words_alone_are_kept() -> None:
    assert skill_keys("Experience") == {"experience"}
    assert skill_keys("Strong") == {"strong"}


def test_matching_is_one_to_one_and_deduplicated() -> None:
    # Equivalent names collapse to one skill before one-to-one matching.
    assert count_skill_matches(["NLP"], ["NLP", "Natural Language Processing"]) == (1, 0, 0)
    assert count_skill_matches(["NLP"], ["NLP", "Rust"]) == (1, 1, 0)
    assert count_skill_matches(["Python", "python"], ["PYTHON"]) == (1, 0, 0)
    assert count_skill_matches(["ML", "NLP"], ["NLP"]) == (1, 0, 1)
    assert count_skill_matches([], ["Rust"]) == (0, 1, 0)


def test_strict_keys_do_not_apply_aliases() -> None:
    assert count_skill_matches(
        ["NLP"], ["Natural Language Processing (NLP)"], strict_skill_keys
    ) == (0, 1, 1)
    assert count_skill_matches(["NLP"], ["nlp"], strict_skill_keys) == (1, 0, 0)
