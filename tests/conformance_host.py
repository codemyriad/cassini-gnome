#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Isolated stdio host for the upstream recording conformance runner (SPEC.md).

The product's native host is a thin relay to the browser service (D-1441), so
this test-only host speaks the native wire to the service's session writer
(recording_session.BrowserHost) directly. The runner gives every case a
private test Library in CASSINI_LIBRARY_DIR and stops the run if a meeting
lands anywhere else, so there is no default.
"""

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from cassini_talk.recording_session import BrowserHost, ProtocolError, read_message, write_message  # noqa: E402


def main(directory, incoming=None, outgoing=None):
    incoming = incoming or sys.stdin.buffer
    outgoing = outgoing or sys.stdout.buffer
    host = BrowserHost(directory)
    try:
        while (message := read_message(incoming)) is not None:
            write_message(outgoing, host.handle(message))
        host.close()
        return 0
    except Exception as error:
        code = error.code if isinstance(error, ProtocolError) else "io" if isinstance(error, OSError) else "state"
        try:
            host.close(str(error), problem_kind="io" if code == "io" else "capture")
        except Exception as cleanup_error:
            print(f"Failed to finalize partial recording: {cleanup_error}", file=sys.stderr)
        write_message(outgoing, {"type": "error", "code": code, "message": str(error)})
        return 1


if __name__ == "__main__":
    sys.exit(main(os.environ["CASSINI_LIBRARY_DIR"]))
