"""Apply the user's location, sponsorship and seniority settings as hard filters.

Each filter passes, fails, or is unclear when the posting does not say. Unclear
jobs stay in the ranking with a red flag; failed jobs rank after every job that
passes.
"""

import re
from dataclasses import dataclass
from typing import Literal

from jobcopilot.config import TargetSettings
from jobcopilot.match.facts import JobFacts
from jobcopilot.match.locations import (
    EVERYWHERE,
    Place,
    city_country,
    country_code,
    mentions_city,
    parse_place,
    split_locations,
)

Outcome = Literal["pass", "fail", "unclear"]
TitleLevel = Literal["intern", "junior", "intermediate", "senior", "lead"]

LEAD = re.compile(
    r"\b(staff|principal|lead(?! (scoring|generation|gen)\b)|manager|director|head|vp"
    r"|vice president|chief|distinguished)\b",
    re.IGNORECASE,
)
SENIOR = re.compile(r"\b(senior|sr)\b\.?", re.IGNORECASE)
INTERN = re.compile(r"\b(intern|internship|co-?op)\b", re.IGNORECASE)
JUNIOR = re.compile(
    r"\b(junior|jr|entry[- ]level|new grad|new graduate|early career)\b", re.IGNORECASE
)
# A Roman ladder numeral ends the title or precedes a comma, parenthesis, dash or
# slash ("II/III" reads as II); a digit counts only straight after a role word,
# so "GPT-4" and "Llama 3" carry no level.
NUMERAL = re.compile(r"\b(I{1,3}|IV|V)\s*(?=$|[,(\-–/])")
DIGIT = re.compile(
    r"\b(?:engineer|scientist|developer|analyst|researcher)\s+([1-5])\s*(?=$|[,(\-–/])",
    re.IGNORECASE,
)
NUMERAL_LEVELS: dict[str, TitleLevel] = {
    "I": "junior",
    "1": "junior",
    "II": "intermediate",
    "2": "intermediate",
    "III": "senior",
    "3": "senior",
    "IV": "senior",
    "4": "senior",
    "V": "senior",
    "5": "senior",
}


# AI labs title every level "Member of Technical Staff"; it is not a staff-level marker.
TECHNICAL_STAFF = re.compile(r"\b(member of (the )?technical staff|technical staff member)\b", re.I)
PLACEHOLDER_LOCATIONS = frozenset({"unknown", "not specified", "n/a", "none", "not stated"})
ARRANGEMENT_ONLY = re.compile(
    r"(fully |100% )?(remote|hybrid|on-?site|in-?office|in office|flexible|work from home|wfh)"
    r"( first| friendly| only)?"
)


def title_level(title: str) -> TitleLevel | None:
    """Read an explicit level from a job title, strongest marker first."""
    title = TECHNICAL_STAFF.sub(" ", title)
    if LEAD.search(title):
        return "lead"
    if SENIOR.search(title):
        return "senior"
    if INTERN.search(title):
        return "intern"
    if JUNIOR.search(title):
        return "junior"
    numeral = NUMERAL.search(title) or DIGIT.search(title)
    if numeral is not None:
        return NUMERAL_LEVELS[numeral.group(1)]
    return None


@dataclass(frozen=True)
class FilterResult:
    name: Literal["location", "sponsorship", "seniority"]
    outcome: Outcome
    detail: str


@dataclass(frozen=True)
class FilterReport:
    results: tuple[FilterResult, ...]

    @property
    def passed(self) -> bool:
        return all(result.outcome != "fail" for result in self.results)

    @property
    def red_flags(self) -> list[str]:
        return [result.detail for result in self.results if result.outcome != "pass"]


def _places(job: JobFacts) -> list[Place]:
    """Combine the board's location options with locations extracted from the text.

    The board's options are authoritative when any of them can be placed:
    extracted options then count only if they can be placed too. Extracted
    values that name only a work arrangement, such as "Remote", are not places.
    """
    source = [parse_place(text) for text in dict.fromkeys(split_locations(job.location))]
    extracted = []
    for text in dict.fromkeys(job.locations):
        plain = text.casefold().strip()
        if plain in PLACEHOLDER_LOCATIONS or ARRANGEMENT_ONLY.fullmatch(plain):
            continue
        place = parse_place(text)
        if place.countries or not any(item.countries for item in source):
            extracted.append(place)
    seen = {place.text for place in source}
    return source + [place for place in extracted if place.text not in seen]


def _work_codes(target: TargetSettings) -> set[str]:
    codes = set()
    for name in target.work_countries:
        code = country_code(name)
        if code is None:
            raise ValueError(f"Unknown work country in settings: {name}")
        codes.add(code)
    return codes


def _open_to(place: Place, work: set[str]) -> bool:
    return EVERYWHERE in place.countries or bool(place.countries & work)


def _within_reach(place: Place, city: str, work: set[str]) -> bool:
    """Match a commute city by name, and by country where the place states one.

    A setting may name its province, state or country after a comma, as in
    "London, Ontario"; otherwise a city the gazetteer knows must be in its own
    country, so "Waterloo, Belgium" is not Waterloo, Ontario, and an unknown
    city must be in a work country.
    """
    name, _, qualifier = city.partition(",")
    if not mentions_city(place, name):
        return False
    stated = parse_place(city).countries if qualifier.strip() else frozenset()
    known = city_country(name)
    if stated:
        expected = set(stated)
    elif known is not None:
        expected = {known}
    else:
        expected = work
    return not place.countries or bool(place.countries & expected)


@dataclass(frozen=True)
class _LocationDecision:
    result: FilterResult
    accepted: tuple[Place, ...]


def _decide_location(job: JobFacts, target: TargetSettings) -> _LocationDecision:
    work = _work_codes(target)
    places = _places(job)
    remote_job = job.remote_type == "remote"
    if not places:
        detail = "Remote; eligible countries not stated" if remote_job else "Location not stated"
        return _LocationDecision(FilterResult("location", "unclear", detail), ())
    maybe: list[tuple[Place, str]] = []
    for place in places:
        remote = place.remote or (remote_job and not place.hybrid and not place.onsite)
        if remote and target.remote:
            if _open_to(place, work):
                return _LocationDecision(
                    FilterResult("location", "pass", f"Remote: {place.text}"), (place,)
                )
            if not place.countries:
                maybe.append((place, f"Remote; eligible countries not stated: {place.text}"))
                continue
        if any(_within_reach(place, city, work) for city in target.commute_cities):
            return _LocationDecision(
                FilterResult("location", "pass", f"Within reach: {place.text}"), (place,)
            )
        if target.relocate and place.countries & work:
            return _LocationDecision(
                FilterResult("location", "pass", f"In a work country: {place.text}"), (place,)
            )
        if not place.countries:
            maybe.append((place, f"Location unclear: {place.text}"))
        elif _open_to(place, work) and not place.names_city:
            maybe.append((place, f"City not stated: {place.text}"))
    if maybe:
        return _LocationDecision(
            FilterResult("location", "unclear", maybe[0][1]), tuple(place for place, _ in maybe)
        )
    shown = "; ".join(place.text for place in places)
    return _LocationDecision(
        FilterResult("location", "fail", f"Outside your locations: {shown}"), ()
    )


def check_location(job: JobFacts, target: TargetSettings) -> FilterResult:
    """Accept remote roles open to a work country and onsite roles within reach.

    An option naming only a work country or region without a city is unclear
    rather than failed, and so is an option the gazetteer cannot place.
    """
    return _decide_location(job, target).result


def _sponsorship(job: JobFacts, accepted: tuple[Place, ...], work: set[str]) -> FilterResult:
    if not accepted or any(not place.countries or _open_to(place, work) for place in accepted):
        return FilterResult("sponsorship", "pass", "No sponsorship needed")
    if job.visa == "no":
        return FilterResult("sponsorship", "fail", "Outside your work countries; no sponsorship")
    if job.visa == "yes":
        return FilterResult("sponsorship", "pass", "Sponsorship offered")
    return FilterResult(
        "sponsorship", "unclear", "Outside your work countries; sponsorship unstated"
    )


def check_sponsorship(job: JobFacts, target: TargetSettings) -> FilterResult:
    """Check sponsorship only for acceptable locations outside the work countries.

    "No sponsorship" is irrelevant where the user can already work, and a job
    whose location fails needs no second red flag.
    """
    accepted = _decide_location(job, target).accepted
    return _sponsorship(job, accepted, _work_codes(target))


def check_seniority(job: JobFacts, target: TargetSettings) -> FilterResult:
    """Compare the title level, or the extracted level, and stated years with settings.

    A senior title still passes when the posting's minimum years fit the
    configured maximum, because titles vary across employers.
    """
    limit = target.max_years_required
    if job.years_min is not None and limit is not None and job.years_min > limit:
        return FilterResult(
            "seniority", "fail", f"Requires {job.years_min:g}+ years; your maximum is {limit}"
        )
    level = title_level(job.title)
    source = "title"
    if level is None and job.seniority in {"junior", "intermediate", "senior"}:
        level = job.seniority  # type: ignore[assignment]
        source = "posting"
    if level is None:
        return FilterResult("seniority", "unclear", "Seniority not stated")
    if level in target.seniority:
        return FilterResult("seniority", "pass", f"{level.capitalize()} ({source})")
    if (
        level == "senior"
        and job.years_min is not None
        and limit is not None
        and job.years_min <= limit
    ):
        return FilterResult(
            "seniority", "pass", f"Senior title, but {job.years_min:g}+ years accepted"
        )
    return FilterResult("seniority", "fail", f"{level.capitalize()} level ({source})")


def apply_filters(job: JobFacts, target: TargetSettings) -> FilterReport:
    """Run every hard filter on one job."""
    location = _decide_location(job, target)
    return FilterReport(
        (
            location.result,
            _sponsorship(job, location.accepted, _work_codes(target)),
            check_seniority(job, target),
        )
    )
