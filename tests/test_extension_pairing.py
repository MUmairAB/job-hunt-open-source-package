"""Verify one-time extension pairing, origin-bound tokens and revocation."""

import json
import re
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from typer.testing import CliRunner

from jobcopilot.cli import app
from jobcopilot.db import connect_database, migrate_database
from jobcopilot.demo import build_demo
from jobcopilot.ui import pairing
from jobcopilot.ui.pairing import (
    PairingError,
    authorize_extension,
    create_pairing_code,
    list_extension_clients,
    redeem_pairing_code,
    revoke_extension_client,
)

ORIGIN = "chrome-extension://" + "a" * 32
OTHER_ORIGIN = "chrome-extension://" + "b" * 32
START = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)


@pytest.fixture
def connection(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    with closing(connect_database(tmp_path / "synthetic.sqlite3")) as database:
        migrate_database(database)
        yield database


def test_code_pairs_once_and_token_works_only_from_its_origin(
    connection: sqlite3.Connection,
) -> None:
    code = create_pairing_code(connection, START)
    assert re.fullmatch(r"[A-Z2-9]{4}-[A-Z2-9]{4}", code)
    token = redeem_pairing_code(connection, f" {code.lower()} ", ORIGIN, START)
    assert authorize_extension(connection, token, ORIGIN, START + timedelta(minutes=1))
    assert not authorize_extension(connection, token, OTHER_ORIGIN, START)
    assert not authorize_extension(connection, token + "x", ORIGIN, START)
    assert not authorize_extension(connection, token, "http://127.0.0.1:8765", START)
    with pytest.raises(PairingError, match="No pairing code is active"):
        redeem_pairing_code(connection, code, OTHER_ORIGIN, START)
    [client] = list_extension_clients(connection)
    assert client.origin == ORIGIN
    assert client.last_used_at == (START + timedelta(minutes=1)).isoformat(timespec="microseconds")
    stored = "\n".join(
        str(tuple(row)) for row in connection.execute("SELECT * FROM extension_clients")
    )
    stored += "\n".join(
        str(tuple(row)) for row in connection.execute("SELECT * FROM extension_pairing_codes")
    )
    assert token not in stored and code.replace("-", "") not in stored


@pytest.mark.parametrize(
    "origin",
    ["http://127.0.0.1:8765", "https://example.org", "chrome-extension://short", None, ""],
)
def test_pairing_refuses_origins_other_than_an_extension(
    connection: sqlite3.Connection, origin: str | None
) -> None:
    code = create_pairing_code(connection, START)
    with pytest.raises(PairingError, match="extension origin"):
        redeem_pairing_code(connection, code, origin, START)  # type: ignore[arg-type]
    # A refused origin does not use up the code.
    assert redeem_pairing_code(connection, code, ORIGIN, START)


def test_code_expires_and_a_new_code_ends_the_old_one(connection: sqlite3.Connection) -> None:
    expired = create_pairing_code(connection, START)
    with pytest.raises(PairingError, match="No pairing code is active"):
        redeem_pairing_code(connection, expired, ORIGIN, START + timedelta(minutes=10))
    first = create_pairing_code(connection, START + timedelta(minutes=20))
    second = create_pairing_code(connection, START + timedelta(minutes=21))
    with pytest.raises(PairingError, match="not valid"):
        redeem_pairing_code(connection, first, ORIGIN, START + timedelta(minutes=22))
    assert redeem_pairing_code(connection, second, ORIGIN, START + timedelta(minutes=22))


def test_repeated_wrong_codes_end_the_active_code(connection: sqlite3.Connection) -> None:
    code = create_pairing_code(connection, START)
    wrong = "2222-2222" if code != "2222-2222" else "3333-3333"
    for _ in range(pairing.MAX_FAILED_ATTEMPTS):
        with pytest.raises(PairingError, match="not valid"):
            redeem_pairing_code(connection, wrong, ORIGIN, START)
    with pytest.raises(PairingError, match="No pairing code is active"):
        redeem_pairing_code(connection, code, ORIGIN, START)


@pytest.mark.parametrize(
    "guess", ["", "not a code", "ABCD-EFG", "ABCD-EFGHI", "ABCD-EFG1", "Ａ" * 8]
)
def test_malformed_codes_count_as_wrong_guesses(connection: sqlite3.Connection, guess: str) -> None:
    create_pairing_code(connection, START)
    with pytest.raises(PairingError, match="not valid"):
        redeem_pairing_code(connection, guess, ORIGIN, START)
    assert (
        connection.execute("SELECT failed_attempts FROM extension_pairing_codes").fetchone()[0] == 1
    )


def test_pairing_again_replaces_the_extensions_earlier_token(
    connection: sqlite3.Connection,
) -> None:
    first = redeem_pairing_code(connection, create_pairing_code(connection, START), ORIGIN, START)
    other = redeem_pairing_code(
        connection, create_pairing_code(connection, START), OTHER_ORIGIN, START
    )
    second = redeem_pairing_code(connection, create_pairing_code(connection, START), ORIGIN, START)
    assert not authorize_extension(connection, first, ORIGIN, START)
    assert authorize_extension(connection, second, ORIGIN, START)
    assert authorize_extension(connection, other, OTHER_ORIGIN, START)


def test_finding_a_client_does_not_write(connection: sqlite3.Connection) -> None:
    token = redeem_pairing_code(connection, create_pairing_code(connection, START), ORIGIN, START)
    assert pairing.find_extension_client(connection, token, ORIGIN) == 1
    assert not connection.in_transaction
    assert list_extension_clients(connection)[0].last_used_at is None


def test_revoked_token_stops_working(connection: sqlite3.Connection) -> None:
    token = redeem_pairing_code(connection, create_pairing_code(connection, START), ORIGIN, START)
    [client] = list_extension_clients(connection)
    assert revoke_extension_client(connection, client.id, START)
    assert not revoke_extension_client(connection, client.id, START)
    assert not revoke_extension_client(connection, 999, START)
    assert not authorize_extension(connection, token, ORIGIN, START)
    assert list_extension_clients(connection)[0].revoked_at is not None


def test_cli_pairs_lists_and_revokes(tmp_path: Path) -> None:
    demo = build_demo(tmp_path / "demo")
    runner = CliRunner()
    paired = runner.invoke(app, ["extension", "pair", "--config", str(demo.config)])
    assert paired.exit_code == 0, paired.output
    code = re.search(r"Pairing code: (\S+)", paired.output)
    assert code is not None
    with closing(
        connect_database(demo.config.parent / "jobcopilot.sqlite3", must_exist=True)
    ) as connection:
        redeem_pairing_code(connection, code.group(1), ORIGIN)
    listed = runner.invoke(app, ["extension", "list", "--config", str(demo.config)])
    assert listed.exit_code == 0
    assert [item["origin"] for item in json.loads(listed.output)] == [ORIGIN]
    revoked = runner.invoke(app, ["extension", "revoke", "1", "--config", str(demo.config)])
    assert revoked.exit_code == 0 and "Revoked" in revoked.output
    again = runner.invoke(app, ["extension", "revoke", "1", "--config", str(demo.config)])
    assert again.exit_code == 1
    huge = runner.invoke(app, ["extension", "revoke", str(2**64), "--config", str(demo.config)])
    assert huge.exit_code == 2 and "Traceback" not in huge.output


def test_cli_pairing_needs_existing_storage(tmp_path: Path) -> None:
    config = tmp_path / "config.toml"
    config.write_text("", encoding="utf-8", newline="\n")
    result = CliRunner().invoke(app, ["extension", "pair", "--config", str(config)])
    assert result.exit_code == 2
    assert not (tmp_path / "jobcopilot.sqlite3").exists()
