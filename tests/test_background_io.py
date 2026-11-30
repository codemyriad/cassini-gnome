# SPDX-License-Identifier: GPL-3.0-or-later
"""D-1215: background pollers must not re-hash, re-walk or re-scan what has not changed.

gi-free so the minimal-env Meson job runs it.
"""

import threading
from pathlib import Path
from uuid import uuid4

BOUND = 10  # seconds; only bounds a hung join, never asserted on (D88)


def test_local_zone_checks_each_candidate_without_walking_the_zoneinfo_tree(monkeypatch):
    import zoneinfo

    from cassini_talk.library_v2 import finalize

    def walk():
        raise AssertionError("available_timezones() walks the whole zoneinfo tree")

    monkeypatch.setattr(zoneinfo, "available_timezones", walk)
    monkeypatch.setattr(finalize.os, "readlink", lambda _path: "/usr/share/zoneinfo/Asia/Tokyo")
    monkeypatch.setenv("TZ", ":Europe/Rome")
    assert finalize.local_zone() == "Europe/Rome"
    for invalid in ("Not/AZone", "America", "../../etc/passwd", "/etc/localtime", "posixrules", "zone.tab"):
        monkeypatch.setenv("TZ", invalid)
        assert finalize.local_zone() == "Asia/Tokyo", invalid
    monkeypatch.setattr(finalize.os, "readlink", lambda _path: "/somewhere/else")
    real_open = open

    def no_timezone_file(path, *args, **kwargs):
        if str(path) == "/etc/timezone":
            raise FileNotFoundError(path)
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr("builtins.open", no_timezone_file)
    monkeypatch.setenv("TZ", "Nope/Nope")
    assert finalize.local_zone() == "UTC"


def _count_digests(monkeypatch):
    from cassini_talk import broker_identity

    calls = []
    original = broker_identity.file_digest

    def counted(path):
        calls.append(Path(path).name)
        return original(path)

    monkeypatch.setattr(broker_identity, "file_digest", counted)
    return calls


def test_broker_identity_hashes_installed_files_once_until_one_changes(tmp_path, monkeypatch):
    import os

    import pytest
    from test_installed_build import payload

    from cassini_talk.broker_identity import expected

    value, root, _launcher = payload(tmp_path)
    calls = _count_digests(monkeypatch)
    first = expected(root)
    hashed = len(calls)
    assert hashed == len(value["files"]) > 0
    for _ in range(5):  # browser poll ticks
        assert expected(root) == first
    assert len(calls) == hashed, "a poll tick re-hashed unchanged installed files"
    first["buildId"] = "mutated by a caller"
    assert expected(root)["buildId"] == value["buildId"], "callers get a copy, not the cache"

    # An update in progress rewrites a payload file: never serve the old identity.
    name = next(iter(value["files"]))
    target = root / name
    replacement = target.with_name(target.name + ".new")
    replacement.write_bytes(target.read_bytes() + b"# partial update\n")
    os.replace(replacement, target)
    with pytest.raises(OSError, match="still being installed"):
        expected(root)
    assert len(calls) > hashed


def test_broker_identity_source_checkout_rereads_only_after_an_edit(tmp_path, monkeypatch):
    from test_installed_build import payload

    from cassini_talk.broker_identity import expected

    _value, root, _launcher = payload(tmp_path)
    (root / "build-info.json").unlink()
    reads = []
    original = Path.read_bytes

    def counted(self):
        reads.append(self.name)
        return original(self)

    monkeypatch.setattr(Path, "read_bytes", counted)
    before = expected(root)
    count = len(reads)
    assert count > 0
    assert expected(root) == before and len(reads) == count
    source = root / "cassini_talk/example.py"
    source.write_text(source.read_text() + "\n# edited, longer\n")
    assert expected(root)["buildId"] != before["buildId"]
    (root / "cassini_talk/added.py").write_text("x = 1\n")
    after_add = expected(root)
    assert after_add["buildId"] != before["buildId"]
    assert expected(root) == after_add


def _meeting(root):
    directory = root / f"Received-{uuid4()}"
    directory.mkdir()
    (directory / "meeting.json").write_text('{"title": "Planning"}')
    return directory


def test_for_meeting_shares_one_scanner_per_root_and_reuses_its_cache(tmp_path, monkeypatch):
    from cassini_talk.library import LibraryScanner

    root = tmp_path / "Library"
    root.mkdir()
    one, two = _meeting(root), _meeting(root)
    other_root = tmp_path / "Other"
    other_root.mkdir()
    elsewhere = _meeting(other_root)
    reads = []
    original = LibraryScanner._read

    def counted(self, fd, directory, *args):
        reads.append(directory.name)
        return original(self, fd, directory, *args)

    monkeypatch.setattr(LibraryScanner, "_read", counted)
    scanner = LibraryScanner.for_meeting(one)
    assert LibraryScanner.for_meeting(two) is scanner
    assert LibraryScanner.for_meeting(elsewhere) is not scanner
    scanner.scan(changed_directories={one})
    LibraryScanner.for_meeting(one).scan(changed_directories={one})
    assert reads.count(one.name) == 1, "a second caller re-read an unchanged meeting"

    # A change on disk is still seen by the shared scanner (no stale rows).
    replacement = one / "meeting.json.new"
    replacement.write_text('{"title": "Planning, renamed"}')
    replacement.replace(one / "meeting.json")
    LibraryScanner.for_meeting(one).scan(changed_directories={one})
    assert reads.count(one.name) == 2


def test_concurrent_for_meeting_scans_are_single_flight(tmp_path, monkeypatch):
    from cassini_talk.library import LibraryScanner

    root = tmp_path / "Library"
    root.mkdir()
    directory = _meeting(root)
    entered, release = threading.Event(), threading.Event()
    reads, inside, overlap = [], [0], []
    original = LibraryScanner._read

    def gated(self, fd, path, *args):
        inside[0] += 1
        overlap.append(inside[0])
        reads.append(path.name)
        entered.set()
        release.wait(BOUND)
        try:
            return original(self, fd, path, *args)
        finally:
            inside[0] -= 1

    monkeypatch.setattr(LibraryScanner, "_read", gated)
    results, errors = [], []

    def caller():
        try:
            snapshot = LibraryScanner.for_meeting(directory).scan(changed_directories={directory})
            results.append(snapshot.meetings)
        except Exception as error:
            errors.append(error)

    first = threading.Thread(target=caller)
    first.start()
    assert entered.wait(BOUND)
    second = threading.Thread(target=caller)
    second.start()
    release.set()
    first.join(BOUND)
    second.join(BOUND)
    assert not first.is_alive() and not second.is_alive() and not errors, errors
    assert max(overlap) == 1, "two scans parsed the same meeting at once"
    assert reads == [directory.name], "the waiting caller re-parsed instead of reusing the first scan"
    assert results[0] == results[1]


def test_for_meeting_keeps_a_bounded_number_of_roots(tmp_path):
    from cassini_talk import library
    from cassini_talk.library import LibraryScanner

    scanners = []
    for index in range(library._SHARED_LIMIT + 3):
        root = tmp_path / f"root-{index}"
        root.mkdir()
        scanners.append(LibraryScanner.for_meeting(_meeting(root)))
    assert len(library._shared_scanners) <= library._SHARED_LIMIT
    assert scanners[-1] in library._shared_scanners.values()
