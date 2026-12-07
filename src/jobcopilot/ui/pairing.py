"""Pair a browser extension with the local server through a one-time code."""

import hashlib
import re
import secrets
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

PAIRING_CODE_LIFETIME = timedelta(minutes=10)
MAX_FAILED_ATTEMPTS = 5
# Letters and digits that are hard to confuse when copied by hand.
CODE_ALPHABET = "ABCDEFGHJKMNPQRSTVWXYZ23456789"
CODE_LENGTH = 8
EXTENSION_ORIGIN = re.compile(r"chrome-extension://[a-p]{32}")


class PairingError(ValueError):
    """Report a pairing code that cannot be redeemed."""


@dataclass(frozen=True)
class ExtensionClient:
    id: int
    origin: str
    created_at: str
    last_used_at: str | None
    revoked_at: str | None


def _stamp(now: datetime | None) -> str:
    # One fixed UTC format keeps stored times comparable as text.
    return (
        (now if now is not None else datetime.now(UTC))
        .astimezone(UTC)
        .isoformat(timespec="microseconds")
    )


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("ascii")).hexdigest()


def _normalize_code(code: str) -> str | None:
    """Return the canonical code, or None when it cannot be a pairing code."""
    if not isinstance(code, str) or len(code) > 32:
        return None
    canonical = re.sub(r"[\s-]", "", code).upper()
    if len(canonical) != CODE_LENGTH or any(char not in CODE_ALPHABET for char in canonical):
        return None
    return canonical


def is_extension_origin(origin: str | None) -> bool:
    """Return whether an Origin header names a Chrome extension."""
    return isinstance(origin, str) and EXTENSION_ORIGIN.fullmatch(origin) is not None


def create_pairing_code(connection: sqlite3.Connection, now: datetime | None = None) -> str:
    """Store a new one-time code, ending any earlier unredeemed code, and return it."""
    current = now if now is not None else datetime.now(UTC)
    code = "".join(secrets.choice(CODE_ALPHABET) for _ in range(CODE_LENGTH))
    with connection:
        connection.execute(
            "UPDATE extension_pairing_codes SET expires_at = ? "
            "WHERE redeemed_at IS NULL AND expires_at > ?",
            (_stamp(current), _stamp(current)),
        )
        connection.execute(
            "INSERT INTO extension_pairing_codes(code_hash, created_at, expires_at) "
            "VALUES (?, ?, ?)",
            (_digest(code), _stamp(current), _stamp(current + PAIRING_CODE_LIFETIME)),
        )
    return f"{code[:4]}-{code[4:]}"


def redeem_pairing_code(
    connection: sqlite3.Connection, code: str, origin: str, now: datetime | None = None
) -> str:
    """Exchange the active code for a token bound to the requesting extension."""
    if not is_extension_origin(origin):
        raise PairingError("Pairing requires a Chrome extension origin")
    current = _stamp(now)
    canonical = _normalize_code(code)
    connection.execute("BEGIN IMMEDIATE")
    try:
        active = connection.execute(
            "SELECT id, code_hash, failed_attempts FROM extension_pairing_codes "
            "WHERE redeemed_at IS NULL AND expires_at > ? ORDER BY id DESC LIMIT 1",
            (current,),
        ).fetchone()
        if active is None:
            raise PairingError("No pairing code is active; run jhc extension pair")
        if canonical is None or not secrets.compare_digest(
            _digest(canonical), str(active["code_hash"])
        ):
            failures = int(active["failed_attempts"]) + 1
            # Too many wrong guesses end the code, so it cannot be found by trial.
            connection.execute(
                "UPDATE extension_pairing_codes SET failed_attempts = ?, "
                "expires_at = CASE WHEN ? >= ? THEN ? ELSE expires_at END WHERE id = ?",
                (failures, failures, MAX_FAILED_ATTEMPTS, current, active["id"]),
            )
            connection.commit()
            raise PairingError("The pairing code is not valid")
        token = secrets.token_urlsafe(32)
        connection.execute(
            "UPDATE extension_pairing_codes SET redeemed_at = ? WHERE id = ?",
            (current, active["id"]),
        )
        # Pairing again replaces the extension's earlier token instead of adding one.
        connection.execute(
            "UPDATE extension_clients SET revoked_at = ? WHERE origin = ? AND revoked_at IS NULL",
            (current, origin),
        )
        connection.execute(
            "INSERT INTO extension_clients(origin, token_hash, created_at) VALUES (?, ?, ?)",
            (origin, _digest(token), current),
        )
        connection.commit()
    except BaseException:
        if connection.in_transaction:
            connection.rollback()
        raise
    return token


def find_extension_client(connection: sqlite3.Connection, token: str, origin: str) -> int | None:
    """Return the unrevoked client that paired this token from this origin, without writing."""
    if not is_extension_origin(origin) or not isinstance(token, str) or not token.isascii():
        return None
    if not 20 <= len(token) <= 100:
        return None
    row = connection.execute(
        "SELECT id, origin FROM extension_clients WHERE token_hash = ? AND revoked_at IS NULL",
        (_digest(token),),
    ).fetchone()
    if row is None or not secrets.compare_digest(str(row["origin"]), origin):
        return None
    return int(row["id"])


def record_extension_use(
    connection: sqlite3.Connection, client_id: int, now: datetime | None = None
) -> None:
    """Note when a paired extension last made a request."""
    with connection:
        connection.execute(
            "UPDATE extension_clients SET last_used_at = ? WHERE id = ?", (_stamp(now), client_id)
        )


def authorize_extension(
    connection: sqlite3.Connection, token: str, origin: str, now: datetime | None = None
) -> bool:
    """Accept an unrevoked token only from the extension origin that paired it."""
    client_id = find_extension_client(connection, token, origin)
    if client_id is None:
        return False
    record_extension_use(connection, client_id, now)
    return True


def list_extension_clients(connection: sqlite3.Connection) -> list[ExtensionClient]:
    """List paired extensions, including revoked ones, oldest first."""
    return [
        ExtensionClient(
            id=int(row["id"]),
            origin=str(row["origin"]),
            created_at=str(row["created_at"]),
            last_used_at=row["last_used_at"],
            revoked_at=row["revoked_at"],
        )
        for row in connection.execute(
            "SELECT id, origin, created_at, last_used_at, revoked_at "
            "FROM extension_clients ORDER BY id"
        )
    ]


def revoke_extension_token(
    connection: sqlite3.Connection, token: str, origin: str, now: datetime | None = None
) -> bool:
    """Revoke the paired extension that presents this token from its own origin."""
    if not authorize_extension(connection, token, origin, now):
        return False
    with connection:
        connection.execute(
            "UPDATE extension_clients SET revoked_at = ? WHERE token_hash = ?",
            (_stamp(now), _digest(token)),
        )
    return True


def revoke_extension_client(
    connection: sqlite3.Connection, client_id: int, now: datetime | None = None
) -> bool:
    """Revoke one paired extension; return False when it is unknown or already revoked."""
    with connection:
        cursor = connection.execute(
            "UPDATE extension_clients SET revoked_at = ? WHERE id = ? AND revoked_at IS NULL",
            (_stamp(now), client_id),
        )
    return cursor.rowcount == 1
