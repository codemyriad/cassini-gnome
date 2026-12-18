spectro_dir = get_option('prefix') / get_option('libdir') / 'zirmeto'
spectro_helper = shared_module('zirmeto-spectro', 'native/spectro.c',
  dependencies: meson.get_compiler('c').find_library('m'),
  # Finalize bytes before build identity hashes the private installed helper.
  # It calls only libm; link libc anyway, as Debian policy (and lintian 2.117 on
  # Ubuntu 24.04, D-1140) requires of a shared library, despite --as-needed.
  link_args: ['-Wl,--strip-all', '-Wl,--push-state,--no-as-needed', '-lc', '-Wl,--pop-state'],
  override_options: ['optimization=3'], install: true, install_dir: spectro_dir,
)
# SPDX-License-Identifier: GPL-3.0-or-later
talk_resources = gnome.compile_resources('zirmeto',
  'zirmeto.gresource.xml',
  gresource_bundle: true,
  install: true,
  install_dir: pkgdatadir,
)

# The launcher's shebang points at this interpreter, so it must be the one
# that has PyGObject: a python3 from a virtualenv usually does not. Missing gi
# is only a warning because packagers often build without runtime deps.
py = python.find_installation('python3')
if not py.language_version().version_compare('>= 3.11')
  warning('Python @0@ found; zirmeto needs Python 3.11 or newer at run time.'.format(py.language_version()))
endif
if not python.find_installation('python3', modules: ['gi'], required: false).found()
  warning('The python3 at @0@ cannot import gi (PyGObject), and the launcher will run with it. Install PyGObject for it, or point Meson at the system Python with a native file whose [binaries] section sets python = \'/usr/bin/python3\'.'.format(py.full_path()))
endif

# On merged-/usr systems PATH may list /usr/sbin first (Arch, Fedora), which
# would give the launcher a #!/usr/sbin/python3 shebang. Prefer /usr/bin when
# it is the same file.
python_path = py.full_path()
foreach sbin : ['/usr/sbin/', '/sbin/']
  if python_path.startswith(sbin)
    candidate = python_path.replace(sbin, '/usr/bin/')
    if fs.is_samepath(candidate, python_path)
      python_path = candidate
    endif
  endif
endforeach

conf = configuration_data()
conf.set('PYTHON', python_path)
conf.set('VERSION', meson.project_version())
conf.set('APPLICATION_ID', application_id)
conf.set('PROFILE', get_option('profile'))
conf.set('localedir', get_option('prefix') / get_option('localedir'))
conf.set('pkgdatadir', pkgdatadir)
conf.set('bindir', get_option('prefix') / get_option('bindir'))

launcher = configure_file(
  input: 'zirmeto.in',
  output: 'zirmeto',
  configuration: conf,
  install: true,
  install_dir: get_option('bindir'),
  install_mode: 'r-xr-xr-x',
)

talk_sources = files(
  'zirmeto/__init__.py',
  'zirmeto/main.py',
  'zirmeto/retiring_executor.py',
  'zirmeto/adw_compat.py',
  'zirmeto/css_compat.py',
  'zirmeto/identity.py',
  'zirmeto/main_loop_watchdog.py',
  'zirmeto/installed_build.py',
  'zirmeto/build_refresh.py',
  'zirmeto/library_window.py',
  'zirmeto/meeting_trash.py',
  'zirmeto/trash_cleanup.py',
  'zirmeto/trash_dialog.py',
  'zirmeto/help_dialog.py',
  'zirmeto/file_checks.py',
  'zirmeto/model_manifest.py',
  'zirmeto/model_download.py',
  'zirmeto/zstd_stream.py',
  'zirmeto/passages.py',
  'zirmeto/passage_index.py',
  'zirmeto/embedding_model.py',
  'zirmeto/embedding_models.py',
  'zirmeto/embedding_worker.py',
  'zirmeto/inference_gate.py',
  'zirmeto/search_index.py',
  'zirmeto/search_page.py',
  'zirmeto/stars.py',
  'zirmeto/moments.py',
  'zirmeto/moments_card.py',
  'zirmeto/meeting_page.py',
  'zirmeto/exact_transcript.py',
  'zirmeto/transcript_navigation.py',
  'zirmeto/transcript_accessible.py',
  'zirmeto/transcript_row.py',
  'zirmeto/transcript_label.py',
  'zirmeto/transcript_geometry.py',
  'zirmeto/speaker_merges.py',
  'zirmeto/speaker_edits.py',
  'zirmeto/speakers_dialog.py',
  'zirmeto/_brand_tokens.py',
  'zirmeto/brand_mark.py',
  'zirmeto/first_run_hero.py',
  'zirmeto/tokens.py',
  'zirmeto/status_badge.py',
  'zirmeto/transcribing_status.py',
  'zirmeto/meeting_text.py',
  'zirmeto/markup_runs.py',
  'zirmeto/listen.py',
  'zirmeto/listening_bar.py',
  'zirmeto/listening_bar_model.py',
  'zirmeto/listening_timeline.py',
  'zirmeto/listening_timeline_model.py',
  'zirmeto/listening_shortcuts.py',
  'zirmeto/shortcuts_table.py',
  'zirmeto/meeting_store.py',
  'zirmeto/meeting_date.py',
  'zirmeto/meeting_rename.py',
  'zirmeto/rename_dialog.py',
  'zirmeto/set_date_dialog.py',
  'zirmeto/transcription.py',
  'zirmeto/transcript_publish.py',
  'zirmeto/speech_models.py',
  'zirmeto/parakeet_suggestion.py',
  'zirmeto/parakeet_suggestion_widget.py',
  'zirmeto/models.json',
  'zirmeto/voices_logic.py',
  'zirmeto/campplus_model.py',
  'zirmeto/campplus.py',
  'zirmeto/voice_models.py',
  'zirmeto/voice_backfill.py',
  'zirmeto/browser_connection.py',
  'zirmeto/browser_health.py',
  'zirmeto/browser_status.py',
  'zirmeto/voice_store.py',
  'zirmeto/voice_board.py',
  'zirmeto/saved_voices_page.py',
  'zirmeto/voice_enroll.py',
  'zirmeto/phrase_recorder.py',
  'zirmeto/voice_enroll_dialog.py',
  'zirmeto/voice_question.py',
  'zirmeto/worker_voices.py',
  'zirmeto/diarization.py',
  'zirmeto/diarization_abi.py',
  'zirmeto/diarization_audio.py',
  'zirmeto/diarization_models.py',
  'zirmeto/worker_diarization.py',
  'zirmeto/nemotron.py',
  'zirmeto/nemotron_model.py',
  'zirmeto/parakeet.py',
  'zirmeto/parakeet_abi.py',
  'zirmeto/parakeet_model.py',
  'zirmeto/parakeet_client.py',
  'zirmeto/parakeet_worker.py',
  'zirmeto/sherpa_runtime.py',
  'zirmeto/sherpa-pins.json',
  'zirmeto/cohere.py',
  'zirmeto/cohere_language.py',
  'zirmeto/lid.176.ftz',
  'zirmeto/fasttext-NOTICE.md',
  'zirmeto/fasttext-LICENSE.txt',
  'zirmeto/cohere_abi.py',
  'zirmeto/cohere_model.py',
  'zirmeto/cohere_client.py',
  'zirmeto/cohere_worker.py',
  'zirmeto/cohere_strings.json',
  'zirmeto/transcribe_runtime.py',
  'zirmeto/whistle_client.py',
  'zirmeto/speech_threads.py',
  'zirmeto/whistle_worker.py',
  'zirmeto/speech_pipeline.py',
  'zirmeto/session_follower.py',
  'zirmeto/recognition_cache.py',
  'zirmeto/recognition_fallback.py',
  'zirmeto/scratch_budget.py',
  'zirmeto/silent_tracks.py',
  'zirmeto/sound_check.py',
  'zirmeto/sound_check_dialog.py',
  'zirmeto/opus_input.py',
  'zirmeto/fir-48k-16k.json',
  'zirmeto/inline_line.py',
  'zirmeto/open_meeting.py',
  'zirmeto/export_model.py',
  'zirmeto/export_audio.py',
  'zirmeto/portable_context.py',
  'zirmeto/portable_writer.py',
  'zirmeto/meeting_time.py',
  'zirmeto/exporting.py',
  'zirmeto/export_dialog.py',
  'zirmeto/zip_export.py',
  'zirmeto/zip_export_dialog.py',
  'zirmeto/received.py',
  'zirmeto/archive_import.py',
  'zirmeto/batch_import.py',
  'zirmeto/import_feedback.py',
  'zirmeto/import_types.py',
  'zirmeto/import-types.json',
  'zirmeto/audio_import.py',
  'zirmeto/import_dialog.py',

  'zirmeto/capture_guard.py',
  'zirmeto/background_recording.py',
  'zirmeto/windowless.py',
  'zirmeto/status_notifier.py',
  'zirmeto/capture_sources.py',
  'zirmeto/source_ownership.py',
  'zirmeto/source_spans.py',
  'zirmeto/capture_record.py',
  'zirmeto/capture_report.py',
  'zirmeto/source_report.py',
  'zirmeto/call_policy.py',
  'zirmeto/call_history.py',
  'zirmeto/speech_gate.py',
  'zirmeto/pipewire_watch.py',
  'zirmeto/session_clock.py',
  'zirmeto/session_events.py',
  'zirmeto/what_is_recorded.py',
  'zirmeto/strings.py',
  'zirmeto/i18n.py',
  'zirmeto/calendar_formats.py',
  'zirmeto/cldr-dates.json',
  'zirmeto/CLDR-LICENSE.txt',
  'zirmeto/CLDR-NOTICE.md',
  'zirmeto/strings.json',
  'zirmeto/library.py',
  'zirmeto/storage_compat.py',
  'zirmeto/library_v2_index.py',
  'zirmeto/library_warm.py',
  'zirmeto/library_publication.py',
  'zirmeto/publication_state.py',
  'zirmeto/library_recovery.py',
  'zirmeto/library_edits.py',
  'zirmeto/library_files.py',
  'zirmeto/track_source.py',
  'zirmeto/library_schema.py',
  'zirmeto/meeting.schema.json',
  'zirmeto/library_monitor.py',
  'zirmeto/capture_activity.py',
  'zirmeto/meeting_state.py',
  'zirmeto/ux_formats.py',
  'zirmeto/screenshot.py',
  'zirmeto/player.py',
  'zirmeto/placement.py',
  'zirmeto/folder_player.py',
  'zirmeto/recorder.py',
  'zirmeto/native_recorder.py',
  'zirmeto/spectro_analysis.py',
  'zirmeto/spectro_native.py',
  'zirmeto/spectro_source.py',
  'zirmeto/spectro_transport.py',
  'zirmeto/spectro_view_model.py',
  'zirmeto/spectro_views.py',
  'zirmeto/spectrogram_strip.py',
  'zirmeto/recording_page.py',
  'zirmeto/live_diarizer.py',
  'zirmeto/live_resources.py',
  'zirmeto/live_speakers.py',
  'zirmeto/live_transcript.py',
  'zirmeto/live_transcript_view.py',
  'zirmeto/recording_comfort.py',
  'zirmeto/recording_details.py',
  'zirmeto/capture_details.py',
  'zirmeto/capture_facts.py',
  'zirmeto/capture_details_dialog.py',
  'zirmeto/global_shortcut.py',
  'zirmeto/settings_dialog.py',
  'zirmeto/settings_map.py',
  'zirmeto/library_move.py',
  'zirmeto/library_move_pair.py',
  'zirmeto/library_location.py',
  'zirmeto/library_relocator.py',
  'zirmeto/record_first.py',
  'zirmeto/recording_session.py',
  'zirmeto/writer_loss.py',
  'zirmeto/refusals.py',
  'zirmeto/browser_host.py',
  'zirmeto/browser_captures.py',
  'zirmeto/browser_capture.py',
  'zirmeto/browser_watch.py',
  'zirmeto/native_tap.py',
  'zirmeto/native_queue.py',
  'zirmeto/native_timing.py',
  'zirmeto/capture_clock.py',
  'zirmeto/rotating_wav.py',
  'zirmeto/mapped_audio.py',
  'zirmeto/output_mute.py',
  'zirmeto/browser_control_host.py',
  'zirmeto/browser_service.py',
  'zirmeto/browser_wire.py',
  'zirmeto/browser_peer.py',
  'zirmeto/broker_identity.py',
  'zirmeto/broker_lifecycle.py',
  'zirmeto/broker_logging.py',
  'zirmeto/companion.py',
  'zirmeto/registration.py',
  'zirmeto/companion_bundle.py',
  'zirmeto/companion_local_dialog.py',
  'zirmeto/companion_local_instructions.py',
  'zirmeto/flatpak_bridge.py',
  'zirmeto/desktop_settings.py',
  'zirmeto/flatpak-native-host.sh',
  'zirmeto/cairo_shadows.py',
  'zirmeto/companion_setup.py',
  'zirmeto/portable.py',
  'zirmeto/runtime.py',
  'zirmeto/local-llm-tiers.json',
  'zirmeto/local_llm.py',
  'zirmeto/local_summary.py',
  'zirmeto/summary.py',
  'zirmeto/summary_service.py',
  'zirmeto/draft_titles.py',
  'zirmeto/title-stop.json',
  'zirmeto/summary_models.py',
  'zirmeto/summary_widgets.py',
  'zirmeto/summary_strings.json',
  'zirmeto/transcript.py',
  'zirmeto/readable.py',
)
install_data(talk_sources, install_dir: moduledir)

# S-12 Library v2 (step 3a: not wired into the app yet).
install_data(
  'zirmeto/library_v2/__init__.py',
  'zirmeto/library_v2/edit.py',
  'zirmeto/library_v2/finalize.py',
  'zirmeto/library_v2/fsutil.py',
  'zirmeto/library_v2/journal.py',
  'zirmeto/library_v2/mixdown.py',
  'zirmeto/library_v2/names.py',
  'zirmeto/library_v2/ogg.py',
  'zirmeto/library_v2/publish.py',
  'zirmeto/library_v2/trash.py',
  'zirmeto/library_v2/xschema.py',
  'zirmeto/library_v2/x-schema.json',
  install_dir: moduledir / 'library_v2',
)

# Where the recognition child finds the app's private ONNX Runtime, if any
# (whistle_worker.onnxruntime_dir); a source run has no paths.json.
runtime_paths = configure_file(
  input: 'zirmeto/paths.json.in',
  output: 'paths.json',
  configuration: {'SPECTRO_PATH': spectro_dir / 'libzirmeto-spectro.so', 'ONNXRUNTIME_DIR': onnxruntime_dir, 'SHERPA_DIR': sherpa_dir, 'TRANSCRIBE_DIR': transcribe_dir, 'BINDIR': get_option('prefix') / get_option('bindir'), 'STORE_LISTING_PUBLIC': get_option('store_listing_public').to_string('true', 'false'), 'PROFILE': get_option('profile'), 'PACKAGING': get_option('packaging')},
  install: true,
  install_dir: moduledir,
)

# Content identity changes even for a same-version patch. Ninja tracks every
# runtime source, generated launcher/resource, and bundled companion input.
identity_script = files('../build-aux/build-identity.py')
extension_inputs = run_command(py, identity_script,
  '--list-extension', meson.project_source_root() / 'browser-extension', check: true).stdout().strip().split('\n')
identity_inputs = talk_sources + [launcher, runtime_paths, talk_resources, spectro_helper] + files(extension_inputs)
if get_option('whistle').enabled()
  identity_inputs += files('../whistle/pins.json', '../whistle/cpu_limit.c')
endif
if get_option('transcribe').enabled()
  identity_inputs += [transcribe_bundle]
endif
custom_target('installed-build-identity',
  input: identity_inputs,
  output: 'build-info.json',
  command: [py, identity_script, '--source', meson.project_source_root(),
    '--build', meson.project_build_root(), '--version', meson.project_version(),
    '--profile', get_option('profile'), '--application', application_id,
    '--native-dir', fs.relative_to(spectro_dir, get_option('prefix')), '--output', '@OUTPUT@', '@INPUT@'],
  build_by_default: true,
  install: true,
  install_dir: pkgdatadir,
)

# D-1437: the checkout's `git describe`, so a local build of a post-release main
# says which revision it is. Empty outside a checkout; not part of the identity.
custom_target('source-revision',
  output: 'source-revision',
  command: [py, files('../build-aux/source-revision.py'), meson.project_source_root(), '@OUTPUT@'],
  build_always_stale: true,
  build_by_default: true,
  install: true,
  install_dir: pkgdatadir,
)

# pytest is optional: the Flatpak SDK, for one, does not ship it.
pytest = python.find_installation('python3', modules: ['pytest'], required: false)
# G3: the suite runs as pytest_shards tests, pytest-1 .. pytest-N, balanced by
# file from tests/shard-durations.json (tests/shard_plan.py). Each has its own
# timeout, a private HOME, XDG base directories and basetemp (tests/conftest.py),
# and runs alone by default. The opt-in pytest_parallel experiment allows
# overlap only with an explicit meson test --num-processes=2. The whole suite took 290-330 s of a single
# 360 s deadline in the package containers (openSUSE 329 s, 2026-11-03), after
# tripping the earlier 240 s one (D52.4); four shards took 52-61 s each in the
# roy harness, where the single test took 226 s. A shard over half its budget prints a
# ::warning:: line into meson-logs/testlog.txt, which CI turns into an annotation.
pytest_shards = 4
pytest_budget = 360
if pytest.found()
  foreach shard : range(1, pytest_shards + 1)
    shard_name = 'pytest-@0@'.format(shard)
    test(shard_name,
      pytest,
      depends: [spectro_helper] + gettext_targets[0],
      args: ['-m', 'pytest', '-q', '--durations=20', '-o', 'junit_family=xunit1',
             '--junitxml=' + (meson.project_build_root() / 'meson-logs' / shard_name + '.junit.xml'),
             meson.project_source_root() / 'tests'],
      env: ['PYTHONPATH=' + meson.current_source_dir(), 'ZIRMETO_TEST_TIMINGS=1', 'ZIRMETO_TEST_BUILD=' + meson.project_build_root(),
            'ZIRMETO_TEST_SHARD=@0@/@1@'.format(shard, pytest_shards), 'ZIRMETO_TEST_BUDGET=@0@'.format(pytest_budget)],
      workdir: meson.project_source_root(),
      suite: 'pytest',
      is_parallel: get_option('pytest_parallel'),
      # The suite re-runs both conformance suites as subprocesses, alongside
      # Meson's own conformance tests: 11-21 s in a package build container,
      # over Meson's 30 s default on a loaded builder. Library v2 adds a 60 min
      # alignment golden, a scaled long meeting and a SIGKILL crash matrix.
      timeout: pytest_budget,
    )
  endforeach
endif

configure_file(
  input: 'zirmeto-browser-host.in',
  output: 'zirmeto-browser-host',
  configuration: conf,
  install: true,
  install_dir: get_option('bindir'),
  install_mode: 'r-xr-xr-x',
)
install_subdir('../browser-extension',
  install_dir: pkgdatadir,
  exclude_directories: ['tests', '__pycache__'],
  exclude_files: ['native_host.py', 'control_host.py', 'install-host.py'],
)

# The portable contract gate needs only the Python standard library.
protocol_python = python.find_installation('python3')
test('browser-protocol-integrity', protocol_python,
  args: [meson.project_source_root() / 'browser-protocol/verify.py', '--pinned', meson.project_source_root() / 'browser-extension'],
)
test('brand-tokens-integrity', protocol_python,
  args: [meson.project_source_root() / 'build-aux/generate-brand-tokens.py', '--check'],
)
protocol_tests = python.find_installation('python3', modules: ['jsonschema', 'rfc3339_validator'], required: false)
if protocol_tests.found()
test('browser-protocol-conformance', protocol_tests,
  args: [meson.project_source_root() / 'browser-protocol/conformance/run.py',
         meson.project_source_root() / 'tests/conformance_host.py'],
  timeout: 120,
)
test('browser-control-conformance', protocol_tests,
  args: [meson.project_source_root() / 'browser-protocol/conformance/control/run.py',
         meson.project_source_root() / 'browser-extension/control_host.py'],
  timeout: 120,
)
endif

configure_file(
  input: '../browser-extension/install-host.py',
  output: 'install-host.py',
  configuration: conf,
  install: true,
  install_dir: pkgdatadir / 'browser-extension',
  install_mode: 'r-xr-xr-x',
)

# Audio and GUI integration is opt-in and always uses the private harness.
if get_option('recording_tests')
foreach scenario : ['browser', 'native', 'gtk']
  scenario_args = ['/usr/bin/python3', 'tests/recording/' + scenario + '.py']
  if scenario == 'browser'
    scenario_args = ['node', 'tests/recording/browser.mjs']
  elif scenario == 'gtk'
    scenario_args += ['--build', meson.project_build_root()]
  endif
  test('recording-' + scenario,
    find_program('../tests/recording/run.sh'),
    args: scenario_args,
    suite: 'recording',
    depends: talk_resources,
    timeout: 300,
    workdir: meson.project_source_root(),
  )
endforeach
endif

configure_file(
  input: 'zirmeto-browser-control-host.in',
  output: 'zirmeto-browser-control-host',
  configuration: conf,
  install: true,
  install_dir: get_option('bindir'),
  install_mode: 'r-xr-xr-x',
)

if get_option('recording_tests')
  test('recording-app-control', find_program('../tests/recording/run.sh'),
    args: ['node', 'tests/recording/app-control.mjs'],
    env: ['ZIRMETO_TEST_BUILD=' + meson.project_build_root()],
    suite: 'recording', depends: talk_resources,
    timeout: 300, workdir: meson.project_source_root(),
  )
endif
