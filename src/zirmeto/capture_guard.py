# SPDX-License-Identifier: GPL-3.0-or-later
"""UX2 confirmation 1: explicit stop-and-keep or background recording."""

import logging
from concurrent.futures import ThreadPoolExecutor

from .strings import text

LOG = logging.getLogger(__name__)


def recorder_busy(recorder):
    return recorder is not None and bool(
        recorder.pipeline is not None
        or getattr(recorder, "starting", False)
        or getattr(recorder, "stopping", False)
        or getattr(recorder, "_finishing", False)
    )


def recorder_stopping(recorder):
    return recorder_busy(recorder) and bool(
        getattr(recorder, "stopping", False)
        or getattr(recorder, "_finishing", False)
        or getattr(recorder, "_stop_requested", False)
    )


def capture_saving_only(app):
    """True when every active capture is already stopping/saving and none still records."""
    from pathlib import Path

    from .library import meeting_id

    if getattr(app, "_record_start_future", None):
        return False
    recorders = [r for r in native_recorders(app) if recorder_busy(r)]
    if any(not recorder_stopping(r) for r in recorders):
        return False
    browser_stops = browser_stopping(app)
    saving = bool(recorders) or bool(getattr(app, "_browser_stops", ()))
    stop_all_browser = None in browser_stops
    stopping_ids = {
        identifier for entry in browser_stops if isinstance(entry, str) and (identifier := meeting_id(Path(entry)))
    }
    for status in getattr(app, "_browser_snapshot", {}).get("statuses", []):
        if not browser_capture_busy(status):
            continue
        path = status.get("path")
        identifier = meeting_id(Path(path)) if isinstance(path, str) else None
        if status.get("stopping") or stop_all_browser or (identifier and identifier in stopping_ids):
            saving = True
        else:
            return False
    return saving


def browser_stopping(app):
    """Folders (None: all) whose Stop is in flight, or whose Stop returned
    before the service pushed them stopping or gone. Both show as saving."""
    return set(getattr(app, "_browser_stops", ())) | set(getattr(app, "_browser_stopped", ()))


def browser_capture_busy(status):
    """PCM Stop still owns capture audio until publication/retirement finishes."""
    return bool(status.get("recording") or status.get("stopping"))


def native_recorders(target):
    registry = getattr(target, "native_captures", None)
    if registry is not None:
        return tuple(registry.values())
    recorder = getattr(target, "recorder", None)
    return (recorder,) if recorder is not None else ()


def capture_targets(app):
    from types import SimpleNamespace

    native = [
        SimpleNamespace(recorder=recorder, open_result=False)
        for recorder in native_recorders(app)
        if recorder_busy(recorder)
    ]
    browser = bool(getattr(app, "_record_start_future", None)) or any(
        browser_capture_busy(s) for s in getattr(app, "_browser_snapshot", {}).get("statuses", [])
    )
    return native, browser


def refresh_capture_background(app):
    """Retire hidden windows without treating background completion as Quit."""
    if not getattr(app, "_capture_background", False):
        return False
    if getattr(app, "_capture_confirmation", None):
        return True
    windows = app.get_windows()
    remember_capture_paths(app)
    native, browser = capture_targets(app)
    hidden = [w for w in getattr(app, "_capture_hidden_windows", ()) if w in windows and not w.get_visible()]
    visible = [w for w in windows if w.get_visible()]
    if visible and (native or browser):
        browser_observed = any(
            getattr(w, "_activity_source", None) is not None and getattr(w, "monitor", None) is not None
            for w in visible
        )
        # A secondary non-observer window does not poll browser capture. Retain
        # the hidden observer until another observer is visible or capture saves.
        finished = [w for w in hidden if not browser or browser_observed]
        finish_close(app, finished, background=True)
        if len(finished) < len(hidden):
            return True
        app._capture_hidden_windows = set()
        release_background(app)
        return False
    if native or browser or getattr(app, "_browser_stops", ()):
        return True
    if getattr(app, "_capture_background_saving", False):
        return True
    from gi.repository import GLib

    # Browser activity can disappear before a Library scan observes saved audio.
    # Persist intent before dropping the last window/hold, then let the normal
    # queue finish under its own holds. No inference is cancelled by this close.
    app._capture_background_saving = True
    paths = tuple(getattr(app, "_capture_paths", ()))
    executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="ct-hide-save")

    def save():
        if _auto_write(app):
            return [path for path in paths if _queue_saved(app, path)]
        return []

    def saved(future):
        executor.shutdown(wait=False)

        def complete():
            app._capture_background_saving = False
            try:
                queued = future.result()
            except (OSError, ValueError) as error:
                app.recording_error = str(error)
                app.activate()
                return False
            if not app._quitting:
                for path in queued:
                    app.write_down(path, resume=True)
            if any(capture_targets(app)):
                # A new independent capture may have started while the old
                # saved-intent IO was running. Keep its windows and observer.
                if getattr(app, "_capture_background", False):
                    GLib.timeout_add(100, refresh_capture_background, app)
                return False
            hidden = [
                w for w in app.get_windows() if w in getattr(app, "_capture_hidden_windows", ()) and not w.get_visible()
            ]
            finish_close(app, hidden, background=True)
            app._capture_hidden_windows = set()
            app._capture_paths = set()
            release_background(app)
            return False

        GLib.idle_add(complete)

    executor.submit(save).add_done_callback(saved)
    return False


def release_background(app):
    if getattr(app, "_capture_background", False):
        app._capture_background = False
        app.release()
    _refresh_build(app)


def _refresh_build(app):
    refresh = getattr(app, "build_refresh", None)
    if refresh is not None:
        refresh.capture_changed()


def remember_capture_paths(app):
    paths = getattr(app, "_capture_paths", set())
    native, _ = capture_targets(app)
    for target in native:
        session = getattr(target.recorder, "session", None)
        if session:
            paths.add(str(session.directory))
    for status in getattr(app, "_browser_snapshot", {}).get("statuses", ()):
        if browser_capture_busy(status) and isinstance(status.get("path"), str):
            paths.add(status["path"])
    for window in app.get_windows():
        activity = getattr(window, "_activity_source", None)
        paths.update(getattr(activity, "paths", {}).values())
        for meeting in getattr(getattr(window, "snapshot", None), "meetings", ()):
            if meeting.lifecycle in ("recording", "saving"):
                paths.add(str(meeting.directory))
        for status in getattr(window, "_browser_snapshot", {}).get("statuses", ()):
            if browser_capture_busy(status) and isinstance(status.get("path"), str):
                paths.add(status["path"])
    trash = getattr(app, "meeting_trash", None)
    if trash is not None:
        paths = {path for path in paths if not trash.hides(path)}
    app._capture_paths = paths
    return paths


def confirm_capture_close(app, window, *, quitting=False, force_stop=False):
    from gi.repository import Adw, GLib

    if getattr(app, "_capture_close_allowed", False):
        return False
    # A secondary window does not own the Library's capture. Its close must not
    # offer a default action that stops another visible Library window.
    if not quitting and any(
        w is not window and w.get_visible() and getattr(w, "monitor", None) is not None for w in app.get_windows()
    ):
        return False
    # The guard covers the dialog AND all asynchronous finalization, including
    # the interval after pipelines disappear but before metadata is saved.
    pending = getattr(app, "_capture_confirmation", None)
    if pending:
        # An unanswered close dialog cannot hold back an explicit Stop and
        # Quit: answer it with stop, now for every window.
        resolve = getattr(pending, "zirmeto_stop_and_quit", None)
        if force_stop and resolve is not None:
            resolve()
        return True
    native, browser = capture_targets(app)
    watch = getattr(app, "browser_watch", None)
    idle_quit = quitting and watch is not None and not native and not browser
    if not native and not browser and not idle_quit:
        return False
    remember_capture_paths(app)
    dialog = Adw.AlertDialog(heading=text("confirm.recordingRunning.title"), body=text("confirm.recordingRunning.body"))
    dialog.add_response("cancel", text("recording.background.cancel"))
    dialog.add_response("keep", text("recording.background.keep"))
    dialog.add_response("stop", text("confirm.recordingRunning.primary"))
    dialog.set_default_response("stop")
    dialog.set_close_response("cancel")
    app._capture_confirmation = dialog
    responded = False

    def response(_dialog, choice):
        nonlocal responded
        if responded:
            return
        responded = True
        targets = list(app.get_windows()) if quitting else [window]
        if choice == "cancel":
            app._capture_confirmation = None
            _refresh_build(app)
            return
        if choice == "keep":
            # Keep the windows and recording visible until the desktop permits
            # background operation. Escape never reaches this permission path.
            app._capture_confirmation = True
            app.hold()

            def permitted(allowed):
                try:
                    app._capture_confirmation = None
                    if not allowed or app._quitting or not any(capture_targets(app)):
                        return
                    remember_capture_paths(app)
                    current = [target for target in targets if target in app.get_windows()]
                    app._capture_hidden_windows = getattr(app, "_capture_hidden_windows", set()) | set(current)
                    if not getattr(app, "_capture_background", False):
                        app.hold()
                        app._capture_background = True
                        GLib.timeout_add(100, refresh_capture_background, app)
                    for target in current:
                        target.set_visible(False)
                    app.comfort.tick()  # Publish Stop/Show immediately, even before the first Library scan.
                finally:
                    app.release()
                    _refresh_build(app)

            app.background_recording.request(permitted)
            return
        app._capture_confirmation = True  # Finalization guard; release the closed dialog itself.
        exiting = quitting or not any(w not in targets for w in app.get_windows())
        app._capture_exiting = exiting
        if exiting and watch is not None:
            watch.pause()
        if hasattr(app, "_record_start_generation"):
            app._record_start_generation += 1
        paths = list(remember_capture_paths(app))
        app.hold()
        current_native, _current_browser = capture_targets(app)
        active_native = [target for target in current_native if recorder_busy(target.recorder)]
        waiting = {id(target.recorder) for target in active_native}
        browser_stop = browser or exiting and watch is not None
        browser_done = not browser_stop
        paths.extend(
            str(target.recorder.session.directory)
            for target in native
            if target not in active_native and getattr(target.recorder, "session", None)
        )
        completing = False
        completed = False
        handlers = {}
        executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="ct-close-save")

        def disconnect():
            for recorder, signals in handlers.values():
                for signal in signals:
                    recorder.disconnect(signal)
            handlers.clear()

        def abort():
            nonlocal completed
            if completed:
                return
            completed = True
            disconnect()
            executor.shutdown(wait=False, cancel_futures=True)
            app._capture_confirmation = None
            app._capture_exiting = False
            if watch is not None:
                watch.resume()
            if window is not None:
                window.present()
            app.release()
            _refresh_build(app)

        def ready():
            nonlocal completing
            if waiting or not browser_done or completing or completed:
                return
            completing = True

            def finish_saved():
                if exiting and _auto_write(app):
                    for path in paths:
                        _queue_saved(app, path)

            future = executor.submit(finish_saved)

            def saved(result):
                executor.shutdown(wait=False)

                def close_saved():
                    nonlocal completed
                    if completed:
                        return False
                    try:
                        result.result()
                    except Exception:
                        # Audio is finalized; keep the window for diagnosis.
                        abort()
                    else:
                        completed = True
                        disconnect()
                        app._capture_confirmation = None
                        app._capture_exiting = False
                        if exiting and hasattr(app, "finish_quit"):
                            app.finish_quit()
                        else:
                            if exiting:
                                app.begin_exit()
                            finish_close(app, targets)
                            if exiting:
                                app.quit()
                        app.release()
                    return False

                GLib.idle_add(close_saved)

            future.add_done_callback(saved)

        for target in active_native:
            recorder = target.recorder
            target.open_result = False

            def finished(active, path):
                waiting.discard(id(active))
                paths.append(path)
                ready()

            def failed(active, _message):
                # NativeRecorder reports an interrupted, finalized recording
                # with error followed by finished. Legacy/start failures have
                # no finished signal: check on the next main-loop iteration.
                def check():
                    if id(active) in waiting:
                        abort()
                    return False

                GLib.idle_add(check)

            handlers[id(recorder)] = (
                recorder,
                [recorder.connect("finished", finished), recorder.connect("error", failed)],
            )
        for target in active_native:
            try:
                target.recorder.end_reason = getattr(target.recorder, "end_reason", None) or (
                    "appQuit" if exiting else "user"
                )
                if exiting and hasattr(target.recorder, "cancel_publication"):
                    target.recorder.cancel_publication()
                target.recorder.stop()
            except Exception:
                abort()
                break
        if browser_stop and not completed:
            pending = getattr(app, "_record_start_group", None)
            future = executor.submit(
                stop_browser_captures,
                cancel_groups=[pending] if pending else [],
                quitting=exiting,
                generation=watch.generation if watch is not None else 0,
            )

            def stopped(result):
                def delivered():
                    nonlocal browser_done
                    if completed:
                        return False
                    try:
                        captured = result.result()
                    except Exception:
                        abort()
                        return False
                    paths.extend(captured)
                    if not exiting and _auto_write(app):
                        for path in captured:
                            app.write_down(path, resume=True)
                    browser_done = True
                    ready()
                    return False

                GLib.idle_add(delivered)

            future.add_done_callback(stopped)
        ready()

    def stop_and_quit():
        nonlocal quitting
        quitting = True
        response(dialog, "stop")
        dialog.force_close()

    if idle_quit or force_stop or quitting and not any(w.get_visible() for w in app.get_windows()):
        response(dialog, "stop")
    else:
        dialog.zirmeto_stop_and_quit = stop_and_quit
        dialog.connect("response", response)
        dialog.present(window)
    return True


def finish_close(app, windows, *, background=False):
    previous = getattr(app, "_closing_background_windows", False)
    app._closing_background_windows = previous or background
    app._capture_close_allowed = True
    try:
        for target in windows:
            if hasattr(target, "open_result"):
                target.open_result = False
            target.close()
            if target in app.get_windows() and not target.get_visible():
                cleanup = getattr(target, "_close", None)
                if cleanup is None or not cleanup():
                    target.destroy()
    finally:
        app._capture_close_allowed = False
        app._closing_background_windows = previous
    if not background:
        release_background(app)


def stop_browser_captures(directory=None, *, cancel_groups=(), quitting=False, generation=0, reason="user"):
    from pathlib import Path

    from . import browser_service

    def matches(path):
        return isinstance(path, str) and (directory is None or Path(path).resolve() == Path(directory).resolve())

    def save_end(paths):
        from .capture_facts import record_end
        from .library_location import owned_directory

        for path in paths:
            try:
                record_end(owned_directory(Path(path)), "appQuit" if quitting else reason)
            except (OSError, ValueError):
                # Optional details must never turn saved audio into a failed Stop.
                LOG.warning("Could not save browser recording end details", exc_info=True)
        return paths

    result = browser_service.request(
        "stop-all",
        directory=str(directory) if directory is not None else None,
        cancelGroups=list(cancel_groups),
        quitting=quitting,
        generation=generation,
        reason=reason,
    )
    if any(s.get("recording") and matches(s.get("path")) for s in result.get("statuses", [])):
        raise ValueError("The browser has not confirmed the recording stopped")
    return save_end(result.get("stoppedPaths", []))


def _auto_write(app):
    from .transcription import auto_write_enabled

    return auto_write_enabled(app)


def _queue_saved(app, path):
    from . import cohere_model

    models = getattr(app, "speech_models", None)
    if not models:
        return queue_saved_for_later(path)
    selected = models.snapshot()["selected"]
    if selected == cohere_model.MODEL_ID:
        return queue_saved_for_later(path, style=app.recording_settings.get_string("transcript-style"))
    return queue_saved_for_later(path, queued_model=selected)


def queue_saved_for_later(path, *, style=None, queued_model="whistle"):
    """On explicit exit, publish resumable intent without starting inference."""
    from pathlib import Path

    from .library_edits import transaction
    from .library_location import owned_directory
    from .meeting_store import read_metadata, update_metadata

    if not path:
        return
    try:
        directory = owned_directory(Path(path))
    except ValueError:
        return
    with transaction(directory):
        if not directory.exists() and directory.parent.is_dir():
            return  # D29: a removed meeting is not a failed hidden-window save.
        value = read_metadata(directory)
        if value["transcript"]["status"] in ("none", "failed"):
            from .library import LibraryScanner

            meeting = next(
                (
                    m
                    for m in LibraryScanner.for_meeting(directory).scan(changed_directories={directory}).meetings
                    if m.directory == directory
                ),
                None,
            )
            if meeting and meeting.has_audio and (meeting.origin != "own" or any(t.frames for t in meeting.tracks)):
                from .transcription import frozen_style

                prior = value["transcript"]
                tx = dict(status="queued", reference=prior["reference"])
                if style:
                    tx["jobStyle"] = frozen_style(
                        prior, style, paused=bool(meeting.words or meeting.recognition_cache_kept)
                    )
                else:
                    tx["queuedModel"] = queued_model
                update_metadata(
                    directory,
                    transcript=tx,
                    etaMinutes=None,
                    error=None,
                )
                return True
        return value["transcript"]["status"] in ("queued", "running")
