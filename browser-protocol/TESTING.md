# Layered recording checks

1. Portable raw-JSON stdio vectors in conformance/, against both executable hosts. Each case
   gets a private `ZIRMETO_LIBRARY_DIR`; a host that writes elsewhere stops the run
   (tests/test_library_isolation.py guards the real user Library). Includes
   null/type/lexical-number rules, nonfinite input, sequence, silence gaps, EOF, errors and WAV
   finalization. Swift additionally tests malformed/truncated/oversize native framing directly.
2. Portable extension worklet/clock/buffering unit tests (extension/tests/*.test.cjs).
3. Browser scenarios use pinned Playwright 1.61.1, Chromium 149.0.7827.55. The shared tone
   primitives are in scenarios/; Mac adapters are BrowserExtension/tests/*.mjs. Distinct
   440/880 Hz peers and 660 Hz replacement verify spectral separation (<1% power bleed),
   persisted-sample mute, shared timeline (<400 ms), sender detach/restore, 3-second host
   SIGSTOP, 35-second idle/explicit worker termination, iframe capture, navigation and real
   stereo tabCapture/offscreen cleanup. Legacy idle/stall/mute stimuli still include fixed
   waits tracked by D88. Converted checks use frame counts, protocol/device events or virtual
   time; timeouts only guard hangs. Readiness/finalization use observed states and recorded frame counts.
4. Native Swift sink uses injectable writer and synthetic AVAudioPCMBuffers: one hour ±50 ppm,
   per-source bounded stalls/tail silence, quantization/NaN, planar/interleaved 1/2/4 channels,
   format change, failure once and late callbacks. Loader tests include GNOME timestamps,
   corrupt/empty metadata, stale frame counts, and escaping symlinks.
5. Hardware-native validation is an explicit manual gate. On Mac run
   scripts/check-native-recording.sh after real system-audio permission is granted. The
   sink-only variant does not establish CoreAudio/TCC/device compatibility. Microphone testing
   needs an actual input device. CI builds the app but cannot grant privacy consent.

Hosted Mac CI runs the contract, native writer/loader and WebRTC/media scenarios on macos-15 /
Xcode 16.4 and builds the signed app with its bundled host. Real tabCapture runs on DrMeyers:
hosted macOS has an absent/intermittent Null Audio Device and is not a reliable rendered-tab
audio gate (https://github.com/actions/runner-images/issues/13668). The native workflow is
manual/nightly only. Its sink-only mode also runs tabCapture; full mode additionally attempts
the consent-dependent CoreAudio tap. Local validation uses macOS 27 / Xcode 27.
Failures preserve generated audio/metadata and logs as CI artifacts. No real conversations
or microphones are used in unattended tests.

GNOME has separate real user-gesture/Xvfb, PulseAudio/PipeWire, GTK and Talk harnesses. Their
results are not Mac hardware evidence. A fully merged browser
scenario driver, MLS time-code/Talk HPB fixtures, cross-browser minimum-version runs, and
nightly soaks remain explicit migration work, not implied by a green vector suite. The canonical upstream is codemyriad/cassini-browser-protocol; the Mac app owns its approved
manual/nightly DrMeyers runner. Neither runner setup nor a synthetic fixture grants TCC consent.

SPEC v1.1 adds checked-in macOS/GNOME native-session WAV fixtures, offline Git pin-verification
regressions, and controlled Teams mixed-receiver / Zoom PC-free / Meet switching-slot browser
models. Product account/version observations remain manual in products/results/.


The independent-session capability adds `tests/independent-sessions.mjs`: two
real Chromium WebRTC calls, separate native host connections and folders, both
tabs muted and an explicitly private Pulse sink muted. It checks two isolated
tones, media-clone deduplication, and one meeting continuing after the other's
Stop. It requires ZIRMETO_ISOLATED_AUDIO=1 and validates the private Pulse socket
and sink before mutating them; it refuses to run against a desktop sound server.
Use the GNOME private recording harness locally. Hosted CI starts its own server.
Every test that un-mutes Chromium (`ignoreDefaultArgs: ['--mute-audio']`: `independent-sessions`, `worker-recovery`,
`bfcache`) plays real tones and calls `requirePrivateAudio()` (`tests/support/private-audio.mjs`): it refuses to run
without `ZIRMETO_ISOLATED_AUDIO=1` and a private Pulse socket, so it can never reach the desktop sound server.
`tests/test_audio_isolation.py` fails if any test un-mutes the browser without that guard. Locally, run them under `tests/private-audio.sh` (a private PulseAudio server with a null sink on its own socket;
`tests/private-audio.sh --fetch` once unpacks the `pulseaudio` .deb into `~/.cache`, installing nothing and leaving a PipeWire desktop untouched),
for example `npm run test:audible`; `npm test` already wraps `worker-recovery` and `bfcache` that way.
The default audio writer/control bridge are test fixtures, not product hosts.
ZIRMETO_NATIVE_HOST and ZIRMETO_CONTROL_NATIVE_HOST select actual app adapters;
ZIRMETO_TEST_EXTENSION and PLAYWRIGHT_MODULE select a pinned installed extension
and local Playwright. The generated launchers force all output into the private
fixture Library. Failure artifacts keep recent control events and manifests.

S-6 adds `conformance/session-events/`, copied unchanged from the coordination
fixtures with their origin recorded. `python3 conformance/check-session-events.py`
checks the schema, finite/ordered event times, the source-ID UTF-8 byte bound,
hand-written reader expectations and generated sparse WAV timelines. Unit tests
cover legacy/null annotations, unknown event types/fields, selection bounds and
the 1000-event cap. Neither schema validation nor these silent files prove a
writer's atomic event/track checkpoint: both apps must test crash/failure at
their real writer boundary and read these same fixtures independently.


D33 adds14 literal monotonic lifecycle vectors, checked by
`python3 conformance/check-call-lifecycle.py` and adopted unchanged by both apps.
D-1417 adds whole-tab lifecycle vectors (`conformance/control/whole-tab-lifecycle-vectors.json`,
same checker): a `mode:"tab"` capture never stops for zero sources, a hang-up or a missing page,
never falls back, and ends only on a closed tab or transport. `tests/test_whole_tab_lifecycle.py`
shows the D33 and D52 call oracles fail them, and `extension/tests/whole-tab-service.test.cjs`
checks the popup's whole-tab Start is independent with the microphone off only for an app that configured
`whole-tab-service-v1` (otherwise, and with Zirmeto closed, it stays the direct native capture), and ends as
`pageGone` (another address, a hash-route change, or either right after an in-page call change)
or `tabClosed`, never as a loss, while an identical-address reload keeps recording. Closing the tab also ends the
captured track in the offscreen document; the unit cases deliver that `ended` mid-drain, before `tabs.onRemoved` on a
still-listed tab, and after the browser dropped the tab, and a still-open tab's ended track stays a loss.
`tests/whole-tab-close.mjs` repeats the close with real Chromium tabCapture, the real offscreen document and the fixture
writer, in the browser's own order and with `ended` forced first over CDP, and checks the native Stop is `tabClosed`
with no `failureReason` and no failed tab source. The unit cases also return `pageState` to `present` on the browser's
load completion after a reload of an unhooked page and at the next capture after a navigation, and keep a late offscreen
error or ended track from ending a concurrent call recording or turning a draining Stop into a loss. The vectors'
`admission` cases give the broker rule for the requestId-less `mode:"tab"` start (opt-in, microphone and captureLocal
false, never claiming a pending ask, tab tracks only), checked by the same checker with mutants in
`tests/test_whole_tab_lifecycle.py`. Neither proves an app's live spectrogram or timers.
The actual loaded-extension independent-session test also reloads a live call,
checks the original native connection/capture ID/folder and renewed PCM, closes
another tab, and verifies explicit terminal reasons through the fixture writer.
The fake-control driver does not prove desktop fallback or2s/120s real app timers;
those require the desktop's own adoption tests. Unit cases keep legacy loss behavior,
late old-document events, subframe bounds and invalid Stop side effects covered.

## D52 multi-stream wave 1

`python3 -m unittest discover -s tests -p "test_*.py"` checks the hand-written
lifecycle, outcome and half-open ownership vectors, actual generated public-speech
WAVs, per-source refusals, UTF-8 identity bounds and schema/pinning integrity.
The corpus v2 tests (`test_multistream_corpus.py`, `test_corpus_oracles.py`) run
`shape()`, with one assert per requirement and the thresholds read from
`corpus.json` `constants`. At least one data mutation per requirement must fail
with that requirement's message. The hand-written `expected` literals are checked
against `ownership.py`, `gaps.py` and `floor.py`. Patching `gaps.presence`,
`floor.span` or `floor.person` must make that same check fail; the floor rules the
corpus cannot show (gap masking over non-zero samples, mean removal) have mutants
that must fail synthetic checks. The stored WAVs are checked for every expected
bleed (target minus its own carrier), the three-voice residue, byte-identical D49
and seam overlaps for the pairs `shape()` finds, the noise bed, the floors, and the
pinned digests. Only the schema check needs jsonschema; the rest of the guard runs
on a bare `/usr/bin/python3`.

`test_fallback_corpus.py` holds the D63 vectors. It checks the per-track and pooled
active-seconds bands, the fallback windows and the per-person fallback against
`activity.py` on the stored WAVs, `fallback.json` against `activity.decide()`, and the
turn and word keep/drop cases in `corpus.json` and `writedown.json` against
`writedown.py`. A guard requires a person who falls back only when pooled; each guard
message has a failing data mutation, and code mutants of both oracles must fail the
same literals or, for rules the corpus cannot show, synthetic checks.

`npm test` includes injected-clock retry/long-suspension cases and real Chromium
pre-join, source-switch, call-generation, worker-recovery and independent-session
cases. A receiver switch waits for the actual replacement waveform with unchanged
sample, power and bleed thresholds. Call-generation tests reuse a receiver,
exclude late old peers, and preserve intentional `callChanged` retirement.
Run only with a private audio server. Network-isolated containers need a private
bridge with a route for ICE, not a desktop audio/bus/home mount.

## D58 classified refusals

`conformance/refusals/` holds the injected-refusal writer cases, the wire cases for
`ok:false` result codes and the Details reader lines, with an independent oracle.
`tests/test_refusals.py` checks the oracle against every case, mutates it to prove each
R79 guard fails a case, and validates every expected list against the session schema.
CI cannot produce a real TCC or device denial: each app injects the refusals through its
own start path, writer and reader. `extension/tests/result-codes.test.cjs` checks the
code the extension sets at each `ok:false` site.

## Shared test 9: placement golden (D55)

`conformance/placement/` holds three tone-burst sessions (`make.py`, pinned by
`materialized.sha256`), the hand-computed D55 rounding literals (`placement.json`)
and every burst's expected position per consumer (`bursts.json`), which must equal
the independent oracle `placement.py`. `tests/test_placement.py` checks the
literals, proves that every wrong rounding seen so far (half-even, floor,
ns-then-ceil, whole-ms word base, whole microseconds, ms / 1000 * rate in
doubles, dropped or doubled offset) contradicts one and misplaces a recognized
burst in the folders, reads the WAVs back through the shared onset detector,
validates the sessions, and proves the results checker rejects a one-sample
shift on the exact tier, a 25 ms shift on the 20 ms headline, a missing burst
or leg, NaN or fractional positions, a missing or wrong `offsetsAssumedZero`,
and a played session with an unknown offset. Each app runs its own consumers on
the folders and checks its results file with `placement.py check`, then repeats
on the three app mutants (`make.py --mutant`, `check --mutant`) so that numbers
copied from `bursts.json` fail; see the folder's README.

## Shared test 2: live folder oracle (D68)

`conformance/live-folder/` holds the scenario constants and the `evidence.json`
contract (`scenario.json`), the coordinator-owned oracle (`check.py`) and a
synthetic passing run with 40 named mutants and 4 variant writer forms (`make.py`,
pinned byte for byte by `materialized.sha256` on Linux and macOS Python 3.9). The
shared driver runs the scenario against each app's real writer: a 60 s
`replaceTrack(null)` mute with A the only open source, a late remote, a connected
slot that never sends, Me off then on at 90 s, and a forced resume (SIGKILL of the
audio host: system/lost, one `resume-capture-v1`, browser/restored with new spans
under the same keys). The driver reads each resume request off the app's control
pipe itself, copying the host's stdout through a relay while the launcher execs the
host, which stays the browser's direct child, and records each request with the recording
identity it names, the committed loss it names (`lostAtMs`, R94) and its time
(`scenario.json` `resumeObservation`).
`check.py check` then checks the folder against the evidence brackets and those
requests, the scenario and corpus constants and PCM it measures itself, never
through an app reader; `check.py compare` lines two apps' results up.
`tests/test_live_folder_oracle.py` proves the base run and the variants pass, each
mutant and evidence fault fails exactly its rules, every rule is shown failing at
least once, GNOME's rotated `spans` are read piece by piece and must tile the logical track, and that `check.py`
needs only the standard library. See the folder's README for every rule.

### The driver (`scenarios/live-folder.mjs`)

`runLiveFolder({meeting, remote, app, worker, out})` runs the scenario through an app
adapter (`record`, `selectMe`, `snapshot`, `meetingRow`, `stop`, `audioHostPids`,
`folders`, `controlHost`, `browserPid`, `cleanup`, optional `saved`; the header of the file lists the contract), writes
`evidence.json` and runs `check.py` before the app quits. It needs no Playwright of its
own: the adapter passes the pages and the extension's service worker.

- Teardown, on every path (a `finally`): if Record was asked and Stop was not, the driver
  asks `stop()` (the stop bound); then it awaits the adapter's `cleanup({failed})` once,
  bounded by `CLEANUP_MS`; then `stopRelays` ends any control relay still running and
  `stopLaunchers` kills any control launcher still waiting in `open()` on its FIFO (its
  relay never opened it: the launcher reads neither of the browser's pipes, so the
  browser's exit does not end it). Every identity is read from the process's exact argv
  (`/proc` on Linux; on macOS the kernel's `KERN_PROCARGS2` through `python3`, since `ps`
  joins arguments with spaces): a host runs its whole command as consecutive arguments, a
  relay has `control-relay.mjs` and a launcher its launcher path as one whole argument, and a
  zombie is none of them. So a recycled pid, a similarly named process or a launcher still
  waiting is never taken for the host or the relay. A relay spawned but not yet
  started at teardown cannot be found by its log line; it watches its writer instead (the
  launcher's pid, passed as its third argument) until its FIFO is open, and once that pid
  is gone it opens the FIFO for writing itself without blocking and closes it, so it reads
  the end of its input (`writerGone`, then `end`) and exits. `check.py` is bounded by
  `CHECK_MS`: one that does not finish is killed and fails the run, which is then torn down. `cleanup()` ends everything the adapter started (the
  app and its recording, the browsers, its broker and hosts) and leaves no process; it is
  idempotent, so the adapter may also call it from its own `finally`, and it leaves
  `controlHost.observe` in place for the driver. It runs after a failure's
  `evidence.partial.json` and after `check.py`. `out/teardown.json` says what each step
  did; a step that fails never skips the next, never hides the run's own failure, and
  fails a run that otherwise passed.

- Topology: `connectReceiveSlots(meeting, remote, [[A], null, null], {play: true})`, three
  recvonly slots on one peer. A `null` slot is connected and never gets a track; `muteSlot`
  mutes a slot with `replaceTrack(null)`, so no RTP flows (the real SFU shape). `play`
  makes the page play each slot through an `<audio>` element, as meeting pages do:
  nothing pulls an unplayed receiver, so its jitter buffer fills until the capture starts
  and the recording then lags the sender by 1-2 s (measured on roy: about 50 ms when
  played). That lag carried A's tone up to 1.4 s past the mute and failed O2.silent in
  two of six runs; the driver records A's jitter-buffer delay in `evidence.json` notes.
- Clock: `scenarios/folder-clock.mjs` reads `session.json` (tolerating a missing or
  half-written file) for S, the latest track end, and F(source), one source's. Every
  step waits on the folder or the app with a bound from `scenario.json` and fails with
  the step's name (E1). Times are on the session timeline of `scenarios/session-clock.mjs`:
  the origin the extension holds (a wall-clock `Date.now()`) is mapped onto the system's
  monotonic clock once, as SPEC requires of capturing documents, and the wall clock is never
  read again, so a drifting or stepping wall clock (a hosted VM's ran 500 ppm fast) moves no
  requested or observed time. The mapping is at the origin's own instant: the driver reads
  (monotonic, wall) pairs from before Record until the extension reports the origin (every
  `ORIGIN_SAMPLE_MS`, 10 ms, while Record runs) and places it between the two that bracket it,
  as an app that maps it when recording starts does. A wall-clock step is never interpolated
  across: the origin is placed on the side of the step it was read on, and a step that leaves
  that side ambiguous fails the run explicitly. One
  read when the driver learns the origin, 2.35 s later on a wall clock slewing 510 ppm, put a
  selection the app stamped at once 1.2 ms before its request (Mac #149, O5.selection). They are app-neutral: the `chrome.storage.session` `cassiniSessions[]` entry of
  the meeting tab gives the evidence's `captureId` and integer `timelineOriginMs`.
- Mute: asked once F(A) and the session clock both reach `MUTE_START_MS`, unmuted once both
  reach `mute.requested + MUTE_MS` (O2.muteStart, O2.duration).
- Forced resume: `scenarios/native-launcher.mjs` registers the app's production hosts
  through a POSIX `sh` launcher that writes its pid to `<pids>/<name>-<pid>.pid` and execs
  the host, so the test kills exactly the session's audio host. The driver waits for
  `system/lost` before `browser/restored` (a restore with no committed loss fails at once).
- Resume requests (`scenario.json` `resumeObservation`): the adapter registers its control
  host with `writeNativeHost({..., observe})`. That launcher takes the first free
  `<observe>/<n>` (mkdir, so connections count from 1 in launch order), records `$$ $PPID`
  there, makes a FIFO in it, starts `scenarios/control-relay.mjs` detached (stdin
  `/dev/null`, stdout the browser's pipe) and execs the host with only its stdout into the
  FIFO. The launcher keeps its files private with `umask 077` and gives the host the
  browser's umask back before the exec. The relay copies the FIFO to the browser byte for
  byte, one blocking write per read, logs each native-messaging frame (stamped once the
  frame is whole, before forwarding: `atWall` for people, `atMono` on the same monotonic
  clock for the evidence) and exits at the end of its input; an unreadable
  frame is logged and still forwarded. When the browser closes its end, the relay learns it
  from the next forward (EPIPE), logs `outputError` with the frames it did not deliver
  (`undelivered`: still resume requests, the host asked, written with `delivered: false`)
  and closes the FIFO: the host's first write after the
  close still succeeds into the FIFO, its next one fails as without the relay (Node cannot
  poll a pipe's write end for the hangup). At setup, record, kill, restore and stop the
  driver fails the run if a control host's launch parent or live parent is not
  `browserPid()`, a relay logged an unparsable frame or an input error, a relay has not
  started within `RELAY_START_MS` of its launch (the host then waits on the FIFO), or a
  relay stopped before the end of its input (a relay found gone is judged on its log read
  again, by every one of these checks: it may have logged its end, or a fault, just
  before exiting); `notes.browserPid` and
  `notes.controlParents` keep what each check saw. After the stop observation it writes
  `resumeRequests` in pipe order.
- The mute is held until A's own frames cover `MUTE_MS`; on every poll A must keep one
  span, stay open and see no `othersSource` event. Me on waits for the microphone span
  that starts at the `me:true` selection's `atMs`.

`node --test tests/live-folder-driver.test.mjs` checks the folder clock against
`make.py`'s synthetic folder, its tolerant reads and labelled bounds, the launcher
(pid, arguments, exec, host-name prefixes), the constants the driver reads, and
`runLiveFolder`'s teardown with fake pages and app around a real launcher and relay (a
failure after Record: Stop, one cleanup, the relay stopped; a failure while the control
launcher starts: one cleanup, the launcher waiting on its FIFO killed; a failing or missing
cleanup never hides the run's failure; a relay that starts only after teardown killed its
launcher ends by itself; the waiting launcher is never live and is still killed; a recycled
pid running the same interpreter, or the host's path only as an argument, is never the host
(paths with spaces); a process named like the relay or the launcher (`control-relay.mjs.backup`)
is never signalled; a `check.py` that never exits is killed at its bound; CI runs this file
on macOS too, in `launcher-macos`);
`node --test tests/control-relay.test.mjs` checks the frame reader across chunk
boundaries, the relay's byte-exact passthrough, unparsable and cut-off frames, and the
observing launcher (the host stays the spawner's child, connections in launch order, the
parent check, resume requests in pipe order, undelivered requests kept and marked, a relay
that logs a fault and exits between the first read and the liveness check, stuck relays stopped, the browser-to-host
bytes untouched, the host's umask, a relay that never starts or dies, the browser closing
its end on a real pipe) with no browser.
Protocol CI runs both with `node --check` of every scenario. There is no Playwright run of the
driver here (no protocol host can resume or select): GNOME's `live-folder` job and the
Mac self-test run it against the real writers.

## Extension reload and tab readiness

`node tests/extension-reload.mjs` uses a temporary Chromium profile and unpacked
extension with a disposable signing key, so installed native-host allowlists cannot
connect this fixture to a real app. It reloads through Chromium's extension manager, keeps the meeting
document alive, joins an 880 Hz WebRTC peer, and waits for discovery, the new
relay and non-silent PCM at a fixture native sink in the replacement worker.
It then reloads during active recording while the peer keeps sending, observes one
relay stop and one shared-context close, and records again in the same document
with no page errors. A separate case keeps a pre-handshake hook across an upgrade, checks the reload
guidance and reload action, then rejoins and becomes ready. It uses no
microphone, speaker, installed app or real Library. The 15 s bounds
limit observed worker/discovery/audio waits; there are no fixed settling sleeps.
The test runs in `npm test` and is portable to the bundled Chromium on macOS.

## Security-challenge frames

`node tests/challenge-frames.mjs` loads the extension with a disposable signing key and routes a
meeting page holding an ordinary embedded frame and Cloudflare Turnstile, hCaptcha and reCAPTCHA
challenge frames, all fulfilled locally. It checks that challenge frames have no collector or hook
global, no added `then` on stream/stats prototypes and native WebRTC/WebAudio functions, while the
meeting and embedded frames keep both scripts (D-1217). It proves the manifest exclusion in
Chromium, not that a live challenge passes; that stays a manual check against the troubleshooter.

The VM `relay-readiness` tests exercise incompatible hooks, stale instance replies,
invalidated-relay cleanup (including exactly one stop on invalidated disconnect),
restricted injection, per-frame lost readiness and the
explicit reload action. The control schema/consumer vectors separate native
connectivity from tab readiness and require idle browsers to remain warning-free.

The page-capture unit regression holds the recorder flush on an explicit promise,
then delivers a duplicate Stop. Context closure, stopped, and replacement hookReady
must wait for that flush and occur once; the replacement can then record. This
covers the reviewed disconnect/retire ordering independently of Chromium's choice
to invalidate a relay through its next send or its disconnect callback. Control
unit tests hold recovery across notifications, stale callbacks and an old pending
snapshot; only hello may publish before recovery completes or fails. Reload-action
tests require the response to clear stale readiness and a repeated command to say
gone even before Chrome delivers its loading event.

Mixed-frame readiness regressions combine a healthy frame with an unavailable,
checking, or lost meeting frame. They verify idle inventory omission, refusal of
app and popup track Start before native creation, recovery to exactly one capture,
retained active inventory/status and busy precedence. Separate event-driven cases
change readiness during tab lookup/relay discovery and inventory lookup, and check
that an unrelated unready tab does not block a healthy one.

## Companion diagnostics

The companion-diagnostics unit tests check hello version/install metadata, both
404 file cases, empty/unreadable files, a controlled startup deadline, reconnect
caching, each terminal loss cause, first-cause preservation and normal Stops.
The unpacked-extension browser test checks Chrome's actual development install
type and resource self-check, then removes the worklet only from its disposable
copy and checks the degraded diagnostic. Schema vectors retain legacy hellos and
Stops, and tolerate unknown future cause identifiers. These are extension-side
checks; app setup wording, fallback persistence and Details rendering belong to
the consumer implementations.

The trusted-popup tab-status regression starts two independent captures and
queries each plus an idle tab through the real runtime-message handler. It covers
retained capture with degraded readiness, legacy first-session selection, pending
tab lookup/native acknowledgement/persistence, an untargeted popup Start once its
tab is known, malformed IDs, stopped-tab isolation and popup-only authorization.
Startup barriers are explicit promises/events; they introduce no settling sleeps.

The existing popup transport omits tabId from its legacy status requests (rather
than sending a null reload target); explicit null remains an invalid scoped ID.
The unpacked Chromium reload regression exercises this real popup/RPC pairing.

The popup runs no timer. It refreshes when the worker pushes a change notice over its `zirmeto-popup`
port, and it inspects the meeting page (repair-on-open and the participant roster) only for the open check or
a click on Check again (`fresh` status requests); `tests/support/popup-check.mjs` lets real-browser tests act as
that person. Popup review regressions retain rejoin guidance across observed status refreshes,
clear it on fresh evidence, and clear stale reload refusals on recovery or a
worker error. The real DOM test checks the dark installation warning's computed
foreground/background contrast, with a 4.5:1 floor. Poll-count and UI state waits
are event/state-based; there are no fixed settling sleeps.


`tests/popup-toolbar.mjs` opens the actual toolbar action through
`chrome.action.openPopup` in a disposable extension identity/profile. It checks
the popup target’s settled viewport and content geometry with a long tab title,
without opening a meeting, using native hosts, or recording audio. The normal
headless invocation is part of `npm test`; Linux CI also runs the real headed
Chrome sizing path with `xvfb-run -a env POPUP_HEADED=1 node tests/popup-toolbar.mjs`.
The headed Linux check requires Xvfb and xauth, installed explicitly by CI.
The latter reproduces the viewport/preferred-width feedback that a normal
`popup.html` tab at a preset viewport does not cover. Screenshot:
`artifacts/popup-toolbar.png`. Linux headed runs explicitly use X11.

The headed toolbar gate also runs with `POPUP_ZOOM=3`. It sets Chrome's actual
default zoom through Settings only inside the disposable profile (per-tab zoom
does not apply to action popups), verifies the popup device-pixel ratio, and waits
for settled geometry. Default zoom must prefer 376px; 300% must exercise a smaller
viewport and let body/content fit it without horizontal overflow. It saves the
high-zoom screenshot as `artifacts/popup-toolbar-300.png`. No live profile,
installed extension worktree or foreground user browser is modified.

Nextcloud investigation regressions cover a receiving peer created through a
cached constructor and observed through getters, while preserving prejoin/RTP
and call-change exclusions; a rendered receiver is captured once only after
packet progress. Browser-document tests reproduce a late status-only loading
edge after a ready frame, then require Chrome-owned injection document metadata
before fresh source inventory returns. They reject old/forged/missing metadata,
stale epochs, closed/disconnected frames and hung checks; recovery of an existing
capture must not create a duplicate native Start. The independent real Talk HPB
harness owns the final inventory-before-Start and separate-input WAV proof.


Closed-peer recovery regressions exercise post-close library getters, stats and repeated
close calls after explicit close, a connection-state event, or state-based pruning.
Closed peers remain terminal even with stale connected ICE; listener counts cannot grow,
and capture spans stop without reopening through DOM aliases or delayed negotiation.
Internal discovery, negotiation, scan and sender-enabled reads use the original captured
peer methods rather than the library-facing observation wrappers.


Current-document recovery also defers relay replies and the native Start acknowledgement
independently. Matching hello/ready/unavailable state is retained during browser verification;
wrong instance/protocol/document metadata cannot admit a frame. Both completion orders attach
once only after document proof, handshake readiness and native setup, reusing the same capture.
Tests wait on those states and deferred promises rather than the handshake deadline.

## Real Nextcloud Talk gate

`tests/nextcloud-talk.mjs` drives three independent browser guests through real
Nextcloud Talk and its Janus/signaling backend. The join flow follows the
bookmarklet-waveforms Talk harness, including the guest/device wizard. The
observer loads the shipped extension into a fresh profile with a disposable
extension identity and private native framing/writer fixtures. Peer browsers
use distinct generated 440/880 Hz audio files; no real device is opened and audio
output is disabled. Automated runs reject non-loopback room URLs.

The test first independently observes Talk's remote media, then requires the
extension's native-control inventory to report both received sources with RTP
evidence. Only that real report triggers Start. It checks two separate remote
WAV tracks, absence of a captured microphone, separate tone content, and normal
Stop/finalization. It does not synthesize peers, page discovery, meeting inventory,
or PCM messages. A graph or a connected control host alone cannot pass.

CI's required `nextcloud-talk` job checks out a fixed Nextcloud harness commit
and its digest/app-checksum-locked NC34 baseline, creates a public room in a
disposable full stack, runs the test, and preserves service logs, browser-owned
navigation/relay events, page discovery, native messages and synthetic recording
evidence on failure. It never joins the public manual-debug room or an installed
app/broker. The job is bounded and tears down only its own project.

For an existing disposable local stack (the full Talk media topology):

```sh
NEXTCLOUD_TEST_CALL_URL=http://127.0.0.1:28080/call/TEST_ROOM \
  timeout 240 node tests/nextcloud-talk.mjs
```

This real-product gate complements the synthetic topology vectors; those vectors
alone do not establish that current Nextcloud navigation, adapters and media
elements work with the extension.

Talk participant-name regressions match audio track objects to `.video-container`
participant cards, including duplicate Janus labels/IDs, reordered and promoted cards,
conflicting or missing names, sanitization and static snapshots. DOM names never grant
RTP/capture eligibility. Production relay/worker tests preserve dom provenance in native
track declarations and source ledgers, including failed sources; reserved wire provenance
is refused. Real Talk CI requires the Hypatia label on the isolated440Hz source and
Ibn al-Haytham on880Hz, with dom provenance on both tracks and source outcomes. It uses
#70's locked Nextcloud34/fullHPB disposable-VM harness and private browser/native fixtures;
it does not establish either product app's host adoption or verified speaker identity.


## BFCache port lifecycle

`tests/bfcache.mjs` runs the shipped extension under a disposable ID/profile,
removes Playwright's --disable-back-forward-cache default, and navigates a real
local page away and back. It requires actual pageshow.persisted=true, identical
page/browser document identity and hook constructor, a browser-observed closed
old port, and a new handshaken relay BEFORE making a readiness probe. No fake
lifecycle events, RTC/discovery mocks, native user host or real devices are used. Worker CDP diagnostics must contain no unchecked lastError;
the observer does not consume that property. A negative control with only the
background read removed restores successfully but emits the exact BFCache warning.
The portable case verifies an idle cached document. On Linux, a second case uses
profile-scoped private native hosts and an explicit retained Start on a real
connected receive slot. It closes page WebRTC before caching, preserves the same
normalized call URL through a POST/COOP document transition, and requires a real
persisted restore. No cache safety reason or call-change fence is bypassed. The
capture ID, origin, call generation, folder, one native connection and one native
Start survive while cached, with no Stop/lost packet. After restore, actual
generated WebRTC PCM reaches the same recording; explicit Stop finalizes it.
This proves retained native-session continuity and post-restore PCM, not
uninterrupted page PCM while JavaScript is frozen. The case runs automatically
on Linux; Mac retains the idle browser proof plus lifecycle/drain VM coverage.

Focused VM getter tests check synchronous callback consumption, frame cleanup,
retained session/navigation and genuine frameClosed capture-loss handling for
BFCache, unrelated errors and no-error disconnects. Relay tests cover both queued
disconnect/pageshow orders, stale-port replacement and one old-token flush before
new Start. The real browser uses commit/state waits because BFCache emits no new
load event. Existing reload/active-PCM cases remain separate required coverage.

Chrome's primary guidance: https://developer.chrome.com/blog/bfcache-extension-messaging-changes
and https://developer.chrome.com/docs/extensions/reference/api/runtime#property-lastError.
Graph capture/admission and WhatsApp remain separate follow-ups; this change adds
no new call evidence, source kind or automatic recording policy.

## D74 call-signal contract (SPEC/schema only)

`tests/test_call_signals_contract.py` validates literal message shapes and routing/
lifecycle expectations in conformance/control/call-signals-vectors.json. State
unknown/inactive/active is independent of remoteAudio separated/mixed/unknown.
Mixed active calls route ONLY to app-owned system audio under auto-record opt-in;
separated streams retain existing RTP evidence, while passive media never causes
an automatic meeting/Start. Positive end stops the associated automatic system
recording even with audio continuing. Generation/peer/sequence/reconnect and
opt-out literals guard against stale or unrelated lifecycle actions.

This replaces PR76's superseded graph transport and format proposal. No graph tap,
AudioNode hooks, page-audio-mix capture/native endpoint/probe, graph format fields
or capture code. D74.1 app-owned recordingDetails routing provenance is separate. Native/session schemas and RTP vectors remain unchanged; PR75 is
untouched and remains real-browser negative-only. Fixtures are contract checks,
not actual WhatsApp markers, graph recording or app system-capture implementation.
WhatsApp stays unknown until coordinator authorizes disposable-account evidence.


D74.1 literals extend the contract checks: browserInstance is a stable profile key,
not hello.extensionInstance or a connection incarnation; same-call replacement
reconciles an existing owner and superseded connection/generation ends are ignored.
The120s loss grace, fixed-at-start route, shared system owner/reference counts,
manual Stop suppression and durable open othersRoute metadata are APP policy,
not extension timers or capture code. These are literal/schema checks; consumer
adoption still needs actual held-start, reconnect, monotonic deadline, overlapping
calls, route suppression and cache/export/import E1 tests through app code.


## Extension0.2.25 first call-signals producer increment

extension/tests/call-signals.test.cjs exercises actual producer/AppControl code:
profile-local identity persistence/failure/deadline, strict reviewed origin lookup,
trusted extension adapter facts bound to the browser document, missing/invalid
call-generation refusal, opt-in/ack/monotonic snapshots, navigation withdrawal,
revoked/old-connection async result drops, deduplication and known-mixed browser
Start refusal before inputs. The registered WhatsApp descriptor deliberately has
NO evidence reader, so it reports unknown/unverified, never active/inactive.
Positive lifecycle tests use a fixture-only extension callback, not WhatsApp DOM
selectors, page messages, graph energy or source counts.

PR75's real Chromium negatives are folded into tests/webaudio-capture.mjs and
run by `npm run test:signals` and default npm test. This remains negative-only:
generated AudioWorklet/media playback, sourceCount0/heardfalse, no automatic
meeting/Start/PCM. Synthetic vendor origins are fulfilled locally; no live site or
account is accessed. Actual shipped worker negotiation now additionally verifies
stable profile ID, configure-before-snapshot and Chrome's current document ID;
WhatsApp cases must report mixed/unknown/unverified/null generation. No native
user host/microphone or installed profile; random extension ID/private browser,
disabled physical output, in-memory control peer only. Metadata artifacts contain
no PCM payload. This is transport/admission proof, NOT live WhatsApp support.

Apps'120s loss grace, fixed route, shared owner and Details provenance remain app
adoption work under D74.1. Real site evidence readers are separate reviewed PRs;
WhatsApp markers stay unknown until coordinator approves a disposable test account.
No release, installed-worktree change, UI action or new graph/native capture path.

D88 separates the frozen-evidence policy deadline from host scheduling. The actual worker/AppControl unit harness advances its virtual clock and invokes the registered publisher timer while repeated pings receive pongs; it must withdraw unchanged proof by 3000 ms, with refresh intervals at most 1000 ms. The real Chromium fixture still freezes the shipped MAIN collector, waits for unknown evidence, and verifies request-correlated pongs on the same native-control port before and after withdrawal. Its elapsed withdrawal value is diagnostic only; the existing packet timeout only guards a hang. No real media/security cases are skipped.


## Worker pipeline lineage (D-1278, extension 0.2.41)

`tests/rtc-evidence-pipelines.mjs` (in `npm test`) loads the extension and reads the
shipped MAIN collector directly while real loopback RTC media flows. It models the two
worker shapes current Google Meet uses for the microphone: a `MediaStreamTrackProcessor`
readable transferred to a dedicated worker that writes a sent `MediaStreamTrackGenerator`
(lowpass), and one that writes the encoded writable of a sender with no track (the
WebAssembly encoder; genuine encoded frames come from a second, synthetic sender). Both
must qualify, and closing the peers and stopping the microphone must report `ended`.
A third case qualifies the encoded sender, then transfers 17 more live microphone clones
into its worker (past the 16-track bound); closing every peer and stopping the 16 tracks
the worker retained must not report `ended` while the seventeenth is live.
Negatives keep real send and receive progress and must stay unqualified over several
samples: the microphone and the sink in different workers, a synthetic track behind the
processor, a disabled microphone (which then qualifies once enabled), a main-thread
pipe, and a transfer list read through a getter. Waits are on collector reads with a
failure-only bound. This is collector proof from a controlled model, not a live Meet
session, worker publication or app admission; Meet's own scripts were read to derive
the shapes, and no Meet page or account is used.

## Service start budget (D-1401)

`tests/test_service_budget.py` runs `conformance/control/run-service-budget.py`
against the reference launcher `service-budget-fixture.py`: every
`startupCrash`, `serviceBudgetCases` and `serviceBudgetLoops` vector in
`host-lifecycle-vectors.json`, each attempt a fresh process on a private
endpoint with a logical clock. The two loops are the D-1401 regressions: two
installations that retire each other every 400 ms for 5 min (6 starts in 751
attempts), and a service that crashes at startup every second for 5 min (6
starts in 301 attempts). Neither relies on the reconnect budget or on any
caller backing off. Four broken launchers must each fail on an admission:
ignoring the answer, a budget per installation, a crash that does not count,
and refusals that charge the budget. A fifth refuses correctly but replaces a
newer-version record with a valid v1 one, and must fail the record check, which
decides "newer" from the seeded record rather than the file left behind. The pass criterion is the admission count,
not CPU or elapsed time: a refused attempt exits before initialization, so CPU
follows admitted starts. `test_host_lifecycle.py` keeps an independent oracle
for the same vectors. A real host passes when its launcher passes the runner.

## D73 Web Audio baseline: automatic admission stays negative

`npm run test:webaudio` runs the same five passive-media cases included in
`npm test`: AudioWorklet alone and synthetic YouTube/video and WhatsApp
voice/status/video playback. Real graph RMS and media playback are required.
With verified-auto-admission-v1 negotiated, every observed call-evidence row
remains unknown, the meeting inventory stays empty, and no Start or PCM is sent.
These synthetic vendor pages establish no real-site compatibility.

Native inventory and negotiated snapshots are awaited through packet-publication
events with a retained-snapshot check, including packets published before the
waiter subscribes. The 15-second timeout only guards hangs; there is no settle
sleep or elapsed-time pass condition. The original negative-only baseline from
#75 was incorporated into the call-signals implementation; this follow-up keeps
those assertions and replaces its packet polling. No explicit capture request,
new adapter or graph-capture capability is introduced.

D88 BFCache waits observe native socket packets, worker console and port events,
real pageshow, and recording-directory changes, with an initial retained-state
read after subscription. Async reads serialize and recheck publications received
in flight; atomic manifest replacement stays observable. Seven fast event-helper
unit cases run in npm test, including virtual hang-guard cleanup. The real idle
and Linux retained-native cases keep their document/hook/handshake, session
identity, no-Stop/no-loss and non-silent PCM assertions. No polling sleep or
wall-clock elapsed pass criterion remains in this fixture.

## Simple call signals contract (`calls-v2`, D-1441)

`tests/test_calls_v2.py` runs the oracles in `conformance/calls/` against their literal
vectors: which frame URLs get the call hook (`origin-vectors.json`), the extension's
callStarted/callEnded timelines including mute and silence that must change nothing
(`producer-vectors.json`), and the desktop policy with the reload hold, snapshot
reconciliation of a call that ended while disconnected, false-start discard, user
Stop/Discard held across the browser and PipeWire routes, and GNOME's PipeWire
fallback and its hand-off to a late hook (`policy-vectors.json`). It also checks the
built-in site list against its schema and grammar and the new wire shapes against
`schemas/`, including both popup Start forms. This proves the contract is self-consistent. It does not prove that the
extension or either app implements it: they adopt it by running the same inputs
against their own code, and the real Nextcloud Talk gate keeps checking recordings.

D-1405 host and broker lifecycle vectors (`conformance/control/lifecycle.py LAUNCHER`,
SPEC-CONTROL.md "Lifecycle conformance runner") start real service and client processes of
two installation identities on a private socket and directory, never the user's running
app. Pass conditions are counts and identities: the `start` and `admitted` lines in the
start log, the endpoint-derived budget record's admissions and pending start around a
losing start, the service `instance` every probe sees, and each client's outcome. The
control and audio native hosts are separate client kinds. Clients
rotate through every pair of client kind and installation, the whole rotation at least once
however short the run, and convergence runs once with each installation owning the
service. The 60 s and 45 s durations are how long the stimulus runs, not elapsed-time
assertions; every launcher command, including a second `service` start deciding its
election and `quit` returning once the service has ended, is waited on as a process exit
with a failure-only bound, never a fixed observation window. Both launchers wait on events
too: a starting client blocks on the service's stdout pipe, which the service closes once
it listens or is refused and which ends empty when it loses the election or crashes; `quit`
blocks until the service process is gone (the reference launcher on the `flock` the service
holds for life, the portable one on end-of-file of the quit connection after the service's
`bye`). Each such wait has a bound that fails the command. `tests/test_lifecycle.py` runs
short versions against the reference launcher and nine broken launchers (a client that
retires another installation's service; one that does so only from the watcher; only
from the audio host; only installation A's clients doing so; a second start that takes the
endpoint; one that takes it only after a delay; a start that charges the budget before its
election, which logs no admission when it loses; a client that replaces a service of
another protocol; starts that ignore the budget), each of which must fail its own case. It
also shows the audio-host and early-charge launchers would pass with the audio host folded
into another kind or with the record check removed, and checks the budget bound
against `service_budget.py`; CI also runs the literal durations against the reference
launcher. The runner opens no IPC and sends no Unix-only signal, and
`tests/test_lifecycle_portable.py` drives a launcher built on `multiprocessing.connection`
(Unix socket, or named pipe on Windows) through convergence, incumbent and mismatch on
Linux and, in `.github/workflows/lifecycle-windows.yml`, on Windows. A product host proves
the rules only when its own launcher passes: GNOME first, then macOS and Windows.

## D124 pairing

`npm test` runs the private independent-session fixture with preferred registrations
and again with only legacy registrations. Both disconnect control during capture,
require a fresh snapshot with both sessions, check the folders and stop each tab.
The VM tests also count native commands and reject replay on transport loss.
For desktop adapters, use the matching protocol pin and the new `ZIRMETO_*`
environment variables. Verify both extension generations against each dual-registered
desktop before retiring the old builds.
