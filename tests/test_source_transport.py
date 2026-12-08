"""Check source transport boundaries with synthetic responses and no sockets."""

import socket
import ssl
from collections.abc import Sequence
from dataclasses import replace
from typing import Any

import pytest

from jobcopilot.sources.transport import (
    SourceTransport,
    SourceTransportError,
    TransportPolicy,
    _PinnedHTTPSConnection,
    board_policy,
)

HOST = "api.lever.co"
URL = f"https://{HOST}/v0/postings/synthetic?mode=json"
PUBLIC_IP = "93.184.216.34"


class FakeResponse:
    def __init__(
        self, status: int = 200, body: bytes = b"[]", headers: list[tuple[str, str]] | None = None
    ) -> None:
        self.status = status
        self.body = body
        self.headers = headers or []
        self.read_amounts: list[int] = []
        self.closed = False

    def getheaders(self) -> list[tuple[str, str]]:
        return self.headers

    def read(self, amount: int) -> bytes:
        self.read_amounts.append(amount)
        return self.body[:amount]

    def close(self) -> None:
        self.closed = True


class FakeConnection:
    def __init__(self, response: Any) -> None:
        self.response = response
        self.closed = False
        self.requests: list[tuple[str, str, dict[str, str]]] = []

    def request(self, method: str, target: str, *, headers: dict[str, str]) -> None:
        self.requests.append((method, target, headers))
        if isinstance(self.response, Exception):
            raise self.response

    def getresponse(self) -> Any:
        assert not isinstance(self.response, Exception)
        return self.response

    def close(self) -> None:
        self.closed = True


class Harness:
    def __init__(
        self,
        responses: list[Any],
        addresses: Sequence[str] = (PUBLIC_IP,),
        **policy: Any,
    ) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []
        self.resolutions: list[tuple[str, float]] = []
        self.connections: list[FakeConnection] = []
        self.connect_calls: list[tuple[str, str, float]] = []
        self.responses = list(responses)
        self.addresses = addresses
        self.transport = SourceTransport(
            TransportPolicy(**policy),
            resolver=self.resolve,
            connection_factory=self.connect,
            clock=lambda: self.now,
            sleeper=self.sleep,
            wall_clock=lambda: 0,
        )

    def resolve(self, host: str, timeout: float) -> Sequence[str]:
        self.resolutions.append((host, timeout))
        return self.addresses

    def connect(self, host: str, address: str, timeout: float) -> FakeConnection:
        self.connect_calls.append((host, address, timeout))
        connection = FakeConnection(self.responses.pop(0))
        self.connections.append(connection)
        return connection

    def sleep(self, delay: float) -> None:
        self.sleeps.append(delay)
        self.now += delay


def test_get_pins_validated_address_and_sends_only_generic_headers() -> None:
    harness = Harness([FakeResponse(body="Montréal 🤖".encode())])
    response = harness.transport.get(URL)
    assert response.body.decode() == "Montréal 🤖"
    assert response.final_url == URL
    assert response.status == 200
    assert harness.connect_calls == [(HOST, PUBLIC_IP, 15.0)]
    method, target, headers = harness.connections[0].requests[0]
    assert method == "GET"
    assert target == "/v0/postings/synthetic?mode=json"
    assert headers == {
        "Host": HOST,
        "User-Agent": "JobSearchClient/0.1",
        "Accept-Encoding": "identity",
        "Connection": "close",
    }
    assert harness.connections[0].closed
    assert harness.transport.requests_used == 1


@pytest.mark.parametrize(
    "url",
    [
        "https://linkedin.com/job",
        "https://sub.linkedin.com/job",
        "https://indeed.com/job",
        "https://a.indeed.com/job",
        "https://www.indeed.ca/job",
        "https://lnkd.in/job",
        "https://www.linkedin.cn/job",
        "https://www-linkedin-com.translate.goog/job",
        "https://api.lever.co/v0/https://www.linkedin.com/jobs",
        "https://api.lever.co.evil.example/job",
        "https://api.lever.co./job",
        "https://secret@api.lever.co/job",
        "https://user:secret@api.lever.co/job",
        "http://api.lever.co/job",
        "file:///secret",
        "https://api.lever.co:8443/job",
        "https://api.lever.co:0/job",
        "https://api.lever.co:bad/job",
        "https://api.lever.co/\\secret",
        " https://api.lever.co/job",
        "https://api.lever.co/\nsecret",
        "https://api.lever.co/\x7fsecret",
        "https://api.lever.co/job#secret",
        "https://127.0.0.1/job",
        "https://[::1]/job",
        "https://api.lever.co/Montréal",
        "https://api.lever.co/job?app_key=secret",
        "https://api.lever.co/job?api%5Fkey=secret",
        "https://api.lever.co/job?access_token=secret",
        "https://api.lever.co/job?token=secret",
    ],
)
def test_url_boundary_refuses_before_resolution(url: str) -> None:
    harness = Harness([])
    with pytest.raises(SourceTransportError) as error:
        harness.transport.get(url)
    assert "secret" not in str(error.value)
    assert harness.resolutions == []
    assert harness.connect_calls == []


@pytest.mark.parametrize(
    "address",
    [
        "127.0.0.1",
        "10.0.0.1",
        "172.16.0.1",
        "192.168.1.1",
        "169.254.169.254",
        "100.64.0.1",
        "0.0.0.0",
        "224.0.0.1",
        "240.0.0.1",
        "192.0.2.1",
        "::1",
        "::",
        "fe80::1",
        "fc00::1",
        "ff02::1",
        "2001:db8::1",
        "::ffff:127.0.0.1",
        "::ffff:10.0.0.1",
        "::ffff:169.254.169.254",
        "::ffff:224.0.0.1",
        "fe80::1%en0",
        "invalid",
    ],
)
def test_any_unsafe_dns_result_blocks_entire_destination(address: str) -> None:
    harness = Harness([], addresses=[PUBLIC_IP, address])
    with pytest.raises(SourceTransportError):
        harness.transport.get(URL)
    assert harness.connect_calls == []


def test_empty_dns_answer_is_rejected() -> None:
    harness = Harness([], addresses=[])
    with pytest.raises(SourceTransportError):
        harness.transport.get(URL)


def test_each_retry_resolves_again_and_refuses_rebinding() -> None:
    harness = Harness([OSError("secret")], max_retries=1)
    original_resolve = harness.transport._resolver
    calls = 0

    def resolve(host: str, timeout: float) -> Sequence[str]:
        nonlocal calls
        calls += 1
        return original_resolve(host, timeout) if calls == 1 else ["127.0.0.1"]

    harness.transport._resolver = resolve
    with pytest.raises(SourceTransportError):
        harness.transport.get(URL)
    assert len(harness.connect_calls) == 1
    assert harness.connections[0].closed


@pytest.mark.parametrize(
    "location",
    [
        "https://linkedin.com/secret",
        "https://sub.indeed.com/secret",
        "https://uk.indeed.co.uk/secret",
        "http://api.lever.co/secret",
        "https://not-allowed.example/secret",
        "https://user:secret@api.lever.co/secret",
        "\n/v0/secret",
        "/secret\\job",
        "https://api.lever.co:444/secret",
    ],
)
def test_redirects_cannot_bypass_url_boundary(location: str) -> None:
    harness = Harness([FakeResponse(302, headers=[("Location", location)])])
    with pytest.raises(SourceTransportError) as error:
        harness.transport.get(URL)
    assert "secret" not in str(error.value)
    assert len(harness.connect_calls) == 1


def test_redirect_to_allowed_host_is_validated_and_resolved_independently() -> None:
    harness = Harness(
        [
            FakeResponse(302, headers=[("Location", "https://api.ashbyhq.com/jobs")]),
            FakeResponse(body=b"{}"),
        ]
    )
    response = harness.transport.get(URL)
    assert response.final_url == "https://api.ashbyhq.com/jobs"
    assert [call[0] for call in harness.resolutions] == [HOST, "api.ashbyhq.com"]
    assert harness.transport.requests_used == 2


@pytest.mark.parametrize("headers", [[], [("Location", "/one"), ("location", "/two")]])
def test_missing_or_ambiguous_redirect_location_fails(headers: list[tuple[str, str]]) -> None:
    harness = Harness([FakeResponse(302, headers=headers)])
    with pytest.raises(SourceTransportError):
        harness.transport.get(URL)


def test_redirect_loop_is_bounded() -> None:
    harness = Harness(
        [FakeResponse(302, headers=[("Location", "/loop")]) for _ in range(3)], max_redirects=2
    )
    with pytest.raises(SourceTransportError):
        harness.transport.get(URL)
    assert harness.transport.requests_used == 3


def test_global_request_budget_counts_retries_and_redirects() -> None:
    harness = Harness(
        [FakeResponse(503), FakeResponse(302, headers=[("Location", "/next")])], max_requests=2
    )
    with pytest.raises(SourceTransportError, match="budget"):
        harness.transport.get(URL)
    assert harness.transport.requests_used == 2


def test_retry_after_and_per_host_spacing_are_respected() -> None:
    harness = Harness(
        [FakeResponse(429, headers=[("Retry-After", "4")]), FakeResponse()],
        min_host_interval_seconds=5,
    )
    harness.transport.get(URL)
    assert sum(harness.sleeps) == 5
    assert harness.transport.requests_used == 2


@pytest.mark.parametrize("value", ["99999", "Thu, 01 Jan 1970 00:02:00 GMT", "invalid"])
def test_retry_after_exceeding_wait_budget_never_retries_early(value: str) -> None:
    harness = Harness([FakeResponse(429, headers=[("Retry-After", value)])])
    with pytest.raises(SourceTransportError):
        harness.transport.get(URL)
    assert len(harness.connect_calls) == 1
    assert harness.sleeps == []


def test_retry_after_http_date() -> None:
    harness = Harness(
        [
            FakeResponse(503, headers=[("Retry-After", "Thu, 01 Jan 1970 00:00:05 GMT")]),
            FakeResponse(),
        ]
    )
    harness.transport.get(URL)
    assert harness.sleeps == [5]


@pytest.mark.parametrize("error", [TimeoutError("secret"), OSError("secret")])
def test_io_retries_are_capped_and_redacted(error: Exception) -> None:
    harness = Harness([error, error], max_retries=1)
    with pytest.raises(SourceTransportError) as caught:
        harness.transport.get(URL)
    assert "secret" not in str(caught.value)
    assert harness.transport.requests_used == 2
    assert all(connection.closed for connection in harness.connections)


def test_tls_errors_fail_without_retry() -> None:
    harness = Harness([ssl.SSLCertVerificationError("secret")])
    with pytest.raises(SourceTransportError, match="TLS"):
        harness.transport.get(URL)
    assert harness.transport.requests_used == 1


@pytest.mark.parametrize(
    "headers,body",
    [
        ([("Content-Length", "100")], b""),
        ([], b"123456"),
        ([("Content-Encoding", "gzip")], b"zip"),
        ([("Content-Length", "-1")], b""),
        ([("Content-Length", "2"), ("content-length", "2")], b"{}"),
    ],
)
def test_response_boundaries(headers: list[tuple[str, str]], body: bytes) -> None:
    harness = Harness([FakeResponse(headers=headers, body=body)], max_body_bytes=5)
    with pytest.raises(SourceTransportError):
        harness.transport.get(URL)
    assert harness.connections[0].closed


def test_cache_ttl_and_capacity_are_bounded() -> None:
    harness = Harness(
        [FakeResponse(body=b"first"), FakeResponse(body=b"second"), FakeResponse()],
        cache_ttl_seconds=10,
        max_cache_entries=1,
    )
    assert harness.transport.get(URL).body == b"first"
    assert harness.transport.get(URL).body == b"first"
    assert harness.transport.requests_used == 1
    harness.now = 11
    assert harness.transport.get(URL).body == b"second"
    harness.transport.get(URL + "&page=2")
    assert len(harness.transport._cache) == 1


@pytest.mark.parametrize(
    "headers",
    [
        [("Cache-Control", "no-store")],
        [("Cache-Control", "private")],
        [("Set-Cookie", "synthetic=1")],
    ],
)
def test_responses_requesting_no_cache_are_not_stored(headers: list[tuple[str, str]]) -> None:
    harness = Harness([FakeResponse(headers=headers), FakeResponse()], cache_ttl_seconds=10)
    harness.transport.get(URL)
    harness.transport.get(URL)
    assert harness.transport.requests_used == 2


@pytest.mark.parametrize(
    "changes",
    [
        {"max_requests": 0},
        {"max_retries": 100},
        {"timeout_seconds": float("nan")},
        {"max_body_bytes": True},
        {"allowed_hosts": frozenset({"linkedin.com"})},
        {"allowed_hosts": frozenset({"sub.indeed.com"})},
        {"allowed_hosts": frozenset({"www.indeed.ca"})},
        {"allowed_hosts": frozenset({"lnkd.in"})},
        {"allowed_hosts": frozenset({"*.example.org"})},
    ],
)
def test_invalid_policy_is_rejected(changes: dict[str, Any]) -> None:
    with pytest.raises(SourceTransportError):
        replace(TransportPolicy(), **changes)


def test_real_connection_uses_numeric_socket_and_verified_original_hostname(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, object]] = []

    class FakeSocket:
        def settimeout(self, timeout: float) -> None:
            calls.append(("timeout", timeout))

        def connect(self, address: tuple[str, int]) -> None:
            calls.append(("connect", address))

        def close(self) -> None:
            calls.append(("close", None))

    class FakeContext:
        def wrap_socket(self, raw: FakeSocket, *, server_hostname: str) -> FakeSocket:
            calls.append(("sni", server_hostname))
            return raw

    connection = _PinnedHTTPSConnection(HOST, PUBLIC_IP, 5)
    assert connection._tls_context.check_hostname
    assert connection._tls_context.verify_mode == ssl.CERT_REQUIRED
    monkeypatch.setattr(connection, "_tls_context", FakeContext())
    monkeypatch.setattr(socket, "socket", lambda *args: FakeSocket())
    monkeypatch.setattr(
        socket, "getaddrinfo", lambda *args, **kwargs: pytest.fail("unexpected DNS")
    )
    monkeypatch.setenv("HTTPS_PROXY", "https://127.0.0.1:8888")
    connection.connect()
    connection.close()
    assert ("connect", (PUBLIC_IP, 443)) in calls
    assert ("sni", HOST) in calls
    assert ("close", None) in calls


def test_connection_close_response_keeps_absolute_deadline_until_body_cleanup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import io

    events: list[str] = []
    timers: list[Any] = []

    class FakeTimer:
        def __init__(self, delay: float, callback: Any) -> None:
            self.callback = callback
            self.daemon = False
            timers.append(self)

        def start(self) -> None:
            events.append("timer started")

        def cancel(self) -> None:
            events.append("timer cancelled")

    class FakeSocket:
        def settimeout(self, timeout: float) -> None:
            pass

        def connect(self, address: tuple[str, int]) -> None:
            pass

        def sendall(self, data: bytes) -> None:
            pass

        def makefile(self, mode: str) -> io.BytesIO:
            return io.BytesIO(b"HTTP/1.1 200 OK\r\nConnection: close\r\n\r\nbody")

        def shutdown(self, how: int) -> None:
            events.append("socket aborted")

        def close(self) -> None:
            events.append("socket closed")

    class FakeContext:
        def wrap_socket(self, raw: FakeSocket, *, server_hostname: str) -> FakeSocket:
            return raw

    connection = _PinnedHTTPSConnection(HOST, PUBLIC_IP, 5)
    monkeypatch.setattr(connection, "_tls_context", FakeContext())
    monkeypatch.setattr(socket, "socket", lambda *args: FakeSocket())
    monkeypatch.setattr("jobcopilot.sources.transport.threading.Timer", FakeTimer)
    connection.request("GET", "/synthetic", headers={"Connection": "close"})
    response = connection.getresponse()
    assert response.will_close
    assert "timer started" in events
    assert "timer cancelled" not in events
    assert connection.sock is not None
    timers[0].callback()
    assert "socket aborted" in events
    response.close()
    connection.close()
    assert "timer cancelled" in events


@pytest.mark.parametrize(
    "directives",
    ["no-cache", "max-age=0", 'no-cache="Set-Cookie"', "public, no-store", "private, max-age=60"],
)
def test_cache_revalidation_and_zero_freshness_are_not_cached(directives: str) -> None:
    harness = Harness(
        [FakeResponse(headers=[("Cache-Control", directives)]), FakeResponse()],
        cache_ttl_seconds=10,
    )
    harness.transport.get(URL)
    harness.transport.get(URL)
    assert harness.transport.requests_used == 2


def test_duplicate_cache_control_is_rejected_conservatively() -> None:
    harness = Harness(
        [FakeResponse(headers=[("Cache-Control", "no-store"), ("Cache-Control", "public")])],
        cache_ttl_seconds=10,
    )
    with pytest.raises(SourceTransportError, match="Ambiguous"):
        harness.transport.get(URL)
    assert not harness.transport._cache


@pytest.mark.parametrize(
    "headers,expiry",
    [
        ([("Cache-Control", "max-age=3")], 3),
        ([("Cache-Control", "max-age=20")], 10),
        ([("Cache-Control", "max-age=8"), ("Age", "5")], 3),
    ],
)
def test_cache_never_exceeds_provider_or_local_freshness(
    headers: list[tuple[str, str]],
    expiry: float,
) -> None:
    harness = Harness([FakeResponse(headers=headers), FakeResponse()], cache_ttl_seconds=10)
    harness.transport.get(URL)
    harness.now = expiry - 0.1
    harness.transport.get(URL)
    assert harness.transport.requests_used == 1
    harness.now = expiry
    harness.transport.get(URL)
    assert harness.transport.requests_used == 2


@pytest.mark.parametrize("max_retries,delay", [(2, 120), (0, 120), (0, 5)])
def test_retry_after_cooldown_survives_failed_get(max_retries: int, delay: int) -> None:
    harness = Harness(
        [FakeResponse(429, headers=[("Retry-After", str(delay))]), FakeResponse()],
        max_retries=max_retries,
    )
    with pytest.raises(SourceTransportError):
        harness.transport.get(URL)
    assert harness.transport.requests_used == 1
    if delay > 30:
        with pytest.raises(SourceTransportError, match="wait budget"):
            harness.transport.get(URL)
        assert harness.transport.requests_used == 1
        harness.now = delay
    harness.transport.get(URL)
    assert harness.transport.requests_used == 2
    assert harness.now >= delay


@pytest.mark.parametrize(
    "headers",
    [
        [("Cache-Control", 'no-cache = "Set-Cookie"')],
        [("Expires", "Thu, 01 Jan 1970 00:00:00 GMT")],
        [("Cache-Control", "max-age=invalid")],
        [("Cache-Control", "max-age=20, max-age=40")],
        [("Cache-Control", "max-age=10"), ("Age", "11")],
    ],
)
def test_uncertain_or_expired_freshness_is_not_cached(headers: list[tuple[str, str]]) -> None:
    harness = Harness([FakeResponse(headers=headers), FakeResponse()], cache_ttl_seconds=10)
    harness.transport.get(URL)
    harness.transport.get(URL)
    assert harness.transport.requests_used == 2


def test_response_handle_closes_even_when_headers_refuse_body() -> None:
    response = FakeResponse(headers=[("Content-Length", "100")])
    harness = Harness([response], max_body_bytes=5)
    with pytest.raises(SourceTransportError):
        harness.transport.get(URL)
    assert response.closed
    assert harness.connections[0].closed


class WireSocket:
    """Feed raw HTTP bytes to the standard-library response parser."""

    def __init__(self, data: bytes) -> None:
        self.data = data

    def makefile(self, mode: str) -> Any:
        import io

        return io.BytesIO(self.data)


def wire_response(raw: bytes) -> Any:
    import http.client

    response = http.client.HTTPResponse(WireSocket(raw))  # type: ignore[arg-type]
    response.begin()
    return response


TRUNCATED = b"HTTP/1.1 200 OK\r\nContent-Length: 100\r\nConnection: close\r\n\r\n[]"


def test_short_fixed_length_body_is_retried_and_never_returned() -> None:
    harness = Harness([wire_response(TRUNCATED) for _ in range(3)])
    with pytest.raises(SourceTransportError, match="retries"):
        harness.transport.get(URL)
    assert len(harness.connect_calls) == 3


def test_complete_fixed_length_and_chunked_bodies_are_accepted() -> None:
    complete = b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\n[]"
    chunked = (
        b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\nConnection: close\r\n\r\n"
        b"2\r\n[]\r\n0\r\n\r\n"
    )
    for raw in (complete, chunked):
        assert Harness([wire_response(raw)]).transport.get(URL).body == b"[]"


@pytest.mark.parametrize(
    "headers",
    [
        [("Content-Length", "2"), ("Transfer-Encoding", "chunked")],
        [("Transfer-Encoding", "gzip")],
        [("Transfer-Encoding", "chunked"), ("Transfer-Encoding", "chunked")],
    ],
)
def test_ambiguous_transfer_framing_is_refused(headers: list[tuple[str, str]]) -> None:
    response = FakeResponse(body=b"[]")
    response.getheaders = lambda: headers  # type: ignore[method-assign]
    with pytest.raises(SourceTransportError, match="framing|headers"):
        Harness([response]).transport.get(URL)


@pytest.mark.parametrize(
    "raw",
    [
        TRUNCATED,
        b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked \r\nConnection: close\r\n\r\n[]",
        b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\t\r\nConnection: close\r\n\r\n[]",
    ],
    ids=["truncated", "chunked-space", "chunked-tab"],
)
def test_failed_framing_leaves_existing_lifecycle_counts_unchanged(
    tmp_path: Any, raw: bytes
) -> None:
    import json
    from contextlib import closing
    from datetime import UTC, datetime

    from jobcopilot.db import connect_database, migrate_database
    from jobcopilot.ingest.lifecycle import record_board_collection
    from jobcopilot.sources.directory import BoardDirectory, collect_directory
    from jobcopilot.sources.models import RawPosting

    with closing(connect_database(tmp_path / "jobs.sqlite3")) as connection:
        migrate_database(connection)
        observed = datetime(2026, 1, 1, tzinfo=UTC)
        posting = RawPosting(
            source="lever",
            source_id=json.dumps(["synthetic", "one"]),
            url="https://jobs.lever.co/synthetic/one",
            fetched_at=observed,
            title="ML Engineer",
            company="Synthetic Company",
            description_text="Python",
            payload_json="{}",
        )
        record_board_collection(connection, "lever", "synthetic", [posting], observed_at=observed)
        directory = BoardDirectory.model_validate_json(
            json.dumps(
                {
                    "schema_version": 1,
                    "boards": [
                        {
                            "company": "Synthetic Company",
                            "source": "lever",
                            "board_token": "synthetic",
                            "reference_url": "https://jobs.lever.co/synthetic",
                            "checked_date": "2026-01-01",
                            "canada_relevance_evidence_url": "https://jobs.lever.co/synthetic",
                            "verification_status": "verified_board_reference",
                        }
                    ],
                }
            )
        )
        harness = Harness([wire_response(raw) for _ in range(3)])
        outcomes = collect_directory(
            connection,
            directory,
            harness.transport,
            close_after_missed_fetches=1,
            now=lambda: datetime(2026, 1, 2, tzinfo=UTC),
        )
        assert outcomes[0]["status"] == "FAILED"
        row = connection.execute("SELECT status, missed_fetches FROM jobs").fetchone()
        assert tuple(row) == ("open", 0)
        assert connection.execute("SELECT count(*) FROM board_observations").fetchone()[0] == 1


@pytest.mark.parametrize("padding", [b" ", b"\t"])
def test_padded_chunked_header_is_refused_before_reading(padding: bytes) -> None:
    raw = (
        b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked" + padding + b"\r\n"
        b"Connection: close\r\n\r\n[]"
    )
    response = wire_response(raw)
    assert response.chunked is False
    with pytest.raises(SourceTransportError, match="framing"):
        Harness([response]).transport.get(URL)


def test_padded_chunked_board_read_reports_failure(tmp_path: Any) -> None:
    import json
    from contextlib import closing
    from datetime import UTC, datetime

    from jobcopilot.db import connect_database, migrate_database
    from jobcopilot.sources.directory import BoardDirectory, collect_directory

    raw = b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked \r\nConnection: close\r\n\r\n[]"
    directory = BoardDirectory.model_validate_json(
        json.dumps(
            {
                "schema_version": 1,
                "boards": [
                    {
                        "company": "Synthetic Company",
                        "source": "lever",
                        "board_token": "synthetic",
                        "reference_url": "https://jobs.lever.co/synthetic",
                        "checked_date": "2026-01-01",
                        "canada_relevance_evidence_url": "https://jobs.lever.co/synthetic",
                        "verification_status": "verified_board_reference",
                    }
                ],
            }
        )
    )
    with closing(connect_database(tmp_path / "jobs.sqlite3")) as connection:
        migrate_database(connection)
        outcomes = collect_directory(
            connection,
            directory,
            Harness([wire_response(raw)]).transport,
            now=lambda: datetime(2026, 1, 2, tzinfo=UTC),
        )
        assert outcomes[0]["status"] == "FAILED"
        assert connection.execute("SELECT count(*) FROM board_observations").fetchone()[0] == 0


def test_allowed_client_statuses_are_returned_uncached_and_others_still_raise() -> None:
    missing = b"HTTP/1.1 404 Not Found\r\nContent-Length: 2\r\nConnection: close\r\n\r\n{}"
    harness = Harness(
        [wire_response(missing), wire_response(missing), wire_response(missing)],
        cache_ttl_seconds=60,
    )
    response = harness.transport.get(URL, allowed_statuses=frozenset({404}))
    assert (response.status, response.body) == (404, b"{}")
    assert harness.transport.get(URL, allowed_statuses=frozenset({404})).status == 404
    assert len(harness.connect_calls) == 2
    with pytest.raises(SourceTransportError, match="unsuccessful"):
        harness.transport.get(URL)


@pytest.mark.parametrize("statuses", [frozenset({200}), frozenset({500}), frozenset({True})])
def test_only_client_error_statuses_can_be_allowed(statuses: frozenset[Any]) -> None:
    harness = Harness([])
    with pytest.raises(SourceTransportError, match="client error"):
        harness.transport.get(URL, allowed_statuses=statuses)
    assert harness.connect_calls == []


def test_whole_board_responses_get_a_larger_limit_than_other_pages() -> None:
    """A 675-role board is about 9 MB, over the general 5 MB limit."""
    board = board_policy()
    body = b'{"jobs": []}' + b" " * 9_000_000
    assert board.max_body_bytes >= len(body) > TransportPolicy().max_body_bytes
    general = Harness([FakeResponse(body=body)])
    with pytest.raises(SourceTransportError):
        general.transport.get(URL)
    large = Harness(
        [FakeResponse(body=body)],
        max_body_bytes=board.max_body_bytes,
        timeout_seconds=board.timeout_seconds,
    )
    assert large.transport.get(URL).body == body
    with pytest.raises(SourceTransportError):
        TransportPolicy(max_body_bytes=50_000_001)
