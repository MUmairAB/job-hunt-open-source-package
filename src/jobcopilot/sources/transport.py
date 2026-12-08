"""Fetch unauthenticated public sources through a bounded, pinned HTTPS boundary."""

import http.client
import ipaddress
import math
import queue
import re
import socket
import ssl
import threading
import time
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
from typing import Protocol
from urllib.parse import parse_qsl, urljoin, urlsplit, urlunsplit

from jobcopilot.sources.blocked import carries_blocked_address, is_blocked_host

DEFAULT_HOSTS = frozenset(
    {
        "boards-api.greenhouse.io",
        "api.lever.co",
        "api.eu.lever.co",
        "api.ashbyhq.com",
    }
)
_REDIRECTS = {301, 302, 303, 307, 308}
_RETRYABLE = {429, 500, 502, 503, 504}
_SECRET_PARAMETERS = {
    "key",
    "apikey",
    "appkey",
    "appid",
    "token",
    "accesstoken",
    "authorization",
    "password",
    "secret",
    "clientsecret",
    "signature",
    "credential",
}


class SourceTransportError(ValueError):
    """Report a fetch failure without including remote data or request URLs."""


def board_policy() -> "TransportPolicy":
    """Return the limits for reading a whole board in one response.

    A large employer's board returns every posting with its description at once;
    a 675-role Greenhouse board is about 9 MB, so the general 5 MB body limit
    would refuse it. Boards get a larger limit and a longer exchange deadline.
    """
    return TransportPolicy(max_body_bytes=40_000_000, timeout_seconds=60.0)


@dataclass(frozen=True)
class TransportPolicy:
    """Set conservative local budgets, independently of provider-side limits."""

    allowed_hosts: frozenset[str] = DEFAULT_HOSTS
    timeout_seconds: float = 15.0
    max_body_bytes: int = 5_000_000
    max_redirects: int = 3
    max_retries: int = 2
    min_host_interval_seconds: float = 1.0
    max_requests: int = 100
    cache_ttl_seconds: float = 0.0
    max_cache_entries: int = 32
    max_retry_delay_seconds: float = 30.0

    def __post_init__(self) -> None:
        for value, lower, upper in (
            (self.timeout_seconds, 0.01, 60),
            (self.min_host_interval_seconds, 0, 60),
            (self.cache_ttl_seconds, 0, 86400),
            (self.max_retry_delay_seconds, 0, 60),
        ):
            if isinstance(value, bool) or not math.isfinite(value) or not lower <= value <= upper:
                raise SourceTransportError("Invalid transport policy")
        for value, lower, upper in (
            (self.max_body_bytes, 1, 50_000_000),
            (self.max_redirects, 0, 10),
            (self.max_retries, 0, 5),
            (self.max_requests, 1, 1000),
            (self.max_cache_entries, 0, 100),
        ):
            if type(value) is not int or not lower <= value <= upper:
                raise SourceTransportError("Invalid transport policy")
        if not isinstance(self.allowed_hosts, frozenset) or not self.allowed_hosts:
            raise SourceTransportError("Invalid transport host allowlist")
        for host in self.allowed_hosts:
            if not isinstance(host, str) or not re.fullmatch(r"[a-z0-9]+(?:[.-][a-z0-9]+)*", host):
                raise SourceTransportError("Invalid transport host allowlist")
            if _blocked_host(host):
                raise SourceTransportError("Blocked transport host")


@dataclass(frozen=True)
class SourceResponse:
    """Return response bytes and the validated final reference URL."""

    body: bytes
    final_url: str
    status: int = 200


class Response(Protocol):
    status: int

    def getheaders(self) -> list[tuple[str, str]]: ...
    def read(self, amount: int) -> bytes: ...
    def close(self) -> None: ...


class Connection(Protocol):
    def request(self, method: str, target: str, *, headers: dict[str, str]) -> None: ...
    def getresponse(self) -> Response: ...
    def close(self) -> None: ...


Resolver = Callable[[str, float], Sequence[str]]
ConnectionFactory = Callable[[str, str, float], Connection]


def _blocked_host(host: str) -> bool:
    return is_blocked_host(host)


def validate_public_source_url(url: str, allowed_hosts: Collection[str]) -> tuple[str, str, str]:
    """Return the normalized URL, exact host and HTTP target for an anonymous GET."""
    if not isinstance(url, str) or len(url) > 8192:
        raise SourceTransportError("Invalid source URL")
    if any(ord(character) < 33 or ord(character) == 127 for character in url) or "\\" in url:
        raise SourceTransportError("Invalid source URL")
    try:
        parsed = urlsplit(url)
        host = parsed.hostname
        port = parsed.port
    except ValueError:
        raise SourceTransportError("Invalid source URL") from None
    if (
        parsed.scheme != "https"
        or not host
        or parsed.username is not None
        or parsed.password is not None
        or port not in (None, 443)
        or parsed.fragment
        or _blocked_host(host)
        or carries_blocked_address(f"{parsed.path}?{parsed.query}")
        or host not in allowed_hosts
    ):
        raise SourceTransportError("Source destination is not permitted")
    for name, _ in parse_qsl(parsed.query, keep_blank_values=True):
        if re.sub(r"[^a-z]", "", name.lower()) in _SECRET_PARAMETERS:
            raise SourceTransportError("Authenticated source requests are not supported")
    target = urlunsplit(("", "", parsed.path or "/", parsed.query, ""))
    try:
        target.encode("ascii")
    except UnicodeError:
        raise SourceTransportError("Source URL must be percent encoded") from None
    normalized = urlunsplit(("https", host, parsed.path or "/", parsed.query, ""))
    return normalized, host, target


def _resolve(host: str, timeout: float) -> Sequence[str]:
    # getaddrinfo has no timeout; a daemon worker cannot delay process exit.
    result: queue.Queue[Sequence[str] | OSError] = queue.Queue(maxsize=1)

    def resolve() -> None:
        try:
            result.put(
                [
                    str(entry[4][0])
                    for entry in socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
                ]
            )
        except OSError as error:
            result.put(error)

    threading.Thread(target=resolve, daemon=True).start()
    try:
        value = result.get(timeout=timeout)
    except queue.Empty:
        raise SourceTransportError("Source DNS lookup timed out") from None
    if isinstance(value, OSError):
        raise SourceTransportError("Source DNS lookup failed") from None
    return value


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, hostname: str, address: str, timeout: float) -> None:
        context = ssl.create_default_context()
        context.set_alpn_protocols(["http/1.1"])
        super().__init__(hostname, 443, timeout=timeout, context=context)
        self._tls_context = context
        self._timeout_seconds = timeout
        self._address = address
        self._deadline_timer: threading.Timer | None = None
        self._receiving_response = False

    def connect(self) -> None:
        address = ipaddress.ip_address(self._address)
        raw_socket = socket.socket(
            socket.AF_INET6 if address.version == 6 else socket.AF_INET, socket.SOCK_STREAM
        )
        self.sock = raw_socket
        raw_socket.settimeout(self.timeout)
        started = time.monotonic()
        try:
            raw_socket.connect((str(address), 443))
            remaining = self._timeout_seconds - (time.monotonic() - started)
            if remaining <= 0:
                raise TimeoutError
            raw_socket.settimeout(remaining)
            self.sock = self._tls_context.wrap_socket(raw_socket, server_hostname=self.host)
            remaining = self._timeout_seconds - (time.monotonic() - started)
            if remaining <= 0:
                raise TimeoutError
            # Close even if a peer drips bytes without triggering an I/O timeout.
            self._deadline_timer = threading.Timer(remaining, self._abort)
            self._deadline_timer.daemon = True
            self._deadline_timer.start()
        except (OSError, ValueError):
            self.close()
            raise

    def _abort(self) -> None:
        if self.sock is not None:
            try:
                self.sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            self.sock.close()

    def getresponse(self) -> http.client.HTTPResponse:
        self._receiving_response = True
        try:
            return super().getresponse()
        finally:
            self._receiving_response = False

    def close(self) -> None:
        # getresponse closes will_close connections before their body is read.
        # Keep the socket and absolute deadline until the exchange's explicit cleanup.
        if self._receiving_response:
            return
        if self._deadline_timer is not None:
            self._deadline_timer.cancel()
        super().close()


def _connect(host: str, address: str, timeout: float) -> Connection:
    return _PinnedHTTPSConnection(host, address, timeout)


def validate_public_addresses(values: Sequence[str]) -> str:
    """Validate every DNS result before selecting the first pinned public address."""
    if not values or isinstance(values, str):
        raise SourceTransportError("Source DNS lookup returned no addresses")
    addresses = [ipaddress.ip_address(value) for value in values]
    for address in addresses:
        mapped = address.ipv4_mapped if isinstance(address, ipaddress.IPv6Address) else None
        checked = mapped if mapped is not None else address
        if (
            not checked.is_global
            or checked.is_multicast
            or checked.is_reserved
            or checked.is_loopback
            or checked.is_link_local
            or checked.is_unspecified
            or getattr(address, "scope_id", None) is not None
        ):
            raise SourceTransportError("Source DNS returned an unsafe address")
    return str(addresses[0])


class SourceTransport:
    """Fetch HTTPS GETs sequentially within one in-memory budget and cache."""

    def __init__(
        self,
        policy: TransportPolicy | None = None,
        *,
        resolver: Resolver = _resolve,
        connection_factory: ConnectionFactory = _connect,
        clock: Callable[[], float] = time.monotonic,
        sleeper: Callable[[float], None] = time.sleep,
        wall_clock: Callable[[], float] = time.time,
    ) -> None:
        self.policy = policy if policy is not None else TransportPolicy()
        self._resolver = resolver
        self._connection_factory = connection_factory
        self._clock = clock
        self._sleeper = sleeper
        self._wall_clock = wall_clock
        self._requests = 0
        self._last_request: dict[str, float] = {}
        self._not_before: dict[str, float] = {}
        self._cache: dict[str, tuple[float, SourceResponse]] = {}

    @property
    def requests_used(self) -> int:
        """Count attempted network exchanges, including redirects and retries."""
        return self._requests

    def _validate_url(self, url: str) -> tuple[str, str, str]:
        return validate_public_source_url(url, self.policy.allowed_hosts)

    def _address(self, host: str) -> str:
        try:
            return validate_public_addresses(self._resolver(host, self.policy.timeout_seconds))
        except (OSError, ValueError, TypeError):
            raise SourceTransportError("Source DNS validation failed") from None

    def _wait(self, delay: float) -> None:
        if delay > self.policy.max_retry_delay_seconds:
            raise SourceTransportError("Source delay exceeds the local wait budget")
        if delay > 0:
            self._sleeper(delay)

    def _exchange(self, host: str, target: str) -> tuple[int, dict[str, str], bytes]:
        if self._requests >= self.policy.max_requests:
            raise SourceTransportError("Source request budget exhausted")
        wait = self.policy.min_host_interval_seconds - (
            self._clock() - self._last_request.get(host, -math.inf)
        )
        self._wait(max(wait, self._not_before.get(host, -math.inf) - self._clock()))
        self._requests += 1
        self._last_request[host] = self._clock()
        address = self._address(host)
        connection: Connection | None = None
        response: Response | None = None
        try:
            connection = self._connection_factory(host, address, self.policy.timeout_seconds)
            connection.request(
                "GET",
                target,
                headers={
                    "Host": host,
                    "User-Agent": "JobSearchClient/0.1",
                    "Accept-Encoding": "identity",
                    "Connection": "close",
                },
            )
            response = connection.getresponse()
            headers: dict[str, str] = {}
            for name, value in response.getheaders():
                key = name.lower()
                if key in headers and key in {
                    "location",
                    "content-length",
                    "transfer-encoding",
                    "retry-after",
                    "content-encoding",
                    "cache-control",
                    "age",
                    "date",
                    "expires",
                }:
                    raise SourceTransportError("Ambiguous source response headers")
                headers[key] = value
            if headers.get("content-encoding", "identity").lower() != "identity":
                raise SourceTransportError("Encoded source responses are not supported")
            length = headers.get("content-length")
            transfer = headers.get("transfer-encoding")
            # Mirror http.client exactly: it decodes chunks only for this unpadded value.
            if transfer is not None and (
                length is not None
                or transfer.lower() != "chunked"
                or getattr(response, "chunked", True) is not True
            ):
                raise SourceTransportError("Ambiguous source response framing")
            if length is not None and (
                not length.isascii()
                or not length.isdigit()
                or int(length) > self.policy.max_body_bytes
            ):
                raise SourceTransportError("Source response exceeds the body limit")
            body = response.read(self.policy.max_body_bytes + 1)
            if len(body) > self.policy.max_body_bytes:
                raise SourceTransportError("Source response exceeds the body limit")
            if length is not None and len(body) != int(length):
                # A short fixed-length body must never look like a complete board.
                raise _TransientFailure("Source response body was incomplete")
            return response.status, headers, body
        except SourceTransportError:
            raise
        except ssl.SSLError:
            raise SourceTransportError("Source TLS verification failed") from None
        except (OSError, http.client.HTTPException, ValueError):
            raise _TransientFailure("Source network request failed") from None
        finally:
            if response is not None:
                response.close()
            if connection is not None:
                connection.close()

    def _retry_after(self, value: str | None, attempt: int) -> float:
        if value is None:
            return float(2**attempt)
        if value.isascii() and value.isdigit():
            return float(value)
        try:
            date = parsedate_to_datetime(value)
            if date.tzinfo is None:
                raise ValueError
            return max(0.0, date.timestamp() - self._wall_clock())
        except (TypeError, ValueError, OverflowError):
            raise SourceTransportError("Invalid source retry delay") from None

    def _cache_ttl(self, headers: dict[str, str]) -> float:
        if "set-cookie" in headers or "no-cache" in headers.get("pragma", "").lower():
            return 0.0
        ttl = self.policy.cache_ttl_seconds
        maximum_age: int | None = None
        for raw_directive in headers.get("cache-control", "").lower().split(","):
            name, separator, value = raw_directive.strip().partition("=")
            name = name.strip()
            if name in {"no-cache", "no-store", "private"}:
                return 0.0
            if name == "max-age":
                value = value.strip().strip('"')
                if (
                    not separator
                    or maximum_age is not None
                    or not value.isascii()
                    or not value.isdigit()
                    or len(value) > 10
                ):
                    return 0.0
                maximum_age = int(value)
        if maximum_age is None and "expires" in headers:
            return 0.0
        if maximum_age is not None:
            age = headers.get("age", "0")
            if not age.isascii() or not age.isdigit() or len(age) > 10:
                return 0.0
            elapsed = float(age)
            if "date" in headers:
                try:
                    date = parsedate_to_datetime(headers["date"])
                    if date.tzinfo is None:
                        return 0.0
                    elapsed = max(elapsed, self._wall_clock() - date.timestamp())
                except (TypeError, ValueError, OverflowError):
                    return 0.0
            ttl = min(ttl, max(0.0, maximum_age - elapsed))
        return ttl

    def get(self, url: str, allowed_statuses: frozenset[int] = frozenset()) -> SourceResponse:
        """Return a bounded response after validating every outbound destination.

        Statuses in ``allowed_statuses`` (for example 404 for an optional resource)
        are returned uncached instead of raising; redirects and retries apply first.
        """
        if any(type(status) is not int or not 400 <= status <= 499 for status in allowed_statuses):
            raise SourceTransportError("Only client error statuses can be accepted")
        current, _, _ = self._validate_url(url)
        original = current
        cached = self._cache.get(current)
        if cached is not None and cached[0] > self._clock():
            return cached[1]
        redirects = 0
        while True:
            current, host, target = self._validate_url(current)
            for attempt in range(self.policy.max_retries + 1):
                try:
                    status, headers, body = self._exchange(host, target)
                except _TransientFailure:
                    if attempt == self.policy.max_retries:
                        raise SourceTransportError("Source network retries exhausted") from None
                    self._wait(self._retry_after(None, attempt))
                    continue
                if status in _RETRYABLE:
                    delay = self._retry_after(headers.get("retry-after"), attempt)
                    self._not_before[host] = max(
                        self._not_before.get(host, -math.inf), self._clock() + delay
                    )
                    if attempt == self.policy.max_retries:
                        raise SourceTransportError("Source server retries exhausted")
                    self._wait(delay)
                    continue
                break
            if status in _REDIRECTS:
                if redirects >= self.policy.max_redirects or not headers.get("location"):
                    raise SourceTransportError("Source redirect limit or location invalid")
                try:
                    location = headers["location"]
                    if (
                        any(ord(character) < 33 or ord(character) == 127 for character in location)
                        or "\\" in location
                    ):
                        raise ValueError
                    current = urljoin(current, location)
                except ValueError:
                    raise SourceTransportError("Invalid source redirect") from None
                redirects += 1
                continue
            if status in allowed_statuses:
                return SourceResponse(body=body, final_url=current, status=status)
            if status != 200:
                raise SourceTransportError("Source returned an unsuccessful status")
            result = SourceResponse(body=body, final_url=current, status=status)
            ttl = self._cache_ttl(headers)
            if ttl > 0 and self.policy.max_cache_entries > 0:
                if len(self._cache) >= self.policy.max_cache_entries:
                    self._cache.pop(next(iter(self._cache)))
                self._cache[original] = (self._clock() + ttl, result)
            return result


class _TransientFailure(SourceTransportError):
    """Distinguish retryable I/O failures from permanent boundary refusals."""
