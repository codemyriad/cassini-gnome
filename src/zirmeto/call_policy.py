# SPDX-License-Identifier: GPL-3.0-or-later
"""calls-v2 automatic recording policy (SPEC-CONTROL "Simple call signals", D-1441).

One pure state machine, no I/O and no clock of its own: every input carries the
monotonic milliseconds it happened at, and every output is an ``Action`` the
service carries out. ``browser-protocol/conformance/calls/policy-vectors.json``
runs against this class (tests/test_call_policy.py).

A recording is keyed by its tab id (browser route) or ``PIPEWIRE`` (the Linux
fallback: the browser's output stream plus the microphone). Mute, silence,
packets and energy are not inputs: only call signals and the user end a
recording.
"""

from dataclasses import dataclass, field

RELOAD_GRACE_MS = 30000
FALLBACK_START_MS = 2000
FALLBACK_END_MS = 10000
FALSE_START_MS = 60000
PIPEWIRE = "pipewire"
# The extension's callEnded reason -> the recording's stop reason.
END_REASONS = {"peersClosed": "callEnded", "navigated": "pageGone", "tabClosed": "tabClosed"}


@dataclass(frozen=True)
class Action:
    at_ms: int
    action: str  # start | stop | discard | hold | continue
    key: object  # tab id or PIPEWIRE
    automatic: bool = False
    call_id: str | None = None
    reason: str | None = None
    # Which recording a start or stop belongs to (the policy's own serial; not
    # in the vectors). The service's cleanup names it, so a late failure of one
    # recording never ends the next one on the same key.
    serial: int | None = field(default=None, compare=False)

    @property
    def route(self):
        return PIPEWIRE if self.key == PIPEWIRE else "browser"

    def vector(self):
        """The action in policy-vectors.json's shape."""
        value = {"atMs": self.at_ms, "action": self.action, "route": self.route}
        if self.key != PIPEWIRE:
            value["tabId"] = self.key
        if self.action == "start":
            value["automatic"] = self.automatic
            if self.key != PIPEWIRE:
                value["callId"] = self.call_id
        elif self.action == "continue":
            value["callId"] = self.call_id
        elif self.action == "stop":
            value["reason"] = self.reason
        return value


@dataclass
class _Recording:
    call_id: str | None
    since: int
    automatic: bool
    remote_speech: bool = False
    local_speech: bool = False
    hold_until: int | None = None
    serial: int = 0


class CallPolicy:
    def __init__(self, *, auto=True, linux=True, evidence=None):
        self.auto = auto
        self.linux = linux
        # evidence(key, serial) -> (remote, local): the speech a recording has
        # already carried, read at each decision that depends on it. Speech
        # reaches speech() asynchronously; a call that ends meanwhile is judged
        # on what was heard, not on what was reported so far.
        self.evidence = evidence
        self.recordings = {}
        self.suppressed = set()  # (tab, callId) the user stopped
        self.mic = self.output = self.call_output = False
        self.armed = None  # fallback eligible since
        self.quiet = None  # fallback's browser streams released since
        self.fallback_blocked = False  # a user Stop/Discard until the browser releases both streams
        self.calls_blocked = False  # a fallback Stop also suppresses calls announced meanwhile
        self._actions = []
        self._serial = 0

    # -- inputs ------------------------------------------------------------

    def call_started(self, now, tab, call_id):
        return self._run(now, lambda: self._call_started(now, tab, call_id))

    def call_ended(self, now, tab, call_id, reason):
        def step():
            rec = self.recordings.get(tab)
            if rec and rec.call_id == call_id and rec.hold_until is None:
                if reason == "reloaded":
                    rec.hold_until = now + RELOAD_GRACE_MS
                    self._act(now, "hold", tab)
                elif reason in END_REASONS:
                    self._stop(now, tab, END_REASONS[reason])
            elif rec and rec.hold_until is not None and reason == "tabClosed":
                self._stop(now, tab, "tabClosed")

        return self._run(now, step)

    def meetings(self, now, rows, owns=None):
        """A replacement snapshot: {tabId: callId or None}. It reconciles lost events.
        With several browsers, owns(key) names the recordings this snapshot covers."""

        def step():
            for tab in [key for key in self.recordings if key != PIPEWIRE and (owns is None or owns(key))]:
                rec = self.recordings[tab]
                if tab not in rows:
                    if rec.hold_until is None:
                        self._stop(now, tab, "pageGone")
                elif rows[tab] != rec.call_id and rec.call_id is not None and rec.hold_until is None:
                    self._stop(now, tab, "callEnded")
            for tab, call_id in rows.items():
                if call_id is not None:
                    self._call_started(now, tab, call_id)

        return self._run(now, step)

    def user_record(self, now, tab, call_id=None):
        def step():
            if tab not in self.recordings:
                self._start(now, tab, call_id, False)

        return self._run(now, step)

    def user_stop(self, now, key, *, discard=False):
        def step():
            rec = self.recordings.get(key)
            if rec is None:
                return
            self.fallback_blocked = True
            if key == PIPEWIRE:
                self.calls_blocked = True
            elif rec.call_id is not None:
                self.suppressed.add((key, rec.call_id))
            self._stop(now, key, "user")
            if discard:
                self._act(now, "discard", key)

        return self._run(now, step)

    def speech(self, now, key, *, remote=True, serial=None):
        """key's recording carried speech; with serial, only if key still holds that recording."""

        def step():
            rec = self.recordings.get(key)
            if rec is not None and (serial is None or rec.serial == serial):
                if remote:
                    rec.remote_speech = True
                else:
                    rec.local_speech = True

        return self._run(now, step)

    def pipewire(self, now, mic, output, call_output=None):
        def step():
            if self.linux:
                self.mic, self.output = bool(mic), bool(output)
                # Only natural end detection uses the narrower playback estimate.
                # Explicit Stop stays in force until all browser streams close.
                self.call_output = self.output if call_output is None else bool(call_output)

        return self._run(now, step)

    def ended(self, now, key, serial=None):
        """The recording ended outside this policy (an error, the popup, a failed start).
        With serial, only if key still holds that recording, not a later one."""

        def step():
            rec = self.recordings.get(key)
            if rec is not None and (serial is None or rec.serial == serial):
                del self.recordings[key]

        return self._run(now, step)

    def start_failed(self, now, key, serial=None, *, remember=True):
        """A Start that recorded nothing. Like ended(); with remember, an
        automatic one is not tried again for the same call: a later snapshot
        or callStarted of that call starts nothing until the user's Record or
        a new call (the fallback: until the browser releases both streams)."""

        def step():
            rec = self.recordings.get(key)
            if rec is None or serial is not None and rec.serial != serial:
                return
            del self.recordings[key]
            if remember and rec.automatic:
                if key == PIPEWIRE:
                    self.fallback_blocked = True
                elif rec.call_id is not None:
                    self.suppressed.add((key, rec.call_id))

        return self._run(now, step)

    def advance(self, now):
        """Fire every timer due at or before now."""
        return self._run(now, lambda: None)

    def set_auto(self, now, enabled):
        def step():
            self.auto = bool(enabled)

        return self._run(now, step)

    # -- queries -----------------------------------------------------------

    def next_due(self):
        """The earliest pending timer (monotonic ms), or None."""
        due = [due for due, _, _ in self._timers()]
        return min(due) if due else None

    def recording(self, key):
        rec = self.recordings.get(key)
        return None if rec is None else dict(callId=rec.call_id, automatic=rec.automatic, since=rec.since)

    def serial(self, key):
        """The serial of key's recording, or None."""
        rec = self.recordings.get(key)
        return None if rec is None else rec.serial

    # -- internals ---------------------------------------------------------

    def _run(self, now, step):
        self._actions = []
        self._fire(now)
        step()
        self._settle(now)
        actions, self._actions = self._actions, []
        return actions

    def _act(self, at, action, key, **fields):
        self._actions.append(Action(at, action, key, **fields))

    def _start(self, now, key, call_id, automatic):
        self._serial += 1
        self.recordings[key] = _Recording(call_id=call_id, since=now, automatic=automatic, serial=self._serial)
        self._act(now, "start", key, automatic=automatic, call_id=call_id, serial=self._serial)

    def _heard(self, key, rec):
        """Fold in the speech the recording carried but has not reported yet."""
        if self.evidence is not None and not (rec.remote_speech and rec.local_speech):
            remote, local = self.evidence(key, rec.serial)
            rec.remote_speech = rec.remote_speech or bool(remote)
            rec.local_speech = rec.local_speech or bool(local)

    def _stop(self, now, key, reason):
        rec = self.recordings.pop(key)
        self._heard(key, rec)
        self._act(now, "stop", key, reason=reason, serial=rec.serial)
        false_start = (
            reason not in ("user", "superseded")
            and rec.automatic
            and not rec.remote_speech
            and now - rec.since < FALSE_START_MS
        )
        if false_start or reason == "superseded":
            self._act(now, "discard", key)

    def _call_started(self, now, tab, call_id):
        rec = self.recordings.get(tab)
        if rec and rec.hold_until is not None:
            rec.call_id, rec.hold_until = call_id, None
            self._act(now, "continue", tab, call_id=call_id, serial=rec.serial)
            return
        if rec and rec.call_id is None:
            rec.call_id = call_id  # a manual recording adopts the tab's next call
            return
        if rec and rec.call_id == call_id:
            return
        if rec:
            self._stop(now, tab, "callEnded")
        if self.calls_blocked:
            self.suppressed.add((tab, call_id))
        if not self.auto or (tab, call_id) in self.suppressed:
            return
        fallback = self.recordings.get(PIPEWIRE)
        if fallback and fallback.automatic:
            self._heard(PIPEWIRE, fallback)
            if fallback.remote_speech or fallback.local_speech or now - fallback.since >= FALSE_START_MS:
                # The fallback already holds this call: never record it twice.
                self.suppressed.add((tab, call_id))
                return
            self._stop(now, PIPEWIRE, "superseded")
        self._start(now, tab, call_id, True)

    def _timers(self):
        due = [(rec.hold_until, 0, key) for key, rec in self.recordings.items() if rec.hold_until is not None]
        if PIPEWIRE in self.recordings and self.quiet is not None:
            due.append((self.quiet + FALLBACK_END_MS, 1, PIPEWIRE))
        if self.armed is not None:
            due.append((self.armed + FALLBACK_START_MS, 2, None))
        return due

    def _fire(self, now):
        while True:
            due = [item for item in self._timers() if item[0] <= now]
            if not due:
                return
            at, kind, key = min(due, key=lambda item: (item[0], item[1], str(item[2])))
            if kind == 0:
                self._stop(at, key, "pageGone")
            elif kind == 1:
                self._stop(at, PIPEWIRE, "callEnded")
            else:
                self._start(at, PIPEWIRE, None, True)
            self._settle(at)

    def _eligible(self):
        return (
            self.linux and self.auto and not self.recordings and self.mic and self.output and not self.fallback_blocked
        )

    def _settle(self, now):
        if not (self.mic or self.output):
            self.fallback_blocked = self.calls_blocked = False
        self.armed = (self.armed if self.armed is not None else now) if self._eligible() else None
        released = PIPEWIRE in self.recordings and not (self.mic or self.call_output)
        self.quiet = (self.quiet if self.quiet is not None else now) if released else None
