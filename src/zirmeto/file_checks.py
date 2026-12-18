# SPDX-License-Identifier: GPL-3.0-or-later
"""File checks shared by the model store and isolated recognition workers."""

import hashlib
import mmap
import os
import stat
from concurrent.futures import CancelledError


def regular_input(path):
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    if not stat.S_ISREG(os.fstat(descriptor).st_mode):
        os.close(descriptor)
        raise ValueError("Recording is not a regular file")
    return os.fdopen(descriptor, "rb")


def check_cancelled(event):
    if event is not None and event.is_set():
        raise CancelledError()


def _file_id(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def matches_sha256(stream, info, expected_sha, cancelled=None):
    """Check the complete file and reject changes while reading."""
    check_cancelled(cancelled)
    identity = _file_id(info)
    result = hashlib.sha256()
    # Use page-aligned scratch space to avoid slow unaligned copies on large
    # reads. Never map the file itself, as it can be truncated during a check.
    # Large reads limit GIL handoffs while the worker also imports Silero.
    chunk = 128 * 1024 if cancelled is not None else 8 * 1024 * 1024
    capacity = max(1, min(info.st_size, chunk))
    with mmap.mmap(-1, capacity, flags=mmap.MAP_PRIVATE) as data, memoryview(data) as block:
        while size := stream.readinto(block):
            check_cancelled(cancelled)
            result.update(block[:size])
    return identity == _file_id(os.fstat(stream.fileno())) and result.hexdigest() == expected_sha
