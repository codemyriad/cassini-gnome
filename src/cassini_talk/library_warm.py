# SPDX-License-Identifier: GPL-3.0-or-later
"""What a reopened Library window shows before its own first scan (D-1274).

Closing the window destroys it, but the process often stays (automatic
recording, background capture, writing down). Reopening it from the app menu,
the indicator or a notification used to start a cold scan of the whole Library
behind a spinner. The application keeps one scanner for the life of the
process, so its stat-keyed caches stay warm, and the last Library the window
showed, so the next window draws it at once while its own scan confirms it.
"""

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class KeptLibrary:
    root: Path
    snapshot: object
    selected_key: str | None


class WarmLibrary:
    def __init__(self, scanner_factory=None):
        self._scanner_factory = scanner_factory
        self._scanner = None
        self._kept = None

    @property
    def scanner(self):
        """One collection scanner per process: a new window reuses its caches."""
        if self._scanner is None:
            if self._scanner_factory is None:
                from .library import LibraryCollectionScanner

                self._scanner_factory = LibraryCollectionScanner
            self._scanner = self._scanner_factory()
        return self._scanner

    def keep(self, root, snapshot, selected_key=None):
        """Remember what a closing window showed. An unread or unavailable Library is not kept."""
        if snapshot is None or getattr(snapshot, "unavailable", False):
            self._kept = None
            return
        self._kept = KeptLibrary(Path(root), snapshot, selected_key)

    def take(self, root):
        """The kept Library for this root, once; a moved Library starts from its own scan."""
        kept, self._kept = self._kept, None
        if kept is None or kept.root != Path(root):
            return None
        return kept

    def forget(self):
        self._kept = None
