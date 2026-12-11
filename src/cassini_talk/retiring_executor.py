# SPDX-License-Identifier: GPL-3.0-or-later
"""A one-worker executor whose thread exits once its queue is empty (D-1437).

ThreadPoolExecutor keeps its worker parked on work_queue.get() for the whole
session. For work that happens once at startup (the Sound check sweep, the
Library recovery sweep) that is an idle thread for hours, and one more stack
in every stall dump. This runs jobs in submission order on one thread at a
time, started on demand and retired when nothing is queued.
"""

import collections
import threading
from concurrent.futures import Executor, Future


class RetiringExecutor(Executor):
    def __init__(self, thread_name):
        self._name = thread_name
        self._lock = threading.Lock()
        self._queue = collections.deque()
        # Same attribute as ThreadPoolExecutor, so teardown code can join the worker.
        self._threads = set()
        self._shutdown = False

    def submit(self, fn, /, *args, **kwargs):
        future = Future()
        with self._lock:
            if self._shutdown:
                raise RuntimeError("cannot schedule new futures after shutdown")
            self._queue.append((future, fn, args, kwargs))
            if not self._threads:
                # Not a daemon, like ThreadPoolExecutor: queued work finishes before exit.
                thread = threading.Thread(target=self._work, name=self._name)
                self._threads.add(thread)
                thread.start()
        return future

    def _work(self):
        me = threading.current_thread()
        while True:
            with self._lock:
                if not self._queue:
                    self._threads.discard(me)
                    return
                future, fn, args, kwargs = self._queue.popleft()
            if not future.set_running_or_notify_cancel():
                continue
            try:
                result = fn(*args, **kwargs)
            except BaseException as error:  # noqa: BLE001 - the future carries it, as in ThreadPoolExecutor.
                future.set_exception(error)
            else:
                future.set_result(result)
            del future, fn, args, kwargs

    def shutdown(self, wait=True, *, cancel_futures=False):
        with self._lock:
            self._shutdown = True
            if cancel_futures:
                while self._queue:
                    self._queue.popleft()[0].cancel()
            threads = tuple(self._threads)
        if wait:
            for thread in threads:
                if thread is not threading.current_thread():
                    thread.join()
