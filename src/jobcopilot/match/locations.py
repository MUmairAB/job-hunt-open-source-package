"""Read countries, cities and work arrangements from free-text job locations.

The gazetteer is deliberately small: countries, multi-country regions,
Canadian provinces, US states and cities that commonly appear on job boards.
Anything it cannot place has no country, which matching reports as unclear
rather than guessing.
"""

import re
import unicodedata
from dataclasses import dataclass

EVERYWHERE = "*"

COUNTRIES = {
    "argentina": "AR",
    "armenia": "AM",
    "bahrain": "BH",
    "belarus": "BY",
    "cote d'ivoire": "CI",
    "cyprus": "CY",
    "ecuador": "EC",
    "ghana": "GH",
    "guatemala": "GT",
    "iceland": "IS",
    "ivory coast": "CI",
    "jordan": "JO",
    "kazakhstan": "KZ",
    "kuwait": "KW",
    "lebanon": "LB",
    "malta": "MT",
    "morocco": "MA",
    "oman": "OM",
    "qatar": "QA",
    "senegal": "SN",
    "slovakia": "SK",
    "slovenia": "SI",
    "tunisia": "TN",
    "australia": "AU",
    "austria": "AT",
    "bangladesh": "BD",
    "belgium": "BE",
    "brazil": "BR",
    "britain": "GB",
    "bulgaria": "BG",
    "canada": "CA",
    "chile": "CL",
    "china": "CN",
    "colombia": "CO",
    "costa rica": "CR",
    "croatia": "HR",
    "czech republic": "CZ",
    "czechia": "CZ",
    "denmark": "DK",
    "egypt": "EG",
    "el salvador": "SV",
    "england": "GB",
    "estonia": "EE",
    "finland": "FI",
    "france": "FR",
    "germany": "DE",
    "great britain": "GB",
    "greece": "GR",
    "hong kong": "HK",
    "hungary": "HU",
    "india": "IN",
    "indonesia": "ID",
    "ireland": "IE",
    "israel": "IL",
    "italy": "IT",
    "japan": "JP",
    "kenya": "KE",
    "korea": "KR",
    "latvia": "LV",
    "lithuania": "LT",
    "luxembourg": "LU",
    "macedonia": "MK",
    "malaysia": "MY",
    "mexico": "MX",
    "netherlands": "NL",
    "new south wales": "AU",
    "queensland": "AU",
    "new zealand": "NZ",
    "nigeria": "NG",
    "north macedonia": "MK",
    "northern ireland": "GB",
    "norway": "NO",
    "pakistan": "PK",
    "peru": "PE",
    "philippines": "PH",
    "poland": "PL",
    "portugal": "PT",
    "romania": "RO",
    "saudi arabia": "SA",
    "scotland": "GB",
    "serbia": "RS",
    "singapore": "SG",
    "south africa": "ZA",
    "south korea": "KR",
    "spain": "ES",
    "sri lanka": "LK",
    "sweden": "SE",
    "switzerland": "CH",
    "taiwan": "TW",
    "thailand": "TH",
    "turkey": "TR",
    "uae": "AE",
    "ukraine": "UA",
    "united arab emirates": "AE",
    "united kingdom": "GB",
    "united states": "US",
    "united states of america": "US",
    "uruguay": "UY",
    "usa": "US",
    "vietnam": "VN",
    "wales": "GB",
}
# Short forms that are only read as countries when written in capitals.
COUNTRY_CODES = {
    "CAN": "CA",
    "KSA": "SA",
    "UK": "GB",
    "US": "US",
    "U.S.": "US",
    "U.S.A.": "US",
    "USA": "US",
}
REGIONS = {
    "americas": frozenset({"CA", "US", "MX", "BR", "AR", "CO", "CL", "PE", "UY", "CR", "SV"}),
    "anywhere": frozenset({EVERYWHERE}),
    "global": frozenset({EVERYWHERE}),
    "namer": frozenset({"CA", "US", "MX"}),
    "north america": frozenset({"CA", "US", "MX"}),
    "worldwide": frozenset({EVERYWHERE}),
}
# Regions that exclude North America still name where the job is.
OTHER_REGIONS = {
    "apac": "APAC",
    "asia": "APAC",
    "emea": "EMEA",
    "eu": "EMEA",
    "europe": "EMEA",
    "european union": "EMEA",
    "latam": "LATAM",
    "latin america": "LATAM",
    "middle east": "EMEA",
    "south america": "LATAM",
}
PROVINCES = {
    "alberta",
    "british columbia",
    "manitoba",
    "new brunswick",
    "newfoundland",
    "newfoundland and labrador",
    "northwest territories",
    "nova scotia",
    "nunavut",
    "ontario",
    "prince edward island",
    "quebec",
    "saskatchewan",
    "yukon",
}
PROVINCE_CODES = {
    "AB",
    "BC",
    "MB",
    "NB",
    "NL",
    "NS",
    "NT",
    "NU",
    "ON",
    "PE",
    "PEI",
    "QC",
    "SK",
    "YT",
}
STATES = {
    "alabama",
    "alaska",
    "arizona",
    "arkansas",
    "california",
    "colorado",
    "connecticut",
    "delaware",
    "district of columbia",
    "florida",
    "georgia",
    "hawaii",
    "idaho",
    "illinois",
    "indiana",
    "iowa",
    "kansas",
    "kentucky",
    "louisiana",
    "maine",
    "maryland",
    "massachusetts",
    "michigan",
    "minnesota",
    "mississippi",
    "missouri",
    "montana",
    "nebraska",
    "nevada",
    "new hampshire",
    "new jersey",
    "new mexico",
    "new york",
    "north carolina",
    "north dakota",
    "ohio",
    "oklahoma",
    "oregon",
    "pennsylvania",
    "rhode island",
    "south carolina",
    "south dakota",
    "tennessee",
    "texas",
    "utah",
    "vermont",
    "virginia",
    "washington",
    "west virginia",
    "wisconsin",
    "wyoming",
}
STATE_CODES = {
    "AK", "AL", "AR", "AZ", "CA", "CO", "CT", "DC", "DE", "FL", "GA", "HI", "IA", "ID", "IL",
    "IN", "KS", "KY", "LA", "MA", "MD", "ME", "MI", "MN", "MO", "MS", "MT", "NC", "ND", "NE",
    "NH", "NJ", "NM", "NV", "NY", "OH", "OK", "OR", "PA", "RI", "SC", "SD", "TN", "TX", "UT",
    "VA", "VT", "WA", "WI", "WV", "WY",
}  # fmt: skip
CITY_NAMES = {
    "CA": [
        "barrie", "brampton", "burnaby", "calgary", "edmonton", "etobicoke", "fredericton",
        "gatineau", "guelph", "halifax", "hamilton", "kelowna", "kingston", "kitchener", "laval",
        "markham", "mississauga", "moncton", "montreal", "north york", "oakville", "ottawa",
        "quebec city", "regina", "richmond hill", "saskatoon", "scarborough", "sherbrooke",
        "st. john's", "toronto", "vancouver", "vaughan", "victoria", "waterloo", "winnipeg",
    ],
    "US": [
        "ann arbor", "arlington", "atlanta", "austin", "baltimore", "bellevue", "berkeley",
        "boston", "boulder", "brooklyn", "charlotte", "chicago", "columbus", "cupertino",
        "dallas", "denver", "detroit", "durham", "emeryville", "fort collins", "foster city",
        "hoboken", "houston", "irvine", "jersey city", "kansas city", "las vegas", "los angeles",
        "madison", "menlo park", "miami", "minneapolis", "mountain view", "nashville",
        "new haven", "new york city", "nyc", "oakland", "orlando", "palo alto", "philadelphia",
        "phoenix", "pittsburgh", "plano", "portland", "princeton", "raleigh", "redmond",
        "redwood city", "reston", "sacramento", "salt lake city", "san diego", "san francisco",
        "san jose", "san mateo", "santa clara", "santa monica", "seattle", "st. louis",
        "stamford", "sunnyvale", "tampa", "westlake", "bay area", "sf",
    ],
    "GB": ["london", "manchester", "edinburgh", "bristol", "oxford", "glasgow", "leeds", "belfast"],
    "FR": ["paris", "lyon"],
    "DE": ["berlin", "munich", "hamburg", "frankfurt"],
    "NL": ["amsterdam", "rotterdam", "utrecht"],
    "IE": ["dublin"],
    "ES": ["madrid", "barcelona"],
    "PT": ["lisbon", "porto"],
    "PL": ["warsaw", "krakow", "wroclaw", "gdansk"],
    "CH": ["zurich", "geneva"],
    "SE": ["stockholm"],
    "DK": ["copenhagen"],
    "NO": ["oslo"],
    "FI": ["helsinki"],
    "HU": ["budapest"],
    "MK": ["skopje"],
    "RS": ["belgrade"],
    "RO": ["bucharest"],
    "CZ": ["prague"],
    "AT": ["vienna"],
    "GR": ["athens", "athina"],
    "IL": ["tel aviv"],
    "IN": [
        "bangalore", "bengaluru", "chennai", "delhi", "gurgaon", "gurugram", "hyderabad",
        "mumbai", "new delhi", "noida", "pune",
    ],
    "JP": ["tokyo", "osaka"],
    "KR": ["seoul"],
    "SG": ["singapore"],
    "AU": ["sydney", "melbourne", "brisbane"],
    "CN": ["beijing", "shanghai", "shenzhen"],
    "TW": ["taipei"],
    "BR": ["sao paulo", "rio de janeiro"],
    "MX": ["mexico city", "guadalajara"],
    "AR": ["buenos aires"],
    "CO": ["bogota", "medellin"],
    "PH": ["manila"],
    "AE": ["dubai", "abu dhabi"],
    "TR": ["istanbul"],
    "ZA": ["cape town", "johannesburg"],
    "NG": ["lagos"],
    "KE": ["nairobi"],
    "HR": ["zagreb", "split"],
    "SI": ["ljubljana"],
    "SK": ["bratislava"],
    "BG": ["sofia"],
    "EE": ["tallinn"],
    "LV": ["riga"],
    "LT": ["vilnius"],
    "UA": ["kyiv", "kiev", "lviv"],
    "AM": ["yerevan"],
    "GE": ["tbilisi"],
    "SN": ["dakar"],
    "CI": ["abidjan"],
    "GH": ["accra"],
    "MA": ["casablanca"],
    "TN": ["tunis"],
    "CL": ["santiago"],
    "PE": ["lima"],
    "UY": ["montevideo"],
    "EC": ["quito"],
    "CY": ["nicosia", "limassol"],
    "MT": ["valletta"],
    "IS": ["reykjavik"],
}  # fmt: skip
REMOTE = re.compile(r"\b(remote|work from home|wfh|telecommute|distributed|anywhere)\b")
HYBRID = re.compile(r"\bhybrid\b")
ONSITE = re.compile(r"\b(on-?site|in-?office|in office)\b")
ANYWHERE_IN = re.compile(r"\banywhere in\b")


def _plain(text: str) -> str:
    """Lowercase and strip Latin accents so "Montréal" reads as "montreal"."""
    decomposed = unicodedata.normalize("NFKD", text)
    stripped = "".join(char for char in decomposed if not unicodedata.combining(char))
    return " ".join(stripped.casefold().split())


def _contains(text: str, phrase: str) -> bool:
    return re.search(rf"(?<![\w.]){re.escape(phrase)}(?![\w])", text) is not None


@dataclass(frozen=True)
class Place:
    """One location option from a posting.

    `countries` holds ISO country codes, names of regions outside North
    America, or "*" for anywhere. It is empty when nothing could be placed.
    """

    text: str
    countries: frozenset[str]
    names_city: bool
    remote: bool
    hybrid: bool
    onsite: bool


def _phrases() -> list[tuple[str, str, frozenset[str]]]:
    """List place names longest first; on equal length, countries win over cities."""
    entries: list[tuple[str, int, str, frozenset[str]]] = []
    entries += [(name, 0, "country", frozenset({code})) for name, code in COUNTRIES.items()]
    entries += [(name, 1, "region", codes) for name, codes in REGIONS.items()]
    entries += [(name, 1, "region", frozenset({code})) for name, code in OTHER_REGIONS.items()]
    for country, names in CITY_NAMES.items():
        entries += [(name, 2, "city", frozenset({country})) for name in names]
    entries += [(name, 3, "regional", frozenset({"CA"})) for name in PROVINCES]
    entries += [(name, 3, "regional", frozenset({"US"})) for name in STATES]
    entries.sort(key=lambda entry: (-len(entry[0]), entry[1], entry[0]))
    return [(name, kind, codes) for name, _, kind, codes in entries]


PHRASES = [
    (re.compile(rf"(?<![\w.]){re.escape(name)}(?!\w)"), name, kind, codes)
    for name, kind, codes in _phrases()
]


def parse_place(text: str) -> Place:
    """Classify one location option.

    Explicit countries and regions win over provinces and states, which win
    over cities, so "London, Ontario" is Canadian and "Paris, France" French.
    Longer names are read first, so "New Mexico" is not read as Mexico.
    """
    plain = _plain(text)
    remaining = plain
    found: dict[str, set[str]] = {
        "country": set(),
        "region": set(),
        "regional": set(),
        "city": set(),
    }
    for pattern, name, kind, codes in PHRASES:
        if not pattern.search(remaining):
            continue
        if name == "anywhere" and ANYWHERE_IN.search(plain):
            continue
        found[kind].update(codes)
        remaining = pattern.sub(" ", remaining)
    explicit = found["country"] | found["region"]
    explicit |= {
        COUNTRY_CODES[token]
        for token in re.findall(r"[A-Za-z][A-Za-z.]*", text)
        if token in COUNTRY_CODES
    }
    cities = found["city"]
    # A US state applies unless a city from a third country was named, so
    # "Vancouver, WA" is American but "Bangalore, IN" stays Indian.
    us_possible = cities <= {"CA", "US"}
    regional = set(found["regional"] - {"US"})
    if "US" in found["regional"] and us_possible:
        regional.add("US")
    state_code = province_code = False
    for part in (piece.strip() for piece in re.split(r"[,()|/]|\s-\s", text)[1:]):
        if part in PROVINCE_CODES:
            regional.add("CA")
            province_code = True
        elif part == "CA" and cities == {"CA"}:
            # "Toronto, CA" means Canada; "Sunnyvale, CA" means California.
            regional.add("CA")
        elif part in STATE_CODES and us_possible:
            regional.add("US")
            state_code = True
    if state_code and not province_code:
        # "New Brunswick, NJ" names a US city, not the province.
        regional.discard("CA")
    countries = explicit or regional or cities
    if EVERYWHERE in countries:
        countries = {EVERYWHERE}
    return Place(
        text=text,
        countries=frozenset(countries),
        names_city=bool(cities) or _names_city(text),
        remote=REMOTE.search(plain) is not None,
        hybrid=HYBRID.search(plain) is not None,
        onsite=ONSITE.search(plain) is not None,
    )


ARRANGEMENT_WORDS = re.compile(r"\b(remote|hybrid|on-?site|in-?office|hq|headquarters|office)\b")
PLACE_NAMES = set(COUNTRIES) | set(REGIONS) | set(OTHER_REGIONS) | PROVINCES | STATES
PLACE_CODES = set(COUNTRY_CODES) | PROVINCE_CODES | STATE_CODES


def _names_city(text: str) -> bool:
    """Guess whether the first part of an option is a city rather than a wider area."""
    first = re.split(r"[,(;|/:]|\s-\s", text)[0].strip()
    plain = " ".join(ARRANGEMENT_WORDS.sub(" ", _plain(first)).split())
    if not plain or plain in PLACE_NAMES or first in PLACE_CODES:
        return False
    return not all(word.upper() in PLACE_CODES for word in first.split())


def mentions_city(place: Place, city: str) -> bool:
    """Report whether a location option names a city, whatever the gazetteer knows."""
    key = _plain(city)
    return bool(key) and _contains(_plain(place.text), key)


def split_locations(text: str | None) -> list[str]:
    """Split a stored location field into its options."""
    return [part.strip() for part in (text or "").split(";") if part.strip()]


def country_code(name: str) -> str | None:
    """Return the code for a country name from settings, or None if unknown."""
    plain = _plain(name)
    return COUNTRIES.get(plain) or COUNTRY_CODES.get(name.strip())


def city_country(name: str) -> str | None:
    """Return the country of a city the gazetteer knows, or None."""
    key = _plain(name)
    for country, names in CITY_NAMES.items():
        if key in names:
            return country
    return None
