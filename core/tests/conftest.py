"""
Shared fixtures for the `connections` package test suite.

Test structure note (same constraint `connections/test_framework.py`
documents): subscribe-or-drop delivery means a receiver must already be
*subscribed* -- its `receive_message()` call already in flight -- before the
sender fires, or the message is dropped by design. Tests that need to prove
delivery either use `trigger_function` (arms the subscription, then fires the
trigger) or `receive_in_background` below (arms it on a thread, then the main
thread sends).
"""
from __future__ import annotations

import socket
import sys
import threading
from typing import Any, Callable

import pytest

# This suite's structures file; every test connection names it in `Structures`.
import core.tests._messages as messages  # noqa: F401
from core.connections.manager import ConnectionManager
from core.DDS import _idl_alias


# --------------------------------------------------------------------------- #
# Ports
# --------------------------------------------------------------------------- #
def _udp_can_bind(port: int) -> bool:
    """Whether UDP can bind `port` on 127.0.0.1. Windows reserves UDP port blocks
    (WinNAT/Hyper-V) that TCP does not see, so a free TCP port can still refuse UDP."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        try:
            sock.bind(("127.0.0.1", port))
        except OSError:
            return False
        return True


@pytest.fixture
def free_port() -> int:
    """One OS-assigned port on 127.0.0.1 that both TCP and UDP can bind, released
    before return so a connection under test can bind it. Small TOCTOU race in
    principle (something else could grab it between release and bind); acceptable
    for a local test suite, same trade-off `pytest`'s own `unused_tcp_port`
    recipe makes."""
    while True:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
            if _udp_can_bind(port):
                return port


@pytest.fixture
def free_ports() -> Callable[[int], list[int]]:
    """Factory for N free ports at once (each bindable by TCP and UDP), all held
    open together so the OS doesn't hand back the same ephemeral port twice."""
    def _make(count: int) -> list[int]:
        socks: list[socket.socket] = []
        ports: list[int] = []
        try:
            while len(ports) < count:
                sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                socks.append(sock)
                sock.bind(("127.0.0.1", 0))
                port = sock.getsockname()[1]
                if _udp_can_bind(port):
                    ports.append(port)
            return ports
        finally:
            for sock in socks:
                sock.close()
    return _make


# --------------------------------------------------------------------------- #
# ConnectionManager: guarantees absolute teardown even if a test fails
# mid-assertion, so one failing test can never leak a live socket/echo task
# into the next one.
# --------------------------------------------------------------------------- #
@pytest.fixture
def manager():
    mgr = ConnectionManager()
    try:
        yield mgr
    finally:
        mgr.shutdown_all()


# --------------------------------------------------------------------------- #
# Background receive_message() -- for tests proving delivery without a
# trigger_function (e.g. dispatch priority tests that must not themselves
# trigger the send).
# --------------------------------------------------------------------------- #
class Background:
    """Runs `connection.receive_message(...)` on a daemon thread and stores
    the (unit, message) result -- or the exception -- for the caller to
    collect after giving the subscription time to arm."""

    def __init__(self, connection: Any, opcode: int, unit_name: str | None, timeout: float):
        self.result: Any = None
        self.exception: BaseException | None = None
        self._done = threading.Event()
        self._thread = threading.Thread(
            target=self._run, args=(connection, opcode, unit_name, timeout), daemon=True
        )
        self._thread.start()

    def _run(self, connection, opcode, unit_name, timeout) -> None:
        try:
            self.result = connection.receive_message(opcode, unit_name, timeout=timeout)
        except BaseException as exc:  # noqa: BLE001 - surfaced to the test thread, not swallowed
            self.exception = exc
        finally:
            self._done.set()

    def join(self, timeout: float = 5.0) -> None:
        if not self._done.wait(timeout):
            raise TimeoutError("background receive_message() did not finish in time")
        if self.exception is not None:
            raise self.exception


@pytest.fixture
def receive_in_background():
    """Factory: `receive_in_background(connection, opcode, unit_name, timeout)`
    -> Background. Caller is responsible for giving it a brief head start
    (the subscription only exists once `receive_message` has actually run on
    the background thread) before sending."""
    return Background


def as_bytes(message: Any) -> bytes:
    """Text messages carry `data: list[int]`; tests compare against plain
    `bytes`."""
    return bytes(message.data)


# --------------------------------------------------------------------------- #
# IDL folder registry (core/DDS/_idl_alias.py)
# --------------------------------------------------------------------------- #
@pytest.fixture
def fresh_idl_registry():
    """An empty IDL folder registry with no bare aliases, restored afterwards,
    so a test may register a copy of the repo's IDL folder without clashing
    with the real one on its file names."""
    # Emptied in place: the validator holds `IDL_MODULES` by `from ... import`.
    packages, names = dict(_idl_alias._packages), dict(_idl_alias.IDL_MODULES)
    aliases = {bare: sys.modules.pop(bare) for bare in names if bare in sys.modules}
    _idl_alias._packages.clear()
    _idl_alias.IDL_MODULES.clear()
    yield
    for bare in _idl_alias.IDL_MODULES:
        sys.modules.pop(bare, None)
    _idl_alias._packages.clear()
    _idl_alias._packages.update(packages)
    _idl_alias.IDL_MODULES.clear()
    _idl_alias.IDL_MODULES.update(names)
    sys.modules.update(aliases)
