# SPDX-License-Identifier: GPL-3.0-or-later
"""Diagnose GTK stalls without depending on a responsive GTK main thread."""

import faulthandler
import logging
import os
import resource
import signal
import sys
import threading
import time

LOG = logging.getLogger(__name__)

POLL_S = 0.05
STALL_S = 0.25
# D-1437: a watchdog wake-up later than 2.5 poll periods means this thread was
# itself held off (CPU contention, the GIL, a process pause). Give the main
# context one more beat before blaming it. This guard sat at STALL_S, so a
# 200-250 ms scheduling pause plus up to 50 ms of heartbeat age read as a stall.
WATCH_GAP_S = 0.125
MAX_FRAMES = 40
_GI_DIR = os.sep + "gi" + os.sep
_GI_LOOPS = ("Gio.py", "GLib.py")  # Gio.Application.run, GLib.MainLoop.run


def _idle_executor_worker(frame):
    """A ThreadPoolExecutor worker parked on its empty work queue (work_queue.get is C)."""
    code = frame.f_code
    return code.co_name == "_worker" and code.co_filename.endswith(os.path.join("concurrent", "futures", "thread.py"))


def _stack(frame):
    lines = []
    while frame is not None and len(lines) < MAX_FRAMES:
        lines.append(f'  File "{frame.f_code.co_filename}", line {frame.f_lineno} in {frame.f_code.co_name}')
        frame = frame.f_back
    if frame is not None:
        lines.append("  ...")
    return lines


def main_attribution(frame):
    """Which Python callback the main thread runs, outermost first below Gio.Application.run."""
    frames = []
    while frame is not None:
        frames.append(frame)
        frame = frame.f_back
    frames.reverse()  # Outermost first.
    run = max(
        (
            i
            for i, f in enumerate(frames)
            if f.f_code.co_name == "run"
            and _GI_DIR in f.f_code.co_filename
            and os.path.basename(f.f_code.co_filename) in _GI_LOOPS
        ),
        default=None,
    )
    if run is None:
        return None
    if run == len(frames) - 1:
        return "no Python callback (C code in the GLib main loop: GTK, GStreamer, or waiting for the GIL)"
    entry = frames[run + 1]
    return f"in callback {entry.f_code.co_name} ({entry.f_code.co_filename}:{entry.f_lineno})"


def dump_threads(stream=None, *, skip=None):
    """A stall dump: the main thread first, busy threads in full, idle pool workers on one line."""
    stream = stream or sys.stderr
    frames = sys._current_frames()
    names = {thread.ident: thread.name for thread in threading.enumerate()}
    main = threading.main_thread().ident
    out = []
    idle = []
    for ident in sorted(frames, key=lambda i: (i != main, names.get(i, ""), i)):
        if ident == skip:
            continue
        frame = frames[ident]
        name = names.get(ident, "?")
        if ident != main and _idle_executor_worker(frame):
            idle.append(name)
            continue
        out.append(f"Thread 0x{ident:016x} [{name}]{' (main)' if ident == main else ''} (most recent call first):")
        out.extend(_stack(frame))
        out.append("")
    if idle:
        out.append(f"Idle executor workers ({len(idle)}): {', '.join(sorted(idle))}")
    stream.write("\n".join(out) + "\n")
    stream.flush()


class MainLoopWatchdog:
    def __init__(self, *, armed=True):
        self._lock = threading.Lock()
        self._stopped = threading.Event()
        self._heartbeat = None
        self._source = 0
        self._thread = None
        # SIGUSR1 provides an on-demand dump even before the stall threshold.
        faulthandler.register(signal.SIGUSR1, all_threads=True)
        if armed:
            self.arm()

    def arm(self):
        from gi.repository import GLib

        with self._lock:
            if self._stopped.is_set() or self._thread is not None:
                return False
            self._heartbeat = None
            self._source = GLib.timeout_add(int(POLL_S * 1000), self._beat)
            self._thread = threading.Thread(target=self._watch, name="ct-watchdog", daemon=True)
            self._thread.start()
            return True

    def _beat(self):
        self._heartbeat = (time.monotonic(), resource.getrusage(resource.RUSAGE_SELF).ru_majflt)
        return not self._stopped.is_set()

    def _watch(self):
        reported = None
        reported_faults = 0
        last_check = time.monotonic()
        while not self._stopped.wait(POLL_S):
            heartbeat = self._heartbeat
            now = time.monotonic()
            watch_gap = now - last_check
            last_check = now
            if heartbeat is None:
                continue  # The main context has not started dispatching yet.
            stamp, faults = heartbeat
            if reported is not None and stamp != reported:
                LOG.warning(
                    "main loop recovered after %.0f ms; major faults since stall: %d",
                    (stamp - reported) * 1000,
                    resource.getrusage(resource.RUSAGE_SELF).ru_majflt - reported_faults,
                )
                reported = None
            if watch_gap > WATCH_GAP_S:
                # The watchdog thread itself was paused or unscheduled (SIGSTOP,
                # cgroup freeze, host stall, CPU or GIL contention). Give the main
                # context one beat cycle to dispatch before blaming it.
                continue
            elapsed = now - stamp
            if elapsed > STALL_S and reported is None:
                reported, reported_faults = stamp, faults
                main = sys._current_frames().get(threading.main_thread().ident)
                attribution = main_attribution(main) if main is not None else None
                LOG.warning(
                    "main loop stalled %.0f ms (watchdog gap %.0f ms); major-fault delta: %d; main thread: %s",
                    elapsed * 1000,
                    watch_gap * 1000,
                    resource.getrusage(resource.RUSAGE_SELF).ru_majflt - faults,
                    attribution or "no GLib main loop on stack",
                )
                dump_threads(skip=threading.get_ident())

    def close(self):
        from gi.repository import GLib

        with self._lock:
            self._stopped.set()
            source, self._source = self._source, 0
        if source:
            GLib.source_remove(source)
        faulthandler.unregister(signal.SIGUSR1)
