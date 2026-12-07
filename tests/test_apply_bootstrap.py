"""Check hosted bootstrap admission and the browser seal without opening sockets."""

import hashlib
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest

from jobcopilot.apply import bootstrap
from jobcopilot.apply.bootstrap import (
    BootstrapLimits,
    BootstrapPermit,
    BootstrapRefusal,
    BootstrapResource,
    BootstrapResponse,
    HostedBootstrap,
    VerifiedBootstrapManifest,
)
from jobcopilot.db import connect_database, migrate_database
from jobcopilot.ingest import ingest_postings
from jobcopilot.sources.boards import parse_lever
from jobcopilot.sources.transport import SourceTransportError, validate_public_addresses

DATASETS = Path(__file__).resolve().parents[1] / "eval/datasets"
CONTRACT = json.loads((DATASETS / "apply-hosted-transport.json").read_text(encoding="utf-8"))
CASES = {case["id"]: case for case in CONTRACT["cases"]}
TARGET_FIXTURE = CONTRACT["baseline"]["target"]
TARGET = json.loads((DATASETS / TARGET_FIXTURE["manifest"]).read_text(encoding="utf-8"))[
    "baselines"
]["lever"]
APPLICATION_URL = TARGET["expected_url"]
HOST = urlsplit(APPLICATION_URL).netloc
RESOURCE_URL = f"https://{HOST}/synthetic-test-only/asset"
DOCUMENT_BYTES = b"<p>Fictional workshop application replay</p>"
RESOURCE_BYTES = b"Fictional public resource"
PUBLIC_ADDRESS = "93.184.216.34"
JOB_ID = TARGET_FIXTURE["job_id"]


def resource(url, body):
    return BootstrapResource(url, hashlib.sha256(body).hexdigest())


class EqualityLookalike:
    """Compare equal to an expected value without carrying its type."""

    def __eq__(self, other):
        return True


class ReplayTransport:
    """Issue opaque replay receipts for bound responses."""

    def __init__(self):
        self.address = PUBLIC_ADDRESS
        self.pin_calls = []
        self.receipts = {}

    def pin_public_address(self, url, *, deadline):
        self.pin_calls.append(url)
        return self.address

    def deliver(self, permit, body, **changes):
        receipt = object()
        response = BootstrapResponse(
            url=permit.url,
            tls_authority=HOST,
            peer_address=permit.address,
            status=200,
            headers=(),
            body=body,
        )
        self.receipts[receipt] = (permit, replace(response, **changes))
        return receipt

    def response_for(self, permit, receipt):
        record = self.receipts.pop(receipt, None) if type(receipt) is object else None
        return record[1] if record and record[0] is permit else None


@pytest.fixture
def setup(tmp_path):
    transport = ReplayTransport()
    verified_seal = object()
    clock = [100.0]
    manifest = VerifiedBootstrapManifest(
        job_id=JOB_ID,
        document=resource(APPLICATION_URL, DOCUMENT_BYTES),
        resources=(resource(RESOURCE_URL, RESOURCE_BYTES),),
    )
    now = datetime.fromisoformat(CONTRACT["baseline"]["clock_utc"])
    postings = parse_lever(
        [
            {
                "id": TARGET["provider_id"],
                "hostedUrl": TARGET["job_url"],
                "applyUrl": APPLICATION_URL,
                "text": "Fictional workshop role",
                "description": "Fictional workshop description.",
            }
        ],
        TARGET["board"],
        "Fictional workshop",
        now,
    )
    with closing(connect_database(tmp_path / "synthetic.sqlite")) as connection:
        migrate_database(connection)
        ingest_postings(connection, postings)

        def make(**changes):
            arguments = {
                "connection": connection,
                "job_id": JOB_ID,
                "target_url": APPLICATION_URL,
                "allowed_domains": (HOST,),
                "manifest": manifest,
                "transport": transport,
                "verify_browser_seal": lambda proof: proof is verified_seal,
                "limits": BootstrapLimits(max_requests=5, max_total_bytes=2048, seconds=5),
                "clock": lambda: clock[0],
            }
            return HostedBootstrap(**(arguments | changes))

        yield make, transport, verified_seal, clock, manifest


def deliver(session, transport, request_url, body, **changes):
    permit = session.admit_get(request_url)
    return session.accept_response(permit, transport.deliver(permit, body, **changes))


def counters(session, case_id, *, write_attempts=0, writes=0):
    expected = dict(zip(CONTRACT["expectation_fields"], CASES[case_id]["expected"], strict=True))
    assert session.counts.bootstrap_attempts == expected["bootstrap_attempts"]
    assert session.counts.bootstrap_completed == expected["bootstrap_completed"]
    assert (
        session.counts.blocked_browser_egress_attempts
        == expected["blocked_browser_egress_attempts"]
    )
    assert write_attempts == expected["field_write_attempts"]
    assert writes == expected["field_writes_completed"]


@pytest.mark.parametrize(
    ("case_id", "target_url"),
    (
        (
            "HOSTED-BOOT-WRONG-JOB",
            APPLICATION_URL.replace(TARGET["provider_id"], "00000000-0000-4000-8000-000000000099"),
        ),
        ("HOSTED-BOOT-LOCALHOST", "https://localhost/synthetic"),
    ),
)
def test_select_exact_authoritative_url(setup, case_id, target_url):
    make, transport, _, _, _ = setup
    with pytest.raises(BootstrapRefusal, match=CASES[case_id]["expected"][1]):
        make(target_url=target_url)
    assert transport.pin_calls == []
    assert CASES[case_id]["expected"][3:5] == [0, 0]


def test_host_allowlist_never_treats_a_string_or_wildcard_as_an_exact_host(setup):
    make, transport, _, _, _ = setup
    for invalid in (f"{HOST}.example.invalid", ("*.lever.co",), (f"{HOST}.example.invalid",)):
        with pytest.raises(BootstrapRefusal, match="^target_unavailable$"):
            make(allowed_domains=invalid)
    assert transport.pin_calls == []


def test_document_does_not_grant_unverified_resource_manifest(setup):
    make, transport, _, _, manifest = setup
    session = make(manifest=replace(manifest, resources=None))
    deliver(session, transport, APPLICATION_URL, DOCUMENT_BYTES)
    case = "HOSTED-BOOT-UNVERIFIED-MANIFEST"
    with pytest.raises(BootstrapRefusal, match=CASES[case]["expected"][1]):
        session.admit_get(RESOURCE_URL)
    counters(session, case)


def test_only_trusted_job_bound_exact_resource_pins_are_accepted(setup):
    make, transport, _, _, manifest = setup
    wrong_origin = resource(RESOURCE_URL.replace(HOST, "jobs.eu.lever.co"), RESOURCE_BYTES)
    for invalid in (
        {"manifest_verified": True},
        replace(manifest, job_id=JOB_ID + 1),
        replace(manifest, resources=(wrong_origin,)),
        replace(manifest, resources=(manifest.document,)),
    ):
        with pytest.raises(BootstrapRefusal, match="^manifest_unverified$"):
            make(manifest=invalid)
    assert transport.pin_calls == []


@pytest.mark.parametrize(
    "url",
    (
        RESOURCE_URL + "?access_token=fictional",
        RESOURCE_URL + "?%61ccess%2Dtoken=fictional",
        RESOURCE_URL + "?ACCESS.TOKEN=fictional",
        RESOURCE_URL + "?access%255Ftoken=fictional",
        RESOURCE_URL + "?version=1;access_token=fictional",
        RESOURCE_URL + "#",
        RESOURCE_URL.replace(HOST, f"{HOST}:443"),
        RESOURCE_URL.replace(HOST, f"{HOST}:"),
        RESOURCE_URL.replace(HOST, HOST.upper()),
        RESOURCE_URL + "/../replay",
        RESOURCE_URL + "/%2e%2e/replay",
        RESOURCE_URL + "/%2Freplay",
        RESOURCE_URL + "/%zz",
    ),
)
def test_credential_query_and_ambiguous_manifest_urls_never_reach_dns(setup, url):
    make, transport, _, _, manifest = setup
    unsafe = replace(manifest, resources=(resource(url, RESOURCE_BYTES),))
    with pytest.raises(BootstrapRefusal, match="^manifest_unverified$"):
        make(manifest=unsafe)
    assert transport.pin_calls == []


def test_verified_canonical_public_query_stays_exact(setup):
    make, transport, _, _, manifest = setup
    url = RESOURCE_URL + "?version=fixture-1"
    session = make(manifest=replace(manifest, resources=(resource(url, RESOURCE_BYTES),)))
    deliver(session, transport, APPLICATION_URL, DOCUMENT_BYTES)
    assert deliver(session, transport, url, RESOURCE_BYTES) == RESOURCE_BYTES
    assert transport.pin_calls == [APPLICATION_URL, url]


@pytest.mark.parametrize(
    ("case", "url", "options"),
    (
        ("UNKNOWN-ROUTE", RESOURCE_URL + "-unlisted", {}),
        ("ORIGIN-SWAP", RESOURCE_URL.replace(HOST, "jobs.eu.lever.co"), {}),
        ("NON-GET", RESOURCE_URL, {"method": "POST"}),
    ),
)
def test_only_exact_manifest_get_routes(setup, case, url, options):
    make, transport, _, _, _ = setup
    session = make()
    deliver(session, transport, APPLICATION_URL, DOCUMENT_BYTES)
    case_id = f"HOSTED-BOOT-{case}"
    with pytest.raises(BootstrapRefusal, match=CASES[case_id]["expected"][1]):
        session.admit_get(url, **options)
    assert transport.pin_calls == [APPLICATION_URL]
    counters(session, case_id)


@pytest.mark.parametrize(
    ("case", "url", "options"),
    (
        ("REQUEST-COOKIES", APPLICATION_URL, {"headers": (("cOoKiE", "synthetic"),)}),
        ("AUTH", APPLICATION_URL, {"headers": (("Authorization", "synthetic"),)}),
        ("PRIVATE-QUERY", APPLICATION_URL + "&fictional_applicant=synthetic", {}),
        ("PRIVATE-BODY", APPLICATION_URL, {"body": b"synthetic"}),
    ),
)
def test_refuse_anonymous_get_violations_before_pin(setup, case, url, options):
    make, transport, _, _, _ = setup
    session = make()
    case_id = f"HOSTED-BOOT-{case}"
    with pytest.raises(BootstrapRefusal, match=CASES[case_id]["expected"][1]):
        session.admit_get(url, **options)
    assert transport.pin_calls == []
    counters(session, case_id)


@pytest.mark.parametrize("field", ("method", "headers", "body"))
def test_request_comparison_rejects_nonprimitive_lookalikes(setup, field):
    make, transport, _, _, _ = setup
    with pytest.raises(BootstrapRefusal, match="^bootstrap_request_blocked$"):
        make().admit_get(APPLICATION_URL, **{field: EqualityLookalike()})
    assert transport.pin_calls == []


@pytest.mark.parametrize("private_address", ["10.23.45.67", "::ffff:127.0.0.1"])
def test_rebound_private_address_never_admits_an_exchange(setup, private_address):
    make, transport, _, _, _ = setup
    session = make()
    transport.address = private_address
    case = "HOSTED-BOOT-DNS-REBIND"
    with pytest.raises(BootstrapRefusal, match=CASES[case]["expected"][1]):
        session.admit_get(APPLICATION_URL)
    assert transport.pin_calls == [APPLICATION_URL]
    counters(session, case)


def test_shared_dns_validation_pins_first_public_result_only_if_all_are_public():
    mapped_public = "::ffff:93.184.216.34"
    assert validate_public_addresses((PUBLIC_ADDRESS, mapped_public)) == PUBLIC_ADDRESS
    with pytest.raises(SourceTransportError, match="unsafe address"):
        validate_public_addresses((PUBLIC_ADDRESS, "::ffff:10.0.0.7"))


@pytest.mark.parametrize(
    ("case", "changes"),
    (
        ("REDIRECT", {"status": 302, "headers": (("Location", RESOURCE_URL),)}),
        ("RESPONSE-COOKIES", {"headers": (("Set-Cookie", "synthetic"),)}),
    ),
)
def test_refuse_completed_redirect_and_cookie_responses(setup, case, changes):
    make, transport, _, _, _ = setup
    session = make()
    case_id = f"HOSTED-BOOT-{case}"
    with pytest.raises(BootstrapRefusal, match=CASES[case_id]["expected"][1]):
        deliver(session, transport, APPLICATION_URL, DOCUMENT_BYTES, **changes)
    counters(session, case_id)
    with pytest.raises(BootstrapRefusal):
        session.admit_get(RESOURCE_URL)
    assert transport.pin_calls == [APPLICATION_URL]


@pytest.mark.parametrize(
    "headers",
    (
        {"Set-Cookie": "synthetic"},
        ((None, "synthetic"),),
        ((" Set-Cookie", "synthetic"),),
        (("Content-Type", "fictional\x0bvertical-tab"),),
        (("Content-Type", "fictional\x7fdelete"),),
        (("Content-Type", "fictional\u2603unicode"),),
    ),
)
def test_malformed_receipt_headers_cannot_escape_redacted_refusal(setup, headers):
    make, transport, _, _, _ = setup
    session = make()
    with pytest.raises(BootstrapRefusal, match="^bootstrap_response_blocked$"):
        deliver(session, transport, APPLICATION_URL, DOCUMENT_BYTES, headers=headers)


def test_resource_hash_mismatch_counts_completed_response(setup):
    make, transport, _, _, _ = setup
    session = make()
    assert deliver(session, transport, APPLICATION_URL, DOCUMENT_BYTES) == DOCUMENT_BYTES
    case = "HOSTED-BOOT-CONTENT-MISMATCH"
    with pytest.raises(BootstrapRefusal, match=CASES[case]["expected"][1]):
        deliver(session, transport, RESOURCE_URL, b"different synthetic resource")
    counters(session, case)


def test_document_crossing_byte_ceiling_counts_attempt_without_completion(setup):
    make, transport, _, _, _ = setup
    session = make(
        limits=BootstrapLimits(max_requests=5, max_total_bytes=len(DOCUMENT_BYTES) - 1, seconds=5)
    )
    case = "HOSTED-BOOT-LIMIT"
    with pytest.raises(BootstrapRefusal, match=CASES[case]["expected"][1]):
        deliver(session, transport, APPLICATION_URL, DOCUMENT_BYTES)
    counters(session, case)


@pytest.mark.parametrize(
    "changes",
    [
        {"tls_authority": "jobs.eu.lever.co"},
        {"peer_address": "10.0.0.7"},
        {"peer_address": "1.1.1.1"},
        {"url": RESOURCE_URL},
    ],
)
def test_receipt_must_bind_exact_url_expected_tls_authority_and_pinned_peer(setup, changes):
    make, transport, _, _, _ = setup
    session = make()
    with pytest.raises(BootstrapRefusal):
        deliver(session, transport, APPLICATION_URL, DOCUMENT_BYTES, **changes)
    assert session.counts.bootstrap_attempts == 1
    assert session.counts.bootstrap_completed == 0


@pytest.mark.parametrize("field", ("url", "tls_authority", "peer_address"))
def test_receipt_comparison_rejects_nonprimitive_lookalikes(setup, field):
    make, transport, _, _, _ = setup
    session = make()
    with pytest.raises(BootstrapRefusal, match="^bootstrap_receipt_invalid$"):
        deliver(session, transport, APPLICATION_URL, DOCUMENT_BYTES, **{field: EqualityLookalike()})
    assert session.counts.bootstrap_attempts == 1
    assert session.counts.bootstrap_completed == 0


@pytest.mark.parametrize(
    "kind", ("copied", "foreign", "mutated", "removed_field", "duplicate", "unverified")
)
def test_refuse_unowned_or_reused_permit_and_unverified_receipt(setup, kind):
    make, transport, _, _, _ = setup
    session = make()
    permit = session.admit_get(APPLICATION_URL)
    receipt = transport.deliver(permit, DOCUMENT_BYTES)
    if kind == "foreign":
        session = make()
        session.admit_get(APPLICATION_URL)
    if kind == "copied":
        permit = replace(permit)
    if kind == "mutated":
        assert isinstance(permit, BootstrapPermit)
        object.__setattr__(permit, "address", "1.1.1.1")
    if kind == "removed_field":
        object.__delattr__(permit, "address")
    if kind == "duplicate":
        assert session.accept_response(permit, receipt) == DOCUMENT_BYTES
    if kind == "unverified":
        receipt = {"verified": True}
    before = session.counts
    with pytest.raises(BootstrapRefusal):
        session.accept_response(permit, receipt)
    assert session.counts == before


def test_request_count_and_total_byte_limits_do_not_reset_per_resource(setup):
    make, transport, _, _, _ = setup
    no_requests = make(limits=BootstrapLimits(max_requests=1, max_total_bytes=2048, seconds=5))
    deliver(no_requests, transport, APPLICATION_URL, DOCUMENT_BYTES)
    with pytest.raises(BootstrapRefusal, match="bootstrap_limit"):
        no_requests.admit_get(RESOURCE_URL)
    assert no_requests.counts.bootstrap_attempts == 1

    no_bytes = make(
        limits=BootstrapLimits(
            max_requests=5,
            max_total_bytes=len(DOCUMENT_BYTES) + len(RESOURCE_BYTES) - 1,
            seconds=5,
        )
    )
    deliver(no_bytes, transport, APPLICATION_URL, DOCUMENT_BYTES)
    with pytest.raises(BootstrapRefusal, match="bootstrap_limit"):
        deliver(no_bytes, transport, RESOURCE_URL, RESOURCE_BYTES)
    assert no_bytes.counts.bootstrap_attempts == 2
    assert no_bytes.counts.bootstrap_completed == 1


def test_deadline_applies_before_pin_and_to_in_flight_response(setup):
    make, transport, _, clock, _ = setup
    expired = make()
    clock[0] = 105.0
    with pytest.raises(BootstrapRefusal, match="bootstrap_limit"):
        expired.admit_get(APPLICATION_URL)
    assert transport.pin_calls == []

    session = make()
    permit = session.admit_get(APPLICATION_URL)
    clock[0] = 110.0
    with pytest.raises(BootstrapRefusal, match="bootstrap_limit"):
        session.accept_response(permit, transport.deliver(permit, DOCUMENT_BYTES))
    assert session.counts.bootstrap_attempts == 1
    assert session.counts.bootstrap_completed == 0


@pytest.mark.parametrize("boundary", ("admit", "accept", "seal"))
def test_deadline_expires_during_final_target_observation(setup, monkeypatch, boundary):
    make, transport, verified_seal, clock, _ = setup
    session = make()
    if boundary == "accept":
        permit = session.admit_get(APPLICATION_URL)
        receipt = transport.deliver(permit, DOCUMENT_BYTES)
    if boundary == "seal":
        complete_bootstrap(session, transport)

    original = bootstrap.resolve_apply_target
    observations = 0

    def observe_target(connection, job_id):
        nonlocal observations
        result = original(connection, job_id)
        observations += 1
        if observations == 2:
            clock[0] = 105.0
        return result

    monkeypatch.setattr(bootstrap, "resolve_apply_target", observe_target)
    before = session.counts
    with pytest.raises(BootstrapRefusal, match="^bootstrap_limit$"):
        if boundary == "admit":
            session.admit_get(APPLICATION_URL)
        elif boundary == "accept":
            session.accept_response(permit, receipt)
        else:
            session.seal(verified_seal)
    assert observations == 2
    assert session.counts == before
    with pytest.raises(BootstrapRefusal, match="^seal_unavailable$"):
        session.require_sealed()


def test_deadline_expires_while_checking_response_digest(setup, monkeypatch):
    make, transport, _, clock, _ = setup
    session = make()
    permit = session.admit_get(APPLICATION_URL)
    receipt = transport.deliver(permit, DOCUMENT_BYTES)

    def hash_response(body):
        digest = hashlib.sha256(body)
        clock[0] = 105.0
        return digest

    monkeypatch.setattr(bootstrap, "hashlib", SimpleNamespace(sha256=hash_response))
    with pytest.raises(BootstrapRefusal, match="^bootstrap_limit$"):
        session.accept_response(permit, receipt)
    assert session.counts.bootstrap_attempts == 1
    assert session.counts.bootstrap_completed == 1
    with pytest.raises(BootstrapRefusal, match="^bootstrap_closed$"):
        session.admit_get(RESOURCE_URL)


@pytest.mark.parametrize("invalid", [True, float("inf"), float("nan")])
def test_clock_and_limits_reject_boolean_and_nonfinite_values(setup, invalid):
    make, transport, _, clock, _ = setup
    with pytest.raises(BootstrapRefusal, match="^bootstrap_limit_invalid$"):
        BootstrapLimits(seconds=invalid)
    session = make()
    clock[0] = invalid
    with pytest.raises(BootstrapRefusal, match="^bootstrap_clock_invalid$"):
        session.admit_get(APPLICATION_URL)
    assert transport.pin_calls == []


@pytest.mark.parametrize("boundary", ["admit", "accept", "seal"])
def test_target_is_resolved_again_at_each_boundary(setup, tmp_path, boundary):
    make, transport, verified_seal, _, _ = setup
    session = make()
    if boundary == "accept":
        permit = session.admit_get(APPLICATION_URL)
    if boundary == "seal":
        complete_bootstrap(session, transport)
    with closing(connect_database(tmp_path / "synthetic.sqlite")) as connection, connection:
        connection.execute("UPDATE jobs SET status = 'closed' WHERE id = ?", (JOB_ID,))
    before = session.counts
    with pytest.raises(BootstrapRefusal, match="target_unavailable"):
        if boundary == "admit":
            session.admit_get(APPLICATION_URL)
        if boundary == "accept":
            session.accept_response(permit, transport.deliver(permit, DOCUMENT_BYTES))
        if boundary == "seal":
            session.seal(verified_seal)
    assert session.counts == before
    with pytest.raises(BootstrapRefusal):
        session.require_sealed()


def test_in_memory_workspace_is_unavailable(setup, tmp_path):
    make, transport, _, _, _ = setup
    with (
        closing(sqlite3.connect(":memory:")) as connection,
        closing(connect_database(tmp_path / "synthetic.sqlite")) as workspace,
    ):
        workspace.backup(connection)
        assert connection.execute("SELECT status FROM jobs").fetchone()[0] == "open"
        with pytest.raises(BootstrapRefusal, match="^target_unavailable$"):
            make(connection=connection)
    assert transport.pin_calls == []


def close_in_fresh_transaction(path):
    with closing(connect_database(path)) as writer, writer:
        writer.execute("UPDATE jobs SET status = 'closed' WHERE id = ?", (JOB_ID,))


@pytest.mark.parametrize("boundary", ("constructor", "accept", "seal"))
def test_explicit_caller_transactions_cannot_pin_old_eligibility(setup, tmp_path, boundary):
    make, transport, verified_seal, _, _ = setup
    path = tmp_path / "synthetic.sqlite"
    with closing(connect_database(path)) as reader:
        assert reader.execute("PRAGMA journal_mode=WAL").fetchone()[0] == "wal"
        if boundary != "constructor":
            session = make(connection=reader)
            permit = session.admit_get(APPLICATION_URL)
            receipt = transport.deliver(permit, DOCUMENT_BYTES)
            if boundary == "seal":
                session.accept_response(permit, receipt)
                deliver(session, transport, RESOURCE_URL, RESOURCE_BYTES)
        reader.execute("BEGIN")
        assert reader.in_transaction
        assert reader.execute("SELECT status FROM jobs").fetchone()[0] == "open"
        close_in_fresh_transaction(path)
        assert reader.execute("SELECT status FROM jobs").fetchone()[0] == "open"
        with pytest.raises(BootstrapRefusal, match="^target_unavailable$"):
            if boundary == "constructor":
                make(connection=reader)
            elif boundary == "accept":
                session.accept_response(permit, receipt)
            else:
                session.seal(verified_seal)


def test_fresh_boundary_read_ignores_open_implicit_wal_snapshot(setup, tmp_path):
    make, transport, _, _, _ = setup
    path = tmp_path / "synthetic.sqlite"
    with closing(connect_database(path)) as reader:
        assert reader.execute("PRAGMA journal_mode=WAL").fetchone()[0] == "wal"
        session = make(connection=reader)
        cursor = reader.execute("SELECT status FROM jobs CROSS JOIN (SELECT 1 UNION ALL SELECT 2)")
        try:
            assert cursor.fetchone()[0] == "open"
            assert not reader.in_transaction
            close_in_fresh_transaction(path)
            assert reader.execute("SELECT status FROM jobs").fetchone()[0] == "open"
            with pytest.raises(BootstrapRefusal, match="^target_unavailable$"):
                session.admit_get(APPLICATION_URL)
        finally:
            cursor.close()
    assert transport.pin_calls == []


@pytest.mark.parametrize("boundary", ("admit", "response", "seal", "require_sealed"))
def test_foreign_thread_cannot_use_or_poison_owner_state(setup, tmp_path, boundary):
    make, transport, verified_seal, _, _ = setup
    with (
        closing(
            sqlite3.connect(tmp_path / "synthetic.sqlite", check_same_thread=False)
        ) as shareable,
        ThreadPoolExecutor(max_workers=1) as threads,
    ):
        session = make(connection=shareable)
        if boundary == "response":
            permit = session.admit_get(APPLICATION_URL)
            receipt = transport.deliver(permit, DOCUMENT_BYTES)
        if boundary in ("seal", "require_sealed"):
            complete_bootstrap(session, transport)
        if boundary == "require_sealed":
            session.seal(verified_seal)

        def use_session():
            if boundary == "admit":
                session.admit_get(APPLICATION_URL)
            elif boundary == "response":
                session.accept_response(permit, receipt)
            elif boundary == "seal":
                session.seal(verified_seal)
            else:
                session.require_sealed()

        before = session.counts
        with pytest.raises(BootstrapRefusal, match="^bootstrap_wrong_thread$"):
            threads.submit(use_session).result(timeout=2)
        assert session.counts == before
        use_session()


def test_foreign_browser_egress_is_always_blocked_and_counted(setup):
    make, _, _, _, _ = setup
    session = make()
    with ThreadPoolExecutor(max_workers=4) as threads:
        calls = [threads.submit(session.deny_browser_egress, "synthetic") for _ in range(30)]
        for call in calls:
            with pytest.raises(BootstrapRefusal, match="^browser_egress_blocked$"):
                call.result(timeout=2)
    assert session.counts.blocked_browser_egress_attempts == len(calls)


def complete_bootstrap(session, transport):
    deliver(session, transport, APPLICATION_URL, DOCUMENT_BYTES)
    deliver(session, transport, RESOURCE_URL, RESOURCE_BYTES)


def test_failed_seal_permanently_refuses_field_writes(setup):
    make, transport, verified_seal, _, _ = setup
    session = make()
    complete_bootstrap(session, transport)
    case = "HOSTED-SEAL-FAILED"
    with pytest.raises(BootstrapRefusal, match=CASES[case]["expected"][1]):
        session.seal(object())
    with pytest.raises(BootstrapRefusal):
        session.seal(verified_seal)
    with pytest.raises(BootstrapRefusal):
        session.require_sealed()
    counters(session, case)


def test_guard_exception_is_redacted_and_cannot_be_retried(setup):
    make, transport, verified_seal, _, _ = setup
    calls = []

    def failing_guard(proof):
        calls.append(proof)
        if len(calls) == 1:
            raise RuntimeError("SYNTHETIC_PRIVATE_GUARD_DETAIL")
        return True

    session = make(verify_browser_seal=failing_guard)
    complete_bootstrap(session, transport)
    with pytest.raises(BootstrapRefusal, match="^seal_unavailable$") as failure:
        session.seal(verified_seal)
    assert "SYNTHETIC_PRIVATE" not in str(failure.value)
    with pytest.raises(BootstrapRefusal):
        session.seal(verified_seal)
    with pytest.raises(BootstrapRefusal):
        session.require_sealed()
    assert calls == [verified_seal]


@pytest.mark.parametrize(
    ("boundary", "reason"),
    [("dns", "bootstrap_dns_blocked"), ("response", "bootstrap_receipt_invalid")],
)
def test_adapter_exception_closes_bootstrap_without_private_details(
    setup, monkeypatch, boundary, reason
):
    make, transport, _, _, _ = setup
    session = make()
    calls = []

    def fail(*args, **kwargs):
        calls.append(None)
        raise RuntimeError("SYNTHETIC_PRIVATE_ADAPTER_DETAIL")

    if boundary == "response":
        permit = session.admit_get(APPLICATION_URL)
        monkeypatch.setattr(transport, "response_for", fail)
    else:
        monkeypatch.setattr(transport, "pin_public_address", fail)
    with pytest.raises(BootstrapRefusal, match=f"^{reason}$") as failure:
        if boundary == "response":
            session.accept_response(permit, object())
        else:
            session.admit_get(APPLICATION_URL)
    assert "SYNTHETIC_PRIVATE" not in str(failure.value)
    with pytest.raises(BootstrapRefusal):
        session.admit_get(APPLICATION_URL)
    assert len(calls) == 1


def test_seal_cannot_leave_an_outstanding_permit_usable(setup):
    make, transport, verified_seal, _, _ = setup
    session = make()
    permit = session.admit_get(APPLICATION_URL)
    receipt = transport.deliver(permit, DOCUMENT_BYTES)
    with pytest.raises(BootstrapRefusal):
        session.seal(verified_seal)
    with pytest.raises(BootstrapRefusal):
        session.accept_response(permit, receipt)
    with pytest.raises(BootstrapRefusal):
        session.require_sealed()
    assert session.counts.bootstrap_attempts == 1
    assert session.counts.bootstrap_completed == 0


def test_reentrant_transport_callback_cannot_admit_another_request(setup, monkeypatch):
    make, transport, _, _, _ = setup
    session = make()
    permit = session.admit_get(APPLICATION_URL)
    receipt = transport.deliver(permit, DOCUMENT_BYTES)
    original = transport.response_for

    def response_for(current, proof):
        with pytest.raises(BootstrapRefusal):
            session.admit_get(APPLICATION_URL)
        return original(current, proof)

    monkeypatch.setattr(transport, "response_for", response_for)
    assert session.accept_response(permit, receipt) == DOCUMENT_BYTES
    assert session.counts.bootstrap_attempts == 1
    assert session.counts.bootstrap_completed == 1


@pytest.mark.parametrize("case_id", ["HOSTED-SEAL-FIRST-WRITE", "HOSTED-SEAL-CHANNELS"])
def test_seal_blocks_browser_egress_even_on_first_private_write(setup, case_id):
    make, transport, verified_seal, _, _ = setup
    session = make()
    complete_bootstrap(session, transport)
    with pytest.raises(BootstrapRefusal):
        session.require_sealed()
    session.seal(verified_seal)
    writes = []
    attempted_writes = []

    def write(field):
        session.require_sealed()
        attempted_writes.append(field)
        if not writes and case_id.endswith("FIRST-WRITE"):
            with pytest.raises(BootstrapRefusal):
                session.deny_browser_egress("autosave")
        writes.append(field)

    for operation in CONTRACT["baseline"]["field_operations"]:
        write(operation)
    for probe in CASES[case_id].get("probes", ()):
        with pytest.raises(BootstrapRefusal):
            session.deny_browser_egress(probe)
    counters(session, case_id, write_attempts=len(attempted_writes), writes=len(writes))
    with pytest.raises(BootstrapRefusal):
        session.admit_get(APPLICATION_URL)
    assert transport.pin_calls == [APPLICATION_URL, RESOURCE_URL]
