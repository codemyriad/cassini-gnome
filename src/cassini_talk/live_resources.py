# SPDX-License-Identifier: GPL-3.0-or-later
"""D-1283: whether the computer has room to transcribe while it records.

Transcribing while recording (D111) is a convenience: it must never cost the
call, the capture or the desktop anything. The recognition child already runs
niced with bounded threads (speech_threads); this gate decides whether it runs
at all. It looks at how busy everything *else* is, so the follower's own
recognition never pauses itself:

    free CPUs = available CPUs × (1 − busy share without the recognition child)

and at MemAvailable. Hysteresis keeps it from flapping: it pauses only after
two busy samples in a row (or at once when memory is tight) and resumes only
with clearly more room than it paused at. Paused, capture is untouched; the
audio stays on disk and Stop's normal transcription finishes the meeting.

Pure and gi-free. The probe and the clock are injected, so tests decide every
sample (D88: no wall-clock assertions).
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from pathlib import Path

LOG = logging.getLogger(__name__)

# Fewer logical CPUs than this never transcribe while recording: the model alone
# would take most of the machine away from the call.
MIN_CPUS = 4
# Free CPUs (not counting the recognition child) below which recognition pauses,
# and at or above which it may run again.
PAUSE_FREE_CPUS = 2.0
RESUME_FREE_CPUS = 3.0
# MemAvailable below which recognition pauses, and at or above which it may run.
PAUSE_MEMORY = 768 * 1024 * 1024
RESUME_MEMORY = 1536 * 1024 * 1024
# Consecutive busy samples before a pause, and good samples before a resume.
PAUSE_AFTER = 2
RESUME_AFTER = 2
# Seconds between samples.
INTERVAL = 2.0


@dataclass(frozen=True)
class Sample:
    """Cumulative CPU time (clock ticks) and available memory at one instant."""

    total: int
    idle: int
    worker: int = 0
    worker_pid: int | None = None
    memory_available: int | None = None


def _proc_stat(proc: Path) -> tuple[int, int] | None:
    try:
        with open(proc / "stat", encoding="ascii") as stream:
            fields = stream.readline().split()
    except (OSError, ValueError):
        return None
    if not fields or fields[0] != "cpu":
        return None
    try:
        # user nice system idle iowait irq softirq steal; guest time is already in user/nice.
        values = [int(value) for value in fields[1:9]]
    except ValueError:
        return None
    if len(values) < 5:
        return None
    return sum(values), values[3] + values[4]


def _worker_ticks(proc: Path, pid: int | None) -> int:
    if pid is None:
        return 0
    try:
        raw = (proc / str(int(pid)) / "stat").read_text(encoding="utf-8", errors="replace")
        # The command name may contain spaces or parentheses; fields follow the last ")".
        fields = raw[raw.rindex(")") + 2 :].split()
        # utime and stime are fields 14 and 15 of the whole line (11 and 12 after the name).
        return int(fields[11]) + int(fields[12])
    except (OSError, ValueError, IndexError):
        return 0


def _memory_available(proc: Path) -> int | None:
    try:
        with open(proc / "meminfo", encoding="ascii") as stream:
            for line in stream:
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        return None
    return None


def read_sample(worker_pid: int | None = None, *, proc: Path = Path("/proc")) -> Sample | None:
    """One sample from procfs, or None when the system does not offer one."""
    stat = _proc_stat(proc)
    if stat is None:
        return None
    total, idle = stat
    return Sample(
        total=total,
        idle=idle,
        worker=_worker_ticks(proc, worker_pid),
        worker_pid=worker_pid,
        memory_available=_memory_available(proc),
    )


def free_cpus(previous: Sample, current: Sample, cpus: int) -> float | None:
    """CPUs left by everything but the recognition child between two samples, or None."""
    elapsed = current.total - previous.total
    if elapsed <= 0:
        return None
    if previous.worker_pid != current.worker_pid:
        # The child started or changed in between: its time is not comparable.
        return None
    busy = elapsed - max(0, current.idle - previous.idle) - max(0, current.worker - previous.worker)
    busy = min(max(busy, 0), elapsed)
    return cpus * (1.0 - busy / elapsed)


class LiveTranscriptionGate:
    """Allow, defer or pause recognition while recording; thread-confined to the follower thread."""

    def __init__(self, *, probe=read_sample, cpus=None, clock=time.monotonic, interval=INTERVAL):
        if cpus is None:
            from .speech_threads import available_cpus

            cpus = available_cpus()
        self.cpus = max(1, int(cpus))
        self.probe = probe
        self.clock = clock
        self.interval = float(interval)
        self.reset()

    def reset(self) -> None:
        """Start over for a new recording: recognition waits for room again."""
        self.allowed = False
        self._previous: Sample | None = None
        self._checked_at: float | None = None
        self._busy = 0
        self._good = 0
        self._ever_allowed = False

    def observe(self, free: float | None, memory: int | None) -> bool:
        """Advance the decision with one observation; returns whether recognition may run."""
        if self.cpus < MIN_CPUS:
            self.allowed = False
            return False
        memory_tight = memory is not None and memory < PAUSE_MEMORY
        if self.allowed:
            if memory_tight:
                self._busy = PAUSE_AFTER
            elif free is not None and free < PAUSE_FREE_CPUS:
                self._busy += 1
            elif free is not None:
                self._busy = 0
            if self._busy >= PAUSE_AFTER:
                self.allowed = False
                self._busy = self._good = 0
                LOG.info("Transcribing while recording paused: the computer is busy (free CPUs %s)", free)
            return self.allowed
        roomy = free is not None and free >= RESUME_FREE_CPUS and (memory is None or memory >= RESUME_MEMORY)
        self._good = self._good + 1 if roomy else 0
        # The first start needs one good sample; a resume after a pause needs RESUME_AFTER.
        if self._good >= (RESUME_AFTER if self._ever_allowed else 1):
            self.allowed = self._ever_allowed = True
            self._busy = self._good = 0
            LOG.info("Transcribing while recording: running (free CPUs %.1f)", free)
        return self.allowed

    def check(self, worker_pid: int | None = None) -> bool:
        """Sample at most once per interval and return the current decision."""
        now = self.clock()
        if self._checked_at is not None and now - self._checked_at < self.interval:
            return self.allowed
        self._checked_at = now
        try:
            sample = self.probe(worker_pid)
        except Exception:
            LOG.debug("Resource probe failed", exc_info=True)
            sample = None
        if sample is None:
            # No way to tell: keep a running follower, never start one blind.
            return self.allowed
        previous, self._previous = self._previous, sample
        free = free_cpus(previous, sample, self.cpus) if previous is not None else None
        return self.observe(free, sample.memory_available)

    def wait(self, event) -> bool:
        """Wait one interval for *event* (the follower's stop event); True when it was set."""
        return event.wait(self.interval)
