# SPDX-License-Identifier: GPL-3.0-or-later
"""D-1437: every thread name fits Linux's 15-byte comm field, unique after truncation."""

import ast
import threading
from concurrent.futures import CancelledError
from pathlib import Path

import pytest

from cassini_talk.retiring_executor import RetiringExecutor

SOURCE = Path(__file__).resolve().parents[1] / "src/cassini_talk"
COMM = 15  # TASK_COMM_LEN - 1: pthread_setname_np and faulthandler cut the rest.
# The two computed names: a native tap and a recorder side, per source kind.
KINDS = ("microphone", "system")
COMPUTED = {
    "'ct-tap-' + self.kind[:3]": lambda kind: "ct-tap-" + kind[:3],
    "f'ct-open-{kind[:3]}'": lambda kind: f"ct-open-{kind[:3]}",
}


def _max_workers(call):
    for keyword in call.keywords:
        if keyword.arg == "max_workers":
            node = keyword.value
            break
    else:
        node = call.args[0] if call.args else None
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "min" and isinstance(node.args[0], ast.Constant):
        return node.args[0].value
    return 10  # len(kinds) and the like: a handful of workers.


def _names():
    """(file, thread name) for every name a worker thread can carry, pool suffixes included."""
    found = []
    for path in sorted(SOURCE.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(), str(path))):
            if not isinstance(node, ast.Call):
                continue
            for keyword in node.keywords:
                if keyword.arg not in ("name", "thread_name_prefix"):
                    continue
                func = getattr(node.func, "attr", getattr(node.func, "id", ""))
                if keyword.arg == "name" and func != "Thread":
                    continue
                value = keyword.value
                if isinstance(value, ast.Constant) and isinstance(value.value, str):
                    names = [value.value]
                elif path.name == "retiring_executor.py":
                    continue  # Its name comes from each RetiringExecutor(...) call, checked below.
                else:
                    source = ast.unparse(value)
                    assert source in COMPUTED, f"{path.name}: unchecked computed thread name {source}"
                    names = [COMPUTED[source](kind) for kind in KINDS]
                if keyword.arg == "thread_name_prefix":
                    names = [f"{name}_{_max_workers(node) - 1}" for name in names]
                found.extend((path.name, name) for name in names)
            if getattr(node.func, "id", "") == "RetiringExecutor" and node.args:
                found.append((path.name, node.args[0].value))
    return found


def test_thread_names_fit_the_kernel_comm_field_and_stay_distinct():
    names = _names()
    assert len(names) > 50
    too_long = [(file, name) for file, name in names if len(name.encode()) > COMM]
    assert too_long == []
    assert all(name.startswith("ct-") for _file, name in names), names
    # Distinct names stay distinct in a stall dump. (One name may be shared by
    # call sites doing the same job, e.g. opening the browser's extension page.)
    by_name = {}
    for file, name in names:
        by_name.setdefault(name.split("_")[0] if "_" in name else name, set()).add(file)
    shared = {name: files for name, files in by_name.items() if len(files) > 1}
    assert shared == {"ct-open-ext": {"companion_local_dialog.py", "settings_dialog.py"}}


def test_retiring_executor_runs_in_order_and_leaves_no_parked_thread():
    executor = RetiringExecutor("ct-test-retire")
    gate = threading.Event()
    order = []
    first = executor.submit(lambda: (gate.wait(5), order.append(1)))
    second = executor.submit(order.append, 2)
    (worker,) = tuple(executor._threads)
    assert worker.name == "ct-test-retire"
    gate.set()
    second.result(5)
    assert first.done() and order == [1, 2]
    worker.join(5)
    assert not worker.is_alive()
    assert executor._threads == set()
    # The next job starts a fresh worker on demand.
    assert executor.submit(lambda: threading.current_thread().name).result(5) == "ct-test-retire"
    executor.shutdown(wait=True)
    assert executor._threads == set()
    with pytest.raises(RuntimeError):
        executor.submit(order.append, 3)


def test_retiring_executor_shutdown_can_cancel_queued_work_and_reports_errors():
    executor = RetiringExecutor("ct-test-cancel")
    gate, started = threading.Event(), threading.Event()
    running = executor.submit(lambda: (started.set(), gate.wait(5))[1])
    queued = executor.submit(lambda: 1 / 0)
    assert started.wait(5)
    executor.shutdown(wait=False, cancel_futures=True)
    gate.set()
    assert running.result(5) is True
    with pytest.raises(CancelledError):
        queued.result(5)
    failing = RetiringExecutor("ct-test-fail")
    with pytest.raises(ZeroDivisionError):
        failing.submit(lambda: 1 / 0).result(5)
    failing.shutdown()
