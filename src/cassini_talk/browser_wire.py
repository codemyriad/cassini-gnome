# SPDX-License-Identifier: GPL-3.0-or-later
"""The browser service's socket: its path, packet framing, and client helpers.

The Unix socket is private to this user. App connections speak JSON lines; the
two native hosts send one JSON line naming their role, then relay Chrome's
native messaging frames byte for byte (browser_host.py).
"""

import json
import os
import socket
import sys
import time
from concurrent.futures import CancelledError
from pathlib import Path

MAX_PACKET = 512 * 1024


def service_path():
    runtime = os.environ.get("XDG_RUNTIME_DIR")
    parent = Path(runtime) if runtime else Path("/tmp") / f"cassini-{os.getuid()}"
    application = os.environ.get("FLATPAK_ID")
    if runtime and application in {"io.codemyriad.CassiniTalk", "io.codemyriad.CassiniTalk.Devel"}:
        # Shared by separate native-host/UI sandboxes of this deployment, but
        # distinct from native Cassini and the other Flatpak application ID.
        parent = parent / "app" / application
    return parent / "cassini" / "browser-v2.sock"


def read_packet(stream):
    line = stream.readline(MAX_PACKET + 1)
    if not line:
        return None
    if len(line) > MAX_PACKET or not line.endswith(b"\n"):
        raise ValueError("Invalid control packet size")
    value = json.loads(line)
    if not isinstance(value, dict):
        raise ValueError("Expected a control object")
    return value


def encode_packet(value):
    data = json.dumps(value, allow_nan=False).encode() + b"\n"
    if len(data) > MAX_PACKET:
        raise ValueError("Control packet is too large")
    return data


def send_packet(stream, value):
    stream.write(encode_packet(value))
    stream.flush()


def connect(path=None, *, timeout=30):
    connection = socket.socket(socket.AF_UNIX)
    connection.settimeout(timeout)
    connection.connect(str(path or service_path()))
    return connection


# A connect that finds no broker: its socket is gone (one that exits unlinks
# it) or nothing listens on it (one that crashed left it behind). A broker that
# listens, however stuck, never refuses: a full backlog fails with EAGAIN.
BROKER_ABSENT = (FileNotFoundError, ConnectionRefusedError)


def ensure_service(path=None, *, cancelled=None, absent=None, clock=None):
    from .broker_lifecycle import handover

    target = Path(path or service_path())
    guard = handover(target, cancelled) if clock is None else handover(target, cancelled, clock=clock)
    with guard:
        if clock is None:
            return _ensure_service(target, cancelled=cancelled, absent=absent)
        return _ensure_service(target, cancelled=cancelled, absent=absent, clock=clock)


def _ensure_service(path=None, *, cancelled=None, absent=None, clock=None):
    """The broker's socket, spawning a broker if none answers. absent(error),
    if given, hears at once that the first connect found no broker
    (BROKER_ABSENT), before the spawn and its wait of up to 5 s: an exiting
    broker still holds its lock while it stops its captures, so the new one
    may not take over within it.

    The listening service wins, whatever its build or installation (D-1406):
    one that speaks another protocol raises BrokerIncompatible and keeps
    running. A status that did not arrive in time keeps it without a verdict."""
    from .broker_lifecycle import check, incumbent

    target = Path(path or service_path())
    try:
        with connect(target, timeout=0.5) as connection:
            status = (
                incumbent(connection, target, cancelled=cancelled)
                if clock is None
                else incumbent(connection, target, cancelled=cancelled, clock=clock)
            )
    except BROKER_ABSENT as error:
        if absent is not None:
            absent(error)
    except TimeoutError:
        raise  # Never report a dead socket as ready after a handover timeout.
    except (OSError, ValueError):
        return target
    else:
        if status is not None:
            if status:
                check(status.get("protocol"))
            return target
    from .broker_lifecycle import _released

    if clock is None:
        _released(target, cancelled)
    else:
        _released(target, cancelled, clock=clock)
    if cancelled is not None and cancelled.is_set():
        raise CancelledError()
    # A filesystem lock in serve() elects one process if browser and app start together.
    env = dict(os.environ)
    env["PYTHONPATH"] = str(Path(__file__).resolve().parents[1])
    command = [sys.executable, "-m", "cassini_talk.browser_service", "--serve", str(target)]
    if os.environ.get("FLATPAK_ID") in {"io.codemyriad.CassiniTalk", "io.codemyriad.CassiniTalk.Devel"}:
        from .flatpak_bridge import broker_command

        command = broker_command(target)
    from .broker_logging import launch

    launch(command, env=env)
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        if cancelled is not None and cancelled.is_set():
            raise CancelledError()
        try:
            connection = connect(target, timeout=0.5)
            connection.close()
            return target
        except OSError:
            time.sleep(0.05)
    raise OSError("Could not start the browser connection service")


def request(action="status", *, path=None, **values):
    with connect(path) as connection, connection.makefile("rwb") as stream:
        send_packet(stream, dict(role="app", action=action, **values))
        response = read_packet(stream)
        if response is None:
            raise OSError("Browser connection service closed")
        if response.get("error"):
            raise ValueError(response["error"])
        return response
