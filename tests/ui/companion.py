#!/usr/bin/python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Real setup dialog, per-user writes, pending/failure/retry and handshake gating."""

import contextlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
from pathlib import Path
from unittest.mock import patch

if os.environ.get("ZIRMETO_SCREENSHOT_ISOLATED") != "1" or os.environ.get("WAYLAND_DISPLAY"):
    raise SystemExit("Use build-aux/ux-screenshot.sh")
if os.environ.get("ZIRMETO_COMPANION_UI_CHILD") != "1":
    result = subprocess.run(
        [sys.executable, __file__],
        env=dict(os.environ, ZIRMETO_COMPANION_UI_CHILD="1"),
        capture_output=True,
        text=True,
        check=False,
    )
    sys.stdout.write(result.stdout)
    sys.stderr.write(result.stderr)
    diagnostics = [
        line
        for line in result.stderr.splitlines()
        if re.search(r"(?:Gtk|Adw|Adwaita|Gdk|Gsk|GLib-GObject)-(?:WARNING|CRITICAL)\b", line)
    ]
    if diagnostics:
        raise SystemExit("GTK diagnostics during companion setup:\n" + "\n".join(diagnostics))
    raise SystemExit(result.returncode)

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))
import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Gst", "1.0")
from dispatch_wait import dispatch_until, drain_app_workers  # noqa: E402
from gi.repository import Adw, Gio, GLib, Gtk  # noqa: E402
from painted import painted_node  # noqa: E402

Gio.resources_register(Gio.Resource.load(str(Path(os.environ["ZIRMETO_TEST_BUILD"]) / "src/zirmeto.gresource")))
from zirmeto import companion, companion_bundle  # noqa: E402
from zirmeto.browser_service import BrowserService, connect, request, send_packet  # noqa: E402
from zirmeto.companion_local_instructions import LocalCompanionInstructions  # noqa: E402
from zirmeto.companion_setup import CompanionSetup  # noqa: E402
from zirmeto.main import ZirmetoApplication  # noqa: E402


class _NotifyingBrowsers(dict):
    def __setitem__(self, key, value):
        super().__setitem__(key, value)
        GLib.idle_add(lambda: GLib.SOURCE_REMOVE)

    def pop(self, key, *default):
        try:
            return super().pop(key, *default)
        finally:
            GLib.idle_add(lambda: GLib.SOURCE_REMOVE)


def until(check):
    dispatch_until(check, "Companion GUI condition timed out")


def visible_labels(widget):
    if not widget.get_visible():
        return []
    labels = [widget.get_label()] if isinstance(widget, Gtk.Label) else []
    child = widget.get_first_child()
    while child:
        labels.extend(visible_labels(child))
        child = child.get_next_sibling()
    return labels


def shot(window, suffix):
    target = Path(os.environ["ZIRMETO_SCREENSHOT_OUT"])
    manager = Adw.StyleManager.get_default()
    try:
        for scheme, extra in ((Adw.ColorScheme.FORCE_LIGHT, ""), (Adw.ColorScheme.FORCE_DARK, "-dark")):
            manager.set_color_scheme(scheme)
            frames = []
            window.add_tick_callback(lambda *_, frames=frames: (frames.append(1), len(frames) < 3)[1])
            window.queue_draw()
            until(lambda frames=frames: len(frames) >= 2)
            node = painted_node(window)
            texture = window.get_renderer().render_texture(node, node.get_bounds())
            assert (texture.get_width(), texture.get_height()) == (1120, 720)
            assert texture.save_to_png(str(target.with_name(target.stem + suffix + extra + ".png")))
    finally:
        manager.set_color_scheme(Adw.ColorScheme.FORCE_LIGHT)


with tempfile.TemporaryDirectory() as temporary, contextlib.ExitStack() as cleanup:
    tmp = Path(temporary)
    # Keep writes and clipboard checks on the real isolated path. Only shorten the guide label.
    expected_folder = Path(os.environ["XDG_DATA_HOME"]) / "zirmeto/browser-companion"
    sample_folder = "~/.local/share/zirmeto/browser-companion"
    set_folder = LocalCompanionInstructions.set_folder

    def show_sample_folder(instructions, folder):
        set_folder(instructions, folder)
        if folder == expected_folder:
            instructions.path.set_label(sample_folder)

    cleanup.enter_context(patch.object(LocalCompanionInstructions, "set_folder", show_sample_folder))
    schemas = tmp / "schemas"
    schemas.mkdir()
    shutil.copyfile(ROOT / "data/io.codemyriad.Zirmeto.gschema.xml", schemas / "io.codemyriad.Zirmeto.gschema.xml")
    subprocess.run(["glib-compile-schemas", str(schemas)], check=True)
    fixtures = tmp / "fixtures"
    subprocess.run([sys.executable, str(ROOT / "ux/library-vectors/make.py"), str(fixtures)], check=True)
    library = Path.home() / "Music/Zirmeto"
    library.parent.mkdir(exist_ok=True)
    library.symlink_to(fixtures / "main/root")
    os.environ.update(
        GSETTINGS_SCHEMA_DIR=str(schemas),
        ZIRMETO_LIBRARY_DIR=str(library),
        ZIRMETO_SCREENSHOT_ACTIVITY=str(fixtures / "main/activity.json"),
        ZIRMETO_SCREENSHOT_NOW="1793107080000",
    )
    Gtk.Settings.get_default().props.gtk_enable_animations = False
    Gtk.Settings.get_default().props.gtk_font_name = "Cantarell 11"
    Adw.StyleManager.get_default().set_color_scheme(Adw.ColorScheme.FORCE_LIGHT)
    service = BrowserService(tmp / "browser.json")
    service.peers = _NotifyingBrowsers()
    ready = threading.Event()
    path = tmp / "broker/browser.sock"
    thread = threading.Thread(target=service.serve, args=(path, ready), daemon=True)
    app = window = settings = None
    setup_dialogs = []
    release = threading.Event()

    def teardown():
        release.set()
        if window is not None and window.get_visible():
            window.close()
        if app is not None and not getattr(app, "_exit_begun", False):
            app.do_shutdown()
        drain_app_workers(
            app,
            windows=(window,),
            setup_dialogs=setup_dialogs,
            settings_dialogs=(settings,),
            service=service,
            service_thread=thread,
        )

    cleanup.callback(teardown)
    thread.start()
    assert ready.wait(5)
    original = companion.installed_browsers
    browsers = original(config=tmp / "browser-config", which=lambda command: "/test/" + command)
    companion.installed_browsers = lambda: browsers
    companion_bundle.store_listing_public = lambda: True
    launches = []
    companion.open_add = lambda browser: (
        launches.append((browser.name, companion.ADD_URL)),
        subprocess.Popen(["/bin/true"]),
    )[1]
    app = ZirmetoApplication("com.gozirmeto.CompanionTest", "test", "development")
    # Actual launch starts registration, with only private configs/executables.
    # Browser transport is supplied by the real private service below.
    from zirmeto.browser_watch import BrowserWatch

    def private_watch():
        # The app's one pushed link, to the private service below (never the default one).
        if app.browser_watch is None:
            app.browser_watch = BrowserWatch(app._browser_changed, path=path, absent=app._browser_absent)

    app._start_browser_watch = private_watch
    os.environ.pop("ZIRMETO_SCREENSHOT_ISOLATED")
    with patch.dict(os.environ, {"ZIRMETO_ISOLATED_AUDIO": "1"}):
        app.register(None)
    os.environ["ZIRMETO_SCREENSHOT_ISOLATED"] = "1"
    app.activate()
    window = app.get_active_window()
    window.set_default_size(1130, 730)
    until(lambda: not window._pending and app.browser_connection.future is None)
    assert app.browser_connection.snapshot()["phase"] == "waiting"
    assert not window.browser_status.get_visible() and not window.first_browser_status.get_visible()
    assert not window.first_companion.get_visible()
    files = list((tmp / "browser-config").rglob("io.codemyriad.*.json"))
    assert len(files) == 16, "Both hosts must be registered at launch without Connect"
    before = {p: (p.read_bytes(), p.stat().st_mtime_ns, p.stat().st_ino) for p in files}
    from zirmeto.settings_dialog import SettingsDialog

    settings = app.settings_dialog = SettingsDialog(app, service_path=path)
    assert settings.browser.get_title() == "Not set up"  # D107 §1: never connected
    assert settings.browser_add.get_visible() and not settings.browser_setup.get_visible()
    dialog = app.companion_setup = CompanionSetup(app, service_path=path)
    setup_dialogs.append(dialog)
    dialog.present(window)
    until(lambda: dialog.future is None)
    assert not dialog.done.get_sensitive() and not dialog.connect_button.get_visible()
    assert sample_folder in visible_labels(dialog)
    assert dialog.local_instructions.copy_button.get_sensitive()
    assert (expected_folder / "manifest.json").is_file()
    assert not launches, "Showing waiting help must never launch a browser"
    for line in (
        "Turn on Developer mode.",
        "Click Load unpacked and choose the Zirmeto folder.",
        "In the folder chooser, press Ctrl+L and paste.",
    ):
        assert any(line in label for label in visible_labels(dialog))
    assert "Remove any older Zirmeto Recorder first." in visible_labels(dialog)
    assert "Restart the browser." in visible_labels(dialog)
    copied_waiting = []
    dialog.local_instructions.copy_button.emit("clicked")
    clipboard = dialog.get_display().get_clipboard()
    clipboard.read_text_async(None, lambda c, result: copied_waiting.append(c.read_text_finish(result)))
    until(lambda: bool(copied_waiting))
    assert copied_waiting == [str(expected_folder)]
    assert not dialog.done.get_sensitive(), "Preparing/copying a folder is not an extension handshake"
    shot(window, "-pending")
    # D39's default Add is a real guide backed by the stable private copy.
    companion_bundle.store_listing_public = lambda: False
    dialog.render()
    settings.render_browser()
    assert dialog.add_button.get_label() == settings.browser_add.get_label() == "Add from Zirmeto"
    assert not dialog.local_add.get_visible() and not settings.browser_add_local.get_visible()
    with patch.object(companion_bundle, "prepare", side_effect=OSError("synthetic unwritable companion folder")):
        dialog.add_button.emit("clicked")
        until(lambda: dialog.prepare_error and dialog.future is None)
        assert dialog.prepare_problem.get_visible()
        assert dialog.prepare_label.get_label() == "Couldn’t prepare the browser companion."
        assert dialog.prepare_retry.get_label() == "Try again" and dialog.prepare_retry.get_sensitive()
        assert dialog.local_dialog is None
        shot(window, "-prepare-failed")
    dialog.prepare_retry.emit("clicked")
    until(lambda: dialog.local_dialog is not None and not dialog.local_dialog.closed)
    local = dialog.local_dialog
    # Mapped is not yet allocated: wait for the laid-out width before checking it.
    until(lambda: local.get_mapped() and local.get_child().get_width() > 0)
    assert local.get_child().get_width() <= 540, "The folder path must wrap instead of widening the guide"
    assert not local.done.get_sensitive() and not dialog.done.get_sensitive()
    assert (local.folder / "manifest.json").is_file()
    assert sample_folder in visible_labels(local)
    assert "Remove any older Zirmeto Recorder first." in visible_labels(local)
    assert "Restart the browser." in visible_labels(local)
    copy_values = []
    local.copy_button.emit("clicked")
    clipboard = local.get_display().get_clipboard()
    clipboard.read_text_async(None, lambda c, r: copy_values.append(c.read_text_finish(r)))
    until(lambda: bool(copy_values))
    assert copy_values[-1] == str(local.folder)
    extension_pages = []
    companion.open_new_tab = lambda browser: (extension_pages.append(browser.name), subprocess.Popen(["/bin/true"]))[1]
    local.address_button.emit("clicked")
    until(lambda: bool(extension_pages) and not local.opening)
    assert extension_pages == ["Chrome"] and not local.done.get_sensitive()
    copy_values.clear()
    clipboard.read_text_async(None, lambda c, r: copy_values.append(c.read_text_finish(r)))
    until(lambda: bool(copy_values))
    assert copy_values[-1] == "chrome://extensions/"
    assert local.address_button.get_label() == "Copy Address and Open Chrome"
    failing_launcher = tmp / "exit-42"
    failing_launcher.write_text("#!/bin/sh\nexit 42\n")
    failing_launcher.chmod(0o700)
    # Exercise an actual child failure rather than a mocked Python exception.
    with patch.object(
        companion,
        "open_new_tab",
        side_effect=lambda browser: companion.open_url(
            companion.Browser(browser.name, str(failing_launcher), browser.config), "about:blank", new_tab=True
        ),
    ):
        local.address_button.emit("clicked")
        until(lambda: local.failed and not local.opening)
        assert local.address_button.get_label() == "Try again" and local.address_button.get_sensitive()
        assert local.problem.get_visible()
        assert local.problem.get_label() == "Couldn’t open Chrome. Open it yourself and paste the address."
        copy_values.clear()
        clipboard.read_text_async(None, lambda c, r: copy_values.append(c.read_text_finish(r)))
        until(lambda: bool(copy_values))
        assert copy_values[-1] == "chrome://extensions/", "Launch failure must keep the copied address"
        shot(window, "-open-failed")
    local.address_button.emit("clicked")
    until(lambda: len(extension_pages) == 2 and not local.opening and not local.failed)
    shot(window, "-local")
    local.force_close()
    companion_bundle.store_listing_public = lambda: True
    dialog.render()
    settings.render_browser()
    assert dialog.local_add.get_visible() and settings.browser_add_local.get_visible()
    dialog.add_button.emit("clicked")
    until(lambda: len(launches) == 1 and dialog.future is None)
    assert not dialog.done.get_sensitive() and dialog.add_caption.get_label() == "Not added yet"
    opener = companion.open_add

    def failed_open(_browser):
        raise OSError("synthetic browser launch failure")

    companion.open_add = failed_open
    dialog.add_button.emit("clicked")
    until(lambda: dialog.local_error is not None)
    assert dialog.failed and dialog.add_retry.get_visible() and not dialog.connect_row.get_visible()
    companion.open_add = opener
    dialog.add_button.emit("clicked")
    until(lambda: len(launches) == 2 and dialog.local_error is None and not dialog.failed)
    real_register = companion.register

    def read_only(**_kwargs):
        raise PermissionError(13, "simulated read-only config")

    companion.register = read_only
    app.retry_browser_connection()  # A profile-change trigger, not a Connect click.
    until(lambda: dialog.failed)
    assert dialog.add_retry.get_label() == "Try again" and dialog.add_retry.get_visible()
    assert not dialog.connect_row.get_visible()
    assert settings.browser_setup.get_visible() and not settings.browser_add.get_visible()
    assert not app.browser_connection.timer, "Permanent config errors must stop retrying"
    shot(window, "-failed")
    companion.register = real_register
    dialog.add_retry.emit("clicked")
    until(lambda: app.browser_connection.future is None and not dialog.failed)
    assert not dialog.connect_button.get_visible() and not dialog.done.get_sensitive()
    assert before == {p: (p.read_bytes(), p.stat().st_mtime_ns, p.stat().st_ino) for p in files}
    assert dialog.connect_caption.get_label() == "" and not dialog.connect_row.get_visible()
    # The native host's socket connection alone is not an extension handshake.
    with connect(path) as connection, connection.makefile("rwb") as stream:
        send_packet(stream, dict(role="extension", browserName="Chrome"))
        until(lambda: len(service.peers) == 1)
        assert request(path=path)["browsers"] == 1
        dialog.poll()
        until(lambda: dialog.future is None)
        assert not dialog.done.get_sensitive()
        # A real legacy hello has no self-check; absence is unknown and must
        # preserve completion through the existing capability contract.
        send_packet(stream, dict(type="hello", version=1, capabilities=["multi-stream-v1"]))
        send_packet(stream, dict(type="status", recording=False))
        until(lambda: app.browser_connection.connected)
        dialog.render()
        assert dialog.done.get_sensitive(), "An absent diagnostic must not block Done"
        send_packet(stream, dict(type="hello", version=1, capabilities=["multi-stream-v1"], filesOk=False))
        send_packet(stream, dict(type="status", recording=False))
        until(lambda: not dialog.done.get_sensitive())
        assert not dialog.done.get_sensitive(), "Explicitly missing extension files require repair"
        send_packet(stream, dict(type="hello", version=1, capabilities=["multi-stream-v1"], filesOk=True))
        send_packet(stream, dict(type="status", recording=False))
        until(lambda: dialog.done.get_sensitive())
        assert app.recording_settings.get_boolean("browser-ever-connected")
        assert window.browser_status.get_visible() and window.first_browser_status.get_visible()
        assert dialog.add_caption.get_label() == "Done. Zirmeto is in Chrome."
        assert dialog.connect_caption.get_label() == "Connected to Chrome"
        assert settings.browser.get_title() == "Connected to Chrome"
        assert not settings.browser_setup.get_visible() and not settings.browser_add.get_visible()
        # Existing connected users can explicitly load the app's stable copy,
        # including when the public-store build flag is off.
        companion_bundle.store_listing_public = lambda: False
        dialog.render()
        settings.render_browser()
        assert dialog.local_add.get_visible()
        # D107 §1: Preferences' connected card is a green dot and Remove… only.
        assert not settings.browser_add_local.get_visible() and settings.browser_remove.get_visible()
        assert settings.browser_dot.has_css_class("status-dot-connected")
        dialog.force_close()
        until(lambda: dialog.closed)
        settings.present(window)
        until(settings.get_mapped)
        app.on_companion_add(parent=settings, local=True)
        dialog = app.companion_setup
        setup_dialogs.append(dialog)
        dialog.service_path = path
        until(dialog.get_mapped)
        assert dialog.local_dialog is None, "Outer Add must not open another installation dialog"
        assert dialog._future_action not in ("local", "store"), "Only background folder help may start before Add"
        assert dialog.add_button.get_visible() and dialog.add_button.get_label() == "Add from Zirmeto"
        dialog.add_button.emit("clicked")
        until(lambda: dialog.local_dialog is not None and not dialog.local_dialog.closed)
        assert dialog.local_dialog.done.get_sensitive(), "Only the real existing connection enables Done"
        dialog.local_dialog.force_close()
        assert sample_folder in visible_labels(dialog)
        shot(window, "-connected")
    until(lambda: not dialog.done.get_sensitive())
    assert not dialog.connect_button.get_visible()
    dialog.force_close()
    until(lambda: dialog.closed)
    settings.force_close()
    until(lambda: settings.closed)
    reopened = app.on_companion_setup(parent=window)
    setup_dialogs.append(reopened)
    until(reopened.get_mapped)
    assert reopened.add_badge.get_label() == "✓" and not reopened.add_button.get_visible()
    assert reopened.add_caption.get_label() == "Done"
    assert reopened.connect_row.get_visible() and not reopened.done.get_sensitive()
    reopened_idle = []
    GLib.idle_add(lambda: reopened_idle.append(True) or GLib.SOURCE_REMOVE)
    until(
        lambda: (
            reopened_idle
            and app.browser_connection.future is None
            and app.browser_connection.health_future is None
            and not app.browser_connection.force
            and app.browser_connection.snapshot()["phase"] == "waiting"
        )
    )
    reopened.render()
    reopened.poll()
    until(lambda: reopened.future is None)
    assert reopened.connect_caption.get_label() == "Waiting for the browser companion"
    assert sample_folder in visible_labels(reopened), "Step 2 waiting must keep the folder instructions visible"
    assert reopened.local_instructions.copy_button.get_sensitive()
    assert not reopened.done.get_sensitive()
    shot(window, "-waiting-help")
    reopened.force_close()
    until(lambda: reopened.closed)
    # Reproduce the cleanup race by parking a real registration before its
    # private writes. Future.cancel() cannot stop this already-running job.
    connection = app.browser_connection
    until(lambda: connection.future is None)
    entered, finished = threading.Event(), threading.Event()
    attempt = connection.attempt

    def late_setup(**kwargs):
        entered.set()
        GLib.idle_add(lambda: GLib.SOURCE_REMOVE)
        assert release.wait(5), "Teardown did not release the registration worker"
        try:
            return attempt(**kwargs)
        finally:
            finished.set()

    connection.attempt = late_setup
    connection.trigger()
    until(entered.is_set)
    pending = connection.future
    try:
        window.close()
        app.do_shutdown()
        assert connection.closed
        assert pending.running() and not pending.done(), "The controlled writer must still be in flight"
    finally:
        release.set()
    # Drain every owner of private registration files or broker startup locks
    # before stopping their service, and before TemporaryDirectory removes them.
    for setup_dialog in setup_dialogs:
        assert setup_dialog.closed
    teardown()
    assert pending.done() and finished.is_set(), "Registration writes must finish before fixture removal"
    print(
        "PASS Companion setup: Add never fabricates installation; sixteen per-user manifests; failed/retry; Done requires hello/status; disconnect clears Done"
    )
