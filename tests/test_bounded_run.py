# SPDX-License-Identifier: GPL-3.0-or-later
"""E1: bounded-run.sh leaves nothing of a run alive, and no bound accepts a limit
that bounds nothing (GNU timeout 0 never times out).

Known limitation (D-208, accepted), not tested here: the sweep is bounded-run.sh
itself, so SIGKILLing the wrapper runs no sweep. In sweep mode (no user systemd
manager) its setsid'd descendants stay alive. Scope mode, the default where
systemd --user works (roy), still ends everything left in the scope, though only
at RuntimeMaxSec (limit + 2 * kill-after + 10 s); a process that moved into a
scope of its own (Chromium) survives in either mode.
"""

import functools
import os
import re
import select
import shutil
import signal
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]
BOUNDED = ROOT / "build-aux/bounded-run.sh"
WRAPPERS = sorted(
    path.relative_to(ROOT).as_posix()
    for path in [ROOT / "build-aux/ux-screenshot.sh", *ROOT.glob("tests/*/run.sh")]
    if "ZIRMETO_RUN_TIMEOUT" in path.read_text()
)
# 2**64 would wrap to 0 in bash arithmetic: a limit has at most 9 digits.
NO_BOUND = ["", "0", "00", "-1", "1.5", "abc", " 5", "5s", "1000000000", "18446744073709551616"]

# The bounded command: like browser_service.ensure_service it starts a process
# in a new session, out of the process group, and that process ignores TERM.
# It reports the detached pid on the inherited descriptor, then ends as told.
COMMAND = r"""
import os, signal, subprocess, sys
ready, ending = int(sys.argv[1]), sys.argv[2]
detached = subprocess.Popen(
    [sys.executable, "-c", "import signal; signal.signal(signal.SIGTERM, signal.SIG_IGN); print(flush=True); signal.pause()"],
    start_new_session=True, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
detached.stdout.readline()
if ending == "stubborn":
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
os.write(ready, f"{detached.pid}\n".encode())
os.close(ready)
if ending == "done":
    sys.exit(7)
signal.pause()
"""
# Hidden from the sweep's marker scan: a detached process with an empty environment
# (or one that rewrites it for its title, as Chromium does), not dumpable (its /proc
# entries belong to root). It forks before acknowledging readiness. The hidden
# child holds the descriptor until the sweep kills it or the test closes its
# release pipe. EOF after the wrapper exits proves the sweep reached the child.
HIDDEN = r"""
import os, signal, subprocess, sys
ready, ending, finish, release = int(sys.argv[1]), sys.argv[2], int(sys.argv[3]), int(sys.argv[4])
hidden_child = r'''
import ctypes, os, signal, sys
ready, release = map(int, sys.argv[1:])
assert ctypes.CDLL(None).prctl(4, 0, 0, 0, 0) == 0  # PR_SET_DUMPABLE: 0
signal.signal(signal.SIGTERM, signal.SIG_IGN)
if os.fork():
    os._exit(0)
os.write(ready, b"ready\n")
os.read(release, 1)
'''
subprocess.Popen(
    [sys.executable, "-c", hidden_child, str(ready), str(release)], start_new_session=True, env={}, pass_fds=[ready, release],
    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
os.close(ready)
os.close(release)
if ending == "done":
    assert os.read(finish, 1) == b"x"
    sys.exit(7)
signal.pause()
"""
# ending -> (limit, bounded-run.sh's status): the command's own status, timeout's
# 124, 137 when the command ignores TERM too, 130 when bounded-run.sh gets INT.
ENDINGS = {"done": (60, 7), "timeout": (2, 124), "stubborn": (2, 137), "interrupt": (60, 130)}


@functools.cache
def scope_missing():
    """Why the scope mechanism cannot run here, or None."""
    result = subprocess.run(
        [str(BOUNDED), "10", "true"],
        env={**os.environ, "ZIRMETO_BOUNDED_RUN_MECHANISM": "scope"},
        capture_output=True,
        text=True,
        timeout=30,
    )
    return None if result.returncode == 0 else result.stderr.strip() or f"exit {result.returncode}"


def started(pid):
    """The process's start time, or None once it has exited (a zombie has too)."""
    try:
        fields = Path(f"/proc/{pid}/stat").read_text().rpartition(")")[2].split()
    except FileNotFoundError:
        return None
    return None if fields[0] in "ZX" else fields[19]


@pytest.mark.parametrize("ending", ENDINGS)
@pytest.mark.parametrize("mechanism", ["sweep", "scope"])
def test_nothing_of_a_run_outlives_it(mechanism, ending):
    if mechanism == "scope" and (reason := scope_missing()):
        pytest.skip(f"no systemd --user scope: {reason}")
    limit, expected = ENDINGS[ending]
    ready, writer = os.pipe()
    env = {**os.environ, "ZIRMETO_BOUNDED_RUN_MECHANISM": mechanism, "ZIRMETO_BOUNDED_RUN_KILL_AFTER": "1"}
    run = subprocess.Popen(
        [str(BOUNDED), str(limit), sys.executable, "-c", COMMAND, str(writer), ending],
        pass_fds=[writer],
        env=env,
        stderr=subprocess.PIPE,
        text=True,
    )
    os.close(writer)
    pid = start = None
    try:
        assert select.select([ready], [], [], 30)[0], "the command never reported its detached process"
        line = os.read(ready, 64).decode()
        assert line.endswith("\n"), f"the command ended before it was ready: {run.communicate(timeout=30)}"
        pid = int(line)
        start = started(pid)
        if mechanism == "scope":
            assert "/zirmeto-bounded-run-" in Path(f"/proc/{pid}/cgroup").read_text()
        else:
            assert b"\0ZIRMETO_BOUNDED_RUN_" in b"\0" + Path(f"/proc/{pid}/environ").read_bytes()
        assert os.getsid(pid) == pid
        if ending == "interrupt":
            run.send_signal(signal.SIGINT)
        _, errors = run.communicate(timeout=60)
        assert (run.returncode, errors) == (expected, "")
        assert started(pid) != start, "the detached process outlived the run"
    finally:
        os.close(ready)
        if run.poll() is None:
            run.kill()
            run.wait()
        # Never leak it, and never kill a process that reused its pid.
        if start is not None and started(pid) == start:
            os.kill(pid, signal.SIGKILL)


@pytest.mark.parametrize("limit", NO_BOUND)
def test_bounded_run_refuses_a_limit_that_bounds_nothing(limit):
    result = subprocess.run([str(BOUNDED), limit, "true"], capture_output=True, text=True, timeout=30)
    assert (result.returncode, result.stderr) == (
        2,
        "bounded-run.sh: SECONDS must be whole seconds, from 1 to 999999999\n",
    )
    escalation = subprocess.run(
        [str(BOUNDED), "5", "true"],
        env={**os.environ, "ZIRMETO_BOUNDED_RUN_KILL_AFTER": limit or "0"},
        capture_output=True,
        text=True,
        timeout=30,
    )
    message = "ZIRMETO_BOUNDED_RUN_KILL_AFTER must be whole seconds, from 1 to 999999999\n"
    assert (escalation.returncode, escalation.stderr) == (2, message)


@pytest.mark.parametrize("script", WRAPPERS)
def test_every_wrapper_refuses_a_limit_that_bounds_nothing(script, tmp_path):
    # With nothing on PATH, exit 2 and the message show the check comes before
    # any docker, Xvfb or file work.
    bash = shutil.which("bash")
    for limit in [value for value in NO_BOUND if value] + ["5", "999999999"]:
        result = subprocess.run(
            [bash, ROOT / script],
            env={"PATH": str(tmp_path), "ZIRMETO_RUN_TIMEOUT": limit},
            cwd=tmp_path,
            capture_output=True,
            text=True,
            timeout=30,
        )
        refused = (result.returncode, result.stderr) == (
            2,
            "ZIRMETO_RUN_TIMEOUT must be whole seconds, from 1 to 999999999\n",
        )
        assert refused == (limit not in ("5", "999999999")), (limit, result.returncode, result.stderr)


@pytest.mark.parametrize("ending", ["done", "timeout"])
def test_the_sweep_kills_what_it_cannot_recognise(ending):
    limit, expected = ENDINGS[ending]
    ready, writer = os.pipe()
    finish, finish_writer = os.pipe()
    release, release_writer = os.pipe()
    env = {**os.environ, "ZIRMETO_BOUNDED_RUN_MECHANISM": "sweep", "ZIRMETO_BOUNDED_RUN_KILL_AFTER": "1"}
    run = subprocess.Popen(
        [str(BOUNDED), str(limit), sys.executable, "-c", HIDDEN, str(writer), ending, str(finish), str(release)],
        pass_fds=[writer, finish, release],
        env=env,
        stderr=subprocess.PIPE,
        text=True,
    )
    os.close(writer)
    os.close(finish)
    os.close(release)
    try:
        assert select.select([ready], [], [], 30)[0] and os.read(ready, 64) == b"ready\n"
        if ending == "done":
            os.write(finish_writer, b"x")
        _, errors = run.communicate(timeout=60)
        assert (run.returncode, errors) == (expected, "")
        # The wrapper has returned. EOF must already be ready while the test
        # still holds the release pipe open.
        assert select.select([ready], [], [], 0)[0], "a hidden process outlived the run"
        assert os.read(ready, 64) == b""
    finally:
        os.close(finish_writer)
        os.close(release_writer)
        os.close(ready)
        if run.poll() is None:
            run.kill()
            run.wait()


def test_a_process_that_leaves_the_scope_dies_too(tmp_path):
    # A process can move itself out of the scope (a nested bounded run, Chromium's
    # own scope): here the inner run's scope, whose bounded-run.sh ignores TERM and
    # is KILLed by the outer timeout before it can clean up.
    if reason := scope_missing():
        pytest.skip(f"no systemd --user scope: {reason}")
    ready, writer = os.pipe()
    env = {**os.environ, "ZIRMETO_BOUNDED_RUN_MECHANISM": "scope", "ZIRMETO_BOUNDED_RUN_KILL_AFTER": "1"}
    inner = f'trap "" TERM; exec "$0" 20 "$1" -c "$2" {writer} stubborn'
    # A file, not a pipe: a process that escaped would hold a pipe open.
    errors = tmp_path / "stderr"
    with errors.open("w") as stderr:
        run = subprocess.Popen(
            [str(BOUNDED), "2", "bash", "-c", inner, BOUNDED, sys.executable, COMMAND],
            pass_fds=[writer],
            env=env,
            stderr=stderr,
        )
    os.close(writer)
    pid = start = None
    try:
        assert select.select([ready], [], [], 30)[0], "the command never reported its detached process"
        pid = int(os.read(ready, 64))
        start = started(pid)
        assert (run.wait(timeout=60), errors.read_text()) == (137, "")
        assert started(pid) != start, "the detached process outlived the run"
    finally:
        os.close(ready)
        if run.poll() is None:
            run.kill()
            run.wait()
        if start is not None and started(pid) == start:
            os.kill(pid, signal.SIGKILL)


def run_reporting(argv, env, tmp_path):
    """Start a bounded run of COMMAND ("done"); return (run, detached pid, its start, stderr file)."""
    ready, writer = os.pipe()
    errors = tmp_path / "stderr"
    with errors.open("w") as stderr:
        run = subprocess.Popen(
            [*argv, str(BOUNDED), "60", sys.executable, "-c", COMMAND, str(writer), "done"],
            pass_fds=[writer],
            env=env,
            stderr=stderr,
        )
    os.close(writer)
    try:
        assert select.select([ready], [], [], 30)[0], "the command never reported its detached process"
        pid = int(os.read(ready, 64))
    finally:
        os.close(ready)
    return run, pid, started(pid), errors


def test_the_scope_stays_in_the_callers_slice(tmp_path):
    # A Codex agent's shell runs in codex.slice (MemoryMax=8G): the bounded command
    # must stay under its caller's limits, not move to app.slice.
    if reason := scope_missing():
        pytest.skip(f"no systemd --user scope: {reason}")
    slice_ = f"zirmeto_bounded_run_test_{os.getpid()}.slice"  # a dash would nest it
    caller = ["systemd-run", "--user", "--scope", "--quiet", "--collect", f"--slice={slice_}", "--"]
    env = {**os.environ, "ZIRMETO_BOUNDED_RUN_MECHANISM": "scope"}
    # Meson gives the test a private runtime directory. The outer caller,
    # like bounded-run itself, needs the user manager's actual socket.
    if not (Path(env.get("XDG_RUNTIME_DIR", "/")) / "systemd/private").is_socket():
        env["XDG_RUNTIME_DIR"] = f"/run/user/{os.getuid()}"
    run, pid, start, errors = run_reporting(caller, env, tmp_path)
    try:
        cgroup = Path(f"/proc/{pid}/cgroup").read_text()
        assert f"/{slice_}/zirmeto-bounded-run-" in cgroup, cgroup
        assert (run.wait(timeout=60), errors.read_text()) == (7, "")
    finally:
        if run.poll() is None:
            run.kill()
            run.wait()
        if start is not None and started(pid) == start:
            os.kill(pid, signal.SIGKILL)
        subprocess.run(["systemctl", "--user", "stop", slice_], capture_output=True, timeout=30)


def test_a_scope_it_cannot_check_is_reported(tmp_path):
    if reason := scope_missing():
        pytest.skip(f"no systemd --user scope: {reason}")
    # systemctl fails (the manager restarting, a bus error): not "gone" but a warning;
    # the sweep still kills what the run left behind.
    (tmp_path / "systemctl").write_text("#!/bin/sh\nexit 1\n")
    (tmp_path / "systemctl").chmod(0o755)
    env = {**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}", "ZIRMETO_BOUNDED_RUN_MECHANISM": "scope"}
    run, pid, start, errors = run_reporting([], env, tmp_path)
    try:
        assert run.wait(timeout=60) == 7
        assert re.fullmatch(r"bounded-run\.sh: could not check zirmeto-bounded-run-[\w-]+\.scope\n", errors.read_text())
        assert started(pid) != start, "the detached process outlived the run"
    finally:
        if run.poll() is None:
            run.kill()
            run.wait()
        if start is not None and started(pid) == start:
            os.kill(pid, signal.SIGKILL)


def test_every_test_environment_installs_bash_and_gnu_timeout():
    # bounded-run.sh is a bash script and passes --kill-after, which busybox's
    # timeout refuses: Alpine's build set must bring both (its Source job runs
    # this file). Every other family has bash and coreutils in its base image.
    recipe = (ROOT / "build-aux/install-deps.sh").read_text()
    apk = re.search(r'\n  apk\)\n(?:    #.*\n)*    build="([^"]*)"', recipe)
    assert apk and {"bash", "coreutils"} <= set(apk.group(1).split())
