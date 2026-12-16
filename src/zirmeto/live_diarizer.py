# SPDX-License-Identifier: GPL-3.0-or-later
"""D118 (D-1368) Tier 2: live speakers on the mixed track, inside the speech child.

The session follower hands the masked 16 kHz audio of the one mixed track (the
same track D24 would diarize, see SessionFollower) to a LiveWindow, which keeps
only the newest WINDOW_SAMPLES (1.8 MB). When recognition has caught up, the
follow loop lets the engine run the warm D24 Sortformer model once over the
window every HOP_SAMPLES of new audio; WindowStitcher keeps speaker numbers
stable across windows. When a live speaker has MIN_PRINT_MS of clean speech in
the window and voice prints are allowed, one CAM++ print is taken and sent to
the app, which matches it against saved voices (the voice store never enters
the child).

Recognition always comes first: the engine runs only when the follower has no
recognition work, and the app sheds prints, then speakers (HARMONY §3.1) with
`follow-live`. Nothing here reads or writes capture files.
"""

from __future__ import annotations

import contextlib
import hashlib
import logging
import struct
from collections import deque

from .live_speakers import (
    HOP_SAMPLES,
    MIN_PRINT_MS,
    MIN_WINDOW_SAMPLES,
    RATE,
    WINDOW_SAMPLES,
    WindowStitcher,
    print_pieces,
    window_state,
)
from .voices_logic import MAX_WINDOW_MS

# CAM++ takes at most this many samples per chunk (SpeakerExtractor.embed, D25 windows).
MAX_CHUNK_SAMPLES = MAX_WINDOW_MS * RATE // 1000

LOG = logging.getLogger(__name__)


class LiveWindow:
    """The newest WINDOW_SAMPLES of one track's masked 16 kHz audio, by track sample."""

    def __init__(self, track_id: str, to_session_ms, *, window: int = WINDOW_SAMPLES, hop: int = HOP_SAMPLES):
        self.track_id = track_id
        self.to_session_ms = to_session_ms
        self.window = int(window)
        self.hop = int(hop)
        self._blocks: deque = deque()
        self._length = 0
        self.start = 0  # Track sample of the first buffered sample.
        self.end = 0  # Track sample after the last buffered sample.
        self.ran_to = 0  # self.end at the last model run.
        self.flushed = False
        self.ended = False

    def feed(self, start: int, block) -> None:
        if not len(block):
            return
        if self._length and start != self.end:
            # A jump (the follower restarted the track): start a fresh window.
            self._blocks.clear()
            self._length = 0
        if not self._length:
            self.start = start
        self._blocks.append(block)
        self._length += len(block)
        self.end = start + len(block)
        while self._blocks and self._length - len(self._blocks[0]) >= self.window:
            dropped = self._blocks.popleft()
            self._length -= len(dropped)
            self.start += len(dropped)

    def due(self) -> bool:
        fresh = self.end - self.ran_to
        if fresh <= 0 or self._length < MIN_WINDOW_SAMPLES:
            return False
        return fresh >= self.hop or (self.ended and not self.flushed)

    def samples(self):
        """(first track sample, contiguous <f4 array) of at most the newest window."""
        import numpy as np

        joined = np.concatenate(list(self._blocks)) if len(self._blocks) > 1 else self._blocks[0]
        if len(joined) > self.window:
            return self.end - self.window, np.ascontiguousarray(joined[-self.window :], dtype="<f4")
        return self.start, np.ascontiguousarray(joined, dtype="<f4")


class LiveSpeakerEngine:
    """Runs live Sortformer (and CAM++ prints) over a LiveWindow when allowed; emits events."""

    def __init__(
        self,
        emit,
        directory,
        *,
        diarizer=None,
        diarization_options=None,
        voices=None,
        extractor_factory=None,
        diarize=True,
        voiceprints=True,
    ):
        self.emit = emit
        self.directory = directory
        self.diarizer = diarizer  # The child's WarmDiarizer (D24 Nemotron), shared with Stop.
        self.diarization_options = diarization_options
        self.voices = voices if isinstance(voices, dict) else None
        self.extractor_factory = extractor_factory or _speaker_extractor
        self.diarize = bool(diarize)
        self.voiceprints = bool(voiceprints)
        self.stitcher = WindowStitcher()
        # Digest and count of the committed turns (session ms) for the Stop report.
        self._turns_digest = hashlib.sha256()
        self.turn_count = 0
        self.printed: set[int] = set()
        self.unavailable = False
        self._extractor = None
        self._extractor_failed = False
        self.runs = 0

    def set_allowed(self, diarize: bool, voiceprints: bool) -> None:
        self.diarize = bool(diarize)
        self.voiceprints = bool(voiceprints) and self.diarize
        if not self.voiceprints:
            # Shed prints first and give their memory back (HARMONY §3.1).
            self._close_extractor()

    def _model(self):
        if self.diarizer is None or self.diarization_options is None:
            return None
        if self.diarizer.model is None and not self.diarizer.warm(self.diarization_options):
            return None
        return self.diarizer.model

    def step(self, window: LiveWindow | None) -> bool:
        """Run one window when due; True when it did model work."""
        if window is None or not self.diarize or self.unavailable or not window.due():
            return False
        model = self._model()
        if model is None:
            self.unavailable = True
            LOG.info("Live speakers unavailable: the diarization model could not be loaded")
            return False
        first, samples = window.samples()
        window.ran_to = window.end
        if window.ended:
            window.flushed = True
        try:
            result = model.infer(samples)
        except Exception:
            LOG.warning("Live speakers stopped: the diarization model failed", exc_info=True)
            self.unavailable = True
            return True
        self.runs += 1
        window_start = window.to_session_ms(first)
        window_end = window.to_session_ms(first + len(samples))
        local = [
            dict(
                startMs=window_start + int(turn["startMs"]),
                endMs=window_start + int(turn["endMs"]),
                speaker=int(turn["speaker"]),
            )
            for turn in result.get("turns", ())
            if isinstance(turn, dict)
        ]
        fresh = self.stitcher.stitch(local, window_start, window_end)
        if fresh:
            for start, end, live in fresh:
                self._turns_digest.update(struct.pack("<qqq", start, end, live))
            self.turn_count += len(fresh)
            self.emit(
                "follow-speakers", directory=self.directory, track=window.track_id, turns=[list(turn) for turn in fresh]
            )
        if self.voiceprints:
            self._prints(window, first, samples, window_start, local)
        return True

    def _prints(self, window, first, samples, window_start, local) -> None:
        # Window turns under their live ids, so prints use the whole window's speech.
        live_rows = []
        for turn in local:
            live = self.stitcher.mapping.get(turn["speaker"])
            if live is not None:
                live_rows.append((turn["startMs"], turn["endMs"], live))
        for live in sorted({row[2] for row in live_rows} - self.printed):
            pieces = print_pieces(live_rows, live)
            if sum(end - start for start, end in pieces) < MIN_PRINT_MS:
                continue
            extractor = self._get_extractor()
            if extractor is None:
                return
            chunks = []
            for start, end in pieces:
                left = max(0, (start - window_start) * RATE // 1000)
                right = min(len(samples), (end - window_start) * RATE // 1000)
                # One long clean turn is fed as consecutive chunks the extractor accepts.
                for cut in range(left, right, MAX_CHUNK_SAMPLES):
                    chunks.append(samples[cut : min(right, cut + MAX_CHUNK_SAMPLES)])
            try:
                found = extractor.embed(chunks)
            except Exception:
                LOG.warning("Live voice prints stopped: the speaker model failed", exc_info=True)
                self._extractor_failed = True
                self._close_extractor()
                return
            self.printed.add(live)
            if found and found.get("embedding"):
                self.emit(
                    "follow-voiceprint",
                    directory=self.directory,
                    track=window.track_id,
                    speaker=live,
                    embedding=list(found["embedding"]),
                    seconds=float(found.get("seconds", 0.0)),
                )

    def _get_extractor(self):
        if self._extractor is None and not self._extractor_failed and self.voices is not None:
            try:
                self._extractor = self.extractor_factory(self.voices)
            except Exception:
                LOG.info("Live voice prints unavailable: the speaker model could not be loaded", exc_info=True)
                self._extractor_failed = True
        return self._extractor

    def _close_extractor(self) -> None:
        extractor, self._extractor = self._extractor, None
        if extractor is not None:
            with contextlib.suppress(Exception):
                extractor.close()

    def report(self) -> dict:
        """What Stop learns: the live state, always windowed, so D24 reruns (HARMONY §3.1)."""
        from .nemotron_model import MODEL_TAG
        from .worker_diarization import PARAMS

        return dict(
            runs=self.runs,
            state=window_state(
                model=MODEL_TAG,
                params=PARAMS,
                turns_digest=self._turns_digest.hexdigest(),
                turn_count=self.turn_count,
            ),
        )

    def close(self) -> None:
        self._close_extractor()


def _speaker_extractor(voices):
    from .campplus import SpeakerExtractor

    return SpeakerExtractor(voices["modelPath"], voices["runtimePath"])
