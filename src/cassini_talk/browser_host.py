# SPDX-License-Identifier: GPL-3.0-or-later
"""Thin native messaging host: a frame relay between Chrome and the browser service.

Standard library only, never a cassini_talk import: any host build works with
any app build (D-1441). It never starts, stops or judges the service. It sends
one JSON line naming its role, then relays frames unchanged in both directions
at once: each native messaging frame from Chrome becomes one line on the
service socket, and each line back one frame (Chrome's JSON never contains a
raw newline). The extension keeps several audio packets in flight per source,
so acknowledgements are windowed, never one round trip per chunk.
"""

import contextlib
import json
import os
import socket
import struct
import sys
import threading
from pathlib import Path

FLATPAK_IDS = ("io.codemyriad.CassiniTalk", "io.codemyriad.CassiniTalk.Devel")
NOT_RUNNING = {"type": "error", "code": "state", "scope": "command", "message": "Cassini is not running."}


def service_path():
    """browser_wire.service_path(), repeated here so the host imports nothing."""
    runtime = os.environ.get("XDG_RUNTIME_DIR")
    parent = Path(runtime) if runtime else Path("/tmp") / f"cassini-{os.getuid()}"
    if runtime and os.environ.get("FLATPAK_ID") in FLATPAK_IDS:
        parent = parent / "app" / os.environ["FLATPAK_ID"]
    return parent / "cassini" / "browser-v2.sock"


def _read_exact(fd, size):
    data = b""
    while len(data) < size and (chunk := os.read(fd, size - len(data))):
        data += chunk
    return data


def _write_all(fd, data):
    while data:
        data = data[os.write(fd, data) :]


def _from_chrome(incoming, connection, done):
    try:
        while len(header := _read_exact(incoming, 4)) == 4:
            (size,) = struct.unpack("=I", header)
            payload = _read_exact(incoming, size)
            if len(payload) != size:
                break
            connection.sendall(payload + b"\n")
    except OSError:
        pass
    finally:
        done.set()


def _to_chrome(stream, outgoing, done):
    try:
        while (line := stream.readline()).endswith(b"\n"):
            _write_all(outgoing, struct.pack("=I", len(line) - 1) + line[:-1])
    except OSError:
        pass
    finally:
        done.set()


def relay(role, *, path=None, stdin=None, stdout=None, refuse=None):
    """Relay until either side closes (Chrome reads nothing after closing its
    port). With no service, answer `refuse` (if any)
    to Chrome's first frame, so its request fails at once instead of hanging.
    CASSINI_CONTROL_SOCKET (conformance) names a test endpoint that takes the
    frames without the role line."""
    incoming = sys.stdin.fileno() if stdin is None else stdin
    outgoing = sys.stdout.fileno() if stdout is None else stdout
    override = os.environ.get("CASSINI_CONTROL_SOCKET")
    connection = socket.socket(socket.AF_UNIX)
    try:
        connection.connect(str(path or override or service_path()))
    except (FileNotFoundError, ConnectionRefusedError):
        connection.close()
        if refuse is not None and len(header := _read_exact(incoming, 4)) == 4:
            _read_exact(incoming, struct.unpack("=I", header)[0])
            data = json.dumps(refuse).encode()
            _write_all(outgoing, struct.pack("=I", len(data)) + data)
        return 0
    with connection, connection.makefile("rb") as stream:
        if not override:
            connection.sendall(json.dumps(role).encode() + b"\n")
        done = threading.Event()
        for target, args in ((_from_chrome, (incoming, connection)), (_to_chrome, (stream, outgoing))):
            threading.Thread(target=target, args=(*args, done), daemon=True).start()
        done.wait()
        with contextlib.suppress(OSError):
            connection.shutdown(socket.SHUT_RDWR)
    return 0


def main(**_ignored):
    return relay({"role": "audio"}, refuse=NOT_RUNNING)


if __name__ == "__main__":
    sys.exit(main())
