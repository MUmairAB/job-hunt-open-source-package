"""Check the hard filters against the persona's settings."""

from dataclasses import replace

import pytest

from jobcopilot.config import TargetSettings
from jobcopilot.match.facts import JobFacts
from jobcopilot.match.filters import apply_filters, check_location, check_seniority, title_level

TARGET = TargetSettings(
    seniority=["junior", "intermediate"],
    work_countries=["Canada"],
    commute_cities=["Toronto", "Waterloo"],
    max_years_required=4,
)
JOB = JobFacts(
    job_id=1,
    company_id=1,
    company="Example",
    title="Machine Learning Engineer",
    location=None,
    description="Build models.",
    extracted=True,
    seniority=None,
    remote_type=None,
    visa=None,
    locations=(),
    years_min=None,
    years_max=None,
    requirements=(),
    requirement_source="extraction",
    unrecognized=(),
)


@pytest.mark.parametrize(
    "title,level",
    [
        ("Staff Machine Learning Engineer", "lead"),
        ("Engineering Manager, ML", "lead"),
        ("Member of Technical Staff, Inference", None),
        ("Sr. Data Scientist", "senior"),
        ("Senior Applied Scientist", "senior"),
        ("Machine Learning Intern", "intern"),
        ("Junior Data Scientist", "junior"),
        ("Machine Learning Engineer II, Ads", "intermediate"),
        ("Software Engineer 2", "intermediate"),
        ("Machine Learning Engineer III", "senior"),
        ("Llama 3 Research Engineer", None),
        ("ML Engineer, Llama 3", None),
        ("LLM Engineer - GPT-4", None),
        ("Data Scientist, Lead Scoring", None),
        ("AI Residency Fellow", None),
        ("Student Success Data Scientist", None),
        ("Software Engineer II/III", "intermediate"),
        ("Data Scientist 3", "senior"),
        ("Tech Lead, ML", "lead"),
        ("Machine Learning Engineer", None),
    ],
)
def test_title_levels(title: str, level: str | None) -> None:
    assert title_level(title) == level


@pytest.mark.parametrize(
    "location,locations,remote_type,outcome",
    [
        ("Toronto, ON", (), None, "pass"),
        ("Waterloo, Belgium", (), None, "fail"),
        ("Waterloo, IA", (), None, "fail"),
        ("Toronto, OH", (), None, "fail"),
        ("Remote - Canada", (), None, "pass"),
        ("Remote (United States | Canada)", (), None, "pass"),
        ("Remote - US", (), None, "fail"),
        ("Vancouver, BC", (), "hybrid", "fail"),
        ("Vancouver, BC", (), "remote", "pass"),
        ("San Francisco", ("Montreal",), "remote", "pass"),
        ("Paris, France", ("Toronto",), None, "pass"),
        ("Canada", (), None, "unclear"),
        ("Remote", (), None, "unclear"),
        (None, (), None, "unclear"),
        # Extracted placeholders and bare arrangements are not places.
        ("New York, NY", ("unknown",), "hybrid", "fail"),
        ("Remote - US", ("remote",), "remote", "fail"),
        # The board's placeable locations outrank an unplaced extracted one.
        ("Remote U.S.", ("Gotham",), "remote", "fail"),
        ("Gotham", ("Metropolis",), None, "unclear"),
    ],
)
def test_location_filter(
    location: str | None, locations: tuple[str, ...], remote_type: str | None, outcome: str
) -> None:
    job = replace(JOB, location=location, locations=locations, remote_type=remote_type)
    assert check_location(job, TARGET).outcome == outcome


def test_relocation_accepts_any_city_in_a_work_country() -> None:
    job = replace(JOB, location="Calgary, AB")
    assert check_location(job, TARGET).outcome == "fail"
    assert check_location(job, TARGET.model_copy(update={"relocate": True})).outcome == "pass"


def test_unknown_work_country_is_a_settings_error() -> None:
    with pytest.raises(ValueError, match="Unknown work country"):
        check_location(JOB, TARGET.model_copy(update={"work_countries": ["Narnia"]}))


def test_sponsorship_matters_only_outside_work_countries() -> None:
    inside = replace(JOB, location="Toronto, ON", visa="no")
    assert apply_filters(inside, TARGET).results[1].outcome == "pass"
    commuter = TARGET.model_copy(update={"commute_cities": ["Detroit"]})
    refused = replace(JOB, location="Detroit, MI", visa="no")
    assert apply_filters(refused, commuter).results[1].outcome == "fail"
    silent = replace(refused, visa="unknown")
    assert apply_filters(silent, commuter).results[1].outcome == "unclear"
    offered = replace(refused, visa="yes")
    assert apply_filters(offered, commuter).passed


@pytest.mark.parametrize(
    "title,seniority,years_min,outcome",
    [
        ("Machine Learning Engineer", "intermediate", None, "pass"),
        ("Machine Learning Engineer", None, None, "unclear"),
        ("Machine Learning Engineer", "senior", None, "fail"),
        ("Senior Machine Learning Engineer", None, 3.0, "pass"),
        ("Senior Machine Learning Engineer", None, None, "fail"),
        ("Machine Learning Engineer", "intermediate", 5.0, "fail"),
        ("Staff Machine Learning Engineer", None, 2.0, "fail"),
        ("Junior Data Scientist", "senior", None, "pass"),
    ],
)
def test_seniority_filter(
    title: str, seniority: str | None, years_min: float | None, outcome: str
) -> None:
    job = replace(JOB, title=title, seniority=seniority, years_min=years_min)
    assert check_seniority(job, TARGET).outcome == outcome


def test_report_collects_red_flags() -> None:
    report = apply_filters(replace(JOB, location="Canada"), TARGET)
    assert report.passed
    assert report.red_flags == ["City not stated: Canada", "Seniority not stated"]


def test_commute_cities_may_name_their_region() -> None:
    london = TARGET.model_copy(update={"commute_cities": ["London, Ontario"]})
    for location in ("London, ON", "London, Ontario, Canada"):
        assert check_location(replace(JOB, location=location), london).outcome == "pass"
    assert check_location(replace(JOB, location="London, UK"), london).outcome == "fail"
    plain = TARGET.model_copy(update={"commute_cities": ["London"]})
    # A bare "London" means the gazetteer's London, in the United Kingdom.
    assert check_location(replace(JOB, location="London, ON"), plain).outcome == "fail"
