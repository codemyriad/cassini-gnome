# SPDX-License-Identifier: GPL-3.0-or-later
"""The browser service: one long-lived process that owns browser recordings.

It accepts five kinds of connection on its private socket, each named by the
first line it sends:

* ``extension``: a companion's control link, through the thin control host
  (browser_peer.py keeps what it says);
* ``audio``: a recording's audio, through the thin audio host
  (browser_captures.py writes it);
* ``application``: an app's one persistent link, which says whether automatic
  recording may run and receives every state change as a pushed diff;
* ``meter``: a live spectrogram (spectro_transport.py);
* ``app``: one request and its reply (Record, Stop, Discard, settings).

Automatic recording follows the calls-v2 policy (call_policy.py): the
companion's callStarted/callEnded events and meetings snapshots, the user's
Record/Stop/Discard and, on Linux, whether the browser holds a microphone and an
output stream (pipewire_watch.py). Every transition lands in the content-free
call history (call_history.py), so "why did this start or stop?" has an answer.
"""

import argparse
import contextlib
import errno
import json
import logging
import os
import signal
import socket
import struct
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .broker_lifecycle import PROTOCOL
from .browser_captures import CaptureRegistry
from .browser_peer import SENDER_ME, BrowserPeer, meeting_rows
from .browser_wire import (  # noqa: F401  (re-exported: the app's client helpers)
    BROKER_ABSENT,
    MAX_PACKET,
    connect,
    encode_packet,
    ensure_service,
    read_packet,
    request,
    send_packet,
    service_path,
)
from .call_history import CallHistory
from .call_policy import PIPEWIRE, Action, CallPolicy
from .refusals import StartCancelled

LOG = logging.getLogger(__name__)

COMMAND_TIMEOUT = 25
STOP_TIMEOUT = 25
# While a recording runs, its levels and minutes left reach the app this often.
LIVE_PUSH_S = 0.5
# A burst of changes reaches the app as one diff.
PUSH_SETTLE_S = 0.05
# A newer companion reconnects within 1–30 s and on a one-minute alarm; past
# that without another newer hello, it went away.
APP_TOO_OLD_S = 65
LISTENER_BROKEN = frozenset((errno.EBADF, errno.EINVAL, errno.ENOTSOCK))
ACCEPT_RETRY = 0.1
# How often a serving service compares its own installation with the build it
# loaded (D-1406). Native reads are stat-cached; a Flatpak asks the host.
SELF_CHECK_INTERVAL = 10
# Why a recording stopped, in the app's words, for a signal (not the user).
STOP_CAUSES = frozenset(("callEnded", "tabClosed", "pageGone"))
# D58 startFailed details for local refusals and unanswered Starts (banner only).
_RETIRE = dict(independent=True, reason="user")
RESUME_CAPTURE = "resume-capture-v1"
LOCAL_DETAILS = {
    "The browser disconnected": "disconnected",
    "This meeting is already being recorded": "busy",
    "This meeting is no longer available": "gone",
}


class StartRejected(ValueError):
    """The companion refused a Start (an ok:false result)."""

    def __init__(self, message, result=None):
        from .refusals import from_result

        super().__init__(message)
        self.refusal = from_result(result)


class StartRefused(ValueError):
    """A Start that recorded nothing, with the refusals its banner shows (D58)."""

    def __init__(self, message, refusals):
        super().__init__(message)
        self.refusals = list(refusals)


def start_refusals(error):
    """The refusals a failed Start shows in its banner. A cancelled Start shows none."""
    from .refusals import entry

    if hasattr(error, "refusals"):
        return list(error.refusals)
    if isinstance(error, StartRejected):
        return [error.refusal]
    message = str(error)
    if (
        isinstance(error, StartCancelled)
        or isinstance(error, ValueError)
        and message == "Recording start was cancelled"
    ):
        return []
    detail = "timeout" if isinstance(error, TimeoutError) else LOCAL_DETAILS.get(message)
    return [entry(0, "browser", "startFailed", detail=detail)]


def _peer_credentials(connection):
    return struct.unpack("3i", connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))


class _Job:
    """One submission's actions for one key, run after that key's earlier jobs."""

    def __init__(self, actions):
        self.actions, self.done, self.error = actions, threading.Event(), None


class _Submission:
    """Policy actions queued under the service lock, with the I/O left to do
    outside it: the browser Starts to retire and the key runners to start."""

    def __init__(self, jobs=(), retire=(), runners=()):
        self.jobs, self.retire, self.runners = list(jobs), list(retire), list(runners)


class _Retirement:
    """A cancelled browser Start's retirement, decided under the service lock:
    its Stop (fields, or None once its audio was admitted) is sent exactly
    once, by whichever comes first: the stopper's _launch, or the Start itself
    before its key's runner may go on to the key's next Start. However late
    _launch runs, its Stop never follows that next Start (D-1443)."""

    def __init__(self, peer, tab, request_id, stop):
        self.peer, self.tab, self.request_id, self.stop = peer, tab, request_id, stop
        self._lock = threading.Lock()
        self.sent = False

    def dispatch(self):
        """Send the Stop unless it was. Returns once it was handed to the peer's writer."""
        with self._lock:
            if self.sent:
                return
            self.sent = True
            if self.stop is not None:
                # Never blocks: the peer queues it for its writer, in send order.
                with contextlib.suppress(OSError, ValueError):
                    self.peer.send(
                        dict(
                            type="command", requestId=self.peer.request_id(), action="stop", tabId=self.tab, **self.stop
                        )
                    )


class Application:
    """One app's persistent link: whether it lets automatic recording run, and its feed."""

    def __init__(self, stream, pid, active, generation, connection=None):
        self.stream, self.pid, self.connection = stream, pid, connection
        self.active, self.generation = active, generation
        self.sent = None  # the last snapshot pushed, for diffs
        self.write_lock = threading.Lock()


class BrowserService:
    def __init__(
        self,
        config=None,
        *,
        command_timeout=COMMAND_TIMEOUT,
        capture_parent=None,
        tap_factory=None,
        require_application=False,
        history=None,
        linux=None,
        clock=time.monotonic,
    ):
        from .broker_identity import running

        self.identity = running()
        self.config = (
            Path(config)
            if config
            else Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "zirmeto/browser.json"
        )
        self.auto_record = False
        with contextlib.suppress(OSError, ValueError, AttributeError):
            source = self.config
            if not config and not os.path.lexists(source):
                source = source.parent.parent / "cassini/browser.json"
            self.auto_record = json.loads(source.read_text()).get("autoRecord") is True
        self.auto_record_revision = time.monotonic_ns()
        self.clock = clock
        self.command_timeout = command_timeout
        self.require_application = require_application
        # Inventory and policy. Never held across socket I/O or a capture's work;
        # it may take the capture registry's lock, never the other way round.
        self.lock = threading.RLock()
        self.peers = {}
        self.applications = {}
        self.paused_pids = {}
        self.registry = CaptureRegistry(
            self._capture_event, parent=capture_parent, tap_factory=tap_factory, whole_tab=self._whole_tab_configured
        )
        self.policy = CallPolicy(
            auto=False,
            linux=sys.platform.startswith("linux") if linux is None else linux,
            evidence=self._speech_evidence,
        )
        # policy key -> the Start awaiting the browser: {"automatic", "cancelled",
        # "serial", "request_id", "peer", "tab"}. One per key: a key's actions run in order.
        self.pending_starts = {}
        self._queues = {}  # policy key -> its _Jobs, the first one running; present while its runner lives
        self._cancelled = set()  # policy serials whose queued Start a stop cancelled before it ran
        self._fallback_starts = 0  # PipeWire fallback Starts in flight (busy)
        self.groups = {}  # Record batch id -> {"cancelled": bool}
        self.recordings = []  # the latest saved recordings, newest first
        self.browser_streams = dict(mic=False, output=False)
        self.app_too_old = None
        self.history = history if history is not None else CallHistory()
        self.workers = ThreadPoolExecutor(max_workers=8, thread_name_prefix="ct-brw-work")
        self._resume_asked = set()  # (captureId, loss serial, peer id): D52.5, one ask each
        self.closed = threading.Event()
        self.pipewire = None
        self._changed_flag = threading.Event()
        # Held while a snapshot is built and sent: an app sees its states in the
        # order they were taken, its first one included (never an older after a newer).
        self._push_lock = threading.Lock()
        self._timers = threading.Condition(self.lock)
        self._serve_failures = {}
        self._listener = None
        self._sync_auto()
        threading.Thread(target=self._run_timers, daemon=True, name="ct-brw-timers").start()
        threading.Thread(target=self._run_pushes, daemon=True, name="ct-brw-push").start()

    # -- compatibility for spectro_transport and tests -----------------------

    @property
    def captures(self):
        return self.registry.captures

    # -- small helpers ---------------------------------------------------------

    def _now(self):
        return int(self.clock() * 1000)

    def _changed(self):
        self._changed_flag.set()

    def _peer_for(self, key):
        """The connected peer and tab a policy key names, or (None, None)."""
        if not isinstance(key, tuple):
            return None, None
        scope, tab = key
        peer = next((p for p in self.peers.values() if p.scope == scope and not p.closed), None)
        return peer, tab

    def _whole_tab_configured(self):
        """Whether a connected companion configured whole-tab-service-v1. The
        registry asks under its own lock: this takes none (a copy of the peers)."""
        return any(p.whole_tab and not p.closed for p in list(self.peers.values()))

    def _speech_evidence(self, key, serial):
        """(remote, local): whether policy recording `serial` on key has carried
        speech, as its capture heard it. The capture reports it through a
        worker (speech-remote/-local), which a callEnded may overtake."""
        capture = self._capture_of(key, serial)
        speech = getattr(capture, "speech", None)
        if not isinstance(speech, dict):
            return False, False
        return tuple(getattr(speech.get(side), "heard", False) is True for side in ("remote", "local"))

    def _meeting_id(self, key):
        peer, tab = self._peer_for(key)
        return f"{peer.id}:{tab}" if peer is not None else None

    def _target(self, identifier):
        """(key, capture) an app command names: a recording ("capture:<id>",
        that recording itself) or a meeting ("<peer>:<tab>", capture None)."""
        if not isinstance(identifier, str):
            raise ValueError("Invalid meeting command")
        if identifier.startswith("capture:"):
            capture = self.registry.get(identifier.removeprefix("capture:"))
            if capture is None:
                raise ValueError("This meeting is no longer available")
            return self.registry.key_of(capture), capture
        peer_id, _, raw_tab = identifier.partition(":")
        peer = self.peers.get(peer_id)
        if peer is None or not raw_tab.isdecimal():
            raise ValueError("This browser is no longer connected")
        return peer.key(int(raw_tab)), None

    def _sync_auto(self):
        """Automatic recording runs while it is on and, in production, an app is attached and active."""
        with self.lock:
            attached = any(
                a.active and a.generation > self.paused_pids.get(a.pid, -1) for a in self.applications.values()
            )
            enabled = self.auto_record and (attached or not self.require_application)
            if enabled == self.policy.auto:
                return
            now = self._now()
            actions = self.policy.set_auto(now, enabled)
            # Turned on (or the app attached) mid-call: the latest snapshots hold the calls in progress.
            for peer in self.peers.values() if enabled else ():
                if peer.calls_v2 and not peer.closed:
                    actions += self._snapshot_actions(now, peer)
            submission = self._enqueue(actions)
        self._launch(submission)
        self._adopt_calls()

    def _snapshot_actions(self, now, peer):
        return self.policy.meetings(
            now,
            {peer.key(tab): row.get("callId") for tab, row in peer.rows.items()},
            owns=lambda key: isinstance(key, tuple) and key[0] == peer.scope,
        )

    # -- policy actions ----------------------------------------------------------

    def _record(self, event, key=None, **fields):
        tab = None if key in (None, PIPEWIRE) else key
        self.history.record(event, tab=tab, **fields)

    def _enqueue(self, actions):
        """Queue policy actions. Call it under self.lock, in the same hold as
        the policy transition that decided them, so a later decision (a
        Stop/Quit) always finds the Starts decided before it: each key's
        actions run in decision order, across calls too (one runner per key),
        keys in parallel. A stop first cancels its own recording's Start,
        queued or awaiting the browser. Returns the _Submission to _launch
        once the lock is released."""
        with self._timers:
            self._timers.notify_all()  # the policy's next timer may have moved
        submission = _Submission()
        batches = {}
        for action in actions:
            batches.setdefault(action.key, []).append(action)
        for key, batch in batches.items():
            job = _Job(batch)
            submission.jobs.append(job)
            queue = self._queues.setdefault(key, [])
            queue.append(job)
            if len(queue) == 1:
                submission.runners.append(key)
            for action in batch:
                if action.action == "stop" and action.serial is not None:
                    submission.retire += self._cancel_start(key, action.serial)
        return submission

    def _launch(self, submission, *, wait=False, deadline=None):
        """Outside self.lock: retire the cancelled browser Starts and start the
        runners of the keys that had none. With wait, block until its jobs are
        done (or the monotonic deadline: False) and re-raise a failed Start
        (the user's Record)."""
        for retirement in submission.retire:
            # The browser may still be starting it: retire that Start now, and
            # stop waiting for its answer (its ask is revoked: it opens nothing).
            # The Start dispatches it too before its key's runner moves on, so
            # this Stop is sent before the key's next Start, or not at all.
            retirement.dispatch()
            retirement.peer.abandon(retirement.request_id)
        for key in submission.runners:
            threading.Thread(target=self._run_queue, args=(key,), daemon=True, name="ct-brw-key").start()
        if submission.jobs:
            self._changed()
        if wait:
            for job in submission.jobs:
                if not job.done.wait(None if deadline is None else max(0.0, deadline - time.monotonic())):
                    return False
                if job.error is not None:
                    raise job.error
        return True

    def _cancel_start(self, key, serial):
        """Under the lock: a stop for policy recording `serial` cancels its Start
        if that has not recorded yet. Every Start is queued in the same lock
        hold as its decision (_enqueue), so one not yet run is in its key's
        queue: it will not run. One awaiting the browser loses its admission
        ask, so a late native Start opens nothing. Returns the _Retirement of
        the browser Start to retire: _launch dispatches it, and so does the
        Start before its key's runner may go on to the key's next Start (the
        first one sends its Stop, if any)."""
        if any(a.action == "start" and a.serial == serial for job in self._queues.get(key, ()) for a in job.actions):
            self._cancelled.add(serial)
        pending = self.pending_starts.get(key)
        if pending is None or pending["serial"] != serial or pending["cancelled"]:
            return []
        pending["cancelled"] = True
        if pending["request_id"] is not None:
            self.registry.forget_ask(pending["request_id"])
        if pending["peer"] is None:
            return []  # Not asked yet: it will not be (_start_browser checks under this lock).
        pending["retired"] = _Retirement(
            pending["peer"], pending["tab"], pending["request_id"], self._retirement_stop(key, pending)
        )
        return [pending["retired"]]

    def _retirement_stop(self, key, pending):
        """Under the lock: the Stop fields that retire a pending browser Start.
        None once its audio was admitted here: the stop queued behind the
        Start stops that recording by its captureId, with its own reason, as
        soon as the Start returns. The captureId the browser published for
        this Start, when that is certain (no other Start of the tab is in
        flight); otherwise the tab's."""
        if self._capture_of(key, pending["serial"], live=True) is not None:
            return None
        peer, tab = pending["peer"], pending["tab"]
        if self._whole_tab_holds(key, peer, tab):
            # The popup's whole-tab recording holds the tab (D-1409): not this
            # Start's, and a Stop without its captureId would end it. The browser
            # refuses a Start beside it (busy), and the revoked ask admits nothing.
            return None
        published = peer.sessions.get(tab, {}).get("captureId")
        if (
            isinstance(published, str)
            and published != pending["previous_capture"]
            and not peer.starts_in_flight(tab) - {pending["request_id"]}
        ):
            return dict(_RETIRE, captureId=published)
        return dict(_RETIRE)

    def _whole_tab_holds(self, key, peer, tab):
        """Under the lock: whether the popup's whole-tab recording (mode "tab",
        outside the policy) holds tab, as the browser published it or as a live
        capture bound to key. A policy Start always asks for mode "tracks": that
        recording is never one of its own."""
        if peer.sessions.get(tab, {}).get("mode") == "tab":
            return True
        return any(
            getattr(c, "whole_tab", False) is True
            and getattr(c, "policy_serial", None) is None
            and getattr(c, "key", None) == key
            for c in self.registry.live()
        )

    def _run_queue(self, key):
        """Run key's jobs one after another until its queue is empty."""
        while True:
            with self.lock:
                job = self._queues[key][0]
            try:
                self._carry_out(key, job.actions)
            except BaseException as error:  # noqa: BLE001 - the waiter re-raises it
                job.error = error
            with self.lock:
                queue = self._queues[key]
                queue.pop(0)
                for action in job.actions:
                    if action.action == "start":
                        self._cancelled.discard(action.serial)
                if not queue:
                    del self._queues[key]
            job.done.set()
            self._changed()
            if not queue:
                return

    def _carry_out(self, key, actions):
        last = None
        for action in actions:
            route = action.route
            if action.action == "start":
                if route == PIPEWIRE:
                    self._start_fallback(action.serial)
                else:
                    try:
                        self._start_browser(key, action.automatic, action.call_id, action.serial)
                    except (OSError, ValueError, TimeoutError):
                        if not action.automatic:
                            raise  # The user's Record shows why (its start banner).
            elif action.action == "stop":
                # The policy's recording, never the tab's previous one still saving.
                last = self._stop(key, action.reason, serial=action.serial)
            elif action.action == "discard":
                self._discard(key, last)  # what the stop before it stopped, if anything
            elif action.action == "hold":
                self._record("held", key, reason="reloaded")
            elif action.action == "continue":
                self._record("continued", key)
                capture = self._capture_of(key, action.serial)
                if capture is not None and capture.adopt_call(action.call_id):
                    # A loss during the reload may now be resumable in the returning call.
                    self._ask_resumes()
            self._changed()

    def _start_browser(self, key, automatic, call_id, serial=None):
        peer, tab = self._peer_for(key)
        with self.lock:
            # A service closing for its update (D-1406) decided under this lock
            # that nothing was starting: it starts nothing after that.
            closing = self.closed.is_set()
            cancelled = serial is not None and serial in self._cancelled
            if not closing and not cancelled:
                pending = dict(
                    automatic=automatic,
                    cancelled=False,
                    serial=serial,
                    request_id=None,
                    peer=None,
                    tab=None,
                    # The tab's recording the browser had published when this
                    # Start was asked: a popup Stop naming it is not this Start's.
                    previous_capture=None,
                    # The recording it opened finished before its answer: this
                    # Start's outcome, not that "finished", ends it in the policy.
                    ended=False,
                    # A stop's _Retirement of this Start, dispatched before the key moves on.
                    retired=None,
                )
                self.pending_starts[key] = pending
        if closing:
            raise ValueError("The browser service is closing")
        if cancelled:
            # Its stop came while it waited behind this key's earlier actions.
            raise StartCancelled("Recording start was cancelled")
        try:
            if peer is None:
                raise ValueError("The browser disconnected")
            fields = dict(
                mode="tracks",
                independent=True,
                captureLocal=SENDER_ME in peer.capabilities,
                microphone=True,
                keepOnNavigation=True,
            )
            if call_id is not None:
                fields["callGeneration"] = call_id
            request_id = peer.request_id()
            with self.lock:
                # A stop decided under this lock: before, nothing is asked; after, it revokes the ask.
                if pending["cancelled"]:
                    raise StartCancelled("Recording start was cancelled")
                pending.update(
                    request_id=request_id,
                    peer=peer,
                    tab=tab,
                    previous_capture=peer.sessions.get(tab, {}).get("captureId"),
                )
                self.registry.expect(request_id, key, automatic, serial)
            try:
                result = peer.command("start", tab, timeout=self.command_timeout, request_id=request_id, **fields)
            finally:
                self.registry.forget_ask(request_id)
            with self.lock:
                cancelled = pending["cancelled"]
            if cancelled and (result is None or result.get("ok") is not True):
                # Retired already; a refusal of a cancelled Start is no reason to fall back.
                raise StartCancelled("Recording start was cancelled")
            # Admission takes the ask under the registry lock, and the ask is
            # revoked now: this Start's capture is registered, or never will be.
            if result is None and self._capture_of(key, serial, live=True) is not None:
                # The browser opened the recording but its answer was lost (the
                # control link dropped, or it is late). It records: the policy
                # keeps following it, so a callEnded or an ended-call snapshot
                # after a reconnect stops it; its audio link is its own.
                LOG.info("The browser opened a recording without answering its Start")
                result = dict(ok=True)
            if result is None:
                if peer.closed:
                    raise ValueError("The browser disconnected")
                # The Start may still finish in the browser: retire it before any
                # retry, never the tab's other recording (the popup's whole tab).
                with self.lock:
                    stop = self._retirement_stop(key, pending)
                if stop is not None:
                    with contextlib.suppress(OSError, ValueError):
                        peer.send(dict(type="command", requestId=peer.request_id(), action="stop", tabId=tab, **stop))
                raise TimeoutError("The browser did not finish the recording command")
            if result.get("ok") is not True:
                rejected = StartRejected(str(result.get("error", "The browser refused to record"))[:500], result)
                if automatic or rejected.refusal.get("detail") == "busy":
                    # D58 #11: busy may be this tab already recording; never record it twice.
                    raise StartRefused(str(rejected), [rejected.refusal])
                self._start_rejected_fallback(key, peer, tab, rejected, serial, call_id)
                return
            # Cancelled meanwhile: the stop queued behind this Start stops what it opened.
            self._record(
                "recordingStarted",
                key,
                route="browser",
                automatic=automatic,
                recording=_meeting_uuid(self._capture_of(key, serial)),
            )
            # The tab's call may have been adopted while this Start waited.
            self._adopt_calls()
        except (OSError, ValueError, TimeoutError) as error:
            LOG.warning("Browser recording did not start: %s", error)
            with self.lock:
                reason = "cancelled" if pending["cancelled"] else _failure_reason(error)
                if self._capture_of(key, serial, live=True) is not None and not pending["cancelled"]:
                    # A recording this Start opened still runs: the policy keeps
                    # following it until it ends (its "finished" event).
                    actions = []
                else:
                    # Only this recording: the policy may already follow the key's next
                    # one. An automatic refusal is not retried for the same call; a
                    # disconnect is reconciled by the next snapshot after a reconnect.
                    actions = self.policy.start_failed(
                        self._now(), key, serial, remember=reason not in ("cancelled", "disconnected")
                    )
                submission = self._enqueue(actions)
                if peer is not None and not pending["cancelled"]:
                    peer.error = str(error)[:500]
            self._record("startFailed", key, reason=reason)
            self._launch(submission)
            raise
        finally:
            with self.lock:
                if self.pending_starts.get(key) is pending:
                    del self.pending_starts[key]
                # No stop retires it from now on (it is no longer pending).
                retired = pending["retired"]
                actions = []
                if (
                    pending["ended"]
                    and self.policy.serial(key) == serial
                    and self._capture_of(key, serial, live=True) is None
                ):
                    # What it opened finished before the browser answered, and
                    # the answer did not end it (a refusal did, remembered):
                    # it recorded nothing worth retrying for the same call.
                    actions = self.policy.start_failed(self._now(), key, serial)
                submission = self._enqueue(actions)
            self._launch(submission)
            if retired is not None:
                # Its Stop is sent now unless the stopper's _launch sent it: the
                # key's next Start always follows it, never a late one (D-1443).
                retired.dispatch()
            self._changed()

    def _start_rejected_fallback(self, key, peer, tab, rejected, serial=None, call_id=None):
        """D58: the companion rejected the user's Record; The others come from
        the computer's sound. The recording names the call it was asked for
        (or adopts the one the tab joins later), so the browser can be asked to
        resume it in that call, as after an audio loss (D52.5): its audio, and
        Me from the page sender, then join the same folder."""
        from .refusals import NothingOpened

        try:
            capture = self.registry.start_fallback(
                key,
                automatic=False,
                route="system",
                refusals=[rejected.refusal],
                title=peer.rows.get(tab, {}).get("title", ""),
                # Me joins with the browser's audio when the companion records it
                # from the page sender (a resume); an older companion never will.
                native_me=SENDER_ME not in peer.capabilities,
                serial=serial,
                call_generation=call_id,
            )
        except (NothingOpened, StartCancelled):
            raise  # It lists the browser refusal first, or none: a Stop.
        except (OSError, ValueError, TimeoutError) as error:
            # The browser refused first: it leads the banner and its caption.
            raise StartRefused(str(error), [rejected.refusal, *start_refusals(error)]) from error
        self._record("fallbackStarted", key, route="system", reason="startRejected")
        self._record("recordingStarted", key, route="system", automatic=False, recording=_meeting_uuid(capture))
        # The tab's call may have been adopted while this Start waited; the
        # browser may resume it now, or once its hook is ready or it reconnects.
        self._adopt_calls()
        self._ask_resumes()

    def _start_fallback(self, serial=None):
        with self.lock:
            if self.closed.is_set() or serial is not None and serial in self._cancelled:
                return  # Closing for its update (D-1406), or already stopped: it starts nothing.
            if any(getattr(c, "whole_tab", False) is True for c in self.registry.live()):
                # The popup's whole tab records outside the policy, yet it is an active
                # recording (D-1417): no computer sound beside it. Like a failed Start,
                # not tried again until the browser releases both streams.
                LOG.info("A whole-tab recording is running: the computer-sound fallback does not start")
                submission = self._enqueue(self.policy.start_failed(self._now(), PIPEWIRE, serial))
                skip = True
            else:
                self._fallback_starts += 1
                skip = False
        if skip:
            self._launch(submission)
            return
        try:
            capture = self.registry.start_fallback(PIPEWIRE, automatic=True, serial=serial)
            self._record("fallbackStarted", PIPEWIRE, route=PIPEWIRE)
            self._record("recordingStarted", PIPEWIRE, route=PIPEWIRE, automatic=True, recording=_meeting_uuid(capture))
        except Exception as error:
            LOG.warning("The browser fallback recording did not start: %s", error)
            with self.lock:
                # Not tried again until the browser releases both streams.
                submission = self._enqueue(self.policy.start_failed(self._now(), PIPEWIRE, serial))
            self._record("startFailed", PIPEWIRE, route=PIPEWIRE, reason=_failure_reason(error))
            self._launch(submission)
        finally:
            with self.lock:
                self._fallback_starts -= 1

    def _capture_of(self, key, serial, *, live=False):
        """The capture policy recording `serial` opened on key (with live, only
        an unfinished one); without a serial, key's unfinished capture."""
        if serial is None:
            return self.registry.for_key(key)
        capture = self.registry.for_serial(serial, live=live)
        return capture if capture is not None and getattr(capture, "key", None) == key else None

    def _stop(self, key, reason, *, serial=None, capture=None):
        """Stop one recording on key: `capture`, or the one policy recording
        `serial` opened, or (neither given) key's unfinished one. Never another
        recording of the same tab, such as the previous one still saving.
        Returns the capture it stopped. A policy stop cancelled its Start when
        it was queued (_cancel_start) and runs after it."""
        if capture is None:
            capture = self._capture_of(key, serial)
        self._record("recordingStopped", key, reason=reason, recording=_meeting_uuid(capture))
        if capture is not None:
            capture.policy_reason = reason
        peer, tab = self._peer_for(key)
        if peer is not None and key != PIPEWIRE:
            fields = dict(independent=True, reason=reason if reason != "superseded" else "user")
            # Decided and queued in one hold of the lock that a Start's ask also
            # takes: a tab-wide Stop precedes that Start, or sees it pending.
            with self.lock:
                if capture is not None and capture.capture_id is not None and capture.route == "browser":
                    fields["captureId"] = capture.capture_id
                    send = True
                elif capture is not None and _stop_sent(capture):
                    # Stopped already, its Stop with it: a repeat (a second
                    # stop-all of its folder, say) ends no other recording of the tab.
                    send = False
                else:
                    # A tab-wide stop: only while no other recording of this tab
                    # still runs or awaits the browser's admission, which it
                    # would end or cancel instead.
                    own = serial if capture is None else getattr(capture, "policy_serial", None)
                    pending = self.pending_starts.get(key)
                    send = (
                        not (
                            pending is not None
                            and not pending["cancelled"]
                            and (own is None or pending["serial"] != own)
                        )
                        and not self._whole_tab_holds(key, peer, tab)
                        and not any(
                            c is not capture
                            and getattr(c, "route", "browser") == "browser"
                            and not getattr(c, "stopping", False)
                            and getattr(c, "key", None) == key
                            for c in self.registry.live()
                        )
                    )
                if send:
                    with contextlib.suppress(OSError, ValueError):
                        peer.send(dict(type="command", requestId=peer.request_id(), action="stop", tabId=tab, **fields))
        if capture is not None:
            try:
                capture.stop(reason=_end_reason(reason), user_stopped=reason == "user")
            except (OSError, ValueError, TimeoutError):
                LOG.exception("Could not stop a browser recording")
        return capture

    def _discard(self, key, capture):
        """A false start or the user's Discard of `capture` (none: nothing to
        discard): the app moves it to the Library trash."""
        if capture is None:
            return
        capture.discard_requested = True
        recording = _meeting_uuid(capture)
        self._record("discarded", key, recording=recording)
        if capture.finished and capture.directory is not None:
            self._remember_saved(capture)

    # -- capture events ----------------------------------------------------------

    def _capture_event(self, capture, event):
        # Called by the capture, perhaps under its own lock: never take ours here.
        if not self.closed.is_set():
            with contextlib.suppress(RuntimeError):
                self.workers.submit(self._on_capture_event, capture, event)
        self._changed()

    def _on_capture_event(self, capture, event):
        key = getattr(capture, "key", None)
        if event == "error":
            capture.stop(capture.error, user_stopped=False)
        elif event in ("speech-remote", "speech-local") and key is not None:
            serial = getattr(capture, "policy_serial", None)
            with self.lock:
                # Only the recording that heard it, never the key's next one.
                actions = (
                    self.policy.speech(self._now(), key, remote=event == "speech-remote", serial=serial)
                    if serial is not None
                    else []
                )
                submission = self._enqueue(actions)
            self._launch(submission)
        elif event == "sources":
            self._ask_resumes()  # a committed loss (system/lost) may be resumable
        elif event == "finished":
            serial = getattr(capture, "policy_serial", None)
            with self.lock:
                # Only the policy recording this capture belongs to, never the key's next one.
                tracked = key is not None and serial is not None and self.policy.serial(key) == serial
                current = self._capture_of(key, serial, live=True) if tracked else None
                pending = self.pending_starts.get(key)
                actions = []
                if tracked and current is None and pending is not None and pending["serial"] == serial:
                    # Its Start still waits for the browser's answer: that outcome
                    # ends it in the policy, so a refusal is remembered for the
                    # call instead of finding nothing to remember (_start_browser).
                    pending["ended"] = True
                elif tracked and current is None:
                    actions = self.policy.ended(self._now(), key, serial)
                submission = self._enqueue(actions)
            if getattr(capture, "policy_reason", None) is None:
                # Ended outside the policy: the popup, the tab, an error, the disk.
                self._record(
                    "recordingStopped", key, reason=capture.end_reason or "error", recording=_meeting_uuid(capture)
                )
            self._launch(submission)
            if capture.directory is not None or getattr(capture, "nothing_recorded", False):
                self._remember_saved(capture)
        self._changed()

    def _remember_saved(self, capture):
        if capture.directory is None:
            return
        path = str(capture.directory)
        try:
            title = capture.host.session.manifest.get("title") or ""
        except AttributeError:
            title = ""
        entry = dict(path=path, title=title, message="Recording saved")
        reason = getattr(capture, "policy_reason", None)
        if getattr(capture, "discard_requested", False):
            entry["discard"] = True
        elif getattr(capture, "automatic", False) and reason in STOP_CAUSES:
            entry["stopCause"] = reason
        with self.lock:
            self.recordings = [entry] + [r for r in self.recordings if r["path"] != path][:19]
        self._changed()

    # -- the companion's control link ---------------------------------------------

    def _serve_extension(self, stream, connection, packet):
        peer = BrowserPeer(stream, connection, packet.get("browserName"), packet.get("browserInstance"))
        with self.lock:
            self.peers[peer.id] = peer
        ignored = set()
        try:
            while (packet := read_packet(stream)) is not None:
                self._extension_packet(peer, packet, ignored)
        finally:
            peer.close()
            with self.lock:
                # Losing the control link stops nothing (calls-v2): the next
                # snapshot after a reconnect reconciles.
                self.peers.pop(peer.id, None)
            self._changed()

    def _extension_packet(self, peer, packet, ignored):
        kind = packet.get("type")
        actions = []
        now = self._now()
        with self.lock:
            if kind == "hello":
                version = packet.get("version")
                if type(version) is int and version > 1:
                    # A newer companion: visible as appTooOld until it stops retrying.
                    self.app_too_old = self.clock()
                    LOG.warning("Browser companion speaks control version %d; update Zirmeto", version)
                self.app_too_old = None if version == 1 else self.app_too_old
                peer.hello(packet)
            elif kind == "configured":
                peer.configured(packet)
            elif kind == "meetings":
                rows = meeting_rows(packet)
                for tab, row in rows.items():
                    before = peer.rows.get(tab, {}).get("hook")
                    if row["hook"] != before and row["hook"] in ("ready", "unavailable"):
                        self._record("hooked" if row["hook"] == "ready" else "hookUnavailable", peer.key(tab))
                peer.rows = rows
                if peer.calls_v2:
                    actions = self._snapshot_actions(now, peer)
            elif kind in ("callStarted", "callEnded") and peer.calls_v2:
                tab, call = packet.get("tabId"), packet.get("callId")
                if type(tab) is int and isinstance(call, str) and 0 < len(call.encode()) <= 200:
                    key = peer.key(tab)
                    if kind == "callStarted":
                        self._record("callStarted", key)
                        actions = self.policy.call_started(now, key, call)
                        if not actions and self.policy.recording(key) is None and self.policy.auto:
                            self._record("suppressed", key)
                    elif packet.get("reason") in ("peersClosed", "navigated", "reloaded", "tabClosed"):
                        self._record("callEnded", key, reason=packet["reason"])
                        actions = self.policy.call_ended(now, key, call, packet["reason"])
            elif kind == "status":
                peer.status(packet)
                for tab, session in peer.sessions.items():
                    if isinstance(session.get("captureId"), str):
                        self.registry.bind(session["captureId"], peer.key(tab))
            elif kind == "result":
                peer.result(packet)
            elif kind == "recordRequest":
                # A Stop's target is resolved here, in packet order: the recording
                # the popup showed, never whichever one the tab holds by the time
                # the worker runs.
                self.workers.submit(self._record_request, peer, packet, self._popup_stop_target(peer, packet))
            elif kind != "pong":
                # Forward compatible: a newer companion's message is not a broken link.
                name = kind[:64] if isinstance(kind, str) else type(kind).__name__
                if name not in ignored and len(ignored) < 16:
                    ignored.add(name)
                    LOG.info("Ignoring browser control event: %s", name)
            # In this same hold: a Stop/Quit decided after it finds these Starts queued.
            submission = self._enqueue(actions)
        self._launch(submission)
        if kind in ("callStarted", "meetings"):
            self._adopt_calls()
        if kind in ("status", "meetings"):
            self._ask_resumes()
        self._changed()

    def _adopt_calls(self):
        """Outside the lock. A manual recording started before its call adopts
        the tab's call in the policy (CallPolicy._call_started); its capture
        adopts it too, so a resume ask after an audio loss, and the native
        resume, name that call (D52.5). Run after every call signal and after
        a Start opens its capture, so an adoption during a pending Start is
        not lost."""
        with self.lock:
            adoptions = []
            for key in list(self.policy.recordings):
                call = self.policy.recording(key)["callId"]
                capture = self._capture_of(key, self.policy.serial(key), live=True)
                if (
                    call is not None
                    and capture is not None
                    # A tab's recordings: the browser's, and its stand-in for a rejected Start.
                    and getattr(capture, "route", "browser") in ("browser", "system")
                    and capture.call_generation != call
                ):
                    adoptions.append((capture, call))
        # Each takes its capture's own lock: never under ours.
        if [capture for capture, call in adoptions if capture.adopt_call(call)]:
            self._ask_resumes()

    def _ask_resumes(self):
        """D52.5: ask the browser, once per loss and control connection, to resume
        each recording whose browser audio was lost while its call goes on in the
        same tab (the companion has released the tab). Nothing here retries."""
        asks = []
        with self.lock:
            live = self.registry.live()
            self._resume_asked = {a for a in self._resume_asked if any(a[0] == c.capture_id for c in live)}
            for capture in live:
                peer, tab = self._peer_for(getattr(capture, "key", None))
                if peer is None or RESUME_CAPTURE not in peer.capabilities or not peer.status_seen:
                    continue
                row = peer.rows.get(tab, {})
                ask = (capture.capture_id, capture.loss_serial, peer.id)
                if (
                    ask in self._resume_asked
                    or not (capture.browser_lost and capture.others)
                    or capture.audio_connected
                    or capture.stopping
                    or capture.finished
                    or capture.call_generation is None
                    or row.get("callId") != capture.call_generation
                    or row.get("hook") != "ready"
                    or tab in peer.busy_tabs()
                ):
                    continue
                self._resume_asked.add(ask)
                asks.append((peer, tab, capture))
        for peer, tab, capture in asks:
            self.workers.submit(self._ask_resume, peer, tab, capture)

    def _ask_resume(self, peer, tab, capture):
        from .session_events import source_state

        request_id = peer.request_id()
        capture.mark_resume_ask(request_id)  # R82 1b: one refusal entry per ask
        try:
            lost_at = source_state(capture.host.session.manifest.get("events")).since_ms
            result = peer.command(
                "start",
                tab,
                timeout=self.command_timeout,
                request_id=request_id,
                mode="tracks",
                independent=True,
                captureLocal=not capture.native_me,
                keepOnNavigation=True,
                callGeneration=capture.call_generation,
                resumeCapture=dict(captureId=capture.capture_id, timelineOriginMs=capture.origin_ms, lostAtMs=lost_at),
            )
        except (AttributeError, OSError, ValueError) as error:
            capture.clear_resume_ask(request_id)
            LOG.info("Could not ask the browser to resume recording %s: %s", capture.capture_id, error)
            return
        self._record("resumeAsked", capture.key)
        if result is not None and result.get("ok") is not True:
            # D52.5: informational; the recording stays on computer sound.
            capture.refuse_resume(
                None, str(result.get("error", "The browser did not resume"))[:500], request_id=request_id
            )

    def _popup_stop_target(self, peer, packet):
        """Under the lock, as the ask arrives: what a popup Stop names (popup-record-v1).
        ("capture", c): its running recording, by captureId; ("serial", n): the
        policy recording whose browser Start is still starting (no captureId,
        or one the browser published before its native audio opened);
        ("done", None): that recording is already stopping or its Start was
        cancelled; None: stale or no Stop."""
        tab = packet.get("tabId")
        if packet.get("action") != "stop" or type(tab) is not int:
            return None
        key = peer.key(tab)
        if "captureId" not in packet:
            # The browser's Start had not reached the tab yet: it is ours only
            # if it is the Start this service is still waiting for.
            return self._pending_start_target(peer, tab, key)
        capture_id = packet.get("captureId")
        if not isinstance(capture_id, str):
            return None
        capture = self.registry.get(capture_id)
        if capture is None:
            # Announced by the browser ("Preparing browser capture…") but its
            # audio has not opened here yet: the Start it belongs to, if that
            # is the one still pending and the browser published this capture
            # for it (not the tab's previous recording).
            pending = self.pending_starts.get(key)
            if (
                pending is None
                or peer.sessions.get(tab, {}).get("captureId") != capture_id
                or capture_id == pending["previous_capture"]
            ):
                return None
            return self._pending_start_target(peer, tab, key)
        if capture.finished or getattr(capture, "key", None) != key:
            return None  # Ended, or never this tab's: a later recording of the tab is not its target.
        if capture.stopping or capture.stop_requested.is_set():
            return ("done", None)
        return ("capture", capture)

    def _pending_start_target(self, peer, tab, key):
        """Under the lock: the popup Stop's target when it names the browser
        Start still starting in tab. Only this service's pending Start for the
        key, asked of this peer, and only when the browser holds no other
        Start for the tab (one abandoned for an earlier call, say, that the
        popup may be showing): never the policy's next recording."""
        pending = self.pending_starts.get(key)
        if (
            pending is None
            or pending["peer"] is not peer
            or pending["tab"] != tab
            or pending["serial"] is None
            or peer.starts_in_flight(tab) - {pending["request_id"]}
        ):
            return None
        return ("done", None) if pending["cancelled"] else ("serial", pending["serial"])

    def _record_request(self, peer, packet, target=None):
        """The popup's Record or Stop (popup-record-v1): answered at once, then done."""
        request_id, action, tab = packet.get("requestId"), packet.get("action"), packet.get("tabId")
        reply = dict(type="recordRequestResult", requestId=request_id, ok=True)
        if not isinstance(request_id, str) or action not in ("start", "stop") or type(tab) is not int:
            reply.update(ok=False, error="Choose a meeting to record.", code="invalid")
        elif action == "start" and self.policy.recording(peer.key(tab)) is not None:
            reply.update(
                ok=False, error="A recording is already running. Stop it before starting another.", code="busy"
            )
        elif action == "stop" and target is None:
            reply.update(ok=False, error="This recording has already ended.", code="gone")
        with contextlib.suppress(OSError, ValueError):
            peer.send(reply)
        if reply["ok"]:
            with contextlib.suppress(OSError, ValueError, TimeoutError):
                if action == "start":
                    self.user_record(peer.key(tab), packet.get("callId"))
                elif target[0] == "capture":
                    capture = target[1]
                    if not (capture.finished or capture.stopping or capture.stop_requested.is_set()):
                        self.user_stop(peer.key(tab), capture=capture)
                elif target[0] == "serial":
                    self.user_stop(peer.key(tab), serial=target[1])

    # -- user actions --------------------------------------------------------------

    def user_record(self, key, call_id=None):
        with self.lock:
            if self.policy.recording(key) is not None or self.registry.for_key(key) is not None:
                raise ValueError("This meeting is already being recorded")
            peer, tab = self._peer_for(key)
            if peer is None or tab not in peer.rows:
                raise ValueError("This meeting is no longer available")
            call_id = call_id or peer.rows[tab].get("callId")
            submission = self._enqueue(self.policy.user_record(self._now(), key, call_id))
        self._launch(submission, wait=True)

    def user_stop(self, key, *, discard=False, reason="user", capture=None, serial=None):
        """Stop key's recording; with `capture` (or the policy recording
        `serial`), that recording only: through the policy when it is the one
        the policy follows, else directly (the tab's previous recording, say,
        while the policy follows its next), never the tab's next one."""
        with self.lock:
            current = self.policy.serial(key)
            if capture is not None:
                tracked = current is not None and getattr(capture, "policy_serial", None) == current
            else:
                tracked = current is not None and serial in (None, current)
            if not tracked and capture is None and serial is not None:
                capture = self._capture_of(key, serial, live=True)
                if capture is None:
                    return  # It ended already; the tab's next recording is not it.
            submission = self._enqueue(self.policy.user_stop(self._now(), key, discard=discard) if tracked else [])
        if tracked:
            self._launch(submission, wait=True)
            return
        # A recording the policy does not follow (the popup's whole tab, a capture without its tab).
        capture = capture or self.registry.for_key(key)
        if capture is not None:
            self._stop(key, reason, capture=capture)
            if discard:
                self._discard(key, capture)

    def start_all(self, *, group_id=None, only=None):
        with self.lock:
            group = self.groups.setdefault(group_id, dict(cancelled=False)) if group_id else None
            targets = []
            for peer in self.peers.values():
                for tab, row in peer.rows.items():
                    identifier = f"{peer.id}:{tab}"
                    if only is not None and identifier != only.get("id"):
                        continue
                    if only is None and not (row.get("heard") or row.get("sourceCount", 0) > 0):
                        continue
                    targets.append((identifier, peer.key(tab), row))
        failures, skipped = [], []

        def one(identifier, key, row):
            try:
                self.user_record(key)
            except (OSError, ValueError, TimeoutError) as error:
                if str(error) == "This meeting is already being recorded":
                    skipped.append(dict(id=identifier, reason="recording"))
                else:
                    failures.append(
                        dict(
                            id=identifier,
                            title=row.get("title"),
                            callGeneration=row.get("callId"),
                            error=str(error)[:500],
                            refusals=start_refusals(error),
                        )
                    )

        threads = [threading.Thread(target=one, args=target, daemon=True, name="ct-brw-start") for target in targets]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(self.command_timeout + 5)
        cancelled = bool(group and group["cancelled"])
        if cancelled:
            self.stop_all()
        with self.lock:
            self.groups.pop(group_id, None)
        return dict(
            self.snapshot(),
            failures=failures,
            skipped=skipped,
            attempted=len(targets) - len(skipped),
            cancelled=cancelled,
        )

    def stop_all(self, directory=None, *, cancel_groups=(), quitting_pid=None, quitting_generation=0, reason="user"):
        """Stop recordings: one folder's, or (directory None) every one, including
        Starts still queued or awaiting the browser's admission. Acknowledged
        only once none of them can still begin recording."""
        quitting = quitting_pid is not None
        with self.lock:
            for group in cancel_groups if isinstance(cancel_groups, list) else ():
                if group in self.groups:
                    self.groups[group]["cancelled"] = True
            if quitting:
                self.paused_pids[quitting_pid] = max(self.paused_pids.get(quitting_pid, -1), quitting_generation)
        self._sync_auto()
        deadline = time.monotonic() + STOP_TIMEOUT
        live = {id(c) for c in self.registry.live()}
        serials = set()  # the policy recordings this stops, a Start's capture among them
        if directory is None:
            with self.lock:
                now = self._now()
                actions = []
                for key in list(self.policy.recordings):
                    if quitting:
                        # Quit ends the recording as it is: no suppression, no false-start Discard.
                        serial = self.policy.serial(key)
                        actions += self.policy.ended(now, key, serial)
                        actions.append(Action(now, "stop", key, reason="appQuit", serial=serial))
                    else:
                        actions += self.policy.user_stop(now, key)
                serials = {a.serial for a in actions if a.action == "stop" and a.serial is not None}
                submission = self._enqueue(actions)
            # Runs after each key's queued and pending Starts, which the stops cancelled first.
            drained = self._launch(submission, wait=True, deadline=deadline)
            captures = self.registry.live()
        else:
            drained = True
            captures = [c for c in self.registry.live() if c.directory and str(c.directory) == directory]

        def one(capture):
            key = self.registry.key_of(capture)
            if quitting:
                serial = getattr(capture, "policy_serial", None)
                with self.lock:
                    submission = self._enqueue(
                        self.policy.ended(self._now(), key, serial) if serial is not None else []
                    )
                self._launch(submission)
                self._stop(key, "appQuit", capture=capture)
            else:
                self.user_stop(key, reason=reason, capture=capture)

        threads = [threading.Thread(target=one, args=(c,), daemon=True, name="ct-brw-stop") for c in captures]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(max(0.0, deadline - time.monotonic()))
        if not drained:
            # A Start this Stop cancelled has not answered: it could still open a recording.
            raise TimeoutError("The browser has not confirmed the recording stopped")
        # What was live, and what a cancelled Start opened before the stop behind it ran.
        stopped = [
            str(c.directory)
            for c in self.registry.values()
            if c.directory is not None
            and (c in captures or directory is None and (id(c) in live or getattr(c, "policy_serial", None) in serials))
        ]
        return dict(self.snapshot(), stoppedPaths=stopped)

    def discard(self, directory):
        capture = self.registry.by_directory(directory)
        if capture is None:
            with self.lock:
                for entry in self.recordings:
                    if entry["path"] == directory:
                        entry["discard"] = True
                        entry.pop("stopCause", None)
            self._changed()
            return self.snapshot()
        key = self.registry.key_of(capture)
        if capture.finished:
            self._discard(key, capture)
        else:
            self.user_stop(key, discard=True, capture=capture)
        return self.snapshot()

    def configure(self, enabled):
        if type(enabled) is not bool:
            raise ValueError("Invalid automatic recording setting")
        self.config.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.config.with_suffix(".tmp")
        temporary.write_text(json.dumps(dict(autoRecord=enabled)) + "\n")
        os.replace(temporary, self.config)
        with self.lock:
            self.auto_record = enabled
            self.auto_record_revision = max(self.auto_record_revision + 1, time.monotonic_ns())
        self._sync_auto()
        self._changed()
        return self.snapshot()

    def pipewire_changed(self, mic, output, call_output=None):
        with self.lock:
            self.browser_streams = dict(mic=bool(mic), output=bool(output))
            submission = self._enqueue(self.policy.pipewire(self._now(), mic, output, call_output))
        self._launch(submission)
        self._changed()

    # -- state for the app -----------------------------------------------------------

    def busy(self):
        with self.lock:
            return bool(
                self.registry.live()
                or self.pending_starts
                or self._queues
                or self._fallback_starts
                or self.groups
                or any(p.pending or p.sessions for p in self.peers.values())
            )

    def snapshot(self):
        captures = self.registry.values()
        owned = {id(c): c.snapshot() for c in captures if c.directory is not None}
        with self.lock:
            peers = [p for p in self.peers.values() if not p.closed]
            meetings, statuses = [], []
            for capture in captures:
                if id(capture) not in owned:
                    continue
                key = getattr(capture, "key", None)
                value = owned[id(capture)]
                identifier = self._meeting_id(key) if isinstance(key, tuple) and key[0] != "capture" else None
                phase = "saving" if value.get("stopping") else "recording" if value.get("recording") else None
                statuses.append(
                    dict(
                        value,
                        id=identifier or "capture:" + str(capture.capture_id),
                        tabId=key[1] if isinstance(key, tuple) else None,
                        phase=phase,
                        automatic=getattr(capture, "automatic", False),
                        route=getattr(capture, "route", "browser"),
                    )
                )
            # A Start awaiting the browser, or decided and queued behind its key's earlier actions.
            starting = {key: pending["automatic"] for key, pending in self.pending_starts.items()}
            for key, jobs in self._queues.items():
                for action in (a for job in jobs for a in job.actions if a.action == "start"):
                    if action.serial not in self._cancelled:
                        starting.setdefault(key, action.automatic)
            for key, automatic in starting.items():
                if self.registry.for_key(key) is None and (identifier := self._meeting_id(key)):
                    statuses.append(
                        dict(
                            id=identifier,
                            tabId=key[1],
                            recording=False,
                            starting=True,
                            stopping=False,
                            phase="starting",
                            path=None,
                            automatic=automatic,
                        )
                    )
            by_id = {s["id"]: s for s in statuses}
            for peer in peers:
                for tab, row in peer.rows.items():
                    identifier = f"{peer.id}:{tab}"
                    status = by_id.get(identifier, {})
                    meeting = {k: v for k, v in row.items() if k != "callId"}
                    meeting.update(
                        id=identifier,
                        callGeneration=row.get("callId"),
                        recording=bool(status.get("recording")),
                        path=status.get("path"),
                        busy=tab in peer.busy_tabs()
                        or peer.key(tab) in self.pending_starts
                        or peer.key(tab) in starting,
                        browserRecording=bool(peer.sessions),
                        error=peer.error,
                    )
                    meetings.append(meeting)
            ready = [p for p in peers if p.hello_seen and p.status_seen]
            return dict(
                identity=dict(self.identity),
                # Kept for clients before protocol 3: without it they would
                # signal this process instead of asking (and being refused).
                idleShutdown=True,
                brokerBusy=self.busy(),
                protocol=PROTOCOL,
                browsers=len(peers),
                connectedBrowsers=len(ready),
                browserPeers=[p.health_peer() for p in ready],
                browserNames=sorted({p.browser_name for p in ready if p.browser_name}),
                appTooOld=self.app_too_old is not None and self.clock() - self.app_too_old <= APP_TOO_OLD_S,
                autoRecord=self.auto_record,
                autoRecordRevision=self.auto_record_revision,
                browserStreams=dict(self.browser_streams),
                meetings=meetings,
                recordings=[dict(r) for r in self.recordings],
                statuses=statuses,
            )

    def _run_pushes(self):
        """Push each app the top-level fields that changed: on every change, and
        while a recording runs, its levels every LIVE_PUSH_S."""
        while not self.closed.is_set():
            live = bool(self.registry.live())
            self._changed_flag.wait(LIVE_PUSH_S if live else None)
            if self.closed.is_set():
                return
            self.closed.wait(PUSH_SETTLE_S)
            self._changed_flag.clear()
            with self._push_lock:
                with self.lock:
                    applications = list(self.applications.values())
                if not applications:
                    continue
                try:
                    snapshot = self.snapshot()
                except Exception:
                    LOG.exception("Could not build the state for the app")
                    continue
                for application in applications:
                    self._push(application, snapshot)

    @staticmethod
    def _push(application, snapshot):
        with application.write_lock:
            previous = application.sent or {}
            changed = {k: v for k, v in snapshot.items() if previous.get(k) != v}
            if not changed and application.sent is not None:
                return
            try:
                send_packet(application.stream, dict(type="state", changed=changed))
                application.sent = snapshot
            except (OSError, ValueError):
                pass  # Its reader sees the EOF and unregisters it.

    def _run_timers(self):
        """Fire the policy's timers (reload hold, fallback start and end)."""
        with self._timers:
            while not self.closed.is_set():
                due = self.policy.next_due()
                now = self._now()
                if due is None or due > now:
                    self._timers.wait(None if due is None else (due - now) / 1000)
                    continue
                # Queued in this hold; its I/O runs off the lock.
                submission = self._enqueue(self.policy.advance(now))
                if submission.jobs:
                    threading.Thread(target=self._launch, args=(submission,), daemon=True, name="ct-brw-due").start()

    # -- connections ---------------------------------------------------------------

    def _serve_application(self, connection, stream, packet):
        pid, _, _ = _peer_credentials(connection)
        generation = packet.get("generation", 0)
        if type(generation) is not int or generation < 0:
            raise ValueError("Invalid application generation")
        application = Application(stream, pid, packet.get("active", True) is True, generation, connection)
        key = object()
        send_packet(stream, dict(ready=True, protocol=PROTOCOL))
        with self.lock:
            self.applications[key] = application
        try:
            self._sync_auto()
            with self._push_lock:
                # Taken and sent in turn with the worker's: a Stop's newer state never precedes it.
                self._push(application, self.snapshot())
            while (packet := read_packet(stream)) is not None:
                revision = packet.get("generation", 0)
                if type(packet.get("active")) is bool and type(revision) is int and revision >= application.generation:
                    with self.lock:
                        application.generation, application.active = revision, packet["active"]
                    self._sync_auto()
        finally:
            with self.lock:
                self.applications.pop(key, None)
            self._sync_auto()

    def _app_request(self, connection, packet):
        action = packet.get("action")
        if action == "status":
            return self.snapshot()
        if action == "shutdown":
            # Only the service ends itself (D-1406). Clients from before
            # protocol 3 still ask; they keep it.
            return dict(shutdown=False, reason="selfManaged")
        if action == "start-all":
            return self.start_all(group_id=packet.get("groupId"), only=packet.get("only"))
        if action == "stop-all":
            pid, _, _ = _peer_credentials(connection)
            return self.stop_all(
                packet.get("directory"),
                cancel_groups=packet.get("cancelGroups", []),
                quitting_pid=pid if packet.get("quitting") is True else None,
                quitting_generation=packet.get("generation", 0),
                reason=packet.get("reason", "user"),
            )
        if action == "configure":
            return self.configure(packet.get("autoRecord"))
        if action == "discard":
            return self.discard(packet.get("directory"))
        if action == "selection":
            capture = self.registry.by_directory(packet.get("directory"))
            if capture is None:
                raise ValueError("This meeting is no longer recording")
            return capture.select(packet.get("me"), packet.get("others"), retry=packet.get("retry") is True)
        if action == "start":
            self.user_record(self._target(packet.get("id"))[0])
            return self.snapshot()
        if action == "stop":
            key, capture = self._target(packet.get("id"))
            if capture is None:
                # A meeting: the recording the policy follows on it, if any.
                with self.lock:
                    serial = self.policy.serial(key)
                capture = self._capture_of(key, serial)
            self.user_stop(key, capture=capture)
            return dict(self.snapshot(), stoppedPath=str(capture.directory) if capture and capture.directory else None)
        raise ValueError("Invalid meeting command")

    def handle(self, connection):
        with connection:
            stream = connection.makefile("rwb")
            try:
                packet = read_packet(stream)
                role = packet.get("role") if packet else None
                if role == "extension":
                    self._serve_extension(stream, connection, packet)
                elif role == "audio":
                    self.registry.serve_audio(stream)
                elif role == "application":
                    self._serve_application(connection, stream, packet)
                elif role == "meter":
                    from .spectro_transport import serve_meter

                    serve_meter(self, connection, stream, packet.get("path"))
                elif role == "app":
                    try:
                        result = self._app_request(connection, packet)
                    except (OSError, ValueError, TimeoutError) as error:
                        result = {"error": str(error)}
                    send_packet(stream, result)
            except (OSError, ValueError) as error:
                LOG.debug("Connection ended: %s", error)
            finally:
                with contextlib.suppress(OSError, ValueError):
                    stream.close()  # flushing to a peer that left must not raise

    def close(self):
        self.closed.set()
        self._changed_flag.set()
        with self._timers:
            self._timers.notify_all()
        if self.pipewire is not None:
            self.pipewire.close()
        with self.lock:
            links = [a.connection for a in self.applications.values()]
            peers = list(self.peers.values())
        # The app and the companions see the service leave at once.
        for connection in links:
            with contextlib.suppress(OSError, AttributeError):
                connection.shutdown(socket.SHUT_RDWR)
        for peer in peers:
            peer.close()
        listener = self._listener
        if listener is not None:
            with contextlib.suppress(OSError):
                listener.shutdown(socket.SHUT_RDWR)

    def _serve_failure(self, step, error):
        """Log a survived accept-loop failure: in full once, then only on change."""
        key = f"{type(error).__name__}: {error}"
        if self._serve_failures.get(step) != key:
            self._serve_failures[step] = key
            LOG.error("Browser service %s failed; recordings continue", step, exc_info=error)

    def _watch_installation(self, interval, changed):
        """D-1406: the service alone notices that its own installation changed.

        Off the accept loop: a Flatpak asks its host, which may take seconds.
        An update still being installed is not a change yet.
        """
        from .broker_identity import installation_changed

        while not self.closed.wait(interval):
            try:
                if installation_changed(self.identity):
                    LOG.info("Browser service installation changed; closing once idle")
                    changed.set()
                    return
            except (OSError, ValueError) as error:
                LOG.debug("Browser service installation check deferred: %s", error)

    def serve(self, path, ready=None, *, idle_timeout=None, watch_pipewire=False, self_check=None):
        import fcntl

        path = Path(path)
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if path.parent.stat().st_uid != os.getuid() or path.parent.stat().st_mode & 0o077:
            raise PermissionError("Browser service directory must be private to this user")
        with path.with_suffix(".lock").open("w") as lock_file:
            try:
                fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return
            path.unlink(missing_ok=True)
            with socket.socket(socket.AF_UNIX) as server:
                server.bind(str(path))
                path.chmod(0o600)
                server.listen(16)
                server.settimeout(0.5)
                self._listener = server
                if watch_pipewire and self.policy.linux:
                    from .pipewire_watch import PipeWireWatch

                    self.pipewire = PipeWireWatch(self.pipewire_changed)
                if ready:
                    ready.set()
                idle_since = time.monotonic()
                cause = "it was asked to close"
                installation_changed = threading.Event()
                if self_check is not None:
                    threading.Thread(
                        target=self._watch_installation,
                        args=(self_check, installation_changed),
                        name="ct-brk-self",
                        daemon=True,
                    ).start()
                try:
                    while not self.closed.is_set():
                        if not path.parent.is_dir():
                            cause = "its socket directory was removed"
                            break
                        connection = None
                        try:
                            connection, _ = server.accept()
                        except TimeoutError:
                            pass
                        except OSError as error:
                            if self.closed.is_set():
                                break
                            if error.errno in LISTENER_BROKEN:
                                cause = f"its listening socket failed: {error}"
                                raise
                            # A full descriptor table or an aborted peer is transient.
                            self._serve_failure("accept", error)
                            self.closed.wait(ACCEPT_RETRY)
                        if connection is not None:
                            try:
                                if _peer_credentials(connection)[1] != os.getuid():
                                    connection.close()
                                else:
                                    idle_since = time.monotonic()
                                    threading.Thread(
                                        target=self.handle, args=(connection,), daemon=True, name="ct-brw-conn"
                                    ).start()
                            except Exception as error:
                                connection.close()
                                self._serve_failure("admit", error)
                        if installation_changed.is_set():
                            # Decided under the lock: a Start that takes it
                            # later sees the service closed and starts nothing.
                            with self.lock:
                                updating = not self.busy()
                                if updating:
                                    self.closed.set()
                            if updating:
                                cause = "its installation changed"
                                break
                        if idle_timeout is not None:
                            with self.lock:
                                active = self.peers or self.applications or self.registry.live()
                            if active:
                                idle_since = time.monotonic()
                            elif time.monotonic() - idle_since >= idle_timeout:
                                cause = "it was idle"
                                break
                except BaseException as error:
                    if isinstance(error, KeyboardInterrupt):
                        cause = "it was interrupted (SIGINT)"
                    elif not isinstance(error, OSError) or error.errno not in LISTENER_BROKEN:
                        cause = f"{type(error).__name__}: {error}"
                    raise
                finally:
                    self._listener = None
                    path.unlink(missing_ok=True)
                    live = self.registry.live()
                    if live:
                        LOG.warning("Browser service closing because %s; finishing %d recording(s)", cause, len(live))
                    else:
                        LOG.info("Browser service closing because %s", cause)
                    self.close()
                    self.registry.close()
                    self.workers.shutdown(wait=False, cancel_futures=True)


def _stop_sent(capture):
    """Whether `capture` was stopped already (it is saving, or saved)."""
    requested = getattr(capture, "stop_requested", None)
    return bool(
        getattr(capture, "finished", False)
        or getattr(capture, "stopping", False)
        or (requested is not None and requested.is_set())
    )


def _meeting_uuid(capture):
    """The recording's opaque Library id (its folder's UUID), for the call history."""
    directory = getattr(capture, "directory", None) if capture is not None else None
    if directory is None:
        return None
    from .library import meeting_id

    return meeting_id(Path(directory))


def _failure_reason(error):
    """A content-free code for a Start that failed (the call history)."""
    from .refusals import NothingOpened

    if isinstance(error, (StartRefused, StartRejected)):
        return "rejected"
    if isinstance(error, NothingOpened):
        return "nothingOpened"
    if isinstance(error, StartCancelled):
        return "cancelled"
    if isinstance(error, TimeoutError):
        return "timeout"
    return LOCAL_DETAILS.get(str(error), "error")


def _end_reason(reason):
    """The session end reason a policy stop writes (SPEC.md end reasons)."""
    return "user" if reason in ("user", "superseded") else reason


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--serve", required=True)
    parser.add_argument("--idle-timeout", type=float)
    args = parser.parse_args()
    if args.idle_timeout is not None and args.idle_timeout <= 0:
        parser.error("idle timeout must be positive")
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    service = BrowserService(require_application=True)
    LOG.info("Browser service started: %s", service.identity)
    signal.signal(signal.SIGTERM, lambda *_: service.close())
    with contextlib.suppress(KeyboardInterrupt):
        service.serve(args.serve, idle_timeout=args.idle_timeout, watch_pipewire=True, self_check=SELF_CHECK_INTERVAL)


if __name__ == "__main__":
    main()
