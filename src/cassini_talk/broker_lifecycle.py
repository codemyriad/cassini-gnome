# SPDX-License-Identifier: GPL-3.0-or-later
"""Client side of the browser service lifecycle (SPEC-CONTROL "Host and broker lifecycle").

The service that listens wins. A client keeps any live service and checks one
integer protocol; it never terminates a service that updates itself. Only a
service from before self-update (protocol < 3) may be asked, once and only
while idle, to close: that only goes up, so two installations settle (D-1406).
"""

import contextlib
import fcntl
import logging
import os
import socket
import stat
import struct
import threading
import time
from concurrent.futures import CancelledError

LOG = logging.getLogger(__name__)

# The app↔service protocol, independent of the extension wire version. 3: the
# service updates itself and refuses client shutdown requests.
PROTOCOL = 3
# The first protocol whose service updates itself. Fixed: a later client never
# asks a service at or above it to close, whatever either protocol becomes.
SELF_UPDATING = 3


class BrokerIncompatible(OSError):
    """A live browser service speaks another app↔service protocol (brokerStale).

    The client reports this and leaves the service and its endpoint running.
    """

    def __init__(self, protocol):
        super().__init__(f"The running browser service speaks protocol {protocol!r}, not {PROTOCOL}")
        self.protocol = protocol


def compatible(protocol):
    return type(protocol) is int and protocol == PROTOCOL


def check(protocol):
    if not compatible(protocol):
        raise BrokerIncompatible(protocol)


@contextlib.contextmanager
def handover(path, cancelled=None, *, clock=None):
    """Serialize clients across election, a one-time legacy retirement and readiness."""
    now = clock or time.monotonic
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if path.parent.stat().st_uid != os.getuid() or path.parent.stat().st_mode & 0o077:
        raise PermissionError("Browser service directory must be private to this user")
    descriptor = os.open(
        path.with_suffix(".startup.lock"), os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600
    )
    try:
        if os.fstat(descriptor).st_uid != os.getuid() or not stat.S_ISREG(os.fstat(descriptor).st_mode):
            raise PermissionError("Browser startup lock must be an owned regular file")
        deadline = now() + 15
        while True:
            if cancelled is not None and cancelled.is_set():
                raise CancelledError()
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if now() >= deadline:
                    raise TimeoutError("Browser service handover is still in progress") from None
                (cancelled or threading.Event()).wait(0.025)
        yield
    finally:
        os.close(descriptor)


def busy(status):
    if status.get("brokerBusy") is True:
        return True
    states, meetings = status.get("statuses"), status.get("meetings", [])
    if not isinstance(states, list) or not isinstance(meetings, list):
        return True  # No evidence that this process is idle.
    return any(
        not isinstance(row, dict)
        or row.get("recording")
        or row.get("stopping")
        or row.get("starting")
        or row.get("busy")
        or row.get("browserRecording")
        or row.get("phase") in ("starting", "recording", "saving")
        for row in [*states, *meetings]
    )


def inspect(connection):
    from .browser_service import read_packet, send_packet

    credentials = struct.unpack("3i", connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
    with connection.makefile("rwb") as stream:
        send_packet(stream, dict(role="app", action="status"))
        value = read_packet(stream)
    if not isinstance(value, dict) or value.get("error"):
        raise OSError("Browser service did not report its status")
    return value, credentials


def _released(path, cancelled, *, clock=None):
    now = clock or time.monotonic
    deadline = now() + 5
    from .installed_build import _open_regular

    try:
        lock = _open_regular(path.with_suffix(".lock"))
    except FileNotFoundError:
        return  # No lock inode exists for a previous listener.
    with lock:
        if os.fstat(lock.fileno()).st_uid != os.getuid():
            raise PermissionError("Browser service lock belongs to another user")
        while True:
            if cancelled is not None and cancelled.is_set():
                raise CancelledError()
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                if now() >= deadline:
                    raise TimeoutError("The older browser service has not finished closing") from None
                # A filesystem lock has no notification fd. Bound this worker
                # wait, and let a cancelled watcher interrupt it immediately.
                (cancelled or threading.Event()).wait(0.025)
            else:
                fcntl.flock(lock, fcntl.LOCK_UN)
                return


def _wait_released(path, cancelled, clock):
    if clock is None:
        return _released(path, cancelled)
    return _released(path, cancelled, clock=clock)


def incumbent(connection, path, *, cancelled=None, clock=None):
    """The listening service's status to keep it (compatible or not), or None: it closed and released its lock.

    A client never terminates a service that updates itself (protocol >= 3),
    whatever its build or installation. A pre-3 service cannot update itself:
    while idle it is asked to close once, by its own shutdown request, which
    it rechecks under its lock. A pre-3 service without that request (before
    2026-11-06) is kept and reported incompatible until it exits on its own.
    A status that did not arrive in time is {}: alive, protocol unknown.
    """
    from .browser_service import request

    try:
        status, _credentials = inspect(connection)
    except TimeoutError:
        # A listener that accepted but did not answer in time is alive, only
        # slow (a recording under load): no evidence that it is closing or
        # idle, so it keeps its lock and must never be waited out (D-1281).
        LOG.warning("Browser service did not answer its status in time; keeping it")
        return {}
    except OSError:
        _wait_released(path, cancelled, clock)  # EOF or reset: it is closing.
        return None
    protocol = status.get("protocol")
    if type(protocol) is int and protocol >= SELF_UPDATING:
        return status
    if busy(status) or status.get("idleShutdown") is not True:
        return status  # Active audio is never interrupted; the next client asks again once idle.
    if cancelled is not None and cancelled.is_set():
        raise CancelledError()
    try:
        result = request("shutdown", path=path, identity=status.get("identity"))
    except OSError:
        _wait_released(path, cancelled, clock)
        return None
    if result.get("shutdown") is not True:
        return status  # A capture started, or a different service took over.
    LOG.info("Browser service protocol %s cannot update itself; it closed while idle", protocol)
    _wait_released(path, cancelled, clock)
    return None
