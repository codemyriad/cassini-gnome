# Copyright 2026 Codemyriad OÜ
# SPDX-License-Identifier: GPL-3.0-or-later
"""Dispatch real GStreamer playback messages until the expected event."""


def wait_for_playback(predicate, event):
    from gi.repository import GLib

    context = GLib.MainContext.default()
    expired = False

    def expire(*_args):
        nonlocal expired
        expired = True
        return GLib.SOURCE_REMOVE

    guard = GLib.timeout_source_new(10_000)
    guard.set_callback(expire)
    guard.attach(context)
    try:
        while not predicate() and not expired:
            context.iteration(True)
        assert predicate(), f"Playback did not deliver {event}"
    finally:
        guard.destroy()


_GATED_SINK = None


def gated_sink():
    """An audio sink whose NULL -> READY (opening the device) waits for its *gate* event.

    *entered* is set when the opening starts, *released* when it is over, and
    *opened_on* names the thread that opened it.
    """
    global _GATED_SINK
    if _GATED_SINK is None:
        import threading

        from gi.repository import Gst

        class GatedSink(Gst.Bin):
            __gtype_name__ = "CassiniTestGatedSink"

            def __init__(self):
                super().__init__()
                self.entered = threading.Event()
                self.gate = threading.Event()
                self.released = threading.Event()
                self.opened_on = None
                sink = Gst.ElementFactory.make("fakesink", None)
                sink.set_property("sync", False)
                self.add(sink)
                self.add_pad(Gst.GhostPad.new("sink", sink.get_static_pad("sink")))

            def do_change_state(self, transition):
                if transition == Gst.StateChange.NULL_TO_READY:
                    self.opened_on = threading.current_thread().name
                    self.entered.set()
                    self.gate.wait(10)  # Bounds a broken test; the tests open the gate themselves.
                    self.released.set()
                return Gst.Bin.do_change_state(self, transition)

        _GATED_SINK = GatedSink
    return _GATED_SINK()
