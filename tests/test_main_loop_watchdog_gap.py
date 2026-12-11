# SPDX-License-Identifier: GPL-3.0-or-later
"""D-1437: watchdog gap math, recovery duration and compact dumps, on a scripted clock (no GLib)."""

import io
import logging
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

from cassini_talk import main_loop_watchdog


class _Script:
    """Each watchdog wait() advances to the next (now, heartbeat stamp) step; the end stops it."""

    def __init__(self, watchdog, steps):
        self.watchdog, self.steps, self.now = watchdog, list(steps), 0.0

    def wait(self, _timeout):
        if not self.steps:
            return True
        self.now, beat = self.steps.pop(0)
        if beat is not None:
            self.watchdog._heartbeat = (beat, 0)
        return False


def _run(monkeypatch, steps):
    watchdog = main_loop_watchdog.MainLoopWatchdog.__new__(main_loop_watchdog.MainLoopWatchdog)
    watchdog._heartbeat = (0.0, 0)
    script = _Script(watchdog, steps)
    watchdog._stopped = script
    monkeypatch.setattr(main_loop_watchdog, "time", SimpleNamespace(monotonic=lambda: script.now))
    dumps = []
    monkeypatch.setattr(main_loop_watchdog, "dump_threads", lambda **kw: dumps.append(kw))
    watchdog._watch()
    return dumps


def test_a_200_to_250_ms_watchdog_wakeup_gap_gets_one_beat_before_reporting(monkeypatch, caplog):
    caplog.set_level(logging.WARNING, logger=main_loop_watchdog.__name__)
    # The heartbeat is 50 ms old when the watchdog thread is held off for 220 ms
    # (CPU/GIL contention): elapsed 270 ms, gap 220 ms. Before D-1437 the gap guard
    # was 250 ms, so this read as a 270 ms main-loop stall and dumped every thread.
    steps = [(0.05, None), (0.27, None), (0.28, 0.28), (0.33, None)]
    assert _run(monkeypatch, steps) == []
    assert not [r for r in caplog.records if "stalled" in r.getMessage()]


def test_a_real_stall_still_reports_on_the_next_on_time_check_and_times_the_recovery(monkeypatch, caplog):
    caplog.set_level(logging.WARNING, logger=main_loop_watchdog.__name__)
    # The main context never beats: the held-off check at 270 ms is skipped, the
    # on-time one at 320 ms reports, once; the beat at 400 ms ends the stall.
    steps = [(0.05, None), (0.27, None), (0.32, None), (0.37, None), (0.42, 0.40)]
    dumps = _run(monkeypatch, steps)
    messages = [r.getMessage() for r in caplog.records]
    stalls = [m for m in messages if "main loop stalled" in m]
    assert len(dumps) == 1
    assert len(stalls) == 1
    assert stalls[0].startswith("main loop stalled 320 ms (watchdog gap 50 ms)"), stalls
    assert "main thread: no GLib main loop on stack" in stalls[0]
    recovered = [m for m in messages if m.startswith("main loop recovered")]
    assert len(recovered) == 1
    assert recovered[0].startswith("main loop recovered after 400 ms; major faults since stall: "), recovered


def test_gap_guard_is_a_small_multiple_of_the_poll_period():
    assert main_loop_watchdog.POLL_S < main_loop_watchdog.WATCH_GAP_S <= 3 * main_loop_watchdog.POLL_S
    assert main_loop_watchdog.WATCH_GAP_S < main_loop_watchdog.STALL_S - main_loop_watchdog.POLL_S


def test_dump_lists_main_first_and_folds_idle_pool_workers_into_one_line():
    pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="ct-idle-test")
    pool.submit(lambda: None).result()
    worker = next(iter(pool._threads))
    release = threading.Event()
    busy = threading.Thread(target=release.wait, name="ct-busy-test", daemon=True)
    busy.start()
    try:
        # Poll the worker's own frame (no assertion on time): it parks back on its queue right after the job.
        gate = threading.Event()
        for _ in range(5000):
            if main_loop_watchdog._idle_executor_worker(sys._current_frames()[worker.ident]):
                break
            gate.wait(0.001)
        out = io.StringIO()
        main_loop_watchdog.dump_threads(out)
        text = out.getvalue()
    finally:
        release.set()
        busy.join(5)
        pool.shutdown()
    headers = [line for line in text.splitlines() if line.startswith("Thread 0x")]
    assert headers[0].endswith("[MainThread] (main) (most recent call first):"), text
    assert any("[ct-busy-test]" in h for h in headers), text
    assert not any("ct-idle-test" in h for h in headers), text
    # Other tests in the process may have parked pools of their own.
    (idle,) = [line for line in text.splitlines() if line.startswith("Idle executor workers (")]
    assert "ct-idle-test_0" in idle.split(": ", 1)[1].split(", "), idle
    assert "concurrent/futures/thread.py" not in text


def test_main_attribution_names_the_python_callback_under_the_gi_run_frame():
    def frame(name, filename, back=None, lineno=1):
        return SimpleNamespace(f_code=SimpleNamespace(co_name=name, co_filename=filename), f_lineno=lineno, f_back=back)

    root = frame("main", "/app/cassini_talk/main.py")
    run = frame("run", "/usr/lib/python3/dist-packages/gi/overrides/Gio.py", root, 138)
    assert main_loop_watchdog.main_attribution(run).startswith("no Python callback")
    tick = frame("_activity_tick", "/app/cassini_talk/library_window.py", run, 1720)
    inner = frame("update_status", "/app/cassini_talk/recording_page.py", tick, 540)
    assert main_loop_watchdog.main_attribution(inner) == (
        "in callback _activity_tick (/app/cassini_talk/library_window.py:1720)"
    )
    assert main_loop_watchdog.main_attribution(root) is None
