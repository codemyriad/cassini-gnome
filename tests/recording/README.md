# Recording validation

The strategy follows the `../gocassini` Nextcloud Talk harness: use generated
media, validate saved artifacts rather than UI success messages, and keep
repeatable browser tests separate from the larger meeting-service integration.
The browser protocol and source format are shared with Cassini for Mac.

## Layers

`call-signals.mjs` runs the pinned companion (calls-v2) unmodified in Chromium
through both thin native hosts, the browser service and GNOME. A meeting site
playing audio without a call, and a real call on a page that is no meeting
site, never record. A reload holds an automatic recording: the same tab's next
call continues it in the same folder, and with no call back it is saved after
RELOAD_GRACE (`pageGone`).

`app-control.mjs` drives the Library's Record, individual and global Stop on
two concurrent calls served on a built-in meeting site, then the calls-v2
automatic path: turning automatic recording on picks up the call in progress
(not the calls the user stopped), each automatic start has its Stop/Discard
notification, the portal shortcut stops all, a hidden window still records a
new call, hang-up saves it (`callEnded`), and a silent call that ends within a
minute goes to the trash. `source-changes.mjs` then covers hang-up and a closed
tab, the What is recorded dialog off/on, a reload held and continued in the
same folder, a reload without return, and a worker restart: the lost browser
link continues on the computer's sound and is resumed into the same folder
(D52.5), never duplicated. `sources.py` separately
proves native stream release/restart and asynchronous Stop during a source change.
`stall.py` holds the capture lock or slows checkpoint fsyncs under real pulsesrc
taps (R93-2): stalls up to 8 s must lose no input and save completed, Stop during
a stall keeps the audio captured before it, and a stall past the 10 s tap queue
is saved as exact writer loss with interrupted/io status and an error end event
(D69/D69.1). Admission drops incoming callback frames rather than blocking Pulse;
its bounded queue and loss counters are observed directly, without sleeps.

| Layer | Checks |
|---|---|
| Python unit/integration tests | Framing and partial reads, size bounds, invalid metadata, path traversal, sequence rejection, gap preservation, interruption recovery, Opus finalization and decoding |
| AudioWorklet tests | PCM clipping/interleaving, non-finite values, render timestamps, partial-tail flush |
| Native Linux E2E | Actual PulseAudio capture from distinct virtual microphone/desktop sources through `NativeRecorder`; check each track's expected frequency, cross-channel leakage, and published Opus |
| Chromium E2E | Actual extension invocation, MAIN hook, isolated relay, service worker, Chrome Native Messaging, Python host; real peer connections with different tones; mute, replacement offsets, navigation interruption, and mixed-tab fallback |
| GTK E2E | Recording controls, validation, quit finalization, opening a session, playing and pausing a source |
| Nextcloud Talk | Optional two-guest real meeting against the Go Cassini harness, with Chromium-generated fake devices |

Tests must fail when a required dependency or capture path is unavailable.
The regular pytest suite skips GStreamer-only tests on machines without GI;
the recording CI job installs those dependencies and executes the real paths.

## Isolation

`run.sh` starts a disposable PulseAudio container with two null sinks and no
network, then creates a private D-Bus session, Xvfb display, XDG runtime/config/
data/cache directories, and browser profile. Chromium explicitly uses X11.
It does not connect to the Wayland desktop, real microphone/speakers, or the
user's browser profile. `xdotool` is used only inside that private Xvfb display
to invoke Chrome's actual extension action and obtain `activeTab` permission.
No extension APIs, page hooks, PCM messages, or native-host responses are mocked.

## Run

Install Node 24+, Docker, Python 3 with PyGObject, GStreamer base/good plugins,
Xvfb, xauth, xdotool, dbus-run-session, and ImageMagick (GTK screenshots).
For GTK tests also install the app's GTK/libadwaita build requirements.

```sh
npm ci --prefix tests/recording
tests/recording/node_modules/.bin/playwright install chromium
python3 -m pytest -q
node --test browser-extension/tests/worklet.test.cjs
tests/recording/run.sh /usr/bin/python3 tests/recording/native.py
tests/recording/run.sh node tests/recording/browser.mjs
meson setup _build
meson compile -C _build
tests/recording/run.sh /usr/bin/python3 tests/recording/gtk.py --build _build
```

The scripts retain generated audio, machine-readable assertions and screenshots
in `tests/recording/artifacts/` (ignored by git). These contain only test tones.
CI uploads them even after failures. Temporary browser/audio resources are
removed on exit; the cached test image may be reused.

## Nextcloud Talk

Reuse a separate project in the adjacent Go Cassini harness; do not reset an
existing developer stack. A core Talk stack is sufficient for two local peers:

```sh
PROJECT_NAME=cassini-gnome-recording NEXTCLOUD_HOST_PORT=28880 \
  ../gocassini/bin/cassini dev stack up --services core --recording-backend none
PROJECT_NAME=cassini-gnome-recording NEXTCLOUD_HOST_PORT=28880 \
  ../gocassini/bin/cassini dev room create --name 'Recording test'
CASSINI_TALK_ONLY=1 TALK_CALL_URL=http://127.0.0.1:28880/call/ROOM_TOKEN \
  tests/recording/run.sh node tests/recording/browser.mjs
```

Talk runs separately because Chromium's fake-media-device flag interferes with
`tabCapture`; the deterministic tab test uses generated Web Audio instead.
Use the harness's project-scoped teardown when finished.

## Shared contract adoption

The canonical Git snapshot is pinned in `browser-protocol/PINNED_COMMIT`.
Run `python3 build-aux/verify-browser-protocol.py` to check its Git object/tree,
upstream hashes and byte-identical extension. `pytest` and `meson test` run the
shared stdio conformance runner with isolated output and no app launch.
Enable the opt-in suite with `meson configure _build -Drecording_tests=true`,
then run `meson test -C _build --suite recording`.

Each `run.sh` invocation writes to a unique `artifacts/run-*` directory;
`artifacts/latest` points at the most recently started run. Browser evidence
includes host stderr, page/worker console output, and manifest/RMS diagnostics
on failure. The script resolves Node before changing XDG directories; the tested
Node version is pinned in `.node-version`. WAV header sizes are checked after
Stop, since an active writer can update the header during a polling read.
Continuity checks use an independent millisecond wall clock, never the manifest's
whole-second creation timestamp. The original sender's asynchronous retirement
is distinct from the continuously active remote/replacement source timelines.

## App-driven browser recording

`CASSINI_TEST_BUILD=$PWD/_build tests/recording/run.sh node tests/recording/app-control.mjs`
runs the real extension, production native audio/control hosts, private broker and actual
Library widgets. It records two generated WebRTC calls while both tabs and the
private output sink are muted, checks separate remote tones and native microphone
copies, and proves that a later call does not join manual Record. The meeting
page stops one while the other grows; the pill and actual private portal shortcut
stop all. With pinned companion 0.2.25, opt-in must issue no automatic Start,
even for heard RTP: the real control-host writer is observed and setup must show
`setup.companion.autoUnverified`. Manual Record still exercises the hidden native
GNotification/Stop controls over private D-Bus; a new call stays manual. The
verified automatic positive branch waits for producer #79 / 0.2.26 and qualifying
fixtures. GNOME adoption cannot merge before real Talk (including split-PC) qualifies. All device, framing, IPC and widget code is production code;
only the meeting peers and private desktop services are fixtures.

`tests/recording/run.sh /usr/bin/python3 tests/recording/browser-microphone.py`
checks two independent microphone copies, a per-session mic-off choice, tone and
bleed thresholds, stopping one copy and keeping the other growing. Hosted
Recording runs this in its own private Pulse container. The app-control muted-sink
proof also requires `pactl` (`pulseaudio-utils`), always given the explicit private
socket. It refuses the default desktop server.
`CASSINI_TEST_EXTENSION` can select an exact upstream checkout for cross-app PR review.

## Shared live folder (shared test 2, D68)

`CASSINI_RUN_TIMEOUT=360 CASSINI_TEST_BUILD=$PWD/_build tests/recording/run.sh node tests/recording/live-folder.mjs`
runs the protocol's shared driver (`browser-protocol/scenarios/live-folder.mjs`) through
the real app, its production audio and control hosts and the vendored extension: a 60 s
`replaceTrack(null)` mute with A the only open source, a late remote B, a connected slot
that never sends, Me off and back on at 90 s through the real What is recorded dialog, and
a forced resume (SIGKILL of the session's audio host, whose pid the shared launcher
records). After Stop, and before the app quits, the driver writes `evidence.json` and
runs the vendored oracle (`conformance/live-folder/check.py`); `result.json` and
`check.log` stay in the run's artifacts, next to the Library. Every wait is on the
folder's own clock (`session.json`) or the app, bounded by `scenario.json`; nothing is
retried. The tab and the private sink stay unmuted, so the system fallback hears the tab.
CI runs it as the `live-folder` job, in parallel with `capture`; it gates Recording
(since R93), and a failure is root-fixed, never un-gated (D66).
For failures, the run also keeps `broker.log` (the adapter starts the production broker
itself, with its log, before the app; `ensure_service` would discard it), `audio-host.log`,
and `pages-console.log`: both pages' consoles plus a passive main-world observer of the
extension's page/relay traffic (track, trackEnd, sources, warnings, errors, failed acks)
and, every 2 s per track, the newest chunk's `offsetMs` against wall time, all in wall ms
comparable with `evidence.json` `timelineOriginMs`. `pressure.log` samples host and cgroup
CPU, IO and memory pressure each second, to tell a stalled machine from a product fault.
Since companion 0.2.14 (D61.1) a Chromium render stall is no longer hidden: the stalled
context's spans re-anchor forward, the host writes the lost time as a `jump` gap, and a gap
of 1 s or more on any track finishes the folder `interrupted` (`problemKind` `gap`). Every
browser job that requires `completed` (this oracle's `state` rule, `browser.mjs`,
`app-control.mjs`, `flatpak-companion.mjs`) therefore fails on a runner that stalls Chromium
for a second or more, where 0.2.13 placed the later chunks early and nothing noticed. That
failure is real and is not retried or tolerated (D66): the folder's `session.json` names the
track and gap (`tracks[].gaps[]` with `kind` `jump`, `atMs`, `durationMs`), and
`pressure.log` here shows whether the machine stalled.
The control host is registered through the shared observing launcher
(`writeNativeHost({observe})`): it stays the browser's child, and a relay copies its
stdout to the browser and logs every frame, so the driver writes each resume request into
`evidence.json` `resumeRequests` from the pipe itself. `control-pipe/<n>/` keeps each
control connection's `host` (pid and launch parent), `frames.jsonl` and `relay.err`.
The adapter's `cleanup()`, which the driver awaits on every path, stops the recording,
quits the app and closes both browsers, ends the relays, launchers, broker and
microphone producer, and leaves no process: an app that does not exit within 10 s of
the quit request is killed even when the request itself got no answer (a wedged app),
and a last backstop kills it if every earlier step failed. `evidence.cleanup` in
`live-folder-results.json` says what each step did. `node --test
tests/recording/app-exit.test.mjs` checks the quit step against a wedged app.

## Readiness and native repeat validation (R3)

Startup sequencing uses bounded conditions rather than elapsed sleeps. Native
capture first observes one second of continuously nonzero PCM from **each actual
private PulseAudio monitor**, then counts 2.5 seconds of complete interleaved PCM
at the recorder. GTK waits for painted/allocated windows, 0.4 seconds of captured
PCM before Quit, finalization and advancing playback. Browser/Talk checks wait
for real UI/state transitions and captured samples. Poll intervals are not
startup assumptions. The 35-second worker-idle exercise and three-second host
stall remain intentional lifecycle/fault-injection durations.

The final native assertions remain unchanged: two channels, at least two seconds
of decoded audio, expected tones above 0.08, cross-channel tones below 0.01, and
the same measurement window. Browser/Talk duration/tone/bleed assertions are also
unchanged. A timeout fails with observed progress; it does not shorten the
required recording or turn an assertion into a retry. Native `results.json`
checkpoints retain the current stage, failure traceback, producer/capture counts, decoded frames and measured
amplitudes when available, alongside the original Opus/WAV files. A 60-second
watchdog bounds synchronous C-level stalls and preserves thread traces in
`threads.log`. Observations are detached before EOS/teardown so Python streaming
callbacks cannot obstruct synchronous shutdown. GTK retains
failure state and a screenshot. Browser failure diagnostics remain in place.

For repeated validation, run the native command several times through `run.sh`;
CI runs three native invocations without retrying failures;
each invocation creates a new private audio container/display and unique evidence
directory. Report every result, including failures, rather than retrying until a
single success. The readiness unit tests use finite synthetic buffers and verify
silent-input rejection and bounded timeout diagnostics without any audio server.


Failure evidence is collected before a recorder tears down its pipeline. The
`gst-evidence.json` file keeps the error domain/code, exact source path and full
GStreamer debug string, plus a pipeline graph and negotiated source caps/clock.
An appender exception is recorded separately with its track, offset and frame
count, so a later generic “Internal data stream error” cannot conceal the cause.
The comfort proof fails immediately on such an error instead of timing out with
zero levels. Native checkpoints also precede EOS/failure cleanup, so a blocked
C-level state change retains the last graph and the existing thread dump.

Every run retains per-process `gstreamer-<pid>.log`, `pulse-server.log` and
`pulse-state.log` from its private container. The
[GStreamer runtime controls](https://gstreamer.freedesktop.org/documentation/gstreamer/running.html)
document the `%p` log-file pattern; it prevents helper processes from overwriting
one another's evidence. No readiness, duration, tone, bleed or disk threshold is
relaxed, and failures are not retried into a passing result.

The GTK recording probe uses the same passive message/appender fault hooks as the
native and comfort probes. A GUI capture failure therefore retains the original
append exception, track/offset/frame count, complete bus error and pre-disposal
pipeline evidence in gst-evidence.json, in addition to results.json and raw GST
logs. This also covers failures at the first native capture, before the comfort
probe has run. No readiness, duration, tone or bleed thresholds differ.

The standalone browser microphone proof uses the same 100 ms spectral-magnitude
windows as `signal.mjs`, over its original final 12,000 mono frames (250 ms).
Pulse clock corrections can shift phase inside a continuous tone: summing one
complex coefficient across the whole interval can cancel real audio. A hosted
failure had RMS 0.17675 (the expected 0.25-amplitude sine) but coherent power
0.000555; windowed magnitude gives 0.008003. Both are in the original squared
amplitude units. The wanted-power threshold stays 0.001, bleed stays below 1%,
and every frame-count/readiness/duration requirement is unchanged. Analytic
controls still reject silence, another source, a short 20%-duty burst and real
cross-source bleed. Failure JSON retains RMS, magnitude, power and measured
frame count alongside the WAVs; this change never touches captured audio.

The native source-isolation proof (`native.py`: microphone 440 Hz, desktop 880 Hz,
paired across `NativeRecorder`'s separate `microphone` and `system` WAV tracks
alongside its published Opus) measures its 1 s interval in the same 100 ms windows (`stereo_tones`).
A hosted run had the desktop tone at full level in the right channel, but its
producer's pulsesink corrected clock skew by one 20 ms segment at the middle of
the interval, flipping the 880 Hz phase: one coherent coefficient gave 0.0019,
the two halves 0.196 and 0.200, windowed magnitude 0.198. Skew slaving also
runs in the recorder's own pulsesrc (provide-clock=false), so the measurement,
not the producers, is fixed. The > 0.08 wanted and < 0.01 bleed bounds stay.

## Verified automatic Talk admission (D80.5)

With a separate disposable Nextcloud 34/Talk 24 full-profile harness, run
`CASSINI_TEST_TALK_URL=http://127.0.0.1:PORT/call/ROOM CASSINI_TEST_BUILD=BUILD tests/recording/run.sh node tests/recording/app-control.mjs`.
Only loopback room URLs are accepted. The pinned 0.2.26 extension and real GNOME
broker/native hosts run unchanged. Listen-only Talk must expose truthful received
RTP while automatic Start stays absent. Unmuting the captured fake microphone
then qualifies real publisher/subscriber split PCs; the actual GNOME automatic
Start must produce two distinct non-silent remote PCM tracks and save on Stop.
The native collector and an independent topology probe both assert split PCs.
This path does not substitute the producer's test host for the GNOME consumer.
