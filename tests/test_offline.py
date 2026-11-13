"""Check that ordinary tests cannot accidentally open network sockets."""

import socket

import pytest
from pytest_socket import SocketBlockedError


def test_network_is_disabled() -> None:
    """Reject a socket before any external communication can occur."""
    with pytest.raises(SocketBlockedError):
        socket.socket()
