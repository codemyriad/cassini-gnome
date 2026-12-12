# SPDX-License-Identifier: GPL-3.0-or-later
"""Thin native messaging host for the companion's control link (see browser_host)."""

import os
import re
import sys
from pathlib import Path

from .browser_host import FLATPAK_IDS, relay

BROWSERS = {
    "chrome": "Chrome",
    "google-chrome": "Chrome",
    "google-chrome-stable": "Chrome",
    "chromium": "Chromium",
    "chromium-browser": "Chromium",
    "brave": "Brave",
    "brave-browser": "Brave",
    "msedge": "Edge",
    "microsoft-edge": "Edge",
}


def parent_browser_info():
    """The browser that launched this host, and its process instance (pid and
    kernel start tick), so a control reconnect keeps the same browser's tabs.
    A local hint on the private socket only, never part of the shared protocol."""
    if os.environ.get("FLATPAK_ID") in FLATPAK_IDS:
        # The host-side launcher sees Chromium's real PID; the sandbox cannot.
        name = os.environ.get("CASSINI_HOST_BROWSER_NAME")
        instance = os.environ.get("CASSINI_HOST_BROWSER_INSTANCE", "")
        if name in set(BROWSERS.values()) and re.fullmatch(r"[0-9]{1,20}:[0-9]{1,30}", instance):
            return dict(browserName=name, browserInstance=instance)
    pid = os.getppid()
    for _ in range(5):
        if pid <= 1:
            break
        try:
            executable = Path(f"/proc/{pid}/exe").readlink().name.lower()
            if executable in BROWSERS:
                start = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[19]
                return dict(browserName=BROWSERS[executable], browserInstance=f"{pid}:{start}")
            status = Path(f"/proc/{pid}/status").read_text()
            pid = int(next(line.split()[1] for line in status.splitlines() if line.startswith("PPid:")))
        except (OSError, ValueError, StopIteration, IndexError):
            break
    return dict(browserName=None, browserInstance=None)


def main(*, path=None, stdin=None, stdout=None):
    # No service: nothing to control. The companion retries with its backoff.
    return relay({"role": "extension", **parent_browser_info()}, path=path, stdin=stdin, stdout=stdout)


if __name__ == "__main__":
    sys.exit(main())
