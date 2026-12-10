# SPDX-License-Identifier: GPL-3.0-or-later
"""Cross-process priority for speech workers over disposable search inference."""

import fcntl
import os
from contextlib import ExitStack, contextmanager
from pathlib import Path


def _lock(stack, name, mode):
    directory = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "cassini"
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(directory / name, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    stack.callback(os.close, fd)
    fcntl.flock(fd, mode)


@contextmanager
def speech_priority():
    with ExitStack() as stack:
        # Announce intent before waiting for a running embedding to yield.
        _lock(stack, "speech.intent", fcntl.LOCK_SH)
        _lock(stack, "inference.lock", fcntl.LOCK_SH)
        yield


def suspended():
    try:
        with ExitStack() as stack:
            _lock(stack, "speech.intent", fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    # PSI full stalls and the kernel's hot/critical thermal trip points.
    try:
        full = Path("/proc/pressure/memory").read_text().splitlines()[-1].split()
        if full[0] == "full" and float(full[1].removeprefix("avg10=")) >= 1:
            return True
    except (OSError, ValueError, IndexError):
        pass
    for zone in Path("/sys/class/thermal").glob("thermal_zone*"):
        try:
            temp = int((zone / "temp").read_text())
            for trip in zone.glob("trip_point_*_type"):
                if trip.read_text().strip() in {"hot", "critical"} and temp >= int(
                    trip.with_name(trip.name[:-4] + "temp").read_text()
                ):
                    return True
        except (OSError, ValueError):
            continue
    return False


@contextmanager
def embedding_slot():
    with ExitStack() as stack:
        _lock(stack, "inference.lock", fcntl.LOCK_EX | fcntl.LOCK_NB)
        if suspended():
            raise BlockingIOError("Speech or resource pressure")
        yield
