# Linux identity migration audit

Refs D-1320 · Seat local-codex

The table indexes each matching source line, including repeated occurrences on that line. The audit itself is migration documentation. Silvio owns the desktop changes. Keep this receipt with the PR.

| Group | Reason and removal trigger |
|---|---|
| Protocol | Unmodified, offline Git tree proof and conformance suite for 4ac1eece240959c998715943eaba662265f74b15. Never installed as the extension. Repin when D-1321 supplies a shared replacement and remove the temporary extension overlay. |
| Browser | Old extension registrations, SPEC-CONTROL session storage keys, the reconnect alarm, page hook and relay names and pinned harness inputs. Remove aliases after retirement and session keys and harness adapters after a compatible protocol repin. Keep the alarm, hook and relay names: open pages and, in some Chrome versions, alarms outlive an extension update. A rename would wrap WebRTC twice and leave the old alarm waking the worker. |
| Repository | Working GitHub, GHCR and source receipts. Switch active references only after Silvio moves repositories manually and verifies packages and shared workflows. |
| Models | D54 distribution, User-Agent and frozen Sherpa source artifacts. Chris must verify mirror, notices, redirect policy and digests before client switch. Replace fork filenames only with a new approved pin. |
| Pins | Byte-exact upstream schemas, catalog keys, tools and fixtures. Refresh together at a replacement upstream revision. Retain archived recording vectors. |
| Upgrade | Package relationships and obsolete-file assertions. Retire when these installations leave upgrade support. |
| Storage | Literal and localized Library roots, journals, hidden layout, saved voices, browser preferences, settings and model receipts, including recovery tests. Keep until a separately verified storage migration. |
| Format | Published wire identifiers, extensions, catalog compatibility and validation tests. Keep while v1 and shared vectors are supported. Switch new Opus writes only after D-1326 reader approval. |

D124 keeps literal defaults. On upgrade, check the legacy folder in XDG Music after the literal legacy folder and before the new default. Stop on inaccessible roots, including dangling links.

## Verification

Run the two ticket scans, make lint, make test, tests/test_identity.py, all six msgfmt checks and the release metadata validator. The PR records head checks and package evidence. Shared UX PR 130 plus merged main aa6a1aa4d63e3b8b57ec3a4fe08fdee4a312c5e7 supplies the catalog, tokens and fixtures.

## Manual repository handoff

After Silvio moves the repositories, change codemyriad/cassini-gnome to codemyriad/zirmeto-gnome, cassini-ux to zirmeto-ux, cassini-browser-protocol to zirmeto-browser-protocol, cassini-format to zirmeto-format, and the android, ios and mac repositories to their zirmeto- equivalents. The site maps to zirmeto-site. Keep recorder references until Marco and Silvio confirm the new source. Recheck both workflow provenance paths at the merge SHA and the ci-image.sh and container.sh GHCR namespace ghcr.io/codemyriad/cassini-gnome-ci before cutover. No cross-repository uses directive currently needs a simultaneous action switch. Keep paths, commits and action versions fixed. Verify GHCR separately before switching the image namespace. Refresh pinned trees upstream. No automated moves or redirects.

- `codemyriad/cassini-android`
- `codemyriad/cassini-browser-protocol`
- `codemyriad/cassini-gnome`
- `codemyriad/cassini-gnome-ci`
- `codemyriad/cassini-gnome/.github/workflows/build.yml@`
- `codemyriad/cassini-gnome/.github/workflows/meson-tests.yml@`
- `codemyriad/cassini-gnome/commits/`
- `codemyriad/cassini-ios`
- `codemyriad/cassini-mac`
- `codemyriad/cassini-talk-site`
- `codemyriad/cassini-ux`
- `codemyriad/cassini-ux#95`
- `codemyriad/cassini-ux@`
- `codemyriad/cassini-ux@5fc25fa49b86e38d3876a0a26fcb77506bd23305`
- `codemyriad/cassini-ux@aa6a1aa4d63e3b8b57ec3a4fe08fdee4a312c5e7`
- `codemyriad/gocassini`
- `codemyriad/gocassini@44cf097943c787d7df2e3df6f395ee0018c92daf`
- `ghcr.io/codemyriad/cassini-gnome-ci`
- `https://github.com/codemyriad/cassini-android/blob/c46dbb3bb4d18f2963c3debddd30899d1a097b17/data/src/test/kotlin/io/codemyriad/cassini/data/db/NoteSearchTest.kt`
- `https://github.com/codemyriad/cassini-browser-protocol`
- `https://github.com/codemyriad/cassini-browser-protocol/pull/10`
- `https://github.com/codemyriad/cassini-format`
- `https://github.com/codemyriad/cassini-format/issues`
- `https://github.com/codemyriad/cassini-format/tree/main/spec/conformance`
- `https://github.com/codemyriad/cassini-gnome`
- `https://github.com/codemyriad/cassini-gnome.git`
- `https://github.com/codemyriad/cassini-gnome/actions/runs/`
- `https://github.com/codemyriad/cassini-gnome/actions/runs/40675593338`
- `https://github.com/codemyriad/cassini-gnome/actions/runs/40675593353`
- `https://github.com/codemyriad/cassini-gnome/actions/runs/40675593422`
- `https://github.com/codemyriad/cassini-gnome/actions/runs/40675593451`
- `https://github.com/codemyriad/cassini-gnome/actions/runs/40675593457`
- `https://github.com/codemyriad/cassini-gnome/actions/runs/40678787309`
- `https://github.com/codemyriad/cassini-gnome/actions/runs/40678787316`
- `https://github.com/codemyriad/cassini-gnome/actions/runs/40678787346`
- `https://github.com/codemyriad/cassini-gnome/actions/runs/40678787352`
- `https://github.com/codemyriad/cassini-gnome/actions/runs/40680915710`
- `https://github.com/codemyriad/cassini-gnome/actions/runs/40680915721`
- `https://github.com/codemyriad/cassini-gnome/actions/runs/40680915754`
- `https://github.com/codemyriad/cassini-gnome/actions/runs/40680915837`
- `https://github.com/codemyriad/cassini-gnome/actions/runs/40680915909`
- `https://github.com/codemyriad/cassini-gnome/actions/runs/42917600366`
- `https://github.com/codemyriad/cassini-gnome/actions/runs/42917842447`
- `https://github.com/codemyriad/cassini-gnome/actions/runs/42917861610`
- `https://github.com/codemyriad/cassini-gnome/actions/runs/42917879940`
- `https://github.com/codemyriad/cassini-gnome/actions/runs/42934117848`
- `https://github.com/codemyriad/cassini-gnome/actions/runs/42939395812`
- `https://github.com/codemyriad/cassini-gnome/actions/runs/42944277350`
- `https://github.com/codemyriad/cassini-gnome/actions/runs/42949196862`
- `https://github.com/codemyriad/cassini-gnome/actions/runs/42953680492`
- `https://github.com/codemyriad/cassini-gnome/actions/runs/42956864798`
- `https://github.com/codemyriad/cassini-gnome/actions/runs/42979843921`
- `https://github.com/codemyriad/cassini-gnome/actions/runs/43138305541#artifacts`
- `https://github.com/codemyriad/cassini-gnome/actions/runs/46633511580/job/142594039578`
- `https://github.com/codemyriad/cassini-gnome/actions/runs/46633511580/job/142594039599`
- `https://github.com/codemyriad/cassini-gnome/actions/runs/46636509192/job/142604445252`
- `https://github.com/codemyriad/cassini-gnome/actions/runs/46636509192/job/142604445398`
- `https://github.com/codemyriad/cassini-gnome/actions/runs/46636509192/job/142604445416`
- `https://github.com/codemyriad/cassini-gnome/actions/runs/46636509192/job/142604445584`
- `https://github.com/codemyriad/cassini-gnome/actions/runs/46804008393/job/143197552787`
- `https://github.com/codemyriad/cassini-gnome/actions/runs/47832743046/job/146675850934`
- `https://github.com/codemyriad/cassini-gnome/actions/workflows/ci.yml`
- `https://github.com/codemyriad/cassini-gnome/blob/main/CONTRIBUTING.md`
- `https://github.com/codemyriad/cassini-gnome/blob/wip/stand-in-transport-adoption/docs/d52-stand-in-spike.md`
- `https://github.com/codemyriad/cassini-gnome/issues`
- `https://github.com/codemyriad/cassini-gnome/raw/pr-shots/pr-386/`
- `https://github.com/codemyriad/cassini-gnome/releases`
- `https://github.com/codemyriad/cassini-gnome/releases/latest`
- `https://github.com/codemyriad/cassini-gnome/security/advisories/new`
- `https://github.com/codemyriad/cassini-gnome/tree/bbdac7031e07e80a40e884b4dbde1ebe6432e764/tools/cohere-final`
- `https://github.com/codemyriad/cassini-ios/blob/7ac55e88bb1c1baad6c3d261a7889dc0f8fffb7f/Packages/ZirmetoNotebook/Tests/ZirmetoNotebookTests/Library/NoteSearchTests.swift`
- `https://github.com/codemyriad/cassini-mac`
- `https://github.com/codemyriad/cassini-mac/actions/runs/40568637999/artifacts/12763772438`
- `https://github.com/codemyriad/cassini-mac/actions/runs/43074974020/job/130719040723`
- `https://github.com/codemyriad/cassini-ux`
- `https://github.com/codemyriad/cassini-ux/blob/main/contract/TRANSCRIPTION-PARITY.md`
- `https://github.com/codemyriad/cassini-ux/blob/main/review/BUG-CLASSES.md`
- `https://github.com/codemyriad/gocassini/blob/6828ceb360603bf4adaa2f21125b06d3c35d5b17/cassini-go-recorder/internal/topics/probe_golden.json`
- `https://raw.githubusercontent.com/codemyriad/cassini-gnome/main/docs/screenshots/library.png`
- `https://raw.githubusercontent.com/codemyriad/cassini-gnome/main/docs/screenshots/meeting.png`

## Matching lines

| Group | Path | Lines |
|---|---|---|
| Browser | `browser-extension/app-control.js` | 37, 104, 111, 160 |
| Browser | `browser-extension/background.js` | 318–319, 325–326, 335 |
| Browser | `browser-extension/control_host.py` | 9–10 |
| Browser | `browser-extension/install-host.py` | 60, 66 |
| Browser | `browser-extension/page-hook.js` | 6, 8, 582, 589, 595, 864–865 |
| Browser | `browser-extension/relay.js` | 4, 58, 68, 144 |
| Browser | `browser-extension/tests/app-control.test.cjs` | 16–17, 68, 174, 198, 212 |
| Browser | `browser-extension/tests/background-lifecycle.test.cjs` | 27, 34, 51, 64, 75, 86 |
| Browser | `browser-extension/tests/independent-sessions.test.cjs` | 88–89, 190, 266, 295 |
| Browser | `browser-extension/tests/popup-tab-status.test.cjs` | 40 |
| Browser | `browser-extension/tests/reconnect-budget.test.cjs` | 69 |
| Browser | `browser-extension/tests/relay-readiness.test.cjs` | 37, 69, 74 |
| Browser | `src/zirmeto/companion.py` | 19 |
| Browser | `tests/browser-setup/installed.mjs` | 28 |
| Browser | `tests/conformance_host.py` | 8, 40 |
| Browser | `tests/test_browser_profile.py` | 17–18 |
| Browser | `tests/test_companion.py` | 145–146 |
| Format | `CONTRIBUTING.md` | 298 |
| Format | `README.md` | 215 |
| Format | `data/zirmeto.1` | 19 |
| Format | `docs/d95-meeting-time.md` | 24 |
| Format | `docs/import-export.md` | 76, 120 |
| Format | `src/zirmeto/export_dialog.py` | 21 |
| Format | `src/zirmeto/library_edits.py` | 106, 232 |
| Format | `src/zirmeto/library_v2/finalize.py` | 17, 166, 234 |
| Format | `src/zirmeto/library_v2/xschema.py` | 20, 22, 133 |
| Format | `src/zirmeto/live_speakers.py` | 58 |
| Format | `src/zirmeto/meeting_time.py` | 74 |
| Format | `src/zirmeto/portable.py` | 20, 24, 43–44, 46, 49, 68, 215, 423–424, 429, 545, 569–572, 577, 628, 635–636, 639, 644–645, 783, 867 |
| Format | `src/zirmeto/portable_context.py` | 31 |
| Format | `src/zirmeto/portable_writer.py` | 18–20, 22–23, 115, 134, 179, 192, 194, 206, 209–223, 230 |
| Format | `src/zirmeto/recognition_cache.py` | 6, 27 |
| Format | `src/zirmeto/session_follower.py` | 9 |
| Format | `src/zirmeto/spectro_analysis.py` | 19 |
| Format | `src/zirmeto/speech_pipeline.py` | 619 |
| Format | `src/zirmeto/status_notifier.py` | 77 |
| Format | `src/zirmeto/transcript.py` | 7 |
| Format | `src/zirmeto/transcript_publish.py` | 55 |
| Format | `src/zirmeto/transcription.py` | 30, 1523 |
| Format | `src/zirmeto/worker_diarization.py` | 18 |
| Format | `src/zirmeto/worker_voices.py` | 26 |
| Format | `tests/details_fixture.py` | 113, 136 |
| Format | `tests/diarization/pipeline_probe.py` | 110 |
| Format | `tests/fake_follow_worker.py` | 7 |
| Format | `tests/test_background_voices.py` | 53, 58 |
| Format | `tests/test_capture_details.py` | 99, 173 |
| Format | `tests/test_conformance.py` | 77 |
| Format | `tests/test_corpus_pipelines.py` | 749 |
| Format | `tests/test_draft_titles.py` | 68, 569, 595 |
| Format | `tests/test_export.py` | 138, 149, 318, 341, 347–348, 419, 443, 472–473 |
| Format | `tests/test_export_failures.py` | 111 |
| Format | `tests/test_identity.py` | 53, 59, 76 |
| Format | `tests/test_imported_l57.py` | 136 |
| Format | `tests/test_library.py` | 124, 244, 311, 334, 372, 409 |
| Format | `tests/test_library_edits.py` | 177, 186, 438, 554, 748, 755–756 |
| Format | `tests/test_library_monitor.py` | 377 |
| Format | `tests/test_library_rules.py` | 18 |
| Format | `tests/test_library_usability.py` | 35 |
| Format | `tests/test_library_v2_crash.py` | 101 |
| Format | `tests/test_library_v2_finalize.py` | 76, 78, 89, 124, 198–199, 208, 231–235 |
| Format | `tests/test_library_vectors.py` | 20 |
| Format | `tests/test_moments.py` | 173, 178 |
| Format | `tests/test_portable_dates.py` | 27, 29–31, 97, 119 |
| Format | `tests/test_portable_descriptors.py` | 24, 42–48, 51, 86 |
| Format | `tests/test_recognition_cache.py` | 47 |
| Format | `tests/test_recorded_at.py` | 37, 117, 125, 139, 207, 215, 217, 253, 276 |
| Format | `tests/test_render_vector.py` | 178 |
| Format | `tests/test_resource_budget.py` | 95, 626, 663 |
| Format | `tests/test_session_follower.py` | 3409, 3639, 3658 |
| Format | `tests/test_settings_map.py` | 292, 369, 389 |
| Format | `tests/test_shared_placement.py` | 281 |
| Format | `tests/test_silent_tracks.py` | 427, 529 |
| Format | `tests/test_speakers.py` | 39, 46 |
| Format | `tests/test_spectro_analysis.py` | 74 |
| Format | `tests/test_speech_models.py` | 216 |
| Format | `tests/test_summary_service.py` | 29 |
| Format | `tests/test_transcript_publish.py` | 41, 68 |
| Format | `tests/test_transcription.py` | 54, 591 |
| Format | `tests/test_transcription_mode_vectors.py` | 33 |
| Format | `tests/test_transcription_parity.py` | 14 |
| Format | `tests/test_voice_pauses.py` | 37 |
| Format | `tests/test_voice_queue.py` | 39, 147 |
| Format | `tests/test_voice_source.py` | 423, 636 |
| Format | `tests/test_zip_export.py` | 223, 508, 519, 607 |
| Format | `tests/transcript_scroll_support.py` | 97, 102 |
| Format | `tests/ui/import-export.py` | 421, 466, 468, 523, 542 |
| Format | `tests/ui/library-move.py` | 93, 103 |
| Format | `tests/ui/listening-rows.py` | 148, 161, 168, 172 |
| Format | `tests/voices/backfill_probe.py` | 126 |
| Format | `tests/voices/pipeline_probe.py` | 78 |
| Models | `build-aux/arch/PKGBUILD` | 64 |
| Models | `build-aux/flatpak/io.codemyriad.Zirmeto.Devel.json` | 195 |
| Models | `build-aux/flatpak/io.codemyriad.Zirmeto.json` | 195 |
| Models | `build-aux/rpm/zirmeto.spec` | 48, 183 |
| Models | `docs/models.md` | 5, 31, 44 |
| Models | `docs/parakeet.md` | 17, 40 |
| Models | `docs/test-timing-inventory.csv` | 690 |
| Models | `sherpa/NOTICE.md` | 2 |
| Models | `sherpa/fetch.py` | 88, 96 |
| Models | `src/zirmeto/diarization_abi.py` | 2 |
| Models | `src/zirmeto/model_download.py` | 224, 231, 238 |
| Models | `src/zirmeto/model_manifest.py` | 10 |
| Models | `src/zirmeto/models.json` | 2, 91, 104, 111, 118, 131 |
| Models | `src/zirmeto/passage_index.py` | 94 |
| Models | `tests/diarization/prepare_model.py` | 16 |
| Models | `tests/diarization/queue_probe.py` | 40, 75 |
| Models | `tests/parakeet/prepare_model.py` | 30 |
| Models | `tests/test_cohere.py` | 145, 334, 397, 501 |
| Models | `tests/test_diarization_models.py` | 53 |
| Models | `tests/test_model_download.py` | 164, 309, 315, 522, 662, 679 |
| Models | `tests/test_packaging_pins.py` | 72, 160, 162, 166, 174–175 |
| Models | `tests/test_speech_models.py` | 42 |
| Models | `tests/test_summary_service.py` | 295 |
| Models | `tests/test_voice_models.py` | 52 |
| Models | `tests/ui/diarization-models.py` | 94 |
| Models | `tests/ui/model-notices.py` | 72 |
| Models | `tests/ui/speech-models.py` | 108 |
| Models | `tests/ui/voice-models.py` | 113 |
| Models | `tests/voices/backfill_probe.py` | 49, 55 |
| Models | `tests/voices/prepare_model.py` | 16 |
| Pins | `.github/screenshot-refresh/apps.json` | 7, 11–13, 18, 29, 47, 51, 64 |
| Pins | `build-aux/ci/pr-shots.py` | 2, 23 |
| Pins | `docs/zirmeto-ux-auto-cjk.patch` | 15, 20 |
| Pins | `src/zirmeto/cohere_strings.json` | 2 |
| Pins | `src/zirmeto/fir-48k-16k.json` | 3 |
| Pins | `src/zirmeto/import-types.json` | 2, 5 |
| Pins | `src/zirmeto/library_v2/x-schema.json` | 4–5, 22, 97, 243, 423 |
| Pins | `src/zirmeto/local-llm-tiers.json` | 2, 118 |
| Pins | `src/zirmeto/meeting.schema.json` | 185, 639 |
| Pins | `src/zirmeto/sherpa-pins.json` | 2–3, 7, 9 |
| Pins | `src/zirmeto/strings.json` | 2514, 2528, 2549, 4197, 4482, 4707, 19883, 22628, 22671, 29001, 29035, 35013, 35571, 35759, 35773 |
| Pins | `tests/conformance/README.md` | 4 |
| Pins | `tests/conformance/index.json` | 2, 4, 32, 35, 37, 65, 97, 100, 132, 156–157, 168, 174, 194, 203, 222, 225, 229, 238, 257, 261, 270, 286, 297, 303, 321, 352, 355, 359, 365, 387, 391, 409, 412, 416, 434, 441, 468, 472, 477, 483, 502, 531, 534, 537, 548, 567–568, 575, 588, 591, 603, 614, 620, 633, 645, 651, 664, 671, 689, 701, 707, 727, 730, 732, 767, 803, 838, 867, 875, 878, 880, 920, 923, 925, 965, 968, 970, 994, 997–998, 1009 |
| Pins | `tests/export/export-vectors.json` | 4 |
| Pins | `tests/export/manifest.schema.json` | 3–4, 19, 353, 371 |
| Pins | `tests/export/zirmeto-read-pure.py` | 2, 13, 21, 29, 34, 80, 152–153, 157, 159–163, 165, 168, 173, 175, 213 |
| Pins | `tests/parakeet/parakeet-golden.json` | 4, 428–430 |
| Pins | `tests/parakeet/parakeet-pipeline-golden.json` | 4, 430–432 |
| Pins | `tests/parakeet/parakeet-runner-variants.json` | 11–13 |
| Pins | `tests/parakeet/parakeet-text-exceptions.json` | 6 |
| Pins | `tests/parakeet/pins.json` | 2–3, 7, 9 |
| Pins | `tests/parakeet/tools/capi_golden.py` | 41 |
| Pins | `tests/parakeet/tools/make_golden_fork.py` | 7–9, 22–23, 46 |
| Pins | `tests/spectro-vectors/UPSTREAM.json` | 2 |
| Pins | `tests/spectro-vectors/dc-quiet-jfk-v1.golden.json` | 1 |
| Pins | `tests/spectro-vectors/spectro-v1.golden.json` | 1 |
| Pins | `tests/test_source_report.py` | 185 |
| Pins | `tests/ux/HARMONY.md` | 126, 128, 253, 264, 267, 276, 294, 305, 307, 385, 435, 474, 486 |
| Pins | `tests/ux/LIBRARY-RULES.md` | 61, 69 |
| Pins | `tests/ux/LIBRARY.md` | 5, 18, 47, 49, 62 |
| Pins | `tests/ux/MODELS.md` | 9, 30, 42, 69, 93–95, 99, 128 |
| Pins | `tests/ux/SESSION-EVENTS.md` | 3 |
| Pins | `tests/ux/STATUS-BADGES.md` | 69 |
| Pins | `tests/ux/UPSTREAM.json` | 2 |
| Pins | `tests/ux/d52/D52.1.md` | 3, 7–8 |
| Pins | `tests/ux/d52/strings.json` | 295, 307, 310, 313, 316, 319, 325, 337, 340, 343, 346, 349 |
| Pins | `tests/ux/diarization/README.md` | 10, 81, 100 |
| Pins | `tests/ux/diarization/assign-vectors.json` | 2, 6, 8 |
| Pins | `tests/ux/diarization/fetch-pins.json` | 2 |
| Pins | `tests/ux/diarization/golden.json` | 2, 19–20, 798 |
| Pins | `tests/ux/head-start/desktop-segment-cache-vectors.json` | 2–4, 17, 94, 171, 248, 325, 416, 498, 568, 675, 734, 793, 839, 898, 955, 957, 1016, 1070, 1124, 1178, 1232, 1286 |
| Pins | `tests/ux/head-start/transcription-mode-vectors.json` | 2 |
| Pins | `tests/ux/interjections-corpus/README.md` | 8 |
| Pins | `tests/ux/interjections-corpus/corpus-accept-all.expected.json` | 2, 4 |
| Pins | `tests/ux/interjections-corpus/corpus-accept-all.words.json` | 2 |
| Pins | `tests/ux/interjections-review.json` | 2 |
| Pins | `tests/ux/interjections-review.md` | 5, 30 |
| Pins | `tests/ux/interjections/README.md` | 5, 7, 11–13, 34, 39–40, 42, 48, 52–53 |
| Pins | `tests/ux/interjections/acknowledgment.expected.json` | 2, 4 |
| Pins | `tests/ux/interjections/acknowledgment.words.json` | 2 |
| Pins | `tests/ux/interjections/brief-reply.expected.json` | 2, 4 |
| Pins | `tests/ux/interjections/brief-reply.words.json` | 2 |
| Pins | `tests/ux/interjections/competing.expected.json` | 2, 4 |
| Pins | `tests/ux/interjections/competing.words.json` | 2 |
| Pins | `tests/ux/interjections/enclosed-restarts.expected.json` | 2, 4 |
| Pins | `tests/ux/interjections/enclosed-restarts.words.json` | 2 |
| Pins | `tests/ux/interjections/host-end-after-reply-end.expected.json` | 2, 4 |
| Pins | `tests/ux/interjections/host-end-after-reply-end.words.json` | 2 |
| Pins | `tests/ux/interjections/host-end-at-reply-end.expected.json` | 2, 4 |
| Pins | `tests/ux/interjections/host-end-at-reply-end.words.json` | 2 |
| Pins | `tests/ux/interjections/host-start-at-reply-end.expected.json` | 2, 4 |
| Pins | `tests/ux/interjections/host-start-at-reply-end.words.json` | 2 |
| Pins | `tests/ux/interjections/longer-acknowledgment.expected.json` | 2, 4 |
| Pins | `tests/ux/interjections/longer-acknowledgment.words.json` | 2 |
| Pins | `tests/ux/interjections/monologue.expected.json` | 2, 4 |
| Pins | `tests/ux/interjections/monologue.words.json` | 2 |
| Pins | `tests/ux/interjections/overlapping-restarts.expected.json` | 2, 4 |
| Pins | `tests/ux/interjections/overlapping-restarts.words.json` | 2 |
| Pins | `tests/ux/interjections/overlapping-turns.expected.json` | 2, 4 |
| Pins | `tests/ux/interjections/overlapping-turns.words.json` | 2 |
| Pins | `tests/ux/interjections/seam-gap.expected.json` | 2, 4 |
| Pins | `tests/ux/interjections/seam-gap.words.json` | 2 |
| Pins | `tests/ux/interjections/three-host-starts.expected.json` | 2, 4 |
| Pins | `tests/ux/interjections/three-host-starts.words.json` | 2 |
| Pins | `tests/ux/interjections/two-fragment-acknowledgment.expected.json` | 2, 4 |
| Pins | `tests/ux/interjections/two-fragment-acknowledgment.words.json` | 2 |
| Pins | `tests/ux/library-v2/name-vectors-malformed.json` | 2 |
| Pins | `tests/ux/library-v2/name-vectors.json` | 2 |
| Pins | `tests/ux/library-v2/trash-vectors.json` | 2, 33–34, 38, 42, 46, 52, 56, 78–79, 82, 124–125, 128, 150–151, 154, 176–177, 180, 202–203, 206, 228–229, 232, 254, 262, 265, 275–276, 280, 284, 288–289, 293–294, 298, 304, 311, 320–321, 324, 331, 344, 351, 366–367, 370, 377, 392–393, 396, 403, 418–419, 422, 429, 444–445, 448, 455, 470–471, 474, 481, 522–523, 527, 533, 537, 541, 547–548, 551, 570–571, 590–591, 594, 619–620, 644–645, 669–670, 694–695, 745–746, 750, 756, 760, 764, 770–771, 775, 801–802, 826–827, 831, 863–864, 894–895, 925–926, 956–957, 1012–1013, 1017, 1023, 1027, 1031, 1037–1038, 1042, 1068–1069, 1093–1094, 1098, 1130–1131, 1161–1162, 1192–1193, 1223–1224, 1280–1281, 1285, 1291, 1295, 1299, 1305–1306, 1311, 1343–1344, 1373–1374, 1379, 1417–1418, 1454–1455, 1491–1492, 1528–1529, 1560, 1568, 1571, 1581, 1589–1590, 1594–1595, 1600, 1604, 1608, 1614–1616, 1619, 1625, 1632, 1641–1642, 1645–1646, 1652, 1657, 1670–1672, 1675, 1681, 1688, 1703–1704, 1707–1708, 1714, 1719, 1734–1735, 1738–1739, 1745, 1750, 1765–1766, 1769–1770, 1776, 1781, 1796–1797, 1800–1801, 1807, 1812, 1857–1858, 1862, 1884–1885, 1889, 1945–1946, 1950, 1972–1973, 1977, 2003, 2011, 2014, 2033–2034, 2038, 2051, 2060–2061, 2065, 2078, 2112–2113, 2122–2125, 2128, 2150–2153, 2156, 2208–2209, 2213–2214, 2218, 2222, 2226, 2230, 2236–2237, 2240, 2257–2258, 2271–2272, 2275, 2298–2299, 2315–2316, 2332–2333, 2349–2350, 2366–2367, 2382–2383, 2396, 2405–2406, 2410, 2414, 2418–2419, 2424, 2428–2429, 2433, 2439–2440, 2457–2460, 2463, 2483–2484, 2507–2510, 2513, 2535–2538, 2541, 2563–2566, 2569, 2591–2594, 2597, 2619–2622, 2625, 2647–2650, 2653, 2675–2676, 2689, 2703–2704, 2708, 2712–2713, 2717, 2723, 2727, 2731, 2737–2740, 2743, 2759–2760, 2764–2765, 2784–2787, 2790, 2812–2813, 2817–2818, 2839–2840, 2844–2845, 2866–2867, 2871–2872, 2893–2894, 2898–2899, 2920–2921, 2925–2926, 2947–2948, 2952–2953, 2974–2975, 2988, 3005–3006, 3010, 3014–3015, 3019, 3025, 3029, 3033, 3039–3042, 3046, 3068–3069, 3074–3075, 3099–3102, 3106, 3134–3135, 3140–3141, 3167–3168, 3173–3174, 3200–3201, 3206–3207, 3233–3234, 3239–3240, 3266–3267, 3272–3273, 3299–3300, 3305–3306, 3332–3333, 3346, 3355, 3364–3368, 3371, 3393–3397, 3400, 3426–3427, 3440, 3458–3461, 3465, 3487–3490, 3494, 3520–3521, 3534, 3543–3544, 3554–3559, 3563, 3585–3590, 3594, 3620–3621, 3634, 3648–3649, 3653–3654, 3658, 3662, 3666, 3670, 3674, 3680–3683, 3686, 3703–3704, 3717–3720, 3723, 3746–3747, 3763–3764, 3780–3781, 3797–3798, 3814–3815, 3831–3832, 3847–3848, 3862, 3871–3872, 3876, 3880, 3884, 3890, 3894, 3900–3901, 3924–3927, 3931, 3957–3958, 3987–3990, 3994, 4022–4025, 4029, 4057–4060, 4064, 4092–4095, 4099, 4127–4130, 4134, 4162–4163, 4177, 4192–4195, 4199, 4221–4224, 4228, 4254–4255, 4267, 4276–4277, 4281, 4285, 4289–4290, 4294–4295, 4299, 4305–4306, 4322–4324, 4327, 4347–4348, 4370–4372, 4375, 4397–4399, 4402, 4424–4426, 4429, 4451–4453, 4456, 4478–4480, 4483, 4505–4506, 4518, 4529–4530, 4546–4547, 4567–4568, 4581, 4591–4592, 4609–4610, 4628, 4631–4632, 4644, 4658–4659, 4663, 4667–4668, 4672, 4676, 4680, 4686–4688, 4691, 4707–4708, 4711–4712, 4731–4733, 4736, 4758–4759, 4762–4763, 4784–4785, 4788–4789, 4810–4811, 4814–4815, 4836–4837, 4840–4841, 4862–4863, 4866–4867, 4888–4889, 4901, 4915–4916, 4920–4921, 4925, 4929, 4933, 4937, 4943–4945, 4948, 4965–4966, 4979–4981, 4984, 5007–5008, 5024–5025, 5041–5042, 5058–5059, 5075–5076, 5088, 5113–5114, 5118, 5122, 5126, 5132, 5136, 5159–5161, 5164, 5207–5209, 5212, 5234–5236, 5239, 5261–5263, 5266, 5288–5290, 5293, 5315–5317, 5320, 5369–5370, 5374, 5379, 5383, 5387, 5393–5395, 5398, 5418–5419, 5438–5440, 5443, 5469–5470, 5495–5496, 5521–5522, 5547–5548, 5596–5597, 5601–5602, 5606, 5610, 5614, 5618, 5624–5626, 5629, 5646–5647, 5660–5662, 5665, 5688–5689, 5705–5706, 5722–5723, 5739–5740, 5756–5757, 5772–5775, 5788, 5799, 5812–5813, 5817–5818, 5822, 5826, 5830, 5834, 5838–5839, 5843–5844, 5848, 5852, 5856, 5860, 5864, 5870–5876, 5879, 5902–5903, 5916–5922, 5925, 5953–5956, 5959, 5981–5984, 5987, 6009–6012, 6015, 6037–6040, 6043, 6065–6068, 6071, 6091–6094, 6097, 6120–6121, 6137–6138, 6154–6155, 6171–6172, 6188–6189, 6205–6206 |
| Pins | `tests/ux/listen-by-speaker/turns.json` | 2 |
| Pins | `tests/ux/titles/verify.py` | 1 |
| Pins | `tests/ux/transcription-parity/README.md` | 3, 10 |
| Pins | `tests/ux/transcription-parity/cohere-policy-vectors.json` | 2 |
| Pins | `tests/ux/transcription-parity/formatting-and-language-vectors.json` | 2 |
| Pins | `tests/ux/transcription-parity/parakeet-policy-vectors.json` | 2 |
| Pins | `tests/ux/transcription-parity/vad-and-silence-vectors.json` | 2 |
| Pins | `tests/ux/transcription-parity/whistle-policy-vectors.json` | 2, 7, 46, 115, 142, 237, 312, 394 |
| Pins | `tests/ux/voices/AndroidOracle.kt` | 4–5, 40 |
| Pins | `tests/ux/voices/README.md` | 84 |
| Pins | `tests/ux/voices/android-reference.py` | 49–50, 59–60, 64 |
| Pins | `tests/ux/voices/desktop-vectors.json` | 2 |
| Pins | `tests/ux/voices/golden.json` | 2, 24, 37–38 |
| Pins | `tests/ux/voices/vectors.json` | 2, 6, 10, 14, 18, 22, 26, 30, 34, 38, 42, 46, 50, 54, 58, 62, 66, 70, 74, 78, 82, 86, 90, 94, 98, 102, 106, 110, 114, 118, 122, 126, 130 |
| Pins | `tests/whistle/mac-golden.json` | 15 |
| Pins | `tests/whistle/pipeline/UPSTREAM.json` | 2, 18, 29–30, 35 |
| Pins | `tests/whistle/pipeline/fir-48k-16k.json` | 3 |
| Pins | `tests/whistle/pipeline/pipeline-golden.json` | 3 |
| Pins | `tests/whistle/pipeline/whistle-golden.json` | 3 |
| Pins | `tests/whistle/whistle-runner-variants.json` | 4, 21–25 |
| Pins | `tests/whistle/whistle-text-exceptions.json` | 48 |
| Pins | `ux/brand/UPSTREAM.json` | 2 |
| Pins | `ux/brand/mark/UPSTREAM.json` | 2 |
| Pins | `ux/brand/tokens.json` | 2, 4 |
| Pins | `ux/library-vectors/README.md` | 43 |
| Pins | `ux/library-vectors/assets/SHA256.json` | 5, 10, 15, 20, 25 |
| Pins | `ux/library-vectors/assets/build.py` | 44, 53, 61, 64–66, 71, 73–85, 87 |
| Pins | `ux/library-vectors/cases.json` | 152, 226, 286, 351, 411, 976, 989, 1069, 1082, 1282, 1298, 1410, 1423, 1584, 1597, 1666, 1679, 1854, 1867, 1937, 1950, 2172, 2259, 2431, 2521, 2681, 2770, 3009, 3166, 3247, 3495, 3728, 3874, 4049, 4127, 4289, 4379 |
| Pins | `ux/library-vectors/round-trip/README.md` | 7, 22, 63 |
| Pins | `ux/library-vectors/round-trip/background-voice.expected.json` | 44 |
| Pins | `ux/library-vectors/round-trip/background-voice.meeting.json` | 41 |
| Pins | `ux/library-vectors/round-trip/build.py` | 75–77, 192, 216, 226, 228, 230–233, 257, 260, 286, 300–313, 320–321, 324, 374, 386, 477, 542, 581, 609, 621, 674, 706, 719 |
| Pins | `ux/library-vectors/round-trip/marked-moments-passthrough.expected.json` | 42, 98 |
| Pins | `ux/library-vectors/round-trip/marked-moments-passthrough.meeting.json` | 39 |
| Pins | `ux/library-vectors/round-trip/marked-moments.expected.json` | 13, 54, 75 |
| Pins | `ux/library-vectors/round-trip/marked-moments.md` | 20 |
| Pins | `ux/library-vectors/round-trip/marked-moments.meeting.json` | 10, 51 |
| Pins | `ux/library-vectors/round-trip/verify.py` | 50, 68, 96–97, 120, 147–148, 179–180, 280–281, 309–310, 319, 328–329, 400, 466–467, 488, 491, 495, 519 |
| Pins | `ux/library-vectors/verify.py` | 173–178, 181–183 |
| Pins | `ux/semantic-search/README.md` | 5 |
| Protocol | `browser-protocol/.github/workflows/ci.yml` | 19, 92, 96–98, 103, 125–126, 134, 142–143, 184, 189–190, 195, 197, 199, 227 |
| Protocol | `browser-protocol/AGENTS.md` | 1, 3, 6, 16 |
| Protocol | `browser-protocol/README.md` | 1, 3, 10–11, 26, 50, 61, 85, 132–133, 137, 201, 209, 216, 237–238, 243, 246, 248, 256 |
| Protocol | `browser-protocol/SPEC-CONTROL.md` | 3, 5–6, 22, 24, 67, 109, 132–134, 147, 149, 156, 158, 173–174, 286, 288, 393, 430, 620, 1026, 1101, 1348, 1384, 1435–1436, 1454, 1465, 2290, 2419 |
| Protocol | `browser-protocol/SPEC.md` | 34, 37–38, 41, 407, 649 |
| Protocol | `browser-protocol/TESTING.md` | 4, 38, 50, 55, 60–61, 82, 240, 369, 440 |
| Protocol | `browser-protocol/conformance/check-session-events.py` | 166 |
| Protocol | `browser-protocol/conformance/control/fixture-host.py` | 11, 30, 39 |
| Protocol | `browser-protocol/conformance/control/lifecycle-fixture.py` | 16, 43–47, 105, 203 |
| Protocol | `browser-protocol/conformance/control/lifecycle-vectors.json` | 3 |
| Protocol | `browser-protocol/conformance/control/lifecycle.py` | 10, 74–76, 79–80, 128, 258, 281 |
| Protocol | `browser-protocol/conformance/control/popup-record-vectors.json` | 15 |
| Protocol | `browser-protocol/conformance/control/run-service-budget.py` | 10–14, 102, 115–118, 121, 123 |
| Protocol | `browser-protocol/conformance/control/run.py` | 113, 123 |
| Protocol | `browser-protocol/conformance/control/service-budget-fixture.py` | 9, 27, 30–34 |
| Protocol | `browser-protocol/conformance/control/tab-readiness-vectors.json` | 112, 140 |
| Protocol | `browser-protocol/conformance/live-folder/README.md` | 89, 111 |
| Protocol | `browser-protocol/conformance/live-folder/scenario.json` | 61, 67 |
| Protocol | `browser-protocol/conformance/multistream/README.md` | 189 |
| Protocol | `browser-protocol/conformance/multistream/activity.py` | 18 |
| Protocol | `browser-protocol/conformance/multistream/fallback.json` | 3 |
| Protocol | `browser-protocol/conformance/multistream/speech/ATTRIBUTION.md` | 30 |
| Protocol | `browser-protocol/conformance/refusals/writer.json` | 493, 518 |
| Protocol | `browser-protocol/conformance/run.py` | 4, 50, 102, 132 |
| Protocol | `browser-protocol/conformance/session-events/ORIGIN.md` | 3 |
| Protocol | `browser-protocol/conformance/vectors.json` | 5, 70, 101, 132, 163, 194, 225, 255, 271, 287, 303, 319, 335, 351, 367, 383, 410, 437, 464, 491, 518, 545, 572, 599, 626, 653, 680, 744–745, 761, 791, 830 |
| Protocol | `browser-protocol/extension/app-control.js` | 36, 83, 103, 110, 140, 159, 205–206, 232, 241, 293, 337 |
| Protocol | `browser-protocol/extension/background.js` | 71–73, 91, 101–103, 317–318, 324–325, 334, 339, 350, 360, 366–367, 370, 380, 480, 495, 512, 629, 651, 703, 712, 851, 1113, 1271, 1284–1285 |
| Protocol | `browser-protocol/extension/brand-tokens.css` | 1 |
| Protocol | `browser-protocol/extension/capture.js` | 535 |
| Protocol | `browser-protocol/extension/manifest.json` | 4, 13, 35, 55 |
| Protocol | `browser-protocol/extension/meeting-sites.mjs` | 30 |
| Protocol | `browser-protocol/extension/offscreen.html` | 1 |
| Protocol | `browser-protocol/extension/page-hook.js` | 6, 580, 587, 593, 620, 862–863 |
| Protocol | `browser-protocol/extension/pcm-worklet.js` | 2, 54 |
| Protocol | `browser-protocol/extension/popup-state.mjs` | 6, 17–18, 21–22, 61, 67–70, 80, 88, 92–95, 100, 111, 114, 117–118, 122, 124, 128 |
| Protocol | `browser-protocol/extension/popup.html` | 2, 5, 14, 57, 66, 74–75 |
| Protocol | `browser-protocol/extension/popup.js` | 16, 50, 110, 192, 229 |
| Protocol | `browser-protocol/extension/relay.js` | 4, 58, 68, 110, 122, 135, 144, 208 |
| Protocol | `browser-protocol/extension/tests/app-control.test.cjs` | 16–17, 68, 174, 198, 212 |
| Protocol | `browser-protocol/extension/tests/background-lifecycle.test.cjs` | 27, 34, 44, 51, 64, 75, 86 |
| Protocol | `browser-protocol/extension/tests/disk-stop-restart.test.cjs` | 25 |
| Protocol | `browser-protocol/extension/tests/independent-sessions.test.cjs` | 88–89, 190, 250, 266, 295 |
| Protocol | `browser-protocol/extension/tests/multistream-relay.test.cjs` | 11–12 |
| Protocol | `browser-protocol/extension/tests/popup-actions-bound.test.cjs` | 11, 72 |
| Protocol | `browser-protocol/extension/tests/popup-call-without-app.test.cjs` | 1, 17 |
| Protocol | `browser-protocol/extension/tests/popup-record.test.cjs` | 100, 102, 389 |
| Protocol | `browser-protocol/extension/tests/popup-state.test.cjs` | 41, 91, 123, 150, 154, 158, 269, 298 |
| Protocol | `browser-protocol/extension/tests/popup-tab-status.test.cjs` | 22, 40, 45, 126–128 |
| Protocol | `browser-protocol/extension/tests/reconnect-budget.test.cjs` | 69 |
| Protocol | `browser-protocol/extension/tests/relay-lifecycle.test.cjs` | 11, 13, 15, 17, 20–21, 40, 68, 70 |
| Protocol | `browser-protocol/extension/tests/relay-readiness.test.cjs` | 24, 37, 43, 59, 63, 69, 74, 112 |
| Protocol | `browser-protocol/extension/tests/result-codes.test.cjs` | 92, 110 |
| Protocol | `browser-protocol/extension/tests/support/app-control-harness.cjs` | 25, 30, 33, 59 |
| Protocol | `browser-protocol/extension/tests/support/page-capture-harness.cjs` | 5, 45, 83 |
| Protocol | `browser-protocol/extension/tests/whole-tab-service.test.cjs` | 76, 267 |
| Protocol | `browser-protocol/package-lock.json` | 2, 7 |
| Protocol | `browser-protocol/package.json` | 2 |
| Protocol | `browser-protocol/products/README.md` | 9 |
| Protocol | `browser-protocol/products/meet.md` | 15–16 |
| Protocol | `browser-protocol/products/setup.md` | 10–11, 14, 17, 21 |
| Protocol | `browser-protocol/products/teams.md` | 8–9 |
| Protocol | `browser-protocol/products/zoom.md` | 8–9 |
| Protocol | `browser-protocol/proofs/native-relay-events/README.md` | 4 |
| Protocol | `browser-protocol/proofs/native-relay-events/replay.py` | 6 |
| Protocol | `browser-protocol/scenarios/live-folder.mjs` | 14, 28, 194, 232–233, 235–236 |
| Protocol | `browser-protocol/scenarios/native-launcher.mjs` | 34, 47 |
| Protocol | `browser-protocol/scenarios/nextcloud-talk.mjs` | 82–83 |
| Protocol | `browser-protocol/scenarios/tones.mjs` | 13 |
| Protocol | `browser-protocol/schemas/control-lifecycle.schema.json` | 3–4, 36 |
| Protocol | `browser-protocol/schemas/platform-topology.schema.json` | 3, 18 |
| Protocol | `browser-protocol/schemas/request.schema.json` | 3 |
| Protocol | `browser-protocol/tests/apt_install_bounded.sh` | 14, 16, 46 |
| Protocol | `browser-protocol/tests/bfcache.mjs` | 26, 28, 55, 57, 102, 104, 113, 120, 181 |
| Protocol | `browser-protocol/tests/browser_host_fixture.py` | 5, 24 |
| Protocol | `browser-protocol/tests/call-generation.mjs` | 53 |
| Protocol | `browser-protocol/tests/capture-real-time.mjs` | 27, 29 |
| Protocol | `browser-protocol/tests/capture-render-stall.mjs` | 69, 281 |
| Protocol | `browser-protocol/tests/challenge-frames.mjs` | 22–24, 33, 38, 47, 60, 74–75, 103–104 |
| Protocol | `browser-protocol/tests/control_host_fixture.py` | 12 |
| Protocol | `browser-protocol/tests/extension-reload.mjs` | 15–16, 76, 109, 122, 180 |
| Protocol | `browser-protocol/tests/fake_host.py` | 4, 7–8 |
| Protocol | `browser-protocol/tests/fixtures/platforms/ms-teams-2026-11-12.json` | 2 |
| Protocol | `browser-protocol/tests/independent-sessions.mjs` | 4, 17, 19, 21, 24–25, 45, 81–82, 86, 88–89, 91, 126–128, 131, 142, 145, 147 |
| Protocol | `browser-protocol/tests/launcher_paths.py` | 216 |
| Protocol | `browser-protocol/tests/lifecycle_portable_launcher.py` | 28–31, 37 |
| Protocol | `browser-protocol/tests/live-folder-driver.test.mjs` | 306, 391, 536 |
| Protocol | `browser-protocol/tests/meeting-site-scope.mjs` | 13, 38, 49, 63, 74, 77 |
| Protocol | `browser-protocol/tests/nextcloud-app-cache.patch` | 17, 30 |
| Protocol | `browser-protocol/tests/nextcloud-popup-open.mjs` | 14, 32, 42 |
| Protocol | `browser-protocol/tests/nextcloud-talk-recovery.mjs` | 29–32, 34, 39, 138, 142–143, 246, 328, 365 |
| Protocol | `browser-protocol/tests/nextcloud-talk.mjs` | 24, 27, 37, 39, 63, 70, 79, 149, 154, 170–171, 176, 185 |
| Protocol | `browser-protocol/tests/platform-topology-replay.mjs` | 422, 428, 461–462, 468–469, 509, 790, 853, 900, 966, 1068, 1154, 1233 |
| Protocol | `browser-protocol/tests/popup-toolbar.mjs` | 12, 14 |
| Protocol | `browser-protocol/tests/popup.mjs` | 212, 214, 233, 238, 270, 278 |
| Protocol | `browser-protocol/tests/private-audio.sh` | 11, 19, 31, 38–39, 48–49 |
| Protocol | `browser-protocol/tests/product-topologies.mjs` | 44 |
| Protocol | `browser-protocol/tests/rtc-evidence-attacks.mjs` | 13, 16, 18–19, 30, 35, 40, 44, 60, 63, 67, 69, 80, 85–86, 100, 103, 105, 118–119, 127–129 |
| Protocol | `browser-protocol/tests/rtc-evidence-control.mjs` | 7 |
| Protocol | `browser-protocol/tests/rtc-evidence-observations.mjs` | 13, 41, 53, 55, 57, 80, 90, 101, 163–164, 169, 171, 189, 203–204, 214, 216, 219–220, 226, 235, 243, 326, 350, 359, 378–380, 382–383, 389 |
| Protocol | `browser-protocol/tests/rtc-evidence-pipelines.mjs` | 85, 110 |
| Protocol | `browser-protocol/tests/rtc-topology-probe.mjs` | 8, 437, 517, 527, 534, 542, 760, 955, 961, 964, 971, 974, 981, 1184, 1219, 1242, 1314, 1481, 1528, 1562, 1663 |
| Protocol | `browser-protocol/tests/rtc-topology-probe.test.mjs` | 42, 57, 236, 238, 311–313, 324, 442–443, 446, 491, 495, 504 |
| Protocol | `browser-protocol/tests/support/enable-fixture-site.mjs` | 8–9 |
| Protocol | `browser-protocol/tests/support/private-audio.mjs` | 4, 6 |
| Protocol | `browser-protocol/tests/test_audio_isolation.py` | 14, 27–28, 31 |
| Protocol | `browser-protocol/tests/test_brand_alignment.py` | 1, 3, 7, 87–88, 96, 189, 203 |
| Protocol | `browser-protocol/tests/test_ci_hygiene.py` | 90–91, 142, 261, 266, 271, 283, 305, 307, 339, 355, 382, 767, 840, 852 |
| Protocol | `browser-protocol/tests/test_conformance_runner.py` | 15, 17, 27 |
| Protocol | `browser-protocol/tests/test_control.py` | 99 |
| Protocol | `browser-protocol/tests/test_library_isolation.py` | 3–4, 37, 42, 53, 61, 66, 71, 80, 86 |
| Protocol | `browser-protocol/tests/test_lifecycle.py` | 98, 106, 120, 128, 138, 145 |
| Protocol | `browser-protocol/tests/test_live_folder_oracle.py` | 67 |
| Protocol | `browser-protocol/tests/test_pinning.py` | 20, 100 |
| Protocol | `browser-protocol/tests/test_service_budget.py` | 31, 43–44 |
| Protocol | `browser-protocol/tests/webaudio-capture.mjs` | 32, 37, 93, 98, 101, 111, 133 |
| Protocol | `browser-protocol/tests/whole-tab-close.mjs` | 19–20, 95, 98, 107, 110, 122, 140 |
| Protocol | `browser-protocol/tests/worker-recovery.mjs` | 3, 15–16, 18, 33, 36, 39, 46, 61, 65 |
| Protocol | `browser-protocol/tools/brand-tokens.py` | 2, 46 |
| Protocol | `browser-protocol/ux/UPSTREAM.json` | 2, 5 |
| Protocol | `browser-protocol/ux/brand/tokens.json` | 2, 4 |
| Protocol | `browser-protocol/ux/strings/strings.json` | 1054, 1072, 1075, 1078, 1081, 1084, 1090, 1105, 1108, 1111, 1114, 1117, 1123, 1138, 1141, 1144, 1147, 1150, 1221, 1236, 1239, 1242, 1245, 1248, 1254, 1265, 1269, 1272, 1275, 1278, 1281, 1320, 1340, 1343, 1346, 1349, 1352, 1791, 1800, 1803, 1806, 1809, 1812, 1815, 2284, 2297, 2300, 2303, 2306, 2309, 2478, 2492, 2513–2514, 2527, 2531, 2534, 2537, 2540, 2543, 2664, 2888, 3063, 3072, 3132, 3141, 3254, 3269, 3272, 3275, 3278, 3281, 3287, 3298, 3302, 3305, 3308, 3311, 3314, 3320, 3334, 3338, 3341, 3344, 3347, 3350, 3794, 4125, 4161, 4288, 4297, 4301, 4304, 4307, 4310, 4313, 4350, 4363, 4366, 4369, 4372, 4375, 4446–4447, 4462, 4465, 4468, 4471, 4474, 4525, 4546, 4557, 4560, 4563, 4566, 4569, 4583, 4589, 4633, 4645, 4648, 4651, 4654, 4657, 4663, 4671, 4674, 4677, 4680, 4683, 4686, 4692, 4703, 4706, 4709, 4712, 4715, 5062, 5077, 5080, 5083, 5086, 5089, 5128, 5143, 5146, 5149, 5152, 5155, 6450, 6464, 6467, 6470, 6473, 6476, 6554, 6568, 6571, 6574, 6577, 6580, 6685, 6700, 6703, 6706, 6709, 6712, 6816, 6831, 6834, 6837, 6840, 6843, 7283, 7286, 7289, 8031, 8221, 8233, 8236, 8239, 8242, 8245, 8517, 8532, 8535, 8538, 8541, 8544, 8583, 8598, 8601, 8604, 8607, 8610, 8891, 9018, 9033, 9036, 9039, 9042, 9045, 9266, 9642, 9645, 9648, 9651, 9654, 9928, 10686, 10701, 10704, 10707, 10710, 10713, 10719, 10731, 10734, 10737, 10740, 10743, 10947, 10965, 10968, 10971, 10974, 10977, 11027, 11223, 11238, 11241, 11244, 11247, 11250, 11256, 11271, 11274, 11277, 11280, 11283, 11388, 11403, 11406, 11409, 11412, 11415, 11522, 11537, 11540, 11543, 11546, 11549, 11658, 11675, 11678, 11681, 11684, 11687, 11728, 11743, 11746, 11749, 11752, 11755, 11900, 11917, 11920, 11923, 11926, 11929, 12175, 12181, 12190, 12193, 12196, 12199, 12202, 12613, 12628, 12631, 12634, 12637, 12640, 12952, 12963, 12966, 12969, 12972, 12975, 13050, 13134, 13146, 13149, 13152, 13155, 13158, 13232, 13259, 13261, 13270, 13273, 13276, 13279, 13282, 13288, 13290, 13299, 13302, 13305, 13308, 13311, 13317, 13319, 13328, 13331, 13334, 13337, 13340, 13346, 13348, 13357, 13360, 13363, 13366, 13369, 13377, 13406, 13590, 13602, 13605, 13608, 13611, 13614, 13620, 13632, 13635, 13638, 13641, 13644, 13743, 13755, 13758, 13761, 13764, 13767, 14148, 14160, 14163, 14166, 14169, 14172, 15528, 15540, 15543, 15546, 15549, 15552, 16818, 16830, 16833, 16836, 16839, 16842, 17781, 17790, 17793, 17796, 17799, 17802, 17805, 17820, 17841, 17853, 17856, 17859, 17862, 17865, 17871, 17879, 17882, 17885, 17888, 17891, 17894, 17900, 17908, 17911, 17914, 17917, 17920, 17923, 17929, 17939, 17942, 17945, 17948, 17951, 17954, 18076, 18088, 18091, 18094, 18097, 18100, 18136, 18145, 18148, 18151, 18154, 18157, 18160, 18166, 18178, 18181, 18184, 18187, 18190, 18256, 18268, 18271, 18274, 18277, 18280, 18736, 18747, 18750, 18753, 18756, 18759, 18925, 18937, 18940, 18943, 18946, 18949, 18955, 18967, 18970, 18973, 18976, 18979, 19043, 19050, 19054, 19057, 19060, 19063, 19066, 19311, 19478, 19485, 19489, 19492, 19495, 19498, 19501, 19507, 19514, 19518, 19521, 19524, 19527, 19530, 19847, 20795, 20826, 20857, 20886, 20908, 20921, 20924, 20927, 20930, 20933, 20939, 20952, 20955, 20958, 20961, 20964, 21946, 21958, 21961, 21964, 21967, 21970, 22006, 22018, 22021, 22024, 22027, 22030, 22036, 22051, 22054, 22057, 22060, 22063, 22099, 22111, 22114, 22117, 22120, 22123, 22129, 22141, 22144, 22147, 22150, 22153, 22159, 22171, 22174, 22177, 22180, 22183, 22189, 22201, 22204, 22207, 22210, 22213, 22219, 22231, 22234, 22237, 22240, 22243, 22249, 22261, 22264, 22267, 22270, 22273, 22279, 22291, 22294, 22297, 22300, 22303, 22309, 22324, 22327, 22330, 22333, 22336, 22473, 22485, 22488, 22491, 22494, 22497, 22563, 22575, 22578, 22581, 22584, 22587, 22592–22593, 22607, 22610, 22613, 22616, 22619, 22625, 22635, 22639, 22642, 22645, 22648, 22651, 22892, 23042, 23052, 23056, 23059, 23062, 23065, 23068, 23138, 23148, 23152, 23155, 23158, 23161, 23164, 23628, 23639, 23642, 23645, 23648, 23651, 23700, 23703, 23706, 23709, 23712, 23729, 23732, 23735, 23738, 23741, 23948, 23965, 23968, 23971, 23974, 23977, 24015, 24029, 24032, 24035, 24038, 24041, 24584, 24587, 24590, 24593, 24596, 24617, 24620, 24623, 24626, 24629, 24651, 24654, 24657, 24660, 24663, 24682, 24685, 24688, 24691, 24694, 24716, 24719, 24722, 24725, 24728, 24747, 24750, 24753, 24756, 24759, 25050, 25065, 25068, 25071, 25074, 25077, 25928, 26032, 26269, 26276, 26280, 26283, 26286, 26289, 26292, 26356, 26363, 26367, 26370, 26373, 26376, 26379, 26912, 26923, 26926, 26929, 26932, 26935, 27333, 27355, 27369, 27372, 27375, 27378, 27381, 27607, 27621, 27624, 27627, 27630, 27633, 27703, 27717, 27720, 27723, 27726, 27729, 27840, 28965, 28999, 29022, 29035, 29039, 29043, 29047, 29051, 29087, 29100, 29104, 29108, 29112, 29116, 29152, 29160, 29167, 29170, 29173, 29176, 29179, 29215, 29223, 29227, 29230, 29233, 29236, 29239, 29377, 29389, 29392, 29395, 29398, 29401, 29418, 29421, 29424, 29427, 29430, 29433, 29449–29451, 29453, 29457–29459, 29461, 29465–29467, 29469, 29473–29475, 29477, 29481–29483, 29485, 29489–29490, 29492, 29868, 29871, 29874, 29877, 29880, 29900, 29903, 29906, 29909, 29912, 29929, 29932, 29935, 29938, 29941, 29961, 29964, 29967, 29970, 29973, 30678, 30697, 30700, 30703, 30706, 30709, 31047, 31061, 31064, 31067, 31070, 31073, 31144, 31158, 31161, 31164, 31167, 31170, 31176, 31186, 31190, 31193, 31196, 31199, 31202, 31473, 31489, 31492, 31495, 31498, 31501, 31569, 31583, 31587, 31590, 31593, 31596, 31599, 31605, 31623, 31626, 31629, 31632, 31635, 31653, 31655, 31996, 32116, 32130, 32133, 32136, 32139, 32142, 32148, 32162, 32165, 32168, 32171, 32174, 32357, 32410, 32426, 32429, 32432, 32435, 32438, 32444, 32460, 32463, 32466, 32469, 32472, 32478, 32494, 32497, 32500, 32503, 32506, 33477, 33491, 33494, 33497, 33500, 33503, 33608, 33622, 33625, 33628, 33631, 33634, 33711, 34944–34945, 34959, 34962, 34965, 34968, 34971, 35214, 35236, 35250, 35253, 35256, 35259, 35262, 35280, 35404, 35458, 35472, 35475, 35478, 35481, 35484, 35502, 35690, 35704, 35880, 36532, 36546, 36549, 36552, 36555, 36558, 36955, 36972, 36975, 36978, 36981, 36984, 37064, 37322, 37336, 37339, 37342, 37345, 37348, 37364, 37386, 37396, 37400, 37403, 37406, 37409, 37412, 37430, 37652 |
| Repository | `.github/ISSUE_TEMPLATE/config.yml` | 4 |
| Repository | `.github/workflows/ci-images.yml` | 4 |
| Repository | `.github/workflows/screenshot-refresh.yml` | 1–2 |
| Repository | `CONTRIBUTING.md` | 4, 12, 303 |
| Repository | `README.md` | 24, 219 |
| Repository | `SECURITY.md` | 8 |
| Repository | `browser-extension/README.md` | 7 |
| Repository | `build-aux/arch/PKGBUILD` | 10, 21 |
| Repository | `build-aux/ci/ci-image.sh` | 30, 139 |
| Repository | `build-aux/ci/green_main.py` | 372 |
| Repository | `build-aux/ci/measure_ci.py` | 41 |
| Repository | `build-aux/container.sh` | 46 |
| Repository | `build-aux/generate-brand-tokens.py` | 41, 66, 102, 129 |
| Repository | `build-aux/rpm/zirmeto.spec` | 13 |
| Repository | `data/io.codemyriad.Zirmeto.metainfo.xml.in` | 37–40, 78, 82 |
| Repository | `data/zirmeto.1` | 21 |
| Repository | `debian/control` | 25–27 |
| Repository | `debian/copyright` | 4, 31, 33, 39 |
| Repository | `docs/README.md` | 7 |
| Repository | `docs/archive/ci-d82-two-cuts-20261111.md` | 13 |
| Repository | `docs/archive/ci-main-test-timings-20261111.md` | 22–31 |
| Repository | `docs/archive/ci/before-orchestrator-pr53.json` | 11, 31, 51, 71, 91 |
| Repository | `docs/archive/ci/before-pr51.json` | 11, 31, 51, 71 |
| Repository | `docs/archive/ci/engine-baseline-pr50.json` | 11, 19, 27, 35, 43 |
| Repository | `docs/archive/d52-review-requests.md` | 64 |
| Repository | `docs/archive/parity-audit-20261111.md` | 15–16 |
| Repository | `docs/ci.md` | 299 |
| Repository | `docs/cohere-final-results.md` | 20 |
| Repository | `docs/cohere-final.md` | 5 |
| Repository | `docs/exact-transcript.md` | 31 |
| Repository | `docs/local-summary.md` | 19, 52 |
| Repository | `po/en.po` | 4 |
| Repository | `po/es.po` | 4 |
| Repository | `po/fr.po` | 4 |
| Repository | `po/it.po` | 4 |
| Repository | `po/pt_BR.po` | 4 |
| Repository | `po/pt_PT.po` | 4 |
| Repository | `src/tokens.css` | 2 |
| Repository | `src/zirmeto/_brand_tokens.py` | 2 |
| Repository | `src/zirmeto/import_types.py` | 17 |
| Repository | `src/zirmeto/main.py` | 2374 |
| Repository | `src/zirmeto/portable.py` | 67 |
| Repository | `tests/dc/README.md` | 68 |
| Repository | `tests/parakeet/UPSTREAM.json` | 26 |
| Repository | `tests/test_base_mirror.py` | 19 |
| Repository | `tests/test_ci_hygiene.py` | 217–218, 405, 452, 1810 |
| Repository | `tests/test_ci_orchestrator.py` | 176, 195, 589, 594, 609, 623, 633, 646, 652–653, 655, 672, 706, 711, 726, 747 |
| Repository | `tests/test_ci_release.py` | 180, 187 |
| Repository | `tests/test_daily_test_release.py` | 126, 420, 436, 471, 513, 611, 621, 627, 632, 749, 783, 796, 896, 1315 |
| Repository | `tests/test_draft_titles.py` | 28 |
| Repository | `tests/test_import_types.py` | 40 |
| Repository | `tests/test_local_summary.py` | 18 |
| Repository | `tests/test_pr_shots.py` | 227, 275, 294, 298, 329, 339, 350, 363, 373, 392, 410, 467, 533, 565, 584, 599 |
| Repository | `tests/test_screenshot_refresh.py` | 21, 68 |
| Repository | `tests/test_tokens.py` | 25, 116 |
| Repository | `tests/test_ux_refresh.py` | 76 |
| Repository | `tests/ui/library.py` | 455 |
| Storage | `.github/workflows/recording.yml` | 111, 177 |
| Storage | `README.md` | 211 |
| Storage | `build-aux/flatpak/io.codemyriad.Zirmeto.Devel.json` | 16–17 |
| Storage | `build-aux/flatpak/io.codemyriad.Zirmeto.json` | 16–17 |
| Storage | `src/zirmeto/browser_service.py` | 203 |
| Storage | `src/zirmeto/identity.py` | 14 |
| Storage | `src/zirmeto/library_v2/finalize.py` | 7 |
| Storage | `src/zirmeto/library_v2/journal.py` | 4–5, 70, 108, 344 |
| Storage | `src/zirmeto/library_v2/publish.py` | 288, 311 |
| Storage | `src/zirmeto/library_v2/trash.py` | 2, 10, 13, 47–48, 199 |
| Storage | `src/zirmeto/meeting_trash.py` | 5 |
| Storage | `src/zirmeto/model_download.py` | 79 |
| Storage | `src/zirmeto/model_manifest.py` | 15–16 |
| Storage | `src/zirmeto/settings_map.py` | 20, 22–24, 28 |
| Storage | `src/zirmeto/stars.py` | 5, 11 |
| Storage | `src/zirmeto/storage_compat.py` | 4–10 |
| Storage | `tests/build-refresh/journey.py` | 215 |
| Storage | `tests/desktop/indicator.py` | 225 |
| Storage | `tests/desktop/windowless.py` | 532 |
| Storage | `tests/flatpak/companion_bridge.py` | 292, 418 |
| Storage | `tests/flatpak/library_persistence.py` | 46–47 |
| Storage | `tests/flatpak/trash.py` | 5, 79, 92, 115 |
| Storage | `tests/recording/live-folder.mjs` | 166 |
| Storage | `tests/test_ci_hygiene.py` | 135 |
| Storage | `tests/test_diarization_prestage.py` | 1032 |
| Storage | `tests/test_flatpak_bridge.py` | 257–258 |
| Storage | `tests/test_identity.py` | 20, 29, 88, 110 |
| Storage | `tests/test_library_location.py` | 41, 155, 187, 340, 344, 346–347, 392 |
| Storage | `tests/test_library_move.py` | 81, 99, 153 |
| Storage | `tests/test_library_publication.py` | 55, 127 |
| Storage | `tests/test_library_published_files.py` | 29, 41, 67 |
| Storage | `tests/test_library_published_move.py` | 48, 51, 119–121, 149, 282, 361 |
| Storage | `tests/test_library_published_trash.py` | 58, 75, 131, 185, 207, 233, 236, 266, 302 |
| Storage | `tests/test_library_recovery.py` | 437, 510 |
| Storage | `tests/test_library_v2_crash.py` | 231 |
| Storage | `tests/test_library_v2_finalize.py` | 345, 483 |
| Storage | `tests/test_library_v2_guards.py` | 44 |
| Storage | `tests/test_library_v2_review.py` | 146, 161, 197, 472, 506 |
| Storage | `tests/test_library_v2_trash_vectors.py` | 28, 66, 198, 262, 283, 333, 350, 367, 375, 383, 397 |
| Storage | `tests/test_meeting_trash.py` | 4, 75, 83, 92, 154 |
| Storage | `tests/test_model_download.py` | 795, 808, 817–818 |
| Storage | `tests/test_publication_state.py` | 16, 67 |
| Storage | `tests/test_recording_details.py` | 176 |
| Storage | `tests/test_recording_teardown.py` | 38 |
| Storage | `tests/test_settings_map.py` | 312, 326, 331, 336–338, 349–350, 354 |
| Storage | `tests/test_stars.py` | 17, 30–31, 89, 91, 154 |
| Storage | `tests/test_voice_application.py` | 351, 386 |
| Storage | `tests/test_zip_export.py` | 645, 650 |
| Storage | `tests/ui/library-move.py` | 181, 199 |
| Storage | `tests/ui/starring.py` | 74 |
| Storage | `tests/ui/trash.py` | 285, 354, 440 |
| Upgrade | `NEWS` | 137–138 |
| Upgrade | `README.md` | 60 |
| Upgrade | `build-aux/arch/PKGBUILD` | 15–17 |
| Upgrade | `build-aux/ci/package_migration.py` | 22, 24, 26–27, 49–50, 52–54, 70, 74, 82, 87–88, 93, 96, 178, 180–181, 192, 206 |
| Upgrade | `build-aux/rpm/zirmeto.spec` | 8–10, 260 |
| Upgrade | `build-aux/smoke-installed.py` | 115–117 |
| Upgrade | `data/io.codemyriad.Zirmeto.metainfo.xml.in` | 125 |
| Upgrade | `debian/changelog` | 26 |
| Upgrade | `debian/control` | 31–34 |
