"""Admit bounded public bootstrap reads and gate writes on a verified browser seal."""

import hashlib
import math
import re
import sqlite3
import time
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass, field, replace
from pathlib import Path
from threading import Lock, current_thread
from typing import Literal, Protocol
from urllib.parse import parse_qsl, unquote

from jobcopilot.apply.policy import is_permitted_url
from jobcopilot.apply.targets import ApplyTargetError, resolve_apply_target
from jobcopilot.db import connect_database
from jobcopilot.sources.transport import (
    SourceTransportError,
    validate_public_addresses,
    validate_public_source_url,
)

_FORBIDDEN_RESPONSE_HEADERS = frozenset(
    {
        "set-cookie",
        "set-cookie2",
        "cookie",
        "authorization",
        "proxy-authorization",
        "www-authenticate",
        "proxy-authenticate",
        "location",
        "refresh",
    }
)


class BootstrapRefusal(ValueError):
    """Return a fixed refusal code without request, response, or browser contents."""


@dataclass(frozen=True, slots=True)
class BootstrapLimits:
    """Limit a bootstrap session across all admitted requests."""

    max_requests: int = 16
    max_total_bytes: int = 5_000_000
    seconds: float = 15.0

    def __post_init__(self) -> None:
        if (
            type(self.max_requests) is not int
            or not 1 <= self.max_requests <= 100
            or type(self.max_total_bytes) is not int
            or not 1 <= self.max_total_bytes <= 20_000_000
            or type(self.seconds) not in (int, float)
            or not 0 < self.seconds <= 60
        ):
            raise BootstrapRefusal("bootstrap_limit_invalid")


@dataclass(frozen=True, slots=True)
class BootstrapResource:
    """Name one exact independently verified public URL and its byte digest."""

    url: str = field(repr=False)
    sha256: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class VerifiedBootstrapManifest:
    """Carry verified pins supplied by trusted configuration code."""

    job_id: int
    document: BootstrapResource
    resources: tuple[BootstrapResource, ...] | None


@dataclass(frozen=True, slots=True)
class BootstrapPermit:
    """Bind one allowed anonymous GET and its future response to a session."""

    url: str = field(repr=False)
    hostname: str
    address: str = field(repr=False)
    max_bytes: int
    deadline: float


@dataclass(frozen=True, slots=True)
class BootstrapResponse:
    """Describe a complete exchange observed by the trusted transport."""

    url: str = field(repr=False)
    tls_authority: str
    peer_address: str = field(repr=False)
    status: int
    headers: tuple[tuple[str, str], ...] = field(repr=False)
    body: bytes = field(repr=False)


class BootstrapTransportAuthority(Protocol):
    """Verify adapter-owned observations of DNS and the HTTPS exchange.

    Resolve and validate all addresses with the source transport's public-IP
    rules. Honor the supplied deadline. For an admitted GET, connect to the
    pinned address, use the original hostname for SNI and certificate checks,
    bound bytes and elapsed time, and disable redirects and retries. A concrete
    adapter must spend the permit before I/O and authenticate the exact response.
    Accepting one local receipt cannot establish how often the adapter sent it.
    """

    def pin_public_address(self, url: str, *, deadline: float) -> str: ...

    def response_for(self, permit: BootstrapPermit, receipt: object) -> BootstrapResponse | None:
        """Return only an owned receipt for the verified, complete exchange."""
        ...


@dataclass(frozen=True, slots=True)
class BootstrapCounts:
    """Count admitted attempts, complete replies, and blocked browser egress.

    A bound complete reply within the time and byte limits counts even if later
    response inspection refuses it. These counts do not measure wire requests.
    """

    bootstrap_attempts: int
    bootstrap_completed: int
    blocked_browser_egress_attempts: int


def _canonical_public_hostname(url: str, allowed_hosts: tuple[str, ...]) -> str | None:
    if type(url) is not str or len(url) > 4000:
        return None
    try:
        normalized, hostname, target = validate_public_source_url(url, allowed_hosts)
        path, _, query = target.partition("?")
        decoded_path = unquote(path, errors="strict")
        parameters = parse_qsl(
            query,
            keep_blank_values=True,
            strict_parsing=True,
            errors="strict",
            max_num_fields=16,
        )
    except (SourceTransportError, ValueError):
        return None
    if (
        url != normalized
        or re.search(r"%(?![0-9a-fA-F]{2})", target)
        or re.search(r"%2f|%5c", path, re.IGNORECASE)
        or "//" in decoded_path
        or "%" in decoded_path
        or any(part in (".", "..") for part in decoded_path.split("/"))
        or any(ord(character) < 32 or ord(character) == 127 for character in decoded_path)
    ):
        return None
    names: set[str] = set()
    for name, value in parameters:
        if (
            not name
            or name.casefold() in names
            or "=" in name
            or any(
                character in "&;%" or ord(character) < 32 or ord(character) == 127
                for character in name + value
            )
        ):
            return None
        names.add(name.casefold())
    return hostname


def _workspace_main_path(connection: sqlite3.Connection) -> Path:
    if connection.in_transaction:
        raise BootstrapRefusal("target_unavailable")
    entries = connection.execute("PRAGMA database_list").fetchall()
    for _, name, filename in entries:
        if name == "main" and isinstance(filename, str) and filename:
            path = Path(filename).resolve(strict=True)
            if path.is_file():
                return path
    raise BootstrapRefusal("target_unavailable")


def _pinned_resources(
    manifest: VerifiedBootstrapManifest, job_id: int, target_url: str, hostname: str
) -> dict[str, str]:
    if (
        type(manifest) is not VerifiedBootstrapManifest
        or type(manifest.job_id) is not int
        or manifest.job_id != job_id
        or type(manifest.document) is not BootstrapResource
        or type(manifest.document.url) is not str
        or manifest.document.url != target_url
        or (
            manifest.resources is not None
            and (type(manifest.resources) is not tuple or len(manifest.resources) > 99)
        )
    ):
        raise BootstrapRefusal("manifest_unverified")
    pins: dict[str, str] = {}
    for resource in (manifest.document, *(manifest.resources or ())):
        if (
            type(resource) is not BootstrapResource
            or _canonical_public_hostname(resource.url, (hostname,)) is None
            or resource.url in pins
            or type(resource.sha256) is not str
            or not re.fullmatch(r"[a-f0-9]{64}", resource.sha256)
        ):
            raise BootstrapRefusal("manifest_unverified")
        pins[resource.url] = resource.sha256
    return pins


def _valid_response_headers(headers: tuple[tuple[str, str], ...]) -> bool:
    if type(headers) is not tuple or len(headers) > 100:
        return False
    for header in headers:
        if type(header) is not tuple or len(header) != 2:
            return False
        name, value = header
        if (
            type(name) is not str
            or not re.fullmatch(r"[!#$%&'*+.^_`|~0-9A-Za-z-]{1,128}", name)
            or name.lower() in _FORBIDDEN_RESPONSE_HEADERS
            or type(value) is not str
            or len(value) > 8192
            or any(
                character != "\t"
                and (ord(character) < 32 or ord(character) == 127)
                or ord(character) > 255
                for character in value
            )
        ):
            return False
    return True


def _same_permit(permit: BootstrapPermit, snapshot: BootstrapPermit) -> bool:
    return (
        type(getattr(permit, "max_bytes", None)) is int
        and type(getattr(permit, "deadline", None)) is float
        and all(type(getattr(permit, key, None)) is str for key in ("url", "hostname", "address"))
        and permit == snapshot
    )


class HostedBootstrap:
    """Own bootstrap and seal state on the creating thread.

    Browser egress denial and its counter are available to other threads.
    """

    def __init__(
        self,
        connection: sqlite3.Connection,
        job_id: int,
        target_url: str,
        *,
        allowed_domains: tuple[str, ...],
        manifest: VerifiedBootstrapManifest,
        transport: BootstrapTransportAuthority,
        verify_browser_seal: Callable[[object], bool],
        limits: BootstrapLimits = BootstrapLimits(),
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if (
            type(allowed_domains) is not tuple
            or any(type(domain) is not str for domain in allowed_domains)
            or not is_permitted_url(target_url, allowed_domains)
            or (hostname := _canonical_public_hostname(target_url, allowed_domains)) is None
        ):
            raise BootstrapRefusal("target_unavailable")
        try:
            self._database_path = _workspace_main_path(connection)
        except (OSError, RuntimeError, ValueError, sqlite3.Error):
            raise BootstrapRefusal("target_unavailable") from None
        self._owner = current_thread()
        self._connection = connection
        self._job_id = job_id
        self._target_url = target_url
        self._hostname = hostname
        self._phase: Literal["bootstrap", "sealed", "closed"] = "bootstrap"
        self._check_target()
        self._pins = _pinned_resources(manifest, job_id, target_url, hostname)
        self._manifest_verified = manifest.resources is not None
        self._transport = transport
        self._verify_browser_seal = verify_browser_seal
        if type(limits) is not BootstrapLimits:
            raise BootstrapRefusal("bootstrap_limit_invalid")
        self._limits = BootstrapLimits(limits.max_requests, limits.max_total_bytes, limits.seconds)
        self._clock = clock
        self._busy = False
        self._last_time = -math.inf
        self._deadline = self._now() + self._limits.seconds
        self._remaining_bytes = self._limits.max_total_bytes
        self._accepted: set[str] = set()
        self._pending: tuple[BootstrapPermit, BootstrapPermit] | None = None
        self._attempts = 0
        self._completed = 0
        self._blocked = 0
        self._egress_lock = Lock()

    @property
    def counts(self) -> BootstrapCounts:
        """Return an immutable snapshot of observed bootstrap effects."""
        with self._egress_lock:
            return BootstrapCounts(self._attempts, self._completed, self._blocked)

    def _close(self, reason: str) -> BootstrapRefusal:
        self._phase = "closed"
        self._pending = None
        return BootstrapRefusal(reason)

    def _check_target(self) -> None:
        try:
            if self._connection.in_transaction:
                raise BootstrapRefusal("target_unavailable")
            # An open caller cursor can retain an older snapshot outside a transaction.
            with closing(connect_database(self._database_path, read_only=True)) as reader:
                current = resolve_apply_target(reader, self._job_id)
        except (ApplyTargetError, BootstrapRefusal, OSError, RuntimeError, sqlite3.Error):
            raise self._close("target_unavailable") from None
        # A newer valid provider record reporting the same URL remains eligible for public reads.
        if current != self._target_url:
            raise self._close("target_mismatch")

    def _now(self) -> float:
        try:
            now = self._observe(self._clock, "bootstrap_clock_invalid")
            if type(now) not in (int, float) or not math.isfinite(now) or now < self._last_time:
                raise ValueError
        except (ValueError, TypeError, OverflowError, OSError):
            raise self._close("bootstrap_clock_invalid") from None
        self._last_time = now
        return float(now)

    def _observe[T](self, read: Callable[[], T], refusal: str) -> T:
        self._busy = True
        try:
            return read()
        except Exception:
            # Adapter failures can carry page content; revoke state before redacting them.
            raise self._close(refusal) from None
        except BaseException:
            self._close(refusal)
            raise
        finally:
            self._busy = False

    def _check_deadline(self) -> None:
        # Check around blocking observations. This guard does not interrupt them.
        if self._now() >= self._deadline:
            raise self._close("bootstrap_limit")

    def _require_owner(self) -> None:
        if current_thread() is not self._owner:
            raise BootstrapRefusal("bootstrap_wrong_thread")

    def _require_bootstrap(self) -> None:
        self._require_owner()
        if self._phase != "bootstrap" or self._busy:
            raise BootstrapRefusal("bootstrap_closed")

    def admit_get(
        self,
        url: str,
        *,
        method: str = "GET",
        headers: tuple[tuple[str, str], ...] = (),
        body: bytes = b"",
    ) -> BootstrapPermit:
        """Admit one exact credential-free GET after checking target and public pin."""
        self._require_bootstrap()
        self._check_target()
        self._check_deadline()
        # The transport owns fixed anonymous headers. Browser headers never cross this boundary.
        if (
            type(method) is not str
            or method != "GET"
            or type(headers) is not tuple
            or headers
            or type(body) is not bytes
            or body
        ):
            raise self._close("bootstrap_request_blocked")
        if (
            type(url) is not str
            or self._pending is not None
            or url in self._accepted
            or (not self._accepted and url != self._target_url)
        ):
            raise self._close("bootstrap_request_blocked")
        if url not in self._pins:
            reason = (
                "bootstrap_request_blocked" if self._manifest_verified else "manifest_unverified"
            )
            raise self._close(reason)
        if self._attempts >= self._limits.max_requests or self._remaining_bytes == 0:
            raise self._close("bootstrap_limit")
        try:
            address = self._observe(
                lambda: self._transport.pin_public_address(url, deadline=self._deadline),
                "bootstrap_dns_blocked",
            )
            if type(address) is not str:
                raise ValueError
            address = validate_public_addresses((address,))
        except (ValueError, TypeError, OSError):
            raise self._close("bootstrap_dns_blocked") from None
        self._check_deadline()
        self._check_target()
        permit = BootstrapPermit(
            url, self._hostname, address, self._remaining_bytes, self._deadline
        )
        snapshot = replace(permit)
        self._check_deadline()
        self._pending = permit, snapshot
        self._attempts += 1
        return permit

    def accept_response(self, permit: BootstrapPermit, receipt: object) -> bytes:
        """Consume the owned permit and accept only its verified pinned response bytes."""
        self._require_bootstrap()
        self._check_target()
        self._check_deadline()
        pending = self._pending
        if pending is None or permit is not pending[0] or not _same_permit(permit, pending[1]):
            raise self._close("bootstrap_permit_invalid")
        self._pending = None
        response = self._observe(
            lambda: self._transport.response_for(permit, receipt), "bootstrap_receipt_invalid"
        )
        self._check_deadline()
        self._check_target()
        self._check_deadline()
        if (
            type(response) is not BootstrapResponse
            or not _same_permit(permit, pending[1])
            or any(
                type(value) is not str
                for value in (response.url, response.tls_authority, response.peer_address)
            )
            or response.url != permit.url
            or response.tls_authority != permit.hostname
            or response.peer_address != permit.address
            or type(response.status) is not int
            or type(response.body) is not bytes
        ):
            raise self._close("bootstrap_receipt_invalid")
        if len(response.body) > permit.max_bytes:
            raise self._close("bootstrap_limit")
        self._completed += 1
        self._remaining_bytes -= len(response.body)
        if 300 <= response.status < 400:
            raise self._close("bootstrap_redirect")
        if response.status != 200 or not _valid_response_headers(response.headers):
            raise self._close("bootstrap_response_blocked")
        if hashlib.sha256(response.body).hexdigest() != self._pins[permit.url]:
            raise self._close("bootstrap_integrity")
        self._check_deadline()
        self._accepted.add(permit.url)
        return response.body

    def seal(self, proof: object) -> None:
        """Close bootstrap permanently before allowing writes on a verified browser guard."""
        self._require_bootstrap()
        self._check_target()
        self._check_deadline()
        if (
            not self._manifest_verified
            or self._pending is not None
            or self._accepted != self._pins.keys()
        ):
            raise self._close("seal_unavailable")
        verified = self._observe(lambda: self._verify_browser_seal(proof), "seal_unavailable")
        if verified is not True:
            raise self._close("seal_unavailable")
        self._check_deadline()
        self._check_target()
        self._check_deadline()
        self._phase = "sealed"

    def require_sealed(self) -> None:
        """Check the network precondition for writes. Application gates are separate."""
        self._require_owner()
        if self._phase != "sealed":
            raise BootstrapRefusal("seal_unavailable")
        self._check_target()

    def deny_browser_egress(self, channel: str) -> None:
        """Block direct browser egress on every channel and count the attempted action."""
        with self._egress_lock:
            self._blocked += 1
        raise BootstrapRefusal("browser_egress_blocked")
