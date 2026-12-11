# SPDX-License-Identifier: GPL-3.0-or-later
"""Read-only PCM sources on one seekable meeting timeline, mixed by GStreamer.

Each appsrc exposes the *meeting* timeline. A seek changes its PCM read cursor
and the silence before its known offset; it never assumes an unknown offset is
zero. This lets audiomixer forward the same seek to every source, including
sources that start later or have already ended. No intermediate audio is written.
A compacted Opus span (S-12 §5) is decoded at 48 kHz by track_source's
seekable decoder instead of being read from its WAV. A known offset is placed at
the track's own rate (D55: placement.frame, as Mac's playback does).
"""

import os
import threading
from fractions import Fraction

from gi.repository import GLib, Gst

from .library import _wave
from .placement import frame
from .player import Player
from .track_source import OpusDecoder

CHUNK_FRAMES = 2048


class PCMSource:
    def __init__(self, track, *, local=False):
        """`local`: an unmapped track's own samples from frame 0, with no leading silence,
        for a consumer that places it at another rate (export places at 48 kHz, D55).
        A clock-mapped or rotated track is always placed by its map, on the 48 kHz grid."""
        if track.start_offset_ms is None:
            raise ValueError("Cannot align a track with an unknown start offset")
        from .mapped_audio import required

        self.track = track
        self.children = [PCMSource(span) for span in getattr(track, "spans", ())]
        self.mapped = (
            bool(self.children)
            or bool(getattr(track, "clock_anchors", ()))
            and required(dict(sampleRate=track.sample_rate, clockAnchors=track.clock_anchors))
        )
        self.mapping = self.source_mask = None
        self._mapped_cache = None
        self.path = track.path
        self.fd = None
        self.codec = track.codec
        self.decoder = None
        self.frames, self.rate, self.channels = track.pcm_frames, track.pcm_rate, track.channels
        self.local = local and not self.mapped
        self.leading_frames = 0 if self.local else frame(track.start_offset_ms, self.rate)
        self.end_frame = self.leading_frames + self.frames
        # Where this source ends on the publication's 48 kHz grid (mixdown.Mapping.end).
        length = self.frames if self.rate == 48000 else round(self.frames * 48000 / self.rate)
        self.end48 = frame(track.start_offset_ms, 48000) + length
        if self.children:
            self.rate = 48000
            self.end_frame = max(child.end48 for child in self.children)
        elif self.mapped:
            from .capture_clock import mapped_end_sample

            end = mapped_end_sample(
                track.frames,
                track.sample_rate,
                track.start_offset_ms,
                track.clock_anchors,
                decoded_frames=track.pcm_frames if track.codec == "opus" else None,
            )
            self.end48 = end
            self.end_frame = max(0, round(end * self.rate / 48000))
        from .source_ownership import FrameMask

        shift = getattr(track, "ownership_offset_ms", 0)
        if self.local:
            # Local frames count from where the export places the track, frame(offset, 48000),
            # in exact ms, so a 48 kHz edge falls on the export's own 48 kHz mask (Mac's PCMInput).
            shift = Fraction(str(shift)) + Fraction(frame(track.start_offset_ms, 48000), 48)
        self.ownership = FrameMask(getattr(track, "ownership_windows", None), self.rate, shift)
        # Each placed span is masked by its own windows on the 48 kHz timeline, also when its track is unplaced.
        self.span_masks = [FrameMask(getattr(child.track, "ownership_windows", None), 48000) for child in self.children]
        self.cursor = 0
        self.lock = threading.Lock()
        self.src = Gst.ElementFactory.make("appsrc", None)
        self.src.set_property(
            "caps",
            Gst.Caps.from_string(
                f"audio/x-raw,format={'F32LE' if self.mapped else 'S16LE'},layout=interleaved,rate={self.rate},channels={self.channels}"
            ),
        )
        self.src.set_property("format", Gst.Format.TIME)
        self.src.set_property("stream-type", 1)  # GST_APP_STREAM_TYPE_SEEKABLE, no GstApp typelib dependency.
        self.src.set_property("duration", self.end_frame * Gst.SECOND // self.rate)
        self.handlers = [self.src.connect("need-data", self._need), self.src.connect("seek-data", self._seek)]

    def _seek(self, _src, ns):
        with self.lock:
            self.cursor = min(self.end_frame, (ns * self.rate + Gst.SECOND - 1) // Gst.SECOND)
        return True

    def _open(self):
        # appsrc calls need-data on its streaming thread, including this initial IO.
        if self.children or self.fd is not None or self.decoder is not None:
            return
        if self.codec == "opus":
            decoder = OpusDecoder(self.path)
            if decoder.info.samples < self.frames or decoder.channels != self.channels:
                decoder.close()
                raise ValueError("Recording source changed after the Library scan")
            self.decoder = decoder
            return
        fd = os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
        try:
            with os.fdopen(os.dup(fd), "rb") as stream:
                frames, rate, channels = _wave(stream, os.fstat(fd))
            if frames < self.frames or (rate, channels) != (self.rate, self.channels):
                raise ValueError("Recording source changed after the Library scan")
        except Exception:
            os.close(fd)
            raise
        self.fd = fd

    def _need(self, src, _length):
        try:
            with self.lock:
                self._open()
                cursor = self.cursor
                frames = min(CHUNK_FRAMES, self.end_frame - cursor)
                if frames <= 0:
                    src.emit("end-of-stream")
                    return
                if self.mapped:
                    data = self._mapped_data(cursor, frames)
                else:
                    silence = min(frames, max(0, self.leading_frames - cursor))
                    audio_frames = frames - silence
                    data = bytes(silence * self.channels * 2)
                    if audio_frames and self.decoder is not None:
                        self.decoder.seek(max(0, cursor - self.leading_frames))
                        data += self.decoder.read(audio_frames)
                        if len(data) != frames * self.channels * 2:
                            raise ValueError("Incomplete recording source")
                    elif audio_frames:
                        data += os.pread(
                            self.fd,
                            audio_frames * self.channels * 2,
                            44 + max(0, cursor - self.leading_frames) * self.channels * 2,
                        )
                        if len(data) != frames * self.channels * 2:
                            raise ValueError("Incomplete recording source")
                data = self.ownership.pcm(data, cursor, self.channels * (4 if self.mapped else 2))
                self.cursor += frames
        except (OSError, ValueError, TimeoutError, GLib.Error) as error:
            message = GLib.Error.new_literal(Gst.ResourceError.quark(), str(error), Gst.ResourceError.READ)
            src.post_message(Gst.Message.new_error(src, message, str(error)))
            src.emit("end-of-stream")
            return
        buffer = Gst.Buffer.new_allocate(None, len(data), None)
        buffer.fill(0, data)
        buffer.pts = cursor * Gst.SECOND // self.rate
        buffer.duration = (cursor + frames) * Gst.SECOND // self.rate - buffer.pts
        src.emit("push-buffer", buffer)

    def _mapped_segment(self, first, end):
        """A bounded native-rate window; sequential Opus reads retain their overlap."""
        import numpy as np

        values = np.zeros((0, self.channels), dtype=np.float64)
        start = first
        if self._mapped_cache is not None:
            base, cached = self._mapped_cache
            if base <= first < base + len(cached):
                stop = min(end, base + len(cached))
                values = cached[first - base : stop - base]
                start = stop
        if start < end:
            count = end - start
            if self.decoder is not None:
                self.decoder.seek(start)
                data = self.decoder.read(count)
            else:
                data = os.pread(self.fd, count * self.channels * 2, 44 + start * self.channels * 2)
            if len(data) != count * self.channels * 2:
                raise ValueError("Incomplete recording source")
            extra = np.frombuffer(data, dtype="<i2").reshape(-1, self.channels).astype(np.float64) / 32768
            values = np.concatenate((values, extra))
        self._mapped_cache = first, values
        return values

    def _mapped_data(self, cursor, count, *, output_rate=None):
        """Use the publisher's clock map, preserving channels and never touching the WAV."""
        import numpy as np

        from .library_v2.mixdown import Mapping, Span
        from .track_source import SpanInfo

        output_rate = output_rate or self.rate
        if self.children:
            output = np.zeros((count, self.channels), dtype=np.float64)
            for child, mask in zip(self.children, self.span_masks, strict=True):
                first, end = frame(child.track.start_offset_ms, 48000), child.end48
                if cursor + count > first and cursor < end:
                    child._open()
                    data = mask.pcm(child._mapped_data(cursor, count, output_rate=48000), cursor, 4 * self.channels)
                    output += np.frombuffer(data, dtype="<f4").reshape(-1, self.channels)
                else:
                    child._release_input()
            return output.astype("<f4").tobytes()
        if self.mapping is None:
            track = self.track
            info = SpanInfo(
                self.codec, (self.path.name,), track.frames, track.sample_rate, self.channels, self.frames, self.rate
            )
            self.mapping = Mapping(
                Span(getattr(track, "id", "source"), self.path, info, track.start_offset_ms, track.clock_anchors)
            )
            self.source_mask = self._source_mask()
        output = np.zeros((count, self.channels), dtype=np.float64)
        source = self.mapping.source(np.arange(cursor, cursor + count, dtype=np.float64) * 48000 / output_rate)
        source *= self.rate / 48000
        inside = (source >= 0) & (source <= self.frames - 1)
        if inside.any():
            positions = source[inside]
            low = np.floor(positions).astype(np.int64)
            first, end = int(low.min()), min(self.frames, int(low.max()) + 2)
            segment = self._mapped_segment(first, end)
            if self.source_mask is not None:
                # Interpolation must not blend an unowned native sample into owned time.
                keep = np.zeros(len(segment), dtype=bool)
                for left, right in self.source_mask.sections(first, len(segment)):
                    keep[left:right] = True
                segment = segment * keep[:, None]
            segment = np.concatenate((segment, np.zeros((1, self.channels))))
            fraction = (positions - low)[:, None]
            index = low - first
            output[inside] = segment[index] * (1 - fraction) + segment[index + 1] * fraction
        return output.astype("<f4").tobytes()

    def _source_mask(self):
        """Ownership in native frames, through the inverse clock map, as the publisher masks before resampling."""
        from .source_ownership import FrameMask

        intervals = getattr(self.track, "ownership_windows", None)
        if intervals is None:
            return None
        shift = getattr(self.track, "ownership_offset_ms", 0)
        timeline = tuple((left - shift, None if right is None else right - shift) for left, right in intervals)
        return FrameMask(self.mapping.local(timeline), self.rate)

    def close(self):
        for child in self.children:
            child.close()
        for handler in self.handlers:
            self.src.disconnect(handler)
        self._release_input()

    def _release_input(self):
        self._mapped_cache = self.mapping = None
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None
        if self.decoder is not None:
            self.decoder.close()
            self.decoder = None


def _close_sources(sources):
    for source in sources:
        source.close()


def _release(pipeline, element):
    if element.get_parent() is pipeline:
        pipeline.remove(element)


class FolderPlayer(Player):
    """Player's transport properties, with PCM appsrc branches instead of playbin."""

    __gtype_name__ = "CassiniFolderPlayer"

    def __init__(self, *, audio_sink=None):
        super().__init__()
        self._not_loaded = self._load_error
        super().shutdown()
        self.sources = []
        self.audio_sink = audio_sink
        self._pipeline = None
        self._bus_handler = None

    @staticmethod
    def can_play(meeting):
        # A track with no samples places nothing: its unknown offset refuses nothing (Mac's canPlaySession).
        tracks = [t for t in meeting.tracks if t.frames != 0]
        return bool(tracks) and meeting.lifecycle == "saved" and all(t.start_offset_ms is not None for t in tracks)

    def load_tracks(self, tracks, duration_ms=None, *, preroll=True):
        self.shutdown()
        # A source that never delivered PCM has nothing to play, and maybe no offset (recording_session).
        tracks = [track for track in tracks if track.frames != 0]
        if not tracks:
            raise ValueError("No recording sources")
        if self.audio_sink is not None and self.audio_sink.get_parent() is not None:
            # A supplied sink (tests, screenshots) is a fakesink or appsink that opens no
            # device, so waiting here for the worker to release it from the last pipeline is brief.
            self.settle()
        pipeline = Gst.Pipeline.new(None)
        self._pipeline = pipeline
        mixer = Gst.ElementFactory.make("audiomixer", None)
        convert = Gst.ElementFactory.make("audioconvert", None)
        tempo = Gst.ElementFactory.make("scaletempo", None)
        sink = self.audio_sink or Gst.ElementFactory.make("autoaudiosink", None)
        if not all((mixer, convert, tempo, sink)):
            raise RuntimeError("GStreamer audio mixing elements are unavailable")
        for element in (mixer, convert, tempo, sink):
            pipeline.add(element)
        if not (mixer.link(convert) and convert.link(tempo) and tempo.link(sink)):
            raise RuntimeError("Could not link the audio mixer")
        try:
            for track in tracks:
                source = PCMSource(track)
                self.sources.append(source)
                convert = Gst.ElementFactory.make("audioconvert", None)
                resample = Gst.ElementFactory.make("audioresample", None)
                queue = Gst.ElementFactory.make("queue", None)
                for element in (source.src, convert, resample, queue):
                    pipeline.add(element)
                if not (
                    source.src.link(convert) and convert.link(resample) and resample.link(queue) and queue.link(mixer)
                ):
                    raise RuntimeError("Could not link a recording source")
        except Exception:
            self.shutdown()
            raise
        self.duration = (
            duration_ms if duration_ms is not None else max(s.end_frame * 1000 // s.rate for s in self.sources)
        )
        self.seek_origin = None
        self.position = 0
        self._pending_seek = None
        self._prerolled = False
        self._at_end = False
        self._seek_seqnum = self._flush_seqnum = self._eos_seqnum = None
        self._watch_stream(tempo)
        bus = pipeline.get_bus()
        bus.add_signal_watch()
        self._bus_handler = bus.connect("message", self._on_message)
        self._load_error = None
        if preroll:
            self._set_state(Gst.State.PAUSED)
        else:
            self._preroll_deferred = True

    def stop(self):
        if self._pipeline is not None:
            super().stop()

    def shutdown(self):
        if self._pipeline is not None:
            self.stop()
            bus = self._pipeline.get_bus()
            if self._bus_handler:
                bus.disconnect(self._bus_handler)
                bus.remove_signal_watch()
                self._bus_handler = None
            if self.audio_sink is not None:
                # Once in NULL, let go of the supplied sink so the next load can add it.
                self._queue(_release, self._pipeline, self.audio_sink)
            self._pipeline = None
        if self.sources:
            # Streaming threads read these until the worker has taken the pipeline to NULL (D-1437).
            self._queue(_close_sources, self.sources)
            self.sources = []
        self._load_error = self._not_loaded
        self._prerolled = False
        self._pending_seek = None
