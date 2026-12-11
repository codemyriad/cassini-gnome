#!/usr/bin/python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Production GTK meter subscription to a separate process with four voices."""

import json
import math
import os
import select
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

if os.environ.get("CASSINI_SCREENSHOT_ISOLATED") != "1" or os.environ.get("WAYLAND_DISPLAY"):
    raise SystemExit("Use build-aux/ux-screenshot.sh")
ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests"), str(ROOT / "tests/recording")]
import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Gst", "1.0")
gi.require_version("Graphene", "1.0")
from desktop_services import DesktopServices  # noqa: E402
from gi.repository import Adw, Gio, GLib, Graphene, Gtk  # noqa: E402
from readiness import wait_until  # noqa: E402
from spectro_memory import render_state_bytes, source_digest  # noqa: E402

Gio.resources_register(Gio.Resource.load(str(Path(os.environ["CASSINI_TEST_BUILD"]) / "src/cassini-talk.gresource")))
from cassini_talk.browser_watch import BrowserWatch  # noqa: E402
from cassini_talk.capture_activity import BrowserActivity  # noqa: E402
from cassini_talk.main import CassiniApplication  # noqa: E402


def until(predicate, description, diagnostics=lambda: {}):
    return wait_until(predicate, description, timeout=15, diagnostics=diagnostics)


def spectrogram_state(window, model=None, views=()):
    """Which session the window holds, so a stall explains itself."""
    sessions = window.spectrograms.sessions
    result = dict(sessions=len(sessions), live=bool(window.live_meeting()))
    result.update(viewsDrawn=[bool(v.model and v.texture) for v in views])
    for view in sessions.values():
        client = getattr(view.feed, "client", None)
        result.update(
            held=model is None or view.model is model,
            last=view.model.last,
            heard={side: any(bands) for side, bands in view.model.bands.items()},
            late=view.model.late,
            ended=view.ended,
            feedDone=view.feed.done,
            meterProblem=repr(getattr(client, "problem", None)),
        )
    if model is not None:
        result["heldLast"] = model.last
    return result


def reply(child, command=None):
    if command:
        child.stdin.write(command + "\n")
        child.stdin.flush()
    assert select.select([child.stdout], [], [], 10)[0], "broker measurement command timed out"
    line = child.stdout.readline()
    assert line, f"broker probe exited ({child.poll()})"
    return json.loads(line)


with tempfile.TemporaryDirectory() as temporary:
    tmp = Path(temporary)
    schemas = tmp / "schemas"
    schemas.mkdir()
    shutil.copyfile(
        ROOT / "data/io.codemyriad.CassiniTalk.gschema.xml", schemas / "io.codemyriad.CassiniTalk.gschema.xml"
    )
    subprocess.run(["glib-compile-schemas", str(schemas)], check=True)
    os.environ.update(GSETTINGS_SCHEMA_DIR=str(schemas), CASSINI_LIBRARY_DIR=str(tmp / "Library"))
    path = tmp / "broker/browser.sock"
    child = subprocess.Popen(
        [sys.executable, str(ROOT / "tests/spectro_broker_probe.py"), str(tmp), str(path)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    app = window = services = None
    try:
        assert reply(child)["ready"]
        services = DesktopServices()
        app = CassiniApplication("io.codemyriad.SpectrogramBrowserTest", "test", "development")
        app.register(None)
        app.activate()
        window = app.get_active_window()
        window.set_default_size(1130, 730)
        window.navigation.set_animate_transitions(False)
        # The app's one pushed link, to the probe's private service (screenshot mode starts none).
        app.browser_watch = BrowserWatch(app._browser_changed, path=path, absent=app._browser_absent)
        window._activity_source = BrowserActivity(window._activity_tick, snapshot=app._browser_snapshot, path=path)
        until(lambda: window.live_meeting() is not None, "independent browser capture in Library")
        window.open_meeting(window.live_meeting())
        page = window.recording_page
        views = (page.mic_level, page.others_level)
        until(
            lambda: (
                all(v.model and v.texture for v in views)
                and all(any(views[0].model.bands[s]) for s in ("me", "others"))
            ),
            "broker PCM reaches both actual application lanes",
            lambda: spectrogram_state(window, views=views),
        )
        assert len(window.spectrograms.sessions) == 1
        model = views[0].model
        assert all(v.model is model for v in views)
        until(
            lambda: model.last is not None and model.last >= 200,
            "four-second browser history",
            lambda: spectrogram_state(window, model),
        )
        frames = []
        measure = os.environ.get("CASSINI_SPECTRO_MEASURE") == "D"
        if measure:
            source_hash = source_digest()
            before = dict(
                cpu_tick=window.spectrograms.tick_cpu_ns,
                cpu_snapshots=sum(v.snapshot_cpu_ns for v in views),
                tick=window.spectrograms.tick_ns,
                snapshots=sum(v.snapshot_ns for v in views),
                late=model.late,
            )
            reply(child, "begin")
            start, cpu = time.monotonic(), time.process_time()
            handler = window.add_tick_callback(
                lambda _w, clock: (frames.append(clock.get_frame_time() / 1000), True)[1]
            )
            loop = GLib.MainLoop()
            GLib.timeout_add(60000, lambda: (loop.quit(), False)[1])
            loop.run()
            elapsed = time.monotonic() - start
            window.remove_tick_callback(handler)
            report = reply(child, "report")
            intervals = sorted(b - a for a, b in zip(frames, frames[1:], strict=False))
            assert source_digest() == source_hash, "source changed during browser measurement"
            report.update(
                sourceSha256=source_hash,
                appRssBytes=int(Path("/proc/self/statm").read_text().split()[1]) * os.sysconf("SC_PAGE_SIZE"),
                renderStateBytes=render_state_bytes(views),
                case="D",
                appCpuPercent=100 * (time.process_time() - cpu) / elapsed,
                drawingTickWallPercent=(window.spectrograms.tick_ns - before["tick"]) / (elapsed * 1e7),
                snapshotWallPercent=(sum(v.snapshot_ns for v in views) - before["snapshots"]) / (elapsed * 1e7),
                drawingTickPercent=(window.spectrograms.tick_cpu_ns - before["cpu_tick"]) / (elapsed * 1e7),
                snapshotPercent=(sum(v.snapshot_cpu_ns for v in views) - before["cpu_snapshots"]) / (elapsed * 1e7),
                frameP95Ms=intervals[math.ceil(len(intervals) * 0.95) - 1],
                frameMaxMs=max(intervals),
                late=model.late - before["late"],
            )
            assert report["selected"] == dict(me=1, others=3) and not report["errors"], report
            Path(os.environ["CASSINI_SCREENSHOT_OUT"]).with_suffix(".json").write_text(
                json.dumps(report, indent=2) + "\n"
            )
            print(json.dumps(report))
        if not measure:
            events = reply(child, "fallback")["events"]
            switched = [
                e["atMs"]
                for e in events
                if e.get("type") == "othersSource" and e.get("source") == "system" and e.get("reason") == "lost"
            ]
            assert len(switched) == 1, events
            # Only the system span's own columns count: browser PCM, sent as
            # captured, reaches at most one 8192-frame chunk past the switch;
            # a second chunk covers its last analysis window.
            prior = math.ceil((switched[0] + 2 * 8192 * 1000 / 48000) / 20)
            until(
                lambda: any(
                    e.get("type") == "othersSource" and e.get("source") == "system"
                    for e in window.recording_page.meeting.capture_events
                ),
                "real fallback checkpoint reached the Recording page",
            )
            until(
                lambda: (
                    model.last > prior
                    and any(any(model.cell("others", slot)[1] or ()) for slot in range(prior + 1, model.last + 1))
                ),
                "system fallback span reached the visible spectrum",
                lambda: dict(
                    spectrogram_state(window, model),
                    prior=prior,
                    othersHeardSincePrior=sum(
                        bool(model.cell("others", slot)[1] and any(model.cell("others", slot)[1]))
                        for slot in range(prior + 1, (model.last or prior) + 1)
                    ),
                    delayMs=round(model.delay.value),
                ),
            )
        scale = window.get_scale_factor()
        assert scale == int(os.environ.get("CASSINI_SCREENSHOT_SCALE", "1"))
        for label, scheme in (("light", Adw.ColorScheme.FORCE_LIGHT), ("dark", Adw.ColorScheme.FORCE_DARK)):
            Adw.StyleManager.get_default().set_color_scheme(scheme)
            paintable = Gtk.WidgetPaintable.new(window)

            def rendered(paintable=paintable):
                snapshot = Gtk.Snapshot.new()
                snapshot.scale(scale, scale)
                paintable.snapshot(snapshot, window.get_width(), window.get_height())
                node = snapshot.to_node()
                if node is None:
                    window.queue_draw()
                return node

            window.queue_draw()
            node = until(rendered, "non-empty browser snapshot after theme/layout invalidation")
            bounds = Graphene.Rect()
            bounds.init(0, 0, 1120 * scale, 720 * scale)
            texture = window.get_renderer().render_texture(node, bounds)
            assert (texture.get_width(), texture.get_height()) == (1120 * scale, 720 * scale)
            output = Path(os.environ["CASSINI_SCREENSHOT_OUT"])
            assert texture.save_to_png(str(output.with_name(output.stem + "-" + label + ".png")))
        window.set_visible(False)
        until(
            lambda: not window.spectrograms.sessions and not window.spectrograms.tick_id,
            "hidden browser view released subscription",
        )
    finally:
        if child.poll() is None:
            child.stdin.write("quit\n")
            child.stdin.flush()
        try:
            child.wait(15)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait(5)
            raise AssertionError("broker measurement did not exit after quit") from None
        if window:
            window._activity_source.close()
            window._activity_source = None
            app._capture_close_allowed = True
            window.close()
            app.comfort.close()
        if services:
            services.close()
    assert child.returncode == 0, "private browser capture failed"
print(
    "PASS separate-process browser spectrogram: four remote tracks, native microphone, shared model and hidden detach"
)
