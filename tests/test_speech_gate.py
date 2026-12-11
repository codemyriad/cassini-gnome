# SPDX-License-Identifier: GPL-3.0-or-later
"""calls-v2 speech: one second in total of 20 ms frames at or above -50 dBFS."""

import math
import struct

from cassini_talk.speech_gate import SpeechGate


def tone(ms, dbfs, rate=48000, channels=1):
    amplitude = 32767 * 10 ** (dbfs / 20) * math.sqrt(2)  # RMS at dbfs
    samples = [int(amplitude * math.sin(2 * math.pi * 440 * n / rate)) for n in range(rate * ms // 1000)]
    return struct.pack(f"<{len(samples) * channels}h", *[s for s in samples for _ in range(channels)])


def test_one_second_of_loud_frames_is_speech_once():
    gate = SpeechGate()
    assert not gate.feed(tone(980, -30), 48000)
    assert gate.feed(tone(20, -30), 48000)
    assert gate.heard and not gate.feed(tone(1000, -30), 48000)


def test_quiet_frames_never_count_and_loud_ones_add_up_across_gaps():
    gate = SpeechGate()
    assert not gate.feed(tone(2000, -60), 48000)
    for _ in range(4):
        assert not gate.feed(tone(240, -40), 48000)
        assert not gate.feed(tone(500, -70), 48000)
    assert gate.feed(tone(40, -40), 48000)


def test_frames_split_across_packets_and_stereo():
    gate = SpeechGate()
    pcm = tone(1100, -20, rate=16000, channels=2)
    pieces = [pcm[i : i + 334] for i in range(0, len(pcm), 334)]
    assert [gate.feed(piece, 16000, 2) for piece in pieces].count(True) == 1
