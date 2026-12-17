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
        self.generation = object()
        self.generation_start = 0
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
            self.generation = object()
            self.ran_to = start
            self.flushed = False
            self._blocks.clear()
            self._length = 0
        if not self._length:
            self.start = start
            self.generation_start = start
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
        # Only absolute track sample ranges from the latest inference, never PCM or a track reference.
        self._generation = None
        self._sequence = 0
        self._announced = False
        self.diarizer_checked = False
        self._pending: deque[tuple[int, list[tuple[int, int]]]] = deque()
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
            self._pending.clear()
            self._close_extractor()

    def step(self, window: LiveWindow | None) -> bool:
        """Return to the follower for controls and recognition after each model load or call."""
        generation = window.generation if window is not None else None
        if generation is not self._generation:
            # A different track or a rewind can cover the same session times
            # with different speakers. Never link it to the previous audio.
            self._pending.clear()
            self.printed.clear()
            self.stitcher.reset_window()
            self._generation = generation
            if generation is not None:
                self._sequence += 1
                self._announced = False
        if window is None or not self.diarize or self.unavailable:
            return False
        if not window.due():
            return self._step_print(window)

        # A newer window supersedes any unfinished opportunities from the previous hop.
        self._pending.clear()
        if self.diarizer is None or self.diarization_options is None:
            self.unavailable = True
            return False
        model = self.diarizer.model
        if not self.diarizer_checked or model is None:
            if not self.diarizer.warm(self.diarization_options) or self.diarizer.model is None:
                self.unavailable = True
                LOG.info("Live speakers unavailable: the diarization model could not be loaded")
            else:
                self.diarizer_checked = True
            return True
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
        # A silent replacement also invalidates labels on a rewound part of a track.
        if fresh or (self._sequence > 1 and not self._announced):
            self._announced = True
            for start, end, live in fresh:
                self._turns_digest.update(struct.pack("<qqq", start, end, live))
            self.turn_count += len(fresh)
            self.emit(
                "follow-speakers",
                directory=self.directory,
                track=window.track_id,
                turns=[list(turn) for turn in fresh],
                generation=self._sequence,
                fromMs=window.to_session_ms(window.generation_start),
            )
        if self.voiceprints and self.voices is not None and not self._extractor_failed:
            self._queue_prints(first, window.end, window_start, local)
        return True

    def _queue_prints(self, first, last, window_start, local) -> None:
        # Window turns under their live ids, so prints use the whole window's speech.
        live_rows = []
        for turn in local:
            live = self.stitcher.mapping.get(turn["speaker"])
            if live is not None:
                live_rows.append((turn["startMs"], turn["endMs"], live))
        for live in sorted({row[2] for row in live_rows} - self.printed):
            ranges = []
            for start, end in print_pieces(live_rows, live):
                left = first + max(0, (start - window_start) * RATE // 1000)
                right = min(last, first + (end - window_start) * RATE // 1000)
                if right > left:
                    ranges.append((left, right))
            if sum(end - start for start, end in ranges) >= MIN_PRINT_MS * RATE // 1000:
                self._pending.append((live, ranges))

    def _step_print(self, window: LiveWindow) -> bool:
        if not self.voiceprints or self.voices is None or not self._pending:
            return False
        # Recheck the buffered speech after recognition or extractor loading.
        oldest = max(window.start, window.end - window.window)
        while self._pending:
            live, ranges = self._pending[0]
            ranges = [(max(start, oldest), end) for start, end in ranges if end > oldest]
            if sum(end - start for start, end in ranges) >= MIN_PRINT_MS * RATE // 1000:
                break
            self._pending.popleft()
        if not self._pending:
            return False
        if self._extractor is None:
            if self._get_extractor() is None:
                self._pending.clear()
            return True

        self._pending.popleft()
        first, samples = window.samples()
        chunks = []
        for start, end in ranges:
            for cut in range(start, end, MAX_CHUNK_SAMPLES):
                chunks.append(samples[cut - first : min(end, cut + MAX_CHUNK_SAMPLES) - first])
        try:
            found = self._extractor.embed(chunks)
        except Exception:
            LOG.warning("Live voice prints stopped: the speaker model failed", exc_info=True)
            self._extractor_failed = True
            self._pending.clear()
            self._close_extractor()
            return True
        if found and found.get("embedding"):
            self.printed.add(live)
            self.emit(
                "follow-voiceprint",
                directory=self.directory,
                track=window.track_id,
                generation=self._sequence,
                speaker=live,
                embedding=list(found["embedding"]),
                seconds=float(found.get("seconds", 0.0)),
            )
        return True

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
        self._pending.clear()
        self._close_extractor()


def _speaker_extractor(voices):
    from .campplus import SpeakerExtractor

    return SpeakerExtractor(voices["modelPath"], voices["runtimePath"])
