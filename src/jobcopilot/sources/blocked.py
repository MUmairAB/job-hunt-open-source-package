"""Recognise LinkedIn and Indeed addresses, which the application never reads or automates."""

import re
import unicodedata
from urllib.parse import unquote

# A LinkedIn or Indeed label followed by another label: linkedin.com, ca.indeed.com,
# indeed.co.uk, and proxy hosts such as www-linkedin-com.translate.goog. The
# browser extension uses the same two patterns.
BLOCKED_HOST = re.compile(r"(?:^|[.-])(?:linkedin|indeed)[.-]|(?:^|[.-])lnkd[.-]in(?:[.-]|$)")
# A LinkedIn or Indeed address inside a path or query, as in archived copies.
BLOCKED_REFERENCE = re.compile(r"(?<![a-z0-9])(?:linkedin|indeed|lnkd)\.[a-z]{2}")


def is_blocked_host(host: str) -> bool:
    """Return whether a host belongs to, or proxies, LinkedIn or Indeed."""
    host = unicodedata.normalize("NFKC", host)
    for dot in ("。", "．", "｡"):
        host = host.replace(dot, ".")
    return BLOCKED_HOST.search(host.casefold().rstrip(".")) is not None


def carries_blocked_address(path_and_query: str) -> bool:
    """Return whether a path or query names a LinkedIn or Indeed address."""
    lowered = path_and_query.casefold()
    return any(BLOCKED_REFERENCE.search(form) is not None for form in (lowered, unquote(lowered)))
