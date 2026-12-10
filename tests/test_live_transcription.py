# SPDX-License-Identifier: GPL-3.0-or-later
"""D-1283: resource-aware transcription while recording and the live partial transcript.

gi-free and deterministic (D88): every resource sample, clock tick and worker
event is scripted; waits are on events, never on wall-clock sleeps.
"""

from __future__ import annotations

import json
import threading
from pathlib import Path

import pytest

from cassini_talk import live_resources, recognition_cache
from cassini_talk.live_resources import LiveTranscriptionGate, QuotaSample, Sample, free_cpus, read_sample
from cassini_talk.live_transcript import LiveSegment, LiveTranscripts, segment_text
from cassini_talk.recording_session import RecordingSession
from cassini_talk.transcription import (
    RECOGNITION_CACHE_FILE,
    TranscriptionMode,
    TranscriptionQueue,
    recognition_cache_model,
)

GIB = 1024 * 1024 * 1024


# --- Resource gate ---------------------------------------------------------------------------


def roomy(memory=4 * GIB):
    return dict(free=6.0, memory=memory)


def test_gate_starts_with_one_roomy_sample_and_never_on_small_machines():
    gate = LiveTranscriptionGate(probe=lambda _pid: None, cpus=8)
    assert gate.allowed is False
    assert gate.observe(6.0, 4 * GIB) is True

    small = LiveTranscriptionGate(probe=lambda _pid: None, cpus=live_resources.MIN_CPUS - 1)
    assert small.observe(float(live_resources.MIN_CPUS - 1), 64 * GIB) is False


def test_gate_defers_start_until_there_is_room_for_cpu_and_memory():
    gate = LiveTranscriptionGate(probe=lambda _pid: None, cpus=8)
    assert gate.observe(None, 4 * GIB) is False  # No CPU delta yet: never start blind.
    assert gate.observe(live_resources.RESUME_FREE_CPUS - 0.5, 4 * GIB) is False
    assert gate.observe(6.0, live_resources.RESUME_MEMORY - 1) is False
    assert gate.observe(live_resources.RESUME_FREE_CPUS, live_resources.RESUME_MEMORY) is True


def test_gate_pauses_after_consecutive_busy_samples_and_resumes_with_hysteresis():
    gate = LiveTranscriptionGate(probe=lambda _pid: None, cpus=8)
    assert gate.observe(6.0, 4 * GIB)
    busy = live_resources.PAUSE_FREE_CPUS - 0.5
    # One busy sample (a compile spike) is not enough; a good one in between resets it.
    assert gate.observe(busy, 4 * GIB) is True
    assert gate.observe(6.0, 4 * GIB) is True
    assert gate.observe(busy, 4 * GIB) is True
    assert gate.observe(busy, 4 * GIB) is False
    # Between the pause and resume thresholds it stays paused.
    between = (live_resources.PAUSE_FREE_CPUS + live_resources.RESUME_FREE_CPUS) / 2
    for _ in range(5):
        assert gate.observe(between, 4 * GIB) is False
    # A resume needs RESUME_AFTER roomy samples in a row.
    assert gate.observe(6.0, 4 * GIB) is False
    assert gate.observe(6.0, 4 * GIB) is True


def test_gate_pauses_at_once_when_memory_runs_short():
    gate = LiveTranscriptionGate(probe=lambda _pid: None, cpus=8)
    assert gate.observe(6.0, 4 * GIB)
    assert gate.observe(6.0, live_resources.PAUSE_MEMORY - 1) is False
    # Unknown CPU keeps the decision; unknown memory does not block.
    assert gate.observe(None, None) is False


def test_free_cpus_does_not_count_the_recognition_child():
    previous = Sample(total=1000, idle=200, worker=100, worker_pid=7)
    # 800 busy ticks of 1000, 700 of them the recognition child: others use 10 %.
    current = Sample(total=2000, idle=400, worker=800, worker_pid=7)
    assert free_cpus(previous, current, 8) == pytest.approx(8 * 0.9)
    # The child changed in between: no comparable delta.
    assert free_cpus(previous, Sample(total=2000, idle=400, worker=0, worker_pid=None), 8) is None
    # No elapsed time: no decision.
    assert free_cpus(previous, previous, 8) is None


def test_gate_check_samples_once_per_interval_on_the_injected_clock():
    now = [0.0]
    samples = iter(
        [
            Sample(total=0, idle=0, memory_available=4 * GIB),
            Sample(total=1000, idle=900, memory_available=4 * GIB),  # 10 % busy of 8 CPUs
            Sample(total=2000, idle=1000, memory_available=4 * GIB),  # 90 % busy
            Sample(total=3000, idle=1100, memory_available=4 * GIB),  # 90 % busy
        ]
    )
    calls = []

    def probe(pid):
        calls.append(pid)
        return next(samples)

    gate = LiveTranscriptionGate(probe=probe, cpus=8, clock=lambda: now[0], interval=2.0)
    assert gate.check() is False  # First sample: no delta yet.
    now[0] = 1.0
    assert gate.check() is False and len(calls) == 1  # Within the interval: no new sample.
    now[0] = 2.0
    assert gate.check(worker_pid=None) is True
    now[0] = 4.0
    assert gate.check() is True  # One busy sample.
    now[0] = 6.0
    assert gate.check() is False  # Two in a row: paused.
    gate.reset()
    assert gate.allowed is False


def test_gate_keeps_its_decision_when_the_probe_fails():
    gate = LiveTranscriptionGate(probe=lambda _pid: (_ for _ in ()).throw(OSError("no proc")), cpus=8)
    assert gate.check() is False
    gate.allowed = True
    gate._checked_at = None
    assert gate.check() is True


def test_gate_wait_returns_when_the_stop_event_is_set():
    gate = LiveTranscriptionGate(probe=lambda _pid: None, cpus=8, interval=3600)
    event = threading.Event()
    event.set()
    assert gate.wait(event) is True


def test_read_sample_parses_procfs(tmp_path):
    (tmp_path / "stat").write_text("cpu  100 20 30 400 50 6 7 8 9 10\ncpu0 1 2 3 4 5 6 7 8\n")
    (tmp_path / "meminfo").write_text("MemTotal: 16000000 kB\nMemAvailable:    2048 kB\n")
    worker = tmp_path / "4242"
    worker.mkdir()
    fields = ["S"] + ["0"] * 10 + ["11", "13"] + ["0"] * 30
    (worker / "stat").write_text("4242 (python3 (worker) x) " + " ".join(fields) + "\n")
    no_cgroup = tmp_path / "no-cgroup"
    sample = read_sample(4242, proc=tmp_path, affinity=None, cgroup_root=no_cgroup)
    assert sample == Sample(total=621, idle=450, worker=24, worker_pid=4242, memory_available=2048 * 1024, cpus=1)
    # A vanished child counts as zero; a missing /proc/stat gives no sample.
    assert read_sample(1, proc=tmp_path, affinity=None, cgroup_root=no_cgroup).worker == 0
    assert read_sample(None, proc=tmp_path / "missing", cgroup_root=no_cgroup) is None


def write_stat(proc, busy_cpus, ticks, host_cpus=32):
    """A /proc/stat after *ticks* per CPU where *busy_cpus* were fully busy and the rest idle."""
    lines = []
    for cpu in range(host_cpus):
        busy = ticks if cpu in busy_cpus else 0
        lines.append(f"cpu{cpu} {busy} 0 0 {ticks - busy} 0 0 0 0 0 0")
    total_busy = ticks * len(busy_cpus)
    head = f"cpu  {total_busy} 0 0 {ticks * host_cpus - total_busy} 0 0 0 0 0 0"
    (proc / "stat").write_text("\n".join([head, *lines]) + "\n")


def test_free_cpus_counts_only_the_permitted_cpus(tmp_path):
    # Review of #505: 32-CPU host, Cassini limited to CPUs 0-3, all four fully busy;
    # 28 idle CPUs elsewhere are no room for Cassini.
    (tmp_path / "meminfo").write_text("MemAvailable: 8000000 kB\n")
    no_cgroup = tmp_path / "no-cgroup"
    permitted = {0, 1, 2, 3}
    write_stat(tmp_path, permitted, 1000)
    previous = read_sample(None, proc=tmp_path, affinity=permitted, cgroup_root=no_cgroup)
    write_stat(tmp_path, permitted, 2000)
    current = read_sample(None, proc=tmp_path, affinity=permitted, cgroup_root=no_cgroup)
    assert previous.cpus == current.cpus == 4
    assert free_cpus(previous, current, 4) == pytest.approx(0.0)
    # The whole host's view would have reported 28 free CPUs.
    host = read_sample(None, proc=tmp_path, affinity=None, cgroup_root=no_cgroup)
    write_stat(tmp_path, permitted, 3000)
    assert free_cpus(host, read_sample(None, proc=tmp_path, affinity=None, cgroup_root=no_cgroup), 32) == (
        pytest.approx(28.0)
    )
    gate = LiveTranscriptionGate(probe=lambda _pid: None, cpus=4)
    assert gate.observe(free_cpus(previous, current, 4), 8 * GIB) is False
    # Busy permitted CPUs that are only the recognition child still leave room.
    child = Sample(total=8000, idle=0, worker=4000, worker_pid=9, cpus=4)
    start = Sample(total=0, idle=0, worker=0, worker_pid=9, cpus=4)
    assert free_cpus(start, child, 4) == pytest.approx(2.0)
    # The permitted set changed between samples: not comparable.
    assert free_cpus(Sample(total=0, idle=0, cpus=8), child, 4) is None


def write_cgroup_scope(directory, quota_cpus, usage_usec):
    directory.mkdir(parents=True, exist_ok=True)
    quota_text = "max" if quota_cpus is None else str(int(quota_cpus * 100000))
    (directory / "cpu.max").write_text(f"{quota_text} 100000\n")
    (directory / "cpu.stat").write_text(f"usage_usec {usage_usec}\nuser_usec 0\nsystem_usec 0\n")
    return directory


def write_cgroup(root, quota_cpus, usage_usec):
    write_cgroup_scope(root, None, 0)
    return write_cgroup_scope(root / "user.slice" / "app", quota_cpus, usage_usec)


def write_worker_stat(proc, pid, ticks):
    worker = proc / str(pid)
    worker.mkdir(parents=True, exist_ok=True)
    fields = ["S"] + ["0"] * 10 + [str(ticks), "0"] + ["0"] * 30
    (worker / "stat").write_text(f"{pid} (worker) " + " ".join(fields) + "\n")


def test_free_cpus_under_a_cgroup_quota_counts_the_quota_and_takes_out_the_child(tmp_path):
    # Review of #505: all 32 CPUs permitted and idle host-wide, but a 4-CPU quota fully used.
    proc = tmp_path / "proc"
    (proc / "self").mkdir(parents=True)
    (proc / "self" / "cgroup").write_text("0::/user.slice/app\n")
    (proc / "meminfo").write_text("MemAvailable: 8000000 kB\n")
    cgroup = tmp_path / "cgroup"
    everything = set(range(32))
    now = [0]

    def sample(worker_pid=None):
        return read_sample(worker_pid, proc=proc, affinity=everything, cgroup_root=cgroup, clock=lambda: now[0])

    write_stat(proc, {0, 1, 2, 3}, 100)
    write_cgroup(cgroup, 4, 0)
    previous = sample()
    assert previous.quotas == (QuotaSample("/user.slice/app", 4.0, 0),)
    # One second later: the cgroup used 4 CPU-seconds.
    write_stat(proc, {0, 1, 2, 3}, 200)
    write_cgroup(cgroup, 4, 4_000_000)
    now[0] = 1_000_000_000
    current = sample()
    assert free_cpus(previous, current, 4) == pytest.approx(0.0)
    gate = LiveTranscriptionGate(probe=lambda _pid: None, cpus=4)
    assert gate.observe(free_cpus(previous, current, 4), 8 * GIB) is False

    # Half the quota used, all of it the recognition child: the child never pauses itself.
    ticks = live_resources.TICKS_PER_SECOND
    start = Sample(
        total=0,
        idle=0,
        worker=0,
        worker_pid=7,
        cpus=32,
        quotas=(QuotaSample("/user.slice/app", 4.0, 0),),
        clock=0,
    )
    after = Sample(
        total=32 * ticks,
        idle=30 * ticks,
        worker=2 * ticks,
        worker_pid=7,
        cpus=32,
        quotas=(QuotaSample("/user.slice/app", 4.0, 2_000_000),),
        clock=1_000_000,
    )
    assert free_cpus(start, after, 4) == pytest.approx(4.0)
    # Others use 3 of the 4 quota CPUs (plus 1 for the child): 1 free.
    others = Sample(
        total=32 * ticks,
        idle=28 * ticks,
        worker=ticks,
        worker_pid=7,
        cpus=32,
        quotas=(QuotaSample("/user.slice/app", 4.0, 4_000_000),),
        clock=1_000_000,
    )
    assert free_cpus(start, others, 4) == pytest.approx(1.0)
    # The quota appeared, disappeared or changed between samples: not comparable.
    no_quota = Sample(total=0, idle=0, worker_pid=7, cpus=32)
    assert free_cpus(no_quota, after, 4) is None
    assert free_cpus(start, Sample(total=32 * ticks, idle=30 * ticks, worker_pid=7, cpus=32), 4) is None


def test_free_cpus_under_nested_cgroup_quotas_takes_the_tightest_remaining_headroom(tmp_path):
    # Review of #505 round 2: Cassini's idle 4-CPU cgroup sits beneath an 8-CPU parent
    # fully consumed by siblings; the gate must see ~0 free CPUs and defer recognition.
    proc = tmp_path / "proc"
    (proc / "self").mkdir(parents=True)
    (proc / "self" / "cgroup").write_text("0::/user.slice/app\n")
    (proc / "meminfo").write_text("MemAvailable: 8000000 kB\n")
    cgroup = tmp_path / "cgroup"
    parent = cgroup / "user.slice"
    app = parent / "app"
    everything = set(range(32))
    ticks = live_resources.TICKS_PER_SECOND
    now = [0]

    def sample(worker_pid=None):
        return read_sample(worker_pid, proc=proc, affinity=everything, cgroup_root=cgroup, clock=lambda: now[0])

    write_cgroup_scope(cgroup, None, 0)
    write_cgroup_scope(parent, 8, 0)
    write_cgroup_scope(app, 4, 0)
    write_stat(proc, set(range(8)), ticks)
    previous = sample()
    assert previous.quotas == (QuotaSample("/user.slice", 8.0, 0), QuotaSample("/user.slice/app", 4.0, 0))

    # One second later: siblings exhaust the 8-CPU parent while Cassini's 4-CPU child is idle.
    write_cgroup_scope(parent, 8, 8_000_000)
    write_cgroup_scope(app, 4, 0)
    write_stat(proc, set(range(8)), 2 * ticks)
    now[0] = 1_000_000_000
    current = sample()
    headroom = free_cpus(previous, current, 4)
    assert headroom == pytest.approx(0.0)
    gate = LiveTranscriptionGate(probe=lambda _pid: None, cpus=4)
    assert gate.observe(headroom, 8 * GIB) is False

    # Recognition child runs inside both scopes: its usage is subtracted in each scope without
    # double-subtracting, and the smaller remaining headroom wins.
    write_worker_stat(proc, 7, 0)
    write_cgroup_scope(parent, 8, 10_000_000)
    write_cgroup_scope(app, 4, 1_000_000)
    write_stat(proc, set(range(6)), 3 * ticks)
    now[0] = 2_000_000_000
    s0 = sample(worker_pid=7)

    # Siblings use 3.5 CPUs, Cassini non-worker uses 0.5 CPUs, recognition child uses 2.0 CPUs:
    # parent delta = 6.0 CPUs -> headroom 8.0 - (6.0 - 2.0) = 4.0;
    # app delta    = 2.5 CPUs -> headroom 4.0 - (2.5 - 2.0) = 3.5.
    write_worker_stat(proc, 7, 2 * ticks)
    write_cgroup_scope(parent, 8, 16_000_000)
    write_cgroup_scope(app, 4, 3_500_000)
    write_stat(proc, set(range(6)), 4 * ticks)
    now[0] = 3_000_000_000
    s1 = sample(worker_pid=7)
    roomy = free_cpus(s0, s1, 4)
    assert roomy == pytest.approx(3.5)
    assert gate.observe(roomy, 8 * GIB) is True

    # Siblings now consume 6.5 CPUs while the recognition child uses 1.5 CPUs in both scopes:
    # parent delta = 8.0 CPUs -> headroom 8.0 - (8.0 - 1.5) = 1.5;
    # app delta    = 1.5 CPUs -> headroom 4.0 - (1.5 - 1.5) = 4.0;
    # minimum headroom is 1.5 (< PAUSE_FREE_CPUS).
    write_worker_stat(proc, 7, int(3.5 * ticks))
    write_cgroup_scope(parent, 8, 24_000_000)
    write_cgroup_scope(app, 4, 5_000_000)
    write_stat(proc, set(range(8)), 5 * ticks)
    now[0] = 4_000_000_000
    s2 = sample(worker_pid=7)
    tight = free_cpus(s1, s2, 4)
    assert tight == pytest.approx(1.5)
    assert LiveTranscriptionGate(probe=lambda _pid: None, cpus=4).observe(tight, 8 * GIB) is False


# --- Live transcript store -------------------------------------------------------------------


def segment(ms, text="hello", track="microphone", key=None):
    return LiveSegment(ms, track, key or f"{ms:064x}:{16000}", "microphone", text)


def test_live_transcript_orders_by_session_time_dedupes_and_reads_incrementally(tmp_path):
    live = LiveTranscripts()
    folder = tmp_path / "meeting"
    assert live.since(folder) == ((), (0, 0), False)
    assert live.add([folder], segment(2000, "second"))
    assert live.add([folder], segment(500, "first", track="system"))
    assert not live.add([folder], segment(2000, "second"))  # Same track and key.
    assert not live.add([folder], segment(9000, ""))  # Nothing to show.
    new, cursor, reset = live.since(folder)
    assert reset is True and [s.text for s in new] == ["second", "first"]  # A first read; arrival order.
    assert live.add([folder], segment(1000, "middle"))
    more, cursor2, reset2 = live.since(folder, cursor)
    assert not reset2 and [s.text for s in more] == ["middle"]
    assert live.since(folder, cursor2)[0] == ()
    assert live.has(folder)
    # Cleared and recreated: the reader starts over.
    live.clear(folder)
    assert live.since(folder, cursor2) == ((), (0, 0), True)
    live.add([folder], segment(0, "again"))
    again, _cursor, reset3 = live.since(folder, cursor2)
    assert reset3 and [s.text for s in again] == ["again"]


def test_live_transcript_bounded_snapshot_returns_the_newest_segments_in_session_order(tmp_path):
    # Review of #505: opening a long recording reads at most *limit* segments.
    live = LiveTranscripts()
    folder = tmp_path / "meeting"
    history = 10_000
    # Arrival order differs from session order (two tracks interleave late).
    for index in reversed(range(history)):
        live.add([folder], segment(index * 10, f"line {index}"))
    segments, cursor, reset = live.since(folder, None, 300)
    assert reset and len(segments) == 300
    assert [item.session_ms for item in segments] == [index * 10 for index in range(history - 300, history)]
    assert cursor[1] == history
    assert live.since(folder, cursor, 300)[0] == ()
    # A later burst bigger than the limit gives its newest *limit* in session order.
    for index in range(history, history + 1000):
        live.add([folder], segment(index * 10, f"line {index}"))
    burst, cursor, reset = live.since(folder, cursor, 300)
    assert not reset and [item.session_ms for item in burst] == [
        index * 10 for index in range(history + 700, history + 1000)
    ]
    # Unbounded readers still get everything that arrived.
    assert len(live.since(folder)[0]) == history + 1000


def test_live_transcript_links_aliases_and_drops_the_oldest_recordings(tmp_path):
    live = LiveTranscripts(max_recordings=2)
    session, published = tmp_path / "session", tmp_path / "published"
    live.add([session], segment(0, "one"))
    live.link([session, published])
    assert [s.text for s in live.since(published)[0]] == ["one"]
    live.clear(published)
    assert not live.has(session)
    for name in ("a", "b", "c"):
        live.add([tmp_path / name], segment(0, name))
    assert not live.has(tmp_path / "a") and live.has(tmp_path / "b") and live.has(tmp_path / "c")


def test_segment_text_prefers_text_then_words():
    assert segment_text(dict(text="  Hello \n there ", relativeWords=[])) == "Hello there"
    assert segment_text(dict(text="", relativeWords=[dict(text=" Hi"), dict(text="you "), dict(text=" ")])) == "Hi you"
    assert segment_text(None) == "" and segment_text(dict(text=None, words=None)) == ""


# --- Worker follow loop: pause and resume ----------------------------------------------------


class ScriptedReader:
    """A StdinLineReader stand-in: one scripted command per read, then idle (None)."""

    def __init__(self, follower_box, script):
        self.box = follower_box
        self.script = list(script)
        self.reads = 0

    def try_readline(self, _timeout=0.0, **_kw):
        self.reads += 1
        if not self.script:
            raise AssertionError("follow loop kept reading after the script ended")
        command = self.script.pop(0)
        if callable(command):
            command = command(self.box["follower"])
        return None if command is None else (json.dumps(command) + "\n").encode()


def test_follow_loop_pause_stops_reading_and_recognising_until_resume(monkeypatch):
    pytest.importorskip("numpy")  # run_follow_loop builds its detector from speech_pipeline.
    from cassini_talk import session_follower

    box = {}

    class FakeFollower:
        def __init__(self, directory, model, identity, detector, *, on_cache_entry, on_segment, **_kw):
            self.steps = 0
            self.refreshes = 0
            self.tracks = {}
            self.segments_decoded = 0
            self.on_segment = on_segment
            box["follower"] = self

        def refresh(self):
            self.refreshes += 1

        def step(self):
            self.steps += 1
            self.on_segment(dict(key="k", sessionMs=self.steps * 1000, track="microphone", kind="microphone"))
            return True

        def all_drained(self):
            return False

        def export_prefixes(self):
            return {}

        def close_diarization_staging(self):
            pass

        def ready_for_diarizer_warm(self):
            return False

    monkeypatch.setattr(session_follower, "SessionFollower", FakeFollower)

    def expect(steps):
        def check(follower):
            assert follower.steps == steps, (follower.steps, steps)
            return None

        return check

    script = [
        None,  # step 1
        {"type": "follow-pause"},  # paused: no step
        expect(1),  # paused wait
        None,  # paused check
        expect(1),  # paused wait: still no step
        {"type": "follow-resume"},  # resumed: step 2
        expect(2),  # running again: step 3
        {"type": "follow-stop", "drain": False},
    ]
    emitted = []
    reader = ScriptedReader(box, script)
    action, _detector = session_follower.run_follow_loop(
        object(),
        Path("/nonexistent"),
        dict(directory="/tmp/x", model="whistle@" + "a" * 64),
        lambda kind, **payload: emitted.append((kind, payload)),
        reader=reader,
        detector=object(),
        prefix_store={},
    )
    assert action == "continue"
    follower = box["follower"]
    assert follower.steps == 3 and follower.refreshes == 3
    segments = [payload["segment"]["sessionMs"] for kind, payload in emitted if kind == "follow-segment"]
    assert segments == [1000, 2000, 3000]
    assert emitted[-1][0] == "follow-stopped"


def test_whistle_client_sends_pause_and_resume_and_accepts_segment_events_while_draining():
    from cassini_talk.whistle_client import WhistleClient

    class Pipe:
        def __init__(self):
            self.lines = []

        def write(self, data):
            self.lines.append(json.loads(data))

        def flush(self):
            pass

    client = WhistleClient.__new__(WhistleClient)
    client.worker_name = "Whistle"
    client.process = type("P", (), {"stdin": Pipe(), "poll": lambda self: None})()
    client.cancelled = threading.Event()
    client._process_lock = threading.Lock()
    client.pause_follow(True)
    client.pause_follow(False)
    assert client.process.stdin.lines == [{"type": "follow-pause"}, {"type": "follow-resume"}]

    replies = iter(
        [
            dict(type="follow-segment", segment=dict(key="k", sessionMs=0, track="t")),
            dict(type="follow-stopped"),
        ]
    )
    client._receive_line = lambda _timeout, raise_on_timeout=False: next(replies)
    seen = []
    assert client.stop_follow(drain=True, timeout=60, on_event=seen.append) == dict(type="follow-stopped")
    assert [event["type"] for event in seen] == ["follow-segment"]


# --- TranscriptionQueue: gate, pause and live transcript -------------------------------------


class ScriptedGate:
    """Decisions in order (the last repeats); wait() blocks only on the follower's stop event."""

    def __init__(self, decisions, *, block=False):
        self.decisions = list(decisions)
        self.block = block
        self.checks = []
        self.resets = 0
        self.waits = 0
        self.waited = threading.Event()

    def reset(self):
        self.resets += 1

    def check(self, worker_pid=None):
        self.checks.append(worker_pid)
        return self.decisions.pop(0) if len(self.decisions) > 1 else self.decisions[0]

    def wait(self, event):
        self.waits += 1
        self.waited.set()
        if self.block:
            return event.wait(timeout=30)
        return event.is_set()


def make_bundle(root: Path) -> Path:
    bundle = root / "fake-bundle"
    bundle.mkdir(exist_ok=True)
    (bundle / "pins.json").write_text(json.dumps({"installed": {"whistle.cact": "a" * 64}}))
    return bundle


def key(i):
    return recognition_cache.segment_key("whistle@" + "0" * 64, f"{i:064x}", 16000)


class FollowClient:
    """A follow-mode worker stand-in that replays scripted events and records pause calls."""

    instances: list[FollowClient] = []
    events: list[dict] = []

    def __init__(self, *_args, **_kw):
        self.alive = True
        self.started = False
        self.pauses = []
        self.paused_twice = threading.Event()
        self.replayed = threading.Event()
        self.queue = list(type(self).events)
        self.process = type("P", (), {"pid": 4242})()
        type(self).instances.append(self)

    def start(self):
        self.started = True
        return self

    def is_alive(self):
        return self.alive

    def start_follow(self, directory, model, *, poll_interval_ms=50):
        self.directory = str(directory)

    def pause_follow(self, paused=True):
        self.pauses.append(paused)
        if len(self.pauses) >= 2:
            self.paused_twice.set()

    def poll_follow_event(self, timeout=0.05):
        if self.queue:
            return dict(self.queue.pop(0), directory=self.directory)
        self.replayed.set()
        return None

    def stop_follow(self, *, drain=False, timeout=5.0, on_event=None):
        return dict(type="follow-stopped")

    def cancel(self):
        self.alive = False

    def close(self):
        self.alive = False


@pytest.fixture
def follow_env(tmp_path):
    FollowClient.instances = []
    FollowClient.events = []
    lib = tmp_path / "lib"
    lib.mkdir()
    bundle = make_bundle(tmp_path)
    session = RecordingSession(lib, "Live meeting", source="gnome")
    session.add_track("microphone", None, "microphone", 16000, 1, filename="track-microphone.wav")
    session.checkpoint()
    queues = []

    def make(gate, **kwargs):
        queue = TranscriptionQueue(
            lambda _d: None,
            lambda _d: None,
            bundle=bundle,
            root=lib,
            client_factory=FollowClient,
            mode=TranscriptionMode.TRANSCRIBE_WHILE_RECORDING,
            resource_gate=gate,
            **kwargs,
        )
        queues.append(queue)
        return queue

    yield session, bundle, make
    session.finish()
    for queue in queues:
        queue.close()
        queue.executor.shutdown(wait=True)


def test_follower_waits_for_room_and_stop_while_deferred_never_starts_a_worker(follow_env):
    session, _bundle, make = follow_env
    gate = ScriptedGate([False], block=True)
    queue = make(gate)
    assert queue.follow_recording(session.directory)
    assert gate.waited.wait(timeout=10)
    assert gate.resets == 1 and FollowClient.instances == []
    # Stop while deferred: the thread ends without ever loading a model; capture is not involved.
    queue.preempt_follower(drain=True, wait=True)
    assert FollowClient.instances == []
    assert queue._follow_thread is None


def test_follower_starts_once_there_is_room_then_pauses_and_resumes_with_the_gate(follow_env):
    session, _bundle, make = follow_env
    # Two deferred checks before the start; in the loop: run, busy, busy, room again, ...
    gate = ScriptedGate([False, False, True, True, False, False, True])
    queue = make(gate)
    assert queue.follow_recording(session.directory)
    with queue._idle:
        assert queue._idle.wait_for(lambda: FollowClient.instances and FollowClient.instances[0].started, timeout=10)
    client = FollowClient.instances[0]
    assert gate.waits == 2
    assert client.paused_twice.wait(timeout=10)
    assert client.pauses[:2] == [True, False]
    # The loop passes the child's pid so its own CPU time is not counted as the computer's.
    assert 4242 in gate.checks
    queue.preempt_follower(drain=True, wait=True)


def test_live_transcript_grows_in_session_order_and_ends_with_the_job(follow_env):
    session, bundle, make = follow_env
    model = recognition_cache_model("whistle", bundle)
    # A segment cached by an earlier follower of the same recording: no new recognition,
    # but it still belongs in the live transcript.
    (session.directory / RECOGNITION_CACHE_FILE).write_text(
        json.dumps(
            recognition_cache.document(
                model,
                {
                    key(0): dict(
                        sampleCount=16000,
                        text="Earlier words",
                        language="en",
                        relativeWords=[dict(startMs=0, endMs=1000, text="Earlier")],
                    )
                },
            )
        )
    )

    def cache(i, words):
        return dict(
            type="follow-cache",
            cacheEntry=dict(key=key(i), sampleCount=16000, text=words, language="en", relativeWords=[]),
        )

    def seg(i, ms, track="microphone"):
        return dict(type="follow-segment", segment=dict(key=key(i), sessionMs=ms, track=track, kind="microphone"))

    FollowClient.events = [
        seg(0, 0),
        cache(1, "Then the others spoke."),
        seg(1, 4000, track="system"),
        cache(2, "Meanwhile I answered."),
        seg(2, 2500),
        seg(99, 9000),  # Unknown key: nothing to show.
        dict(type="follow-segment", segment=dict(key=key(1), sessionMs=-5, track="system")),  # Invalid.
    ]
    changed = []
    gate = ScriptedGate([True])
    queue = make(gate, live_changed=changed.append)
    assert queue.follow_recording(session.directory)
    with queue._idle:
        assert queue._idle.wait_for(lambda: FollowClient.instances, timeout=10)
    assert FollowClient.instances[0].replayed.wait(timeout=10)

    segments, cursor, reset = queue.live_since(session.directory)
    assert reset is True  # A first read starts from the beginning.
    assert sorted((s.session_ms, s.text) for s in segments) == [
        (0, "Earlier words"),
        (2500, "Meanwhile I answered."),
        (4000, "Then the others spoke."),
    ]
    assert changed and all(Path(d) == Path(session.directory).absolute() for d in changed)
    assert queue.live_since(session.directory, cursor)[0] == ()

    # Retiring the meeting's job (finished, failed or cancelled) drops the preview.
    queue.preempt_follower(drain=True, wait=True)
    with queue.lock:
        queue.pending.add(session.directory)
        assert queue._retire_locked(session.directory)
    assert not queue.has_live_transcript(session.directory)


def test_no_gate_keeps_the_shipped_behaviour(follow_env):
    session, _bundle, make = follow_env
    queue = make(None)
    assert queue.follow_recording(session.directory)
    with queue._idle:
        assert queue._idle.wait_for(lambda: FollowClient.instances and FollowClient.instances[0].started, timeout=10)
    assert FollowClient.instances[0].replayed.wait(timeout=10)
    assert FollowClient.instances[0].pauses == []
    queue.preempt_follower(drain=True, wait=True)


def test_session_follower_reports_session_time_for_fresh_and_cached_segments(tmp_path):
    np = pytest.importorskip("numpy")
    from fake_follow_worker import DeterministicDetector, DeterministicRecognizer

    from cassini_talk.session_follower import SessionFollower

    session = RecordingSession(tmp_path, "Segments", source="chromium")
    session.add_track("microphone", None, "microphone", 48000, 1, filename="track-microphone.wav")
    rate = 48000
    t = np.arange(rate, dtype=np.float64) / rate
    tone = np.clip(np.round(0.3 * np.sin(2 * np.pi * 440 * t) * 32767), -32768, 32767).astype("<i2")
    silence = np.zeros(int(rate * 0.8), dtype="<i2")
    pcm = np.concatenate([tone, silence, tone, silence, tone, silence]).tobytes()
    step = rate  # 0.5 s chunks of 16-bit mono
    for offset in range(0, len(pcm), step):
        session.append("microphone", pcm[offset : offset + step], (offset // 2) * 1000.0 / rate)
    session.checkpoint()
    session.finish()

    def run(cached_from=None):
        cached, placed = [], []
        follower = SessionFollower(
            session.directory,
            DeterministicRecognizer("whistle"),
            "whistle@" + "a" * 64,
            DeterministicDetector(),
            on_cache_entry=cached.append,
            on_segment=placed.append,
        )
        if cached_from is not None:
            follower._cached_keys = set(cached_from)
        follower.refresh()
        while follower.step():
            pass
        return cached, placed

    cached, placed = run()
    assert cached and len(placed) == len(cached)
    assert [p["key"] for p in placed] == [c["key"] for c in cached]
    assert all(p["track"] and p["kind"] == "microphone" and type(p["sessionMs"]) is int for p in placed)
    assert [p["sessionMs"] for p in placed] == sorted(p["sessionMs"] for p in placed)
    # A second follower over the same audio recognises nothing new but still places every segment.
    again_cached, again_placed = run(cached_from=[c["key"] for c in cached])
    assert again_cached == [] and again_placed == placed


# --- D118 (D-1368): live speakers through the queue ------------------------------------------


class FakeDiarizationModels:
    def request(self, _directory, *, origin):
        return dict(modelPath="/m", runtimePath="/r")


class FakeVoiceModels:
    def __init__(self):
        self.requests = 0

    def request(self, _directory, *, origin):
        self.requests += 1
        return dict(modelPath="/campplus", runtimePath="/r")


class FakeVoiceStore:
    def __init__(self, voices):
        self.voices = voices

    def snapshot(self):
        return dict(ready=True, readOnly=False, voices=self.voices, generation=1)


class LadderGate(ScriptedGate):
    """A gate whose ladder (speakers, voice prints) follows a script alongside recognition."""

    def __init__(self, levels):
        super().__init__([True])
        self.levels = list(levels)
        self.speakers = self.voiceprints = True

    def check(self, worker_pid=None):
        if self.levels:
            self.speakers, self.voiceprints = self.levels.pop(0)
        return super().check(worker_pid)


class LiveFollowClient(FollowClient):
    def __init__(self, *args, **kw):
        super().__init__(*args, **kw)
        self.live_sent = []
        self.live_options = "unset"

    def start_follow(self, directory, model, *, poll_interval_ms=50):
        self.live_options = getattr(self, "live_speakers", None)
        super().start_follow(directory, model, poll_interval_ms=poll_interval_ms)

    def set_live_speakers(self, diarize, voiceprints):
        self.live_sent.append((diarize, voiceprints))


def test_live_speakers_reach_the_store_and_a_saved_voice_names_them_in_place(follow_env):
    from cassini_talk import voices_logic

    session, _bundle, make = follow_env
    alex = [0.0] * voices_logic.DIMENSION
    alex[0] = 1.0
    voice = dict(id="voice_a", name="Alex", model=voices_logic.REVISION, mean=alex)
    stranger = [0.0] * voices_logic.DIMENSION
    stranger[1] = 1.0

    def cache(i, words):
        return dict(
            type="follow-cache",
            cacheEntry=dict(key=key(i), sampleCount=32000, text=words, language="en", relativeWords=[]),
        )

    LiveFollowClient.events = [
        cache(1, "Shall we start?"),
        dict(
            type="follow-segment",
            segment=dict(key=key(1), sessionMs=4000, durationMs=2000, track="system", kind="system"),
        ),
        dict(type="follow-speakers", track="system", turns=[[3500, 6500, 0], [6500, 9000, 1], "bad"]),
        dict(type="follow-voiceprint", track="system", speaker=1, embedding=stranger),  # no match
        dict(type="follow-voiceprint", track="system", speaker=0, embedding=alex),
        dict(type="follow-voiceprint", track="system", speaker=0, embedding=[float("nan")] * 512),
        dict(type="follow-speakers", track="system", turns="nope"),
    ]
    FollowClient.instances = []
    changed = []
    voice_models = FakeVoiceModels()
    gate = LadderGate([(True, True), (True, True), (True, False), (False, False)])
    queue = make(
        gate,
        diarization_models=FakeDiarizationModels(),
        voice_models=voice_models,
        voice_store=FakeVoiceStore([voice]),
        live_changed=changed.append,
    )
    queue.client_factory = LiveFollowClient
    try:
        assert queue.follow_recording(session.directory)
        with queue._idle:
            assert queue._idle.wait_for(lambda: FollowClient.instances, timeout=10)
        client = FollowClient.instances[0]
        assert client.replayed.wait(timeout=10)
        with queue._idle:
            assert queue._idle.wait_for(lambda: (False, False) in client.live_sent, timeout=10)
        # The child was offered live speakers and the CAM++ model for prints.
        assert client.live_options["diarize"] is True and client.live_options["voices"]["modelPath"] == "/campplus"
        # The ladder sheds prints, then speakers (HARMONY §3.1), each sent once.
        assert client.live_sent == [(True, False), (False, False)]

        found = queue.live_speakers(session.directory)
        assert found is not None
        serial, snapshot = found
        segment = queue.live_since(session.directory)[0][0]
        from cassini_talk.live_speakers import speaker_label

        label = speaker_label(segment, snapshot)
        assert (label.key, label.text, label.provisional) == ("system~0", "Alex", False)
        assert snapshot.names == {("system", 0): "Alex"}
        assert queue.live_speakers(session.directory, (serial, snapshot.revision)) is None
        assert changed
    finally:
        queue.preempt_follower(drain=True, wait=True)


@pytest.mark.parametrize("strong_first", [True, False])
def test_a_weaker_later_print_never_takes_a_saved_name_from_a_better_match(follow_env, strong_first):
    # Review of #515: prints are matched together (voices_logic.match weighs rival speakers),
    # so whichever arrives first, Alex names live 0 (cosine 1.00), never live 1 (cosine 0.80).
    from cassini_talk import voices_logic

    session, _bundle, make = follow_env
    alex = [0.0] * voices_logic.DIMENSION
    alex[0] = 1.0
    near = [0.0] * voices_logic.DIMENSION
    near[0], near[1] = 0.8, 0.6
    voice = dict(id="voice_a", name="Alex", model=voices_logic.REVISION, mean=alex)
    strong = dict(type="follow-voiceprint", track="system", speaker=0, embedding=alex)
    weak = dict(type="follow-voiceprint", track="system", speaker=1, embedding=near)
    seen = []
    LiveFollowClient.events = [
        dict(type="follow-speakers", track="system", turns=[[0, 3000, 0], [3000, 6000, 1]]),
        *([strong, weak] if strong_first else [weak, strong]),
    ]
    FollowClient.instances = []
    queue = make(
        None,
        diarization_models=FakeDiarizationModels(),
        voice_models=FakeVoiceModels(),
        voice_store=FakeVoiceStore([voice]),
        live_changed=lambda directory: seen.append(dict(queue.live_speakers(directory)[1].names)),
    )
    queue.client_factory = LiveFollowClient
    try:
        assert queue.follow_recording(session.directory)
        with queue._idle:
            assert queue._idle.wait_for(lambda: FollowClient.instances, timeout=10)
        assert FollowClient.instances[0].replayed.wait(timeout=10)
        _serial, snapshot = queue.live_speakers(session.directory)
        assert snapshot.names == {("system", 0): "Alex"}
        # Live 1 may hold the name only until live 0's better print arrives; never after it.
        named = [names for names in seen if names]
        if strong_first:
            assert named == [{("system", 0): "Alex"}]
        else:
            assert named == [{("system", 1): "Alex"}, {("system", 0): "Alex"}]
    finally:
        queue.preempt_follower(drain=True, wait=True)


def test_without_d24_the_child_gets_no_live_speakers(follow_env):
    session, _bundle, make = follow_env
    LiveFollowClient.events = []
    FollowClient.instances = []
    queue = make(None, voice_store=FakeVoiceStore([]))
    queue.client_factory = LiveFollowClient
    assert queue.follow_recording(session.directory)
    with queue._idle:
        assert queue._idle.wait_for(lambda: FollowClient.instances and FollowClient.instances[0].started, timeout=10)
    client = FollowClient.instances[0]
    assert client.replayed.wait(timeout=10)
    assert client.live_options is None and client.live_sent == []
    queue.preempt_follower(drain=True, wait=True)
