# SPDX-License-Identifier: GPL-3.0-or-later
"""Whether a browser holds a microphone and an output stream (Linux fallback, D-1441).

The calls-v2 policy (call_policy.py) starts the PipeWire fallback once the
browser has held both for FALLBACK_START_MS, and ends it once it has held
neither for FALLBACK_END_MS. Only the end timer uses the estimated call playback. It
listens to the sound server's events (`pactl subscribe`, which PipeWire's pulse
server answers) and lists streams only when a stream appears, changes or goes:
no polling. It reads stream ownership, never audio or media titles.
"""

import contextlib
import json
import logging
import os
import subprocess
import threading
import time

from .call_policy import FALLBACK_START_MS

LOG = logging.getLogger(__name__)
BROWSER_BINARIES = frozenset(
    (
        "chrome",
        "google-chrome",
        "google-chrome-stable",
        "chromium",
        "chromium-browser",
        "brave",
        "brave-browser",
        "msedge",
        "microsoft-edge",
        "microsoft-edge-stable",
        "vivaldi-bin",
        "opera",
    )
)
BROWSER_NAMES = ("chrom", "brave", "edge", "vivaldi", "opera")
SETTLE_S = 0.1


def _browser(properties):
    binary = str(properties.get("application.process.binary", "")).lower()
    if binary in BROWSER_BINARIES:
        return True
    name = str(properties.get("application.name", "")).lower()
    return any(word in name for word in BROWSER_NAMES)


def _streams(source_outputs, sink_inputs, *, own_pid=None):
    """Browser stream indices from `pactl --format=json list source-outputs|sink-inputs`."""
    own = str(os.getpid() if own_pid is None else own_pid)

    def held(streams, *, capture):
        for stream in streams if isinstance(streams, list) else ():
            properties = stream.get("properties", {}) if isinstance(stream, dict) else {}
            if not isinstance(properties, dict) or str(properties.get("application.process.id")) == own:
                continue
            if capture and str(properties.get("stream.monitor", "")).lower() == "true":
                continue  # Recording another stream's sound is not a microphone.
            if _browser(properties):
                yield str(stream.get("index", properties.get("object.serial", "unknown")))

    return bool(set(held(source_outputs, capture=True))), set(held(sink_inputs, capture=False))


def browser_streams(source_outputs, sink_inputs, *, own_pid=None):
    mic, outputs = _streams(source_outputs, sink_inputs, own_pid=own_pid)
    return mic, bool(outputs)


class _CallStreams:
    """Estimate call playback without changing the raw browser stream facts.

    Pulse exposes no tab id. Prefer playback opened near mic acquisition.
    Follow short handoffs in either order, even while the user is muted.
    """

    WINDOW = FALLBACK_START_MS / 1000
    JOIN_TIMEOUT = 10.0

    def __init__(self):
        self.opened = {}
        self.outputs = set()
        self.started = None
        self.lost = None
        self.mic = False

    def update(self, sources, sinks, now):
        mic, outputs = _streams(sources, sinks)
        new = outputs - self.opened.keys()
        self.opened = {key: self.opened.get(key, now) for key in outputs}
        if self.lost is not None and now - self.lost > self.WINDOW and not (self.mic and mic):
            self.started = self.lost = None
        self.mic = mic

        if self.started is None:
            if mic:
                self.started = now
                recent = {key for key, at in self.opened.items() if at >= now - self.WINDOW}
                self.outputs = recent or outputs
        elif self.outputs:
            self.outputs.intersection_update(outputs)
            if not self.outputs:
                # The replacement can open just before the old sink disappears.
                self.outputs = {key for key, at in self.opened.items() if at >= now - self.WINDOW}
                if not self.outputs:
                    self.lost = now
            elif new and mic and now <= self.started + self.JOIN_TIMEOUT:
                recent = {key for key in self.outputs if self.opened[key] >= self.started - self.WINDOW}
                if not recent or now <= self.started + self.WINDOW:
                    self.outputs = recent | new
        elif new and (mic or self.lost is not None):
            # First audio, or a replacement just after the old sink closed.
            self.outputs = new
            self.lost = None
        elif not mic and self.lost is None:
            self.started = None
        return mic, bool(outputs), bool(self.outputs)


def _pactl_list(kind, run):
    result = run(["pactl", "--format=json", "list", kind], capture_output=True, text=True, timeout=2, check=False)
    if result.returncode != 0:
        raise OSError(result.stderr.strip() or f"pactl list {kind} failed")
    return json.loads(result.stdout or "[]")


class PipeWireWatch:
    """Report changes in browser mic, all playback and likely call playback."""

    def __init__(self, changed, *, run=subprocess.run, popen=subprocess.Popen):
        self.changed = changed
        self.run, self.popen = run, popen
        self.state = (False, False, False)
        self.closed = threading.Event()
        self.process = None
        self._dirty = threading.Event()
        threading.Thread(target=self._events, daemon=True, name="ct-pw-events").start()
        threading.Thread(target=self._lists, daemon=True, name="ct-pw-lists").start()

    def _events(self):
        try:
            self.process = self.popen(
                ["pactl", "subscribe"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True
            )
        except OSError as error:
            LOG.info("No sound server events, so no browser fallback: %s", error)
            return
        self._dirty.set()
        for line in self.process.stdout:
            if self.closed.is_set():
                break
            if "source-output" in line or "sink-input" in line:
                self._dirty.set()
        if not self.closed.is_set():
            LOG.info("Sound server events ended; the browser fallback stops watching")
            self._report(False, False, False)
        self._dirty.set()

    def _lists(self):
        streams = _CallStreams()
        while self._dirty.wait() and not self.closed.is_set():
            self.closed.wait(SETTLE_S)  # One listing for a burst of events.
            self._dirty.clear()
            if self.closed.is_set():
                return
            try:
                state = streams.update(
                    _pactl_list("source-outputs", self.run), _pactl_list("sink-inputs", self.run), time.monotonic()
                )
            except (OSError, ValueError, subprocess.SubprocessError) as error:
                LOG.debug("Could not list sound streams: %s", error)
                continue
            self._report(*state)

    def _report(self, mic, output, call_output):
        if (mic, output, call_output) != self.state:
            self.state = (mic, output, call_output)
            try:
                self.changed(mic, output, call_output)
            except Exception:
                LOG.exception("Browser stream change handler failed")

    def close(self):
        self.closed.set()
        self._dirty.set()
        if self.process is not None:
            with contextlib.suppress(OSError):
                self.process.terminate()
