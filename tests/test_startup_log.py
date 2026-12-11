# SPDX-License-Identifier: GPL-3.0-or-later
"""D-1437: timestamped STDERR lines and a startup banner that names a checkout's revision."""

import importlib.util
import logging
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from cassini_talk import installed_build
from cassini_talk.installed_build import log_formatter, source_revision

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("source_revision_script", ROOT / "build-aux/source-revision.py")
script = importlib.util.module_from_spec(spec)
spec.loader.exec_module(script)

BANNER = re.compile(r"build=([a-f0-9]{64}) start=([a-f0-9]{32}) pid=(\d+)")  # tests/build-refresh/journey.py


def _format(message, *args, level=logging.WARNING):
    record = logging.LogRecord("x", level, __file__, 1, message, args, None)
    record.created, record.msecs = 1_700_000_000.042, 42.0
    return log_formatter().format(record)


def test_stderr_lines_carry_a_local_timestamp_to_the_millisecond():
    line = _format("main loop stalled %d ms", 286)
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.042 WARNING main loop stalled 286 ms", line), line


def test_lifecycle_log_installs_the_timestamped_handler_once(monkeypatch):
    root = logging.getLogger()
    monkeypatch.setattr(root, "handlers", [])
    installed_build.lifecycle_log("first")
    installed_build.lifecycle_log("second")
    assert len(root.handlers) == 1
    assert "%(asctime)s.%(msecs)03d" in root.handlers[0].formatter._fmt


def test_banner_names_the_revision_and_keeps_the_journey_match(tmp_path, monkeypatch):
    lines = []
    monkeypatch.setattr(installed_build, "lifecycle_log", lambda message, *args: lines.append(message % args))
    build = installed_build.InstalledBuild.__new__(installed_build.InstalledBuild)
    build.root, build.running_version, build.running = tmp_path, "0.4.3", {"buildId": "a" * 64}
    build.announce()
    (tmp_path / "source-revision").write_text("v0.4.4-beta.35-2-g08a45ee0abcd\n")
    build.announce()
    assert lines[0].startswith("Cassini 0.4.3 build=")
    assert lines[1].startswith("Cassini 0.4.3 (v0.4.4-beta.35-2-g08a45ee0abcd) build=")
    assert all(BANNER.search(line) for line in lines)


@pytest.mark.parametrize("content", ["", "\n", "two words\n", "x" * 300, "../etc\n", b"\xff\n"])
def test_unusable_revision_files_are_ignored(tmp_path, content):
    path = tmp_path / "source-revision"
    path.write_bytes(content if isinstance(content, bytes) else content.encode())
    assert source_revision(tmp_path) is None
    assert source_revision(tmp_path / "missing") is None


def test_build_script_writes_describe_inside_a_checkout_and_nothing_outside(tmp_path, monkeypatch):
    # The test's own temp directory may sit inside this checkout (meson basetemp).
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    output = tmp_path / "source-revision"
    outside = tmp_path / "plain"
    outside.mkdir()
    assert script.describe(outside) == ""
    if shutil.which("git") is None:
        return  # Package builds have no git: the outside-a-checkout case above is the one they build.
    repo = tmp_path / "repo"
    repo.mkdir()
    git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    subprocess.run([*git, "init", "-q"], check=True)
    subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "x"], check=True)
    subprocess.run([*git, "tag", "v9.9.9-beta.1"], check=True)
    subprocess.run(
        ["python3", str(ROOT / "build-aux/source-revision.py"), str(repo), str(output)], check=True, timeout=60
    )
    assert output.read_text() == "v9.9.9-beta.1\n"
    assert source_revision(tmp_path) == "v9.9.9-beta.1"
