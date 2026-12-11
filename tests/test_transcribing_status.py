# SPDX-License-Identifier: GPL-3.0-or-later
"""Unit tests for WP5 Transcribing status line, popover model, and queue step progress (L-45, L-48)."""

import locale
from dataclasses import replace
from types import SimpleNamespace

import pytest
from durable import Changes, Finished
from test_library import capture, write_metadata

from cassini_talk import ux_formats as fmt
from cassini_talk.i18n import using_language
from cassini_talk.recording_session import RecordingSession
from cassini_talk.strings import plural, text
from cassini_talk.transcribing_status import (
    STEP_INDEX,
    STEPS,
    ResolvedTranscribingState,
    popover_stat_values,
    resolve_transcribing_state,
    status_line_parts,
)
from cassini_talk.transcription import TranscriptionProgress, TranscriptionQueue


def _fake_meeting(
    *,
    transcript: str = "running",
    duration_ms: int = 2_830_000,
    eta_minutes: int | None = 4,
    word_ends_ms: tuple[int, ...] = (),
):
    words = tuple(SimpleNamespace(end_ms=end_ms) for end_ms in word_ends_ms)
    return SimpleNamespace(
        transcript=transcript,
        duration_ms=duration_ms,
        eta_minutes=eta_minutes,
        words=words,
    )


def test_status_line_parts_contract_strings_and_eta_variants():
    assert status_line_parts(None) == ("Transcribing…", None)
    assert status_line_parts(0) == ("Transcribing, less than a minute left", None)
    assert status_line_parts(1) == ("Transcribing", "· about 1 min left")
    assert status_line_parts(4) == ("Transcribing", "· about 4 min left")

    with using_language("it"):
        assert status_line_parts(None) == (text("states.badge.transcribing.noEta"), None)
        assert status_line_parts(0) == (text("states.badge.transcribing.underMinute"), None)
        assert status_line_parts(4) == (text("transcribing.heading"), "· " + plural("transcribing.eta.minutes", 4))


def test_resolve_transcribing_state_and_popover_stats_match_wp5_board():
    meeting = _fake_meeting(transcript="running", duration_ms=2_830_000, eta_minutes=4)
    live = TranscriptionProgress(
        step="words",
        fraction=0.62,
        audio_done_ms=1_792_000,
        words_so_far=4812,
        eta_minutes=4,
    )
    resolved = resolve_transcribing_state(meeting, live)
    assert resolved == ResolvedTranscribingState(
        step="words",
        percent=62,
        fraction=0.62,
        eta_minutes=4,
        audio_done_ms=1_792_000,
        total_ms=2_830_000,
        words_so_far=4812,
    )
    assert popover_stat_values(resolved) == {
        "percent": "62%",
        "time_left": "About 4 min",
        "audio_done_label": "Audio done",
        "audio_done": "29:52 of 47:10",
        "words_so_far": fmt.number(4812),
    }
    prev_numeric = locale.setlocale(locale.LC_NUMERIC)
    try:
        locale.setlocale(locale.LC_NUMERIC, "en_GB.UTF-8")
    except locale.Error:
        pass
    else:
        expected_grouped = "4,812" if locale.localeconv().get("thousands_sep") == "," else fmt.number(4812)
        assert popover_stat_values(resolved)["words_so_far"] == expected_grouped
    finally:
        locale.setlocale(locale.LC_NUMERIC, prev_numeric)

    under_min = resolve_transcribing_state(
        meeting,
        TranscriptionProgress(step="saving", fraction=1.2, audio_done_ms=9_999_999, words_so_far=5000, eta_minutes=0),
    )
    assert under_min.percent == 99
    assert under_min.audio_done_ms == 2_830_000
    assert popover_stat_values(under_min)["time_left"] == "under 1 min"

    queued_fallback = resolve_transcribing_state(_fake_meeting(transcript="queued", eta_minutes=None))
    assert queued_fallback.step == "reading"
    assert queued_fallback.percent == 0
    assert popover_stat_values(queued_fallback)["time_left"] == "—"

    running_from_snapshot = resolve_transcribing_state(
        _fake_meeting(transcript="running", duration_ms=100_000, eta_minutes=2, word_ends_ms=(25_000, 50_000))
    )
    assert running_from_snapshot.step == "words"
    assert running_from_snapshot.percent == 50
    assert running_from_snapshot.audio_done_ms == 50_000
    assert running_from_snapshot.words_so_far == 2


def test_transcription_queue_emits_live_step_transitions_and_clears_on_finish(tmp_path, monkeypatch):
    monkeypatch.setenv("CASSINI_LIBRARY_DIR", str(tmp_path))
    # The fixture's quiet PCM would be D56-silent; audible tracks keep an eligible group.
    monkeypatch.setattr("cassini_talk.silent_tracks.silent", lambda *_args, **_kwargs: False)
    session = capture(tmp_path)
    write_metadata(session.directory)

    changes = Changes()
    completed = Finished()
    observed: list[TranscriptionProgress] = []

    class FakeDiarizationModels:
        def request(self, _directory, *, origin):
            _ = origin
            return {"modelPath": "/tmp/fake", "runtimePath": "/tmp/fake"}

        def measured(self, _factor):
            pass

    class Client:
        def __init__(self, *_args, **_kwargs):
            pass

        def start(self):
            return self

        def close(self):
            pass

        def process_tracks(self, tracks, notify):
            notify({"type": "planning", "trackId": tracks[0]["id"]})
            notify({"type": "planned", "etaMinutes": 4, "segments": 2})
            words_t0 = [
                {"startMs": 0, "endMs": 250, "text": "Hello"},
                {"startMs": 260, "endMs": 340, "text": "there"},
            ]
            notify(
                {
                    "type": "progress",
                    "trackId": tracks[0]["id"],
                    "trackOrder": 0,
                    "language": "en",
                    "etaMinutes": 3,
                    "segment": {"startSample": 0, "endSample": 1600},
                    "words": words_t0,
                }
            )
            # A mid-recognition segment cache write (speech_pipeline.recognise) and the decode heartbeat
            # emit "planning" messages after "words" has already started; step must never regress.
            notify(
                {
                    "type": "planning",
                    "trackId": tracks[0]["id"],
                    "cacheEntry": {
                        "key": "a" * 64 + ":1600",
                        "text": "Hello there",
                        "words": [{"start": 0.0, "end": 0.04, "text": "Hello"}],
                        "language": "en",
                    },
                }
            )
            notify({"type": "planning", "trackId": tracks[1]["id"]})
            notify(
                {
                    "type": "progress",
                    "trackId": tracks[1]["id"],
                    "trackOrder": 1,
                    "language": "en",
                    "etaMinutes": 2,
                    "segment": {"startSample": 0, "endSample": 3200},
                    "words": [{"startMs": 500, "endMs": 680, "text": "again"}],
                }
            )
            summary = {"language": "en", "diagnostics": [], "segments": 2}
            notify({"type": "recognised", "summary": summary, "etaMinutes": 1})
            notify({"type": "diarizing", "etaMinutes": 1})
            return {
                **summary,
                "diarization": {"model": "fake", "params": {}, "groupIds": [], "diagnostics": []},
            }

    queue_holder: list[TranscriptionQueue] = []

    def on_progress(directory):
        prog = queue_holder[0].progress_for(directory)
        if prog is not None:
            observed.append(prog)

    queue = TranscriptionQueue(
        changes,
        completed,
        root=tmp_path,
        client_factory=Client,
        diarization_models=FakeDiarizationModels(),
        progress_changed=on_progress,
    )
    queue_holder.append(queue)
    try:
        assert queue.enqueue(session.directory)
        initial = queue.progress_for(session.directory)
        assert initial is None or initial.step in {k for k, _ in STEPS}
        completed.wait(1)
        assert queue.progress_for(session.directory) is None
    finally:
        queue.close()

    steps_seen = [p.step for p in observed]
    for expected in ("preparing", "words", "speakers", "saving"):
        assert expected in steps_seen, f"Missing live step {expected!r} in {steps_seen!r}"
    assert [STEP_INDEX[p.step] for p in observed] == sorted(STEP_INDEX[p.step] for p in observed), (
        f"Popover step regressed during recognition: {steps_seen!r}"
    )
    first_words = next(p for p in observed if p.step == "words" and p.words_so_far == 2)
    assert first_words.eta_minutes == 3
    assert 0 < first_words.audio_done_ms < 700
    second_words = next(p for p in observed if p.step == "words" and p.words_so_far == 3)
    assert second_words.audio_done_ms == 700
    assert [p.fraction for p in observed] == sorted(p.fraction for p in observed)
    assert [p.audio_done_ms for p in observed] == sorted(p.audio_done_ms for p in observed)


def test_speakers_step_eta_follows_diarizer_and_clears_when_done(tmp_path, monkeypatch):
    """D-1270: after Words reaches 100% audio, the ETA never stays stale through Speakers & Saving."""
    monkeypatch.setenv("CASSINI_LIBRARY_DIR", str(tmp_path))
    monkeypatch.setattr("cassini_talk.silent_tracks.silent", lambda *_args, **_kwargs: False)
    session = capture(tmp_path)
    write_metadata(session.directory)
    completed = Finished()
    observed: list[TranscriptionProgress] = []

    class FakeDiarizationModels:
        def request(self, _directory, *, origin):
            return {"modelPath": "/tmp/fake", "runtimePath": "/tmp/fake", "origin": origin}

        def measured(self, _factor):
            pass

    class Client:
        def __init__(self, *_args, **_kwargs):
            pass

        def start(self):
            return self

        def close(self):
            pass

        def process_tracks(self, tracks, notify):
            notify({"type": "planned", "etaMinutes": 5, "segments": 1})
            notify(
                {
                    "type": "progress",
                    "trackId": tracks[1]["id"],
                    "trackOrder": 1,
                    "language": "en",
                    "etaMinutes": 3,
                    "segment": {"startSample": 0, "endSample": 3200},
                    "words": [{"startMs": 500, "endMs": 680, "text": "again"}],
                }
            )
            summary = {"language": "en", "diagnostics": [], "segments": 1}
            notify({"type": "recognised", "summary": summary, "etaMinutes": 3})
            notify({"type": "diarizing", "groupId": "others", "etaMinutes": 3})
            notify({"type": "diarizing", "groupId": "others", "etaMinutes": 2})
            notify(
                {
                    "type": "diarized",
                    "groupId": "others",
                    "durationMs": 600,
                    "inputSHA256": "a" * 64,
                    "turns": [],
                    "first": True,
                    "final": True,
                    "reused": False,
                    "etaMinutes": 0,
                }
            )
            return {**summary, "diarization": {"model": "fake", "params": {}, "groupIds": [], "diagnostics": []}}

    holder: list[TranscriptionQueue] = []

    def on_progress(directory):
        if (prog := holder[0].progress_for(directory)) is not None:
            observed.append(prog)

    queue = TranscriptionQueue(
        Changes(),
        completed,
        root=tmp_path,
        client_factory=Client,
        diarization_models=FakeDiarizationModels(),
        progress_changed=on_progress,
    )
    holder.append(queue)
    try:
        assert queue.enqueue(session.directory)
        completed.wait(1)
    finally:
        queue.close()

    speakers = [p for p in observed if p.step == "speakers"]
    # All audio is done for the whole Speakers & matching step.
    assert speakers and len({p.audio_done_ms for p in speakers}) == 1 and speakers[0].audio_done_ms > 0
    assert [p.eta_minutes for p in speakers] == [3, 3, 2, 0]  # recognised, diarizing ×2, diarized
    # Diarization finished: the header no longer claims minutes left next to "Audio done: X of X".
    meeting = _fake_meeting(duration_ms=speakers[-1].audio_done_ms, eta_minutes=3)
    done = resolve_transcribing_state(meeting, speakers[-1])
    assert done.audio_done_ms == done.total_ms and done.eta_minutes == 0
    assert status_line_parts(done.eta_minutes) == (text("states.badge.transcribing.underMinute"), None)
    assert popover_stat_values(done)["time_left"] == text("format.meetingDuration.underMinute")
    saving = [p for p in observed if p.step == "saving"]
    assert saving and all(p.eta_minutes == 0 for p in saving)


def test_multitrack_audio_done_uses_combined_work_ratio_and_resume_resets_step(tmp_path, monkeypatch):
    monkeypatch.setenv("CASSINI_LIBRARY_DIR", str(tmp_path))
    session = RecordingSession(tmp_path, "Two-track meeting", clock=lambda: 0.0)
    session.add_track("mic", "Microphone", "microphone", 48000, 1)
    session.add_track("others", "System audio", "remote", 48000, 1)
    # 10,000 ms (5 x 96,000 frames @ 48 kHz -> 160,000 samples @ 16 kHz) on each track.
    for chunk_idx in range(5):
        session.append("mic", b"\x02\x00" * 96_000, chunk_idx * 2_000)
        session.append("others", b"\x02\x00" * 96_000, chunk_idx * 2_000)
    session.checkpoint()
    session.finish()
    write_metadata(session.directory)

    changes = Changes()
    completed = Finished()
    observed_runs: list[list[TranscriptionProgress]] = [[]]
    attempt = [0]

    class Client:
        def __init__(self, *_args, **_kwargs):
            pass

        def start(self):
            return self

        def close(self):
            pass

        def process_tracks(self, tracks, notify):
            attempt[0] += 1
            notify({"type": "planning", "trackId": tracks[0]["id"]})
            notify({"type": "planned", "etaMinutes": 4, "segments": 2})
            notify(
                {
                    "type": "progress",
                    "trackId": tracks[0]["id"],
                    "trackOrder": 0,
                    "language": "en",
                    "etaMinutes": 2,
                    "segment": {"startSample": 0, "endSample": 160_000},
                    "words": [{"startMs": 0, "endMs": 9_800, "text": "First"}],
                }
            )
            if attempt[0] == 1:
                raise RuntimeError("boom after first track")
            notify(
                {
                    "type": "progress",
                    "trackId": tracks[1]["id"],
                    "trackOrder": 1,
                    "language": "en",
                    "etaMinutes": 1,
                    "segment": {"startSample": 0, "endSample": 80_000},
                    "words": [{"startMs": 1_000, "endMs": 4_500, "text": "Second"}],
                }
            )
            notify(
                {
                    "type": "progress",
                    "trackId": tracks[1]["id"],
                    "trackOrder": 1,
                    "language": "en",
                    "etaMinutes": 0,
                    "segment": {"startSample": 80_000, "endSample": 160_000},
                    "words": [{"startMs": 5_000, "endMs": 9_900, "text": "Third"}],
                }
            )
            summary = {"language": "en", "diagnostics": [], "segments": 3}
            notify({"type": "recognised", "summary": summary, "etaMinutes": 0})
            return summary

    queue_holder: list[TranscriptionQueue] = []

    def on_progress(directory):
        prog = queue_holder[0].progress_for(directory)
        if prog is not None:
            observed_runs[-1].append(prog)

    queue = TranscriptionQueue(
        changes,
        completed,
        root=tmp_path,
        client_factory=Client,
        progress_changed=on_progress,
    )
    queue_holder.append(queue)
    try:
        assert queue.enqueue(session.directory)
        completed.wait(1)
        run1 = list(observed_runs[-1])
        t0_done = next(p for p in run1 if p.step == "words" and p.words_so_far >= 1)
        # After track 0 finishes (50% of combined 16 kHz samples), audio_done_ms must be ~half
        # of the 10,000 ms meeting rather than jumping to full length while track 1 remains.
        assert t0_done.audio_done_ms == 5_000
        assert t0_done.audio_done_ms < 10_000

        assert not any(p.resuming for p in run1)

        # Retry/resume starts a fresh _run, so the step legitimately restarts at "reading".
        observed_runs.append([])
        assert queue.enqueue(session.directory)
        completed.wait(2)
        run2 = list(observed_runs[-1])
        assert run2[0].step == "reading"
        assert [STEP_INDEX[p.step] for p in run2] == sorted(STEP_INDEX[p.step] for p in run2)
        # D121 (D-1411): the kept word "First" (to 9.8 s of the 10 s mic track) is a resume:
        # Resuming from the first report, and Audio done starts from that kept coverage
        # (9.8 s of 20 s combined work -> 4.9 s of the 10 s meeting), never from 0:00.
        assert all(p.resuming for p in run2)
        assert run2[0].audio_done_ms == 4_900
        words_run2 = [p for p in run2 if p.step == "words"]
        assert [p.audio_done_ms for p in words_run2] == [4_900, 5_000, 7_500, 10_000]
        assert [p.audio_done_ms for p in run2] == sorted(p.audio_done_ms for p in run2)
    finally:
        queue.close()


@pytest.mark.parametrize("dark", (False, True))
def test_headless_gsk_transcribing_primitives_render_visible_ink(dark):
    gi = pytest.importorskip("gi")
    try:
        for namespace in ("Gtk", "Gdk", "Gsk"):
            gi.require_version(namespace, "4.0")
        gi.require_version("Graphene", "1.0")
    except ValueError:
        pytest.skip("GTK / GSK introspection is unavailable")
    from gi.repository import Gdk, Graphene, Gsk, Gtk

    from cassini_talk.transcribing_status import (
        snapshot_chevron,
        snapshot_progress_bar,
        snapshot_spinner,
        snapshot_step_indicator,
    )

    def render_max_alpha(draw_fn, w: int, h: int) -> int:
        snap = Gtk.Snapshot.new()
        draw_fn(snap)
        node = snap.to_node()
        assert node is not None
        texture = renderer.render_texture(node, Graphene.Rect().init(0, 0, w, h))
        downloader = Gdk.TextureDownloader.new(texture)
        downloader.set_format(Gdk.MemoryFormat.R8G8B8A8_PREMULTIPLIED)
        gbytes, stride = downloader.download_bytes()
        buf = gbytes.get_data()
        return max(buf[y * stride + x * 4 + 3] for y in range(h) for x in range(w))

    renderer = Gsk.CairoRenderer.new()
    renderer.realize(None)
    try:
        assert render_max_alpha(lambda s: snapshot_spinner(s, 14, 45.0, dark=dark), 14, 14) >= 200
        for state in ("done", "active", "upcoming"):
            assert render_max_alpha(lambda s, st=state: snapshot_step_indicator(s, st, dark=dark), 16, 16) >= 200
        assert render_max_alpha(lambda s: snapshot_chevron(s, dark=dark), 7, 11) >= 180
        assert render_max_alpha(lambda s: snapshot_progress_bar(s, 120, 4, 0.62, dark=dark), 120, 4) >= 200
    finally:
        renderer.unrealize()


def test_d121_resuming_status_line_uses_the_shared_catalog():
    """D121 (D-1411): a resumed job says Resuming, never Transcribing."""
    from cassini_talk.transcribing_status import popover_title

    assert status_line_parts(None, True) == ("Resuming…", None)
    assert status_line_parts(0, True) == ("Resuming, less than a minute left", None)
    assert status_line_parts(4, True) == ("Resuming", "· about 4 min left")
    with using_language("it"):
        assert status_line_parts(None, True) == (text("states.badge.resuming.noEta"), None)
        assert status_line_parts(0, True) == (text("states.badge.resuming.underMinute"), None)
        assert status_line_parts(4, True) == (
            text("transcribing.resuming"),
            "· " + plural("transcribing.eta.minutes", 4),
        )
    meeting = _fake_meeting(word_ends_ms=(1_000,))
    assert popover_title(resolve_transcribing_state(meeting, TranscriptionProgress(resuming=True))) == "Resuming"
    assert popover_title(resolve_transcribing_state(meeting, TranscriptionProgress())) == "Transcribing"
    # Words published by a cold job, with no job reporting, are not a resume.
    assert not resolve_transcribing_state(meeting).resuming


def test_d121_checklist_omits_speakers_only_when_no_speaker_stage_runs():
    from cassini_talk.transcribing_status import visible_steps

    every = tuple(key for key, _sid in STEPS)
    assert visible_steps(None) == every
    assert visible_steps(True) == every
    assert visible_steps(False) == ("reading", "preparing", "words", "saving")


def test_d121_step_four_shows_speakers_checked_and_a_resume_never_shows_zero_above_kept_words():
    meeting = _fake_meeting(duration_ms=3_847_000)
    speakers = resolve_transcribing_state(
        meeting,
        TranscriptionProgress(
            step="speakers",
            fraction=0.93,
            audio_done_ms=3_847_000,
            words_so_far=11_442,
            eta_minutes=5,
            has_speaker_stage=True,
            speakers_done_ms=1_920_000,
            speakers_total_ms=7_680_000,
        ),
    )
    stats = popover_stat_values(speakers)
    assert stats["audio_done_label"] == "Speakers checked"
    assert stats["audio_done"] == "32:00 of 2:08:00"
    assert stats["percent"] == "93%"
    # Without diarizer progress (a saved-voices pass only) the stat stays Audio done.
    voices_only = resolve_transcribing_state(meeting, TranscriptionProgress(step="speakers", fraction=0.95))
    assert popover_stat_values(voices_only)["audio_done_label"] == "Audio done"
    # A resume whose kept coverage is not measured yet shows "—", never 0:00 above kept words.
    warm = resolve_transcribing_state(
        meeting, TranscriptionProgress(step="preparing", fraction=0.04, words_so_far=11_442, resuming=True)
    )
    assert popover_stat_values(warm)["audio_done"] == "— of 1:04:07"
    with using_language("it"):
        assert popover_stat_values(speakers)["audio_done_label"] == text("transcribing.stat.speakersChecked")


def test_d121_stopped_with_progress_offers_resume_for_kept_words_or_a_cache(tmp_path, monkeypatch):
    from cassini_talk import recognition_cache
    from cassini_talk.transcribing_status import stopped_with_progress

    def meeting(transcript, words=(), kept=False):
        return SimpleNamespace(transcript=transcript, words=words, directory=tmp_path, recognition_cache_kept=kept)

    word = SimpleNamespace(end_ms=1_000)
    assert stopped_with_progress(meeting("none", (word,)))
    assert not stopped_with_progress(meeting("none"))
    assert not stopped_with_progress(meeting("done", (word,)))
    assert not stopped_with_progress(meeting("failed", (word,)))
    assert stopped_with_progress(meeting("none", kept=True))
    assert not stopped_with_progress(meeting("done", kept=True))
    # The GTK side reads the scan's flag and never touches storage itself (BUG-CLASSES #2).
    (tmp_path / recognition_cache.FILE).write_bytes(b"{}")

    def no_storage(*_args, **_kwargs):
        raise AssertionError("stopped_with_progress must not stat the meeting folder")

    monkeypatch.setattr("os.lstat", no_storage)
    monkeypatch.setattr("os.stat", no_storage)
    assert not stopped_with_progress(meeting("none"))
    assert stopped_with_progress(meeting("none", kept=True))
    monkeypatch.undo()

    cache = tmp_path / recognition_cache.FILE
    cache.write_bytes(b"")
    assert not recognition_cache.present(tmp_path), "An empty cache keeps no work"
    cache.write_bytes(b"{}")
    assert recognition_cache.present(tmp_path)
    cache.unlink()
    (tmp_path / recognition_cache.JOURNAL_FILE).write_bytes(b"{}\n")
    assert recognition_cache.present(tmp_path)
    (tmp_path / recognition_cache.JOURNAL_FILE).unlink()
    (tmp_path / "elsewhere").write_bytes(b"{}")
    cache.symlink_to(tmp_path / "elsewhere")
    assert not recognition_cache.present(tmp_path), "A link is never followed"
    assert not recognition_cache.present(tmp_path / "missing")


def test_d121_library_scan_reports_a_kept_recognition_cache_off_the_gtk_thread(tmp_path, monkeypatch):
    """D121 (D-1411): the background scan, not the meeting page, decides Transcribe vs Resume."""
    import threading

    from cassini_talk import library as library_module
    from cassini_talk import recognition_cache
    from cassini_talk.library import LibraryScanner

    session = capture(tmp_path)
    write_metadata(session.directory)
    scanner = LibraryScanner(tmp_path, include_published=False)

    def scanned():
        return next(m for m in scanner.scan().meetings if m.directory.name == session.directory.name)

    assert not scanned().recognition_cache_kept
    journal = session.directory / recognition_cache.JOURNAL_FILE
    journal.write_bytes(b"")
    assert not scanned().recognition_cache_kept, "An empty journal keeps no work"
    journal.write_bytes(b"{}\n")
    kept = scanned()
    assert kept.recognition_cache_kept
    # A journal growing during a job keeps the cached row: only kept-or-not joins the fingerprint.
    reads = []
    original_read = LibraryScanner._read
    monkeypatch.setattr(LibraryScanner, "_read", lambda self, *a, **k: reads.append(a) or original_read(self, *a, **k))
    with journal.open("ab") as stream:
        stream.write(b"{}\n" * 64)
    assert scanned() is kept and not reads
    journal.unlink()
    assert not scanned().recognition_cache_kept and len(reads) == 1
    (session.directory / "elsewhere").write_bytes(b"{}")
    (session.directory / recognition_cache.FILE).symlink_to(session.directory / "elsewhere")
    assert not scanned().recognition_cache_kept, "A link is never followed"
    (session.directory / recognition_cache.FILE).unlink()
    (session.directory / recognition_cache.FILE).write_bytes(b"{}")
    assert scanned().recognition_cache_kept

    # Event gate: a stalled lookup holds the scan thread, never the caller deciding Resume.
    entered, gate = threading.Event(), threading.Event()
    original_kept = library_module._cache_kept

    def stalled(fd, name):
        entered.set()
        assert gate.wait(60), "gate never released"
        return original_kept(fd, name)

    monkeypatch.setattr(library_module, "_cache_kept", stalled)
    results = []
    worker = threading.Thread(target=lambda: results.append(LibraryScanner(tmp_path, include_published=False).scan()))
    worker.start()
    assert entered.wait(60), "the background scan never reached the cache lookup"
    from cassini_talk.transcribing_status import stopped_with_progress

    stopped = replace(kept, transcript="none", words=())
    assert stopped_with_progress(stopped), "Resume is decided from the snapshot while the scan is stalled"
    assert worker.is_alive() and not results
    gate.set()
    worker.join(60)
    assert not worker.is_alive()
    assert results[0].meetings[0].recognition_cache_kept


def _speaker_stage_queue(tmp_path, monkeypatch, *, audible, diarized_messages):
    monkeypatch.setenv("CASSINI_LIBRARY_DIR", str(tmp_path))
    if audible:
        monkeypatch.setattr("cassini_talk.silent_tracks.silent", lambda *_args, **_kwargs: False)
    session = capture(tmp_path)
    write_metadata(session.directory)
    completed = Finished()
    observed: list[TranscriptionProgress] = []

    class FakeDiarizationModels:
        def request(self, _directory, *, origin):
            return {"modelPath": "/tmp/fake", "runtimePath": "/tmp/fake", "origin": origin}

        def measured(self, _factor):
            pass

    class Client:
        def __init__(self, *_args, **_kwargs):
            pass

        def start(self):
            return self

        def close(self):
            pass

        def process_tracks(self, tracks, notify):
            notify({"type": "planned", "etaMinutes": 2, "segments": 1})
            notify(
                {
                    "type": "progress",
                    "trackId": tracks[1]["id"],
                    "trackOrder": 1,
                    "language": "en",
                    "etaMinutes": 1,
                    "segment": {"startSample": 0, "endSample": 3200},
                    "words": [{"startMs": 500, "endMs": 680, "text": "again"}],
                }
            )
            summary = {"language": "en", "diagnostics": [], "segments": 1}
            notify({"type": "recognised", "summary": summary, "etaMinutes": 1})
            for message in diarized_messages:
                notify(message)
            return {**summary, "diarization": {"model": "fake", "params": {}, "groupIds": [], "diagnostics": []}}

    holder: list[TranscriptionQueue] = []

    def on_progress(directory):
        if (prog := holder[0].progress_for(directory)) is not None:
            observed.append(prog)

    queue = TranscriptionQueue(
        Changes(),
        completed,
        root=tmp_path,
        client_factory=Client,
        diarization_models=FakeDiarizationModels(),
        progress_changed=on_progress,
    )
    holder.append(queue)
    try:
        assert queue.enqueue(session.directory)
        completed.wait(1)
    finally:
        queue.close()
    return observed


def test_d121_speakers_step_moves_the_bar_with_diarizer_progress(tmp_path, monkeypatch):
    """D121 (D-1411): Step 4 advances 90% -> 97% with checked group audio, never pinned at 92%."""
    heartbeats = [
        {"type": "diarizing", "groupId": "g", "etaMinutes": 3, "speakersDoneMs": done, "speakersTotalMs": 4_000}
        for done in (0, 1_000, 2_000, 3_000)
    ]
    final = {
        "type": "diarized",
        "groupId": "g",
        "durationMs": 4_000,
        "inputSHA256": "a" * 64,
        "turns": [],
        "first": True,
        "final": True,
        "reused": False,
        "etaMinutes": 0,
        "speakersDoneMs": 4_000,
        "speakersTotalMs": 4_000,
    }
    observed = _speaker_stage_queue(tmp_path, monkeypatch, audible=True, diarized_messages=[*heartbeats, final])
    assert all(p.has_speaker_stage is True for p in observed if p.step != "reading")
    speakers = [p for p in observed if p.step == "speakers"]
    assert [p.speakers_done_ms for p in speakers] == [0, 0, 1_000, 2_000, 3_000, 4_000]
    assert all(p.speakers_total_ms == 4_000 for p in speakers[1:])
    assert [round(p.fraction, 4) for p in speakers] == [0.9, 0.9, 0.9175, 0.935, 0.9525, 0.97]
    assert [p.fraction for p in observed] == sorted(p.fraction for p in observed)
    state = resolve_transcribing_state(_fake_meeting(duration_ms=710), speakers[3])
    assert popover_stat_values(state)["audio_done"] == text(
        "transcribing.stat.audioDoneValue", done=fmt.live_badge(2_000), total=fmt.live_badge(4_000)
    )


def test_d121_job_without_eligible_group_has_no_speaker_stage(tmp_path, monkeypatch):
    """D121 (D-1411): D56-silent tracks leave no eligible group: the checklist omits Speakers & matching."""
    observed = _speaker_stage_queue(tmp_path, monkeypatch, audible=False, diarized_messages=[])
    assert observed and all(p.has_speaker_stage is False for p in observed if p.step != "reading")
    assert "speakers" not in {p.step for p in observed}
    from cassini_talk.transcribing_status import visible_steps

    assert "speakers" not in visible_steps(observed[-1].has_speaker_stage)


def test_d121_resume_is_flagged_from_queueing_and_by_a_warm_recognition_cache(tmp_path, monkeypatch):
    """D121 (D-1411): a cold first job is Transcribing; kept words or a cache make it Resuming."""
    from cassini_talk import recognition_cache

    monkeypatch.setenv("CASSINI_LIBRARY_DIR", str(tmp_path))
    session = capture(tmp_path)
    write_metadata(session.directory)
    gate_open = Finished()
    observed: list[TranscriptionProgress] = []

    class Client:
        def __init__(self, *_args, **_kwargs):
            pass

        def start(self):
            return self

        def close(self):
            pass

        def process_tracks(self, tracks, notify):
            notify({"type": "planned", "etaMinutes": 1, "segments": 1})
            return {"language": "en", "diagnostics": [], "segments": 0}

    holder: list[TranscriptionQueue] = []

    def on_progress(directory):
        if (prog := holder[0].progress_for(directory)) is not None:
            observed.append(prog)

    queue = TranscriptionQueue(Changes(), gate_open, root=tmp_path, client_factory=Client, progress_changed=on_progress)
    holder.append(queue)
    try:
        assert queue.enqueue(session.directory)
        gate_open.wait(1)
        assert observed and not any(p.resuming for p in observed)
        observed.clear()
        (session.directory / recognition_cache.FILE).write_text("{}")
        assert queue.enqueue(session.directory)
        gate_open.wait(2)
        assert observed and all(p.resuming for p in observed)
    finally:
        queue.close()
