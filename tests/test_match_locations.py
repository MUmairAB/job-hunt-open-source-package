"""Check how free-text job locations are placed."""

import pytest

from jobcopilot.match.locations import (
    city_country,
    country_code,
    mentions_city,
    parse_place,
    split_locations,
)


@pytest.mark.parametrize(
    "text,countries,remote",
    [
        ("New York, NY (HQ)", {"US"}, False),
        ("Sunnyvale, CA", {"US"}, False),
        ("Toronto, CA", {"CA"}, False),
        ("Remote - US", {"US"}, True),
        ("Remote U.S.", {"US"}, True),
        ("Remote (United States | Canada)", {"CA", "US"}, True),
        ("Toronto, ON (Canada)", {"CA"}, False),
        ("KOHO (CAN)", {"CA"}, False),
        ("North America", {"CA", "US", "MX"}, False),
        ("Remote or Mississauga", {"CA"}, True),
        ("Anywhere in France", {"FR"}, True),
        ("London, ON", {"CA"}, False),
        ("London, UK", {"GB"}, False),
        ("Bangalore, IN", {"IN"}, False),
        ("Albuquerque, New Mexico", {"US"}, False),
        ("Montréal, Quebec, Canada", {"CA"}, False),
        ("Waterloo, Belgium", {"BE"}, False),
        ("Remote, Worldwide", {"*"}, True),
        ("Remote - European Union", {"EMEA"}, True),
        ("Seoul, South Korea", {"KR"}, False),
        ("Remote, KSA", {"SA"}, True),
        ("Remote", set(), True),
        # US cities that share a Canadian city's name follow their state.
        ("Vancouver, WA", {"US"}, False),
        ("Waterloo, IA", {"US"}, False),
        ("Toronto, OH", {"US"}, False),
        ("New Brunswick, NJ", {"US"}, False),
        ("Moncton, New Brunswick", {"CA"}, False),
        ("Tbilisi, Georgia", {"GE"}, False),
        ("Sydney, New South Wales", {"AU"}, False),
        ("The Westchester, White Plains", set(), False),
    ],
)
def test_places(text: str, countries: set[str], remote: bool) -> None:
    place = parse_place(text)
    assert set(place.countries) == countries
    assert place.remote is remote


def test_city_detection_and_helpers() -> None:
    assert parse_place("Toronto, Canada (Hybrid)").hybrid
    assert not parse_place("Canada").names_city
    assert not parse_place("Remote, Canada").names_city
    assert not parse_place("Ontario, Canada").names_city
    assert parse_place("Brantford, Ontario").names_city
    assert mentions_city(parse_place("Toronto, ON"), "toronto")
    assert not mentions_city(parse_place("Torontoville"), "Toronto")
    assert city_country("Waterloo") == "CA" and city_country("Atlantis") is None
    assert country_code("Canada") == "CA" and country_code("USA") == "US"
    assert country_code("Narnia") is None
    assert split_locations("Menlo Park, CA; New York, NY") == ["Menlo Park, CA", "New York, NY"]
    assert split_locations(None) == []
