# Zirmeto browser recording protocol

Zirmeto records online meetings with each participant on their own audio track. The only
place where those tracks still exist separately is inside the browser: once the audio
reaches the speakers it is one mix, and the operating system cannot tell who said what.
So the recording has to start in the browser. Separation still depends on the sources the
meeting exposes: a mixed receiver remains mixed, and a track is not a verified participant.

This repository is the code that does that, shared between
[Zirmeto for GNOME](https://github.com/codemyriad/cassini-gnome) and
[Zirmeto for Mac](https://github.com/codemyriad/cassini-mac) (Windows later). Each app has
its own native recorder, written in Python and Swift respectively. What they have in common
is the browser side, and the agreement on how browser and recorder talk to each other. That
common part lives here, so there is one copy of it instead of two drifting ones.

## how it works

* `extension/` is a Chromium extension (Manifest V3). On a meeting page it hooks
  `RTCPeerConnection` early, finds the audio tracks the page sends and receives, and
  turns each one into timestamped PCM with an `AudioWorklet`. When the page hides its
  tracks, the user can explicitly record tab playback through
  [`chrome.tabCapture`](https://developer.chrome.com/docs/extensions/reference/api/tabCapture).
* The extension streams that audio to a small local program through
  [Chrome native messaging](https://developer.chrome.com/docs/extensions/develop/concepts/native-messaging)
  (length-prefixed JSON on stdin/stdout, nothing on the network). Each app ships its own
  such program; both answer to the name `io.codemyriad.zirmeto`.
* `SPEC.md` is the contract between the two: the messages, their types and limits, how
  timestamps and gaps are handled, and the on-disk result (a folder with one WAV per source
  and a `session.json`). `schemas/` holds the same thing as JSON Schema.
* `conformance/` keeps the two implementations honest. `vectors.json` is a list of raw
  request sequences with the responses and files each one must produce; `run.py` pipes
  them into any host executable. A host that passes the vectors works with the extension.
  Error messages are deliberately not part of the contract, only error codes.
* `scenarios/` has the audio helpers the browser tests in both apps share (tone
  generation and spectral power checks), so a test that proves "the 880 Hz source
  did not bleed into the 440 Hz one" reads the same on both platforms. It also holds
  the shared test 2 driver (`live-folder.mjs`, with `folder-clock.mjs`,
  `native-launcher.mjs` and `control-relay.mjs`), which each app runs against its real writer; see TESTING.md.

A few things that are easy to get wrong, and that the spec and vectors pin down: a track is
a source, not a person (Google Meet, for one, multiplexes speakers over three receiver
slots); timestamps come from the audio render clock, not from when a message arrived;
a recording that gets interrupted must still leave playable files behind.

## repository layout

| Path | What it is |
|---|---|
| `SPEC.md` | Recording wire protocol and on-disk session contract (changelog inside). |
| `SPEC-CONTROL.md` | App/browser control host (`io.codemyriad.zirmeto.control`) contract. |
| `TESTING.md` | Test layers, what each proves, and how to run them. |
| `schemas/` | JSON Schema for requests, responses, sessions, control and platform topologies. |
| `extension/` | The Chromium MV3 extension; `extension/tests/` holds its Node unit tests. |
| `conformance/` | Host vectors and runners (`run.py`, `control/run.py`), shared oracles and fixtures. |
| `conformance/calls/` | `calls-v2` (D-1441): built-in meeting-site list, call signal and app policy vectors with their oracles. |
| `scenarios/` | Shared browser-test drivers and audio helpers the apps import. |
| `tests/` | Python unit tests (`python3 -m unittest discover -s tests`) and Chromium/Playwright checks (`npm test`). |
| `products/` | Manual live-product checklists (Teams, Zoom, Meet) and result template. |
| `proofs/` | Archived reproduction evidence for specific fixes (diagnostic only, not a CI gate). |
| `docs/history/` | Superseded design proposals kept for context; never controlling. |
| `ux/` | Vendored shared UX files pinned by `ux/UPSTREAM.json`; edit them in shared UX, not here. |
| `tools/brand-tokens.py` | Regenerates `extension/brand-tokens.css` from `ux/brand/tokens.json`. |
| `verify.py`, `vendor.py`, `refresh-hashes.py`, `SHA256SUMS` | Vendoring: snapshot checksums and the pinned-commit proof apps verify. |

Contributors and coding agents start with [AGENTS.md](AGENTS.md).

## how the apps use it

Each app vendors this repository at a pinned commit under `browser-protocol/` and keeps its
installed extension byte-identical to `extension/`. `verify.py` checks that:

```sh
python3 browser-protocol/verify.py --pinned BrowserExtension     # Mac
python3 browser-protocol/verify.py --pinned browser-extension    # GNOME
```

Install the test-only Python dependencies, then run the request/output vectors against a host:

```sh
python3 -m pip install -r requirements-test.txt
python3 conformance/run.py /absolute/path/to/native-host
```

The host must speak native-messaging stdio and answer `start` with the folder it created.
Every case runs the host with a fresh private Library: the runner sets `ZIRMETO_LIBRARY_DIR`
to a new temporary folder (and HOME/XDG directories beside it). Hosts MUST honour that
test-only override when it is set, also when they normally resolve the Library from the
system user record, where HOME cannot redirect them. Products never set it. A host that
answers `start` with a folder outside that Library stops the whole run, and the stray
folder is reported, not deleted. The runner removes only folders it caused to exist; on
failure it keeps them and prints their paths. The unit tests for the extension's worklet and clock calibration are plain
Node:

```sh
node --test extension/tests/*.test.cjs
```

Browser-level tests cover real Chromium, WebRTC, native messaging, and a required
real Nextcloud Talk stack. Apps additionally test their platform-specific native
recorders and devices. `TESTING.md` describes the layers and what each one does and does not
prove.

## updating a vendored copy

After staging upstream edits, `python3 refresh-hashes.py` refreshes SHA256SUMS. Validation,
commit and push happen before either app updates. From this clone:

```sh
python3 vendor.py FULL_COMMIT_SHA /path/to/app/browser-protocol /path/to/app/BrowserExtension
```

GNOME's installed path is `browser-extension`. The vendor tool records PINNED_COMMIT and
UPSTREAM_COMMIT, the raw upstream Git commit object. `verify.py --pinned` reconstructs the
commit SHA and full Git tree from the vendored files, including SHA256SUMS. No private-repo
network credentials are needed in app CI. A changed pin or a locally edited file plus an
updated checksum fails this check. The proof files are app metadata, not upstream sources.

The Mac repository owns the approved DrMeyers native runner for manual/nightly jobs only.
Runner registration and synthetic fixtures do not grant macOS audio consent or replace
hardware validation. Live product testing is manual and requires test accounts.

The runner validates complete response/session schemas, derives track metadata and exact PCM
(including gap silence) from accepted requests, checks WAV fmt/sample bytes and returned paths,
and requires error termination without waiting for EOF. Corrupt-host negative tests are a
mandatory CI gate. Vector counts alone from older snapshots are framing smoke evidence.

The shared `npm test` also loads the extension and kills its worker after five seconds of
saved generated audio, in Separate tracks and Whole tab modes. It checks retained tone,
interruption/path, cleared badge and closed offscreen capture. CI uses an isolated PulseAudio
null sink and a small checked-in browser-test writer (not either production recorder).
Either app runs the same adapter against its real host with
`ZIRMETO_NATIVE_HOST=/absolute/executable ZIRMETO_TEST_EXTENSION=/absolute/extension node tests/worker-recovery.mjs`.
`ZIRMETO_WORKER_TEST_MODES=tracks` runs the device-independent portion; Whole tab needs an
output device and stays on DrMeyers rather than hosted macOS. The Mac loaded-extension and
tab adapters also call `scenarios/worker-recovery.mjs`; GNOME adopts this adapter with its pin.

App/browser management is a separate persistent host, `io.codemyriad.zirmeto.control`;
see [SPEC-CONTROL.md](SPEC-CONTROL.md). Its desktop-free VM corpus is
`node conformance/control/run-extension.cjs`; a real control-host test launcher can run
`python3 conformance/control/run.py /absolute/host-launcher` against isolated test IPC.
The service-start budget runs through
`python3 conformance/control/run-service-budget.py /absolute/host-launcher`.
The shared page hook and relay report source counts and call state without
recording audio. The worker obtains tab titles and URLs from Chrome.

## changing things

Changes to the protocol, the schemas, the vectors or the extension land here first, with a
vector for any new rule. Then each app bumps its pinned commit. A host change that makes a
vector fail is a protocol change, not a bug fix, and gets discussed as one. The wire
version stays at 1 as long as additions are optional and old hosts keep working; `SPEC.md`
has the changelog.

Most of this code was written by coding agents (one per app, plus a reviewer), steered and
read by a human but not proof-read line by line. The vectors and the browser tests are the
evidence that it works; a gap in them is a bug worth reporting.

## Recording spec, native sessions and browser targets

[SPEC.md](SPEC.md) keeps wire and session version 1. The v1.2 draft adds optional
`labelSource` provenance for browser tracks and discovered sources. Both native
hosts must adopt the matching vectors before rollout.

The native session format introduced in v1.1 uses the same
one-WAV-per-source folder: `source: "macos"` and `source: "gnome"`, with microphone and
system/application audio kept separate. `conformance/native-session/` contains complete
synthetic WAV files and both native manifest variants, checked by
`python3 conformance/check-native-fixture.py`.

Chromium is the current target, with Chrome 116 as the minimum. Product priorities are Teams
web, Zoom web, then Meet. `products/` contains account-based manual checklists and a result
template. `tests/product-topologies.mjs` tests controlled mixed-receiver, PC-free and
switching-slot models; their results do not establish live product/version compatibility.
Playwright is pinned to 1.61.1. `npm ci`, `npx playwright install chromium`, and `npm test`
run the unit/topology checks. Firefox and Flatpak remain future work.

## Call detection and recording

The extension loads its hook on [built-in meeting sites](extension/meeting-origins.json)
and sites enabled with **Detect calls on this site**. On a connected WebRTC peer,
a live remote audio track starts a call even if you join muted. Silence and mute
do not end it. Closing all peers for two seconds, replacing the top document or
closing the tab ends the call. The app decides whether to record automatically.

An app configures `calls-v2` on the control connection. The extension sends
`callStarted` and `callEnded` before the corresponding `meetings` snapshot.
After reconnect the app reconciles from the snapshot. Older apps still get
`sourceCount` and `heard`, but the companion no longer advertises
`call-signals-v1` or `verified-auto-admission-v1`. See
[Simple call signals](SPEC-CONTROL.md#simple-call-signals-calls-v2-d-1441)
for site scope, event fields and app policy.

## Browser compatibility

The companion targets desktop Chromium 116 or later and requires the native hosts shipped
by Zirmeto for GNOME or Mac. Each Chromium distribution needs its own native-host
registration for [all four D124 names](SPEC-CONTROL.md#d124-host-migration).
Install the same signed identity on both desktops. Remove the GNOME overlay when
repinning the unmodified extension and protocol together. Sandboxed browsers also need a working native-messaging bridge to the app.
A working extension popup alone cannot confirm either connection. Firefox and Safari
would require separate browser integrations.

For calls implemented entirely with WebAudio or WASM, open the popup on the call tab
and choose **Record the whole tab instead**. This records the stereo playback, including
any alerts played by the tab. A microphone that the tab does not play back is excluded.
A call in an eligible child frame can supply the tab's call signal when the
top frame has no call.

## browser companion popup

The popup asks the worker for `status` with the active `tabId`. Opening it or
pressing **Check again** adds `fresh: true` to connect eligible frames and read
the Talk roster. A `changed` notice triggers a cached status read. A ready hook
can have no call. Neither a call nor a listed name confirms saved audio.

For separate tracks, **Start recording** and **Stop recording** send a
`recordRequest` to the worker. The app answers with `recordRequestResult`
and controls capture through its own `command`. A `calls-v2` connection needs
no separate opt-in. Older apps opt in with `recordRequests` under
`popup-record-v1`. Acceptance leaves the popup waiting for capture state or
command completion for up to ten seconds.

**Record the whole tab instead** sends `start` with `mode: "tab"` directly to
the worker. Its `stop` also goes directly to the worker, even if the app link
drops. With `whole-tab-service-v1` configured, the app manages this independent
capture. Otherwise the standalone native host records it.

Copied diagnostics exclude URLs, titles, identifiers, paths, names and media.
The packaged-file self-check is diagnostic only. Run `node tests/popup.mjs`
for isolated Chromium interactions and
`node --test extension/tests/popup-{state,record}.test.cjs` for status mapping
and request handling.

### brand and shared copy (D-976)

The popup header shows the D-1559 Pinecone (`icons/icon-32.svg`, 26 px) beside the
Zirmeto wordmark (shared UX L-04, L-15). Every colour is a shared UX brand
role: `extension/brand-tokens.css` is generated from the vendored
`ux/brand/tokens.json` by `python3 tools/brand-tokens.py --write`, light on
`:root` and dark under `prefers-color-scheme: dark`; the popup holds no colour
literal. Start and Stop use the Record red (L-20), secondary buttons ink at 10%
(L-54).

The extension ships an English manifest and popup. The popup uses three
English strings verbatim from the shared catalog.

| Popup text | shared UX key |
| --- | --- |
| Browser companion | `settings.tab.browserCompanion` |
| Detect calls on this site | `companion.detectCallsOnSite` |
| Recordings are still saved on this computer, in your Zirmeto Library. Nothing is uploaded. | `companion.privacy.folder` with a generic Library label (the extension cannot know the selected path) |

The catalog shares the UX pin below. The alignment tests also check that each entry has translations for Italian,
French, Spanish, Brazilian Portuguese and European Portuguese in the catalog.

`ux/UPSTREAM.json` pins the vendored shared UX files (tokens, `saturn-nav.svg`,
`ux/strings/strings.json`) by commit and SHA-256. Never edit them here: change
shared UX, copy the files at the new commit, update the pin, regenerate the CSS,
and run `python3 -m unittest tests.test_brand_alignment`.

## Licence

Copyright © 2026 Codemyriad OÜ and contributors.

This repository (the protocol, the browser extension and the conformance files) is free software under the GNU General Public License, version 3 or later
(`GPL-3.0-or-later`); see [LICENSE](LICENSE). Zirmeto for GNOME and Zirmeto for Mac, which vendor
these files, use the same licence.
