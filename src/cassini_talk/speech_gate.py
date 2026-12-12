# SPDX-License-Identifier: GPL-3.0-or-later
"""Whether a track carried speech, for the calls-v2 false-start rule.

SPEC-CONTROL "Simple call signals": speech is at least one second in total of
20 ms frames at or above -50 dBFS RMS. Only that yes/no leaves this module;
nothing about the audio is kept.
"""

import array
import operator
import sys

FRAME_MS = 20
SPEECH_MS = 1000
THRESHOLD_DBFS = -50.0
# RMS of 16-bit PCM at THRESHOLD_DBFS, squared, so a frame needs no sqrt.
_THRESHOLD_SQUARED = (32768 * 10 ** (THRESHOLD_DBFS / 20)) ** 2


class SpeechGate:
    def __init__(self):
        self.heard = False
        self._loud_ms = 0
        self._carry = array.array("h")
        self._frame = None

    def feed(self, pcm, rate, channels=1):
        """Feed s16le PCM. True exactly once: when the total reaches SPEECH_MS."""
        if self.heard or not pcm:
            return False
        frame = max(1, rate * FRAME_MS // 1000) * channels
        if frame != self._frame:
            self._carry, self._frame = array.array("h"), frame
        samples = array.array("h")
        samples.frombytes(pcm[: len(pcm) - len(pcm) % 2])
        if sys.byteorder == "big":
            samples.byteswap()
        samples = self._carry + samples
        whole = len(samples) - len(samples) % frame
        for start in range(0, whole, frame):
            chunk = samples[start : start + frame]
            if sum(map(operator.mul, chunk, chunk)) >= _THRESHOLD_SQUARED * frame:
                self._loud_ms += FRAME_MS
                if self._loud_ms >= SPEECH_MS:
                    self.heard = True
                    self._carry = array.array("h")
                    return True
        self._carry = samples[whole:]
        return False
