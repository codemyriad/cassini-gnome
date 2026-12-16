# Linux identity migration audit

Refs D-1320 · Seat local-codex

The table indexes each matching source line, including repeated occurrences on that line. The audit itself is migration documentation. Silvio owns the desktop changes. Keep this receipt with the PR.

| Group | Reason and removal trigger |
|---|---|
| Protocol | Upstream Git tree, compatibility fixtures and audit at b65b2a12e53fcd535ef04e2b6c56a6c1e000292f. Refresh only through a shared repin. |
| Browser | Legacy native host aliases, session keys and in-page hooks preserve pairing, active sessions and communication with open tabs. Retire only after compatible clients and tabs have migrated. |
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
| Browser | `browser-extension/app-control.js` | 4 |
| Browser | `browser-extension/background.js` | 6–8, 351 |
| Browser | `browser-extension/install-host.py` | 60, 66 |
| Browser | `browser-extension/page-hook.js` | 6, 580, 587, 593, 862–863 |
| Browser | `browser-extension/relay.js` | 4, 58, 68, 144 |
| Browser | `browser-extension/tests/relay-readiness.test.cjs` | 37, 69, 74 |
| Browser | `browser-extension/tests/support/session-keys.cjs` | 2 |
| Browser | `src/zirmeto/companion.py` | 19 |
| Browser | `tests/browser-setup/installed.mjs` | 28 |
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
| Protocol | `browser-protocol/.github/workflows/ci.yml` | 126, 134, 142–143, 189, 195, 197, 199, 227 |
| Protocol | `browser-protocol/AGENTS.md` | 6 |
| Protocol | `browser-protocol/README.md` | 10–11 |
| Protocol | `browser-protocol/SPEC-CONTROL.md` | 21, 445, 1041 |
| Protocol | `browser-protocol/SPEC.md` | 34, 42 |
| Protocol | `browser-protocol/TESTING.md` | 38, 240 |
| Protocol | `browser-protocol/conformance/control/host-names.json` | 3 |
| Protocol | `browser-protocol/conformance/live-folder/README.md` | 111 |
| Protocol | `browser-protocol/conformance/live-folder/scenario.json` | 61 |
| Protocol | `browser-protocol/conformance/session-events/ORIGIN.md` | 3 |
| Protocol | `browser-protocol/docs/identity-audit.md` | 3, 18–21, 36–38, 40, 51, 56 |
| Protocol | `browser-protocol/extension/app-control.js` | 4 |
| Protocol | `browser-protocol/extension/background.js` | 6–8, 351 |
| Protocol | `browser-protocol/extension/page-hook.js` | 6, 580, 587, 593, 862–863 |
| Protocol | `browser-protocol/extension/relay.js` | 4, 58, 68, 144 |
| Protocol | `browser-protocol/extension/tests/relay-readiness.test.cjs` | 37, 69, 74 |
| Protocol | `browser-protocol/extension/tests/support/session-keys.cjs` | 2 |
| Protocol | `browser-protocol/proofs/native-relay-events/README.md` | 4 |
| Protocol | `browser-protocol/scenarios/live-folder.mjs` | 232 |
| Protocol | `browser-protocol/scenarios/nextcloud-talk.mjs` | 82 |
| Protocol | `browser-protocol/tests/call-generation.mjs` | 53 |
| Protocol | `browser-protocol/tests/challenge-frames.mjs` | 75, 103 |
| Protocol | `browser-protocol/tests/extension-reload.mjs` | 215–218, 236, 243 |
| Protocol | `browser-protocol/tests/meeting-site-scope.mjs` | 38, 49, 63, 74, 77 |
| Protocol | `browser-protocol/tests/nextcloud-app-cache.patch` | 30 |
| Protocol | `browser-protocol/tests/nextcloud-popup-open.mjs` | 42 |
| Protocol | `browser-protocol/tests/platform-topology-replay.mjs` | 1068, 1233 |
| Protocol | `browser-protocol/tests/product-topologies.mjs` | 44 |
| Protocol | `browser-protocol/tests/rtc-evidence-observations.mjs` | 226, 235 |
| Protocol | `browser-protocol/tests/rtc-evidence-pipelines.mjs` | 110 |
| Protocol | `browser-protocol/tests/test_brand_alignment.py` | 88 |
| Protocol | `browser-protocol/tests/webaudio-capture.mjs` | 111, 133 |
| Protocol | `browser-protocol/ux/UPSTREAM.json` | 2 |
| Protocol | `browser-protocol/ux/brand/tokens.json` | 2, 4 |
| Protocol | `browser-protocol/ux/strings/strings.json` | 2514, 2528, 2549, 4197, 4482, 4707, 19883, 22628, 22671, 29001, 29035, 35013, 35571, 35759, 35773 |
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
| Repository | `tests/ui/library.py` | 465 |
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
| Storage | `tests/ui/library.py` | 63 |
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
