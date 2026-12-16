# Browser recording protocol

The canonical contract, schemas, shared extension and conformance vectors are
vendored under [browser-protocol](../browser-protocol/README.md). Its exact Git
revision is recorded in [PINNED_COMMIT](../browser-protocol/PINNED_COMMIT).
GNOME packages version 0.2.50 with a D124 identity overlay. The original
tree proof and the overlay digests are both verified by make lint. Remove
the overlay when the shared D-1321 extension lands. Keep all four native
registrations until the previous extension retires. Run the extension suite with
`ZIRMETO_TEST_NATIVE_HOST_FIXTURE=$PWD/browser-protocol/tests/browser_host_fixture.py node --test browser-extension/tests/*.test.cjs`.

The current pin, `4ac1eece`, ships companion 0.2.49: a remote receiver is captured only after fresh inbound
audio packets prove it (`packetProof`, 0.2.49, #136, D-1452) and Start/Stop waits are bounded (0.2.48, #134,
D-1440). 0.2.47 (#130) can start the popup's whole-tab recording as an independent service capture for an app that
configures `whole-tab-service-v1`; GNOME does not opt in yet, so that Start stays the direct whole-tab capture.
Before it, `b918596e` shipped companion 0.2.46 with `calls-v2` (#132, #133, D-1441/D-1442): the
extension hooks built-in meeting sites only (and sites the user enables), and pushes `callStarted`/`callEnded`
events and `meetings` rows with `hook`, `callId` and `service`. GNOME adopts it in D-1443: thin native hosts, one
browser service that owns every capture, the shared calls-v2 recording policy, and the Linux PipeWire fallback
(see [call-lifecycle.md](call-lifecycle.md)).
Before it, `0ee15022` shipped companion 0.2.45: control reconnects are bounded by a persisted churn budget
(0.2.45, #126, D-1401) and the MAIN-world WebRTC hook setup tolerates modified prototypes (0.2.44, #125, D-1402).
It also brought the service lifecycle, start-budget and simple call-signal specifications (#127, #129, #132) and the
event-gated Nextcloud Talk silence regression test (#131, D-1387).
Before it, `a29b6d5f` shipped companion 0.2.43: an open popup mirrors finalized verified call signals
(#124, D-1363), worker-generated microphone lineage survives the capture filter and PCM gate (#123, D-1362),
interrupted receivers drop the receive hold and counter continuity (0.2.42, #121, D-1279), and Google Meet calls
whose microphone goes through a worker plus Teams calls through remote silence are detected (0.2.41, #120, D-1278).
Before it, `37914d50` shipped companion 0.2.40 unchanged; on top of `f0927dc6` it only synced the vendored
zirmeto-ux strings to `fa9713c` (#119, D-1266), made the 4-person Talk gate wait for all three receiving peers
(#117, D-1246) and moved upstream CI to Node 24 actions (#118). Since `f0927dc6`, extension hooks stay out of security-challenge
(Turnstile, reCAPTCHA) frames (#116, D-1217), lost meeting frames recover without a reload after an app Stop
(0.2.39, #115), popups are notified immediately when record requests
settle or expire (#113), the popup reports an active call whether or not the
Zirmeto desktop app is connected (#109, D-1153), lists Talk participants before recording starts, asks
for a reload when a tab's relay arrived after the page and reconnects on open (#108), offers an explicit
whole-tab fallback with connection details, and uses the reviewed zirmeto-ux translations (#107, D-1075).
On top of `a5eee34` (companion 0.2.31), it keeps the zirmeto.talk Saturn mark and the
zirmeto-ux brand tokens, with the `companion.privacy` footer (D-976). On top of `39f3d9b` (companion 0.2.30), it keeps
popup-initiated Start and Stop (`popup-record-v1`,
D-983) routed through the connected app's own manual `start`/`stop` commands (this app does not opt in with
`recordRequests` yet, so the popup's Start stays disabled with its "this Zirmeto version" reason), plus Nextcloud Talk
live-room verification when a joined room predates the speaker's audio PC (`0.2.29`, D-982). On top of
`572397f` (companion 0.2.28), it keeps microphone lineage through WebAudio and
`MediaStream.clone()`, so automatic recording starts on Microsoft Teams and other sites that
process the microphone, with tabs opened before the update asked to reload (hook revision 3). It keeps browser-sourced `Me` capture on
separated WebRTC calls (`captureLocal: true` on `start` and `resumeCapture`, sent only to a
companion advertising `sender-me-v1`; an older companion keeps the app's own microphone for `Me`),
one `Me` source per microphone across peer connections (a sender that switches to another microphone becomes its own source), sender mute judged on the render clock,
`getDisplayMedia` display-share audio exclusion (track and stream clones) from `local` sender and
`media` preview capture, a reload-required answer for a page hook older than that exclusion, and
updated D68
`live-folder` and D58 `conformance/refusals` vectors: separated WebRTC calls never open or fall
back `Me` to a raw OS microphone, accepting `Me` gaps across page reloads rather than capturing
unmuted hardware audio while muted in the meeting. Earlier pins include companion 0.2.20 (`85ce233`) with the tab-scoped status popup
(#67/#68). It retains invalidated-relay recovery (#64), extension-owned health and loss-cause diagnostics
(#65), and the English UTF-8 relay sample (#66). It also includes the committed
Stop clock placement fix (#63). Native D69 writer adoption is merged in main;
app-side health presentation remains separate work. The previous pin, `8a3f856c` (protocol main with PR #61, D61.1: steady drift follows the capture clock; on #56: a capture context re-anchors after a render stall; on #55, D68: the live-folder driver's monotonic session clock; on #54, D68.1: every capture AudioContext keeps real time; on #45 and #44: a return before the fallback commits restores at once; either writer form, with the absence in the file), shipped companion 0.2.15, whose capture contexts feed an inaudible constant (6e-8) to their output so Chromium never moves a silent capture graph onto a slow timer, re-anchor forward after a render stall so later chunks are not placed early, and whose browser `track` packets carry
the D61 clock facts (copied into session.json and x["codemyriad.io"].tracks, record-only)
and the span's `documentGeneration` (a live watchdog hint, never written to files). Its
`ok:false` results carry a D58 result `code`, and its native resume packet carries the
command's `requestId`, so a refused resume is keyed to its own ask. It keeps authoritative page-state
publication and a coherent multi-tab inventory. Call identity and the hook
baseline survive worker restarts; persisted addresses use bounded fingerprints.
A worklet must prove its render clock is advancing before source PCM is armed;
per-source readiness failures remain visible while healthy sources keep running.
D33 records explicit end causes
and permits `othersSource.reason: restored` only for a retained browser connection
returning with fresh PCM after fallback; older recordings remain readable.

Run `python3 browser-protocol/verify.py --pinned browser-extension` to verify
both the Git snapshot and extension bytes. Update with
`build-aux/vendor-browser-protocol.sh /path/to/upstream FULL_COMMIT` after the
shared change has landed upstream. Install `browser-protocol/requirements-test.txt`
to run the request-derived stdio conformance suite.

## Browser call lifetime

calls-v2 (D-1443): the companion decides when a call starts and ends; the
service follows the shared policy (`browser-protocol/conformance/calls`). A
reload holds the recording for 30 s for the same tab's next call; a hang-up,
navigation or closed tab stops it. When the browser audio link is lost while
the call goes on, the recording continues on the computer's sound and the
service asks the browser once per loss and control connection to resume it in
the same folder (D52.5). See [call-lifecycle.md](call-lifecycle.md).

The private recording harness (`tests/recording/call-signals.mjs`,
`app-control.mjs`, `live-folder.mjs`) proves these with the real companion.


## Source I/O retirement

Merged protocol PR #28 supplies the source-isolation fix pinned by this branch.
An active capture's ended physical span returns `state/source/retired:true`;
its cleanup and in-flight chunks cannot mean the whole capture was saved.
Capture finalization returns `state/command`. Failed spans are fenced locally,
healthy sources and the microphone continue, and a live source retries a new ID.
The pin is protocol main 85ce233 (#67/#68, companion 0.2.20), on f537d9ce
(#64–#66, companion 0.2.18), on cf9beaa (#63,
committed Stop clock placement), on b8a493a (#62, D69/D69.1 contract), on 8a3f856c (PR #61, D61.1: steady capture-clock drift is followed
without spurious gap steps, while confirmed stalls re-anchor forward; companion 0.2.15),
on e3724c6 (PR #60: a failed/retired span releases its mute hold), on 4451bf0 (PR #58:
the live-folder driver maps the session origin at its own instant), on cf04e024 (PR #56, D61.1: a render stall re-anchors every span of its
capture context forward from the stalled frame, judged on fresh getOutputTimestamp levels; the
host sees only an offset jump and writes its `jump` gap; companion 0.2.14), on ab2823c2 (PR #55,
D68: the live-folder driver times every request and observation on the monotonic clock, its
session origin mapped once, and the control relay stamps each frame on it too), on 54e0006b (PR
#54, D68.1: an inaudible 6e-8 ConstantSource feeds each capture AudioContext's output, so Chromium's silent-sink suspender never moves it onto a slow timer;
captured PCM is unchanged; companion 0.2.13), on e68ebca (PR #53: the live-folder driver reads a
process's exact argv, `/proc` on Linux and `KERN_PROCARGS2` on macOS, and a host runs its whole
command as consecutive arguments), on 98b3513 (PR #52, the shared test 2 live-folder driver, with
#49's live-folder oracle, #48's presence from the D55 placement and #47's placement golden), on
protocol commit 854f4ada (PR #45: the uncommitted-return vector accepts GNOME's kept
othersSource as well as Mac's none/lost then browser/restored, both with the Others absent over the
loss), on protocol commit dba4a327 (PR #44, Mac #134: a call that returns before its fallback
commits restores at once, heard or not; GNOME keeps its written othersSource and writes nothing),
on protocol commit c0284a6f (PR #43, Mac #113: the host joins only a committed
fallback, whose othersSource system/lost is written once the fallback device admits its first
buffer, so the app asks to resume only after that commit, on every control connection; the
`fallbackCommitted` lifecycle step field and two D52.5 cases; an empty gap entry, `durationMs`
and `frames` both 0, is valid and is no range, a mixed one is invalid), on top of protocol
commit 981fb4d5 (PR #42, the D63 corpus vectors: `activeSeconds` bands,
`personActiveSeconds`, `fallback`, `turnCases` and `wordMidpoints` in corpus.json, with
fallback.json, writedown.json and their oracles), on top of protocol commit e6d39987 (PR #41, multistream corpus v2: named `constants`
and a hand-written `expected` block in corpus.json, a third voice, real D49 and seam overlaps,
bleeds both ways, a noisy gapped remote, `captureOutcome`, floor oracle), on top of
protocol commit 032e98fc (the PR #40 merge with Mac's follow-ups, on the PR #39 merge, D61: browser clock facts on `track`,
a span's `documentGeneration` and the departed-generation watchdog rule), on top of
protocol commit 364c87b9 (PR #38, Mac's follow-ups to #37, on the PR #37 merge: the native resume packet carries the ask's `requestId`, a fresh UUID per ask), on top of
the merge commit of protocol PR #36, d789cf30 (the D58 refusal vector follow-ups), on top of
protocol PR #35, 71d9bc4 (D58 classified refusals: the session `refusals` member, optional
`ok:false` result codes and the `conformance/refusals` vectors), on top of protocol PR #34,
95b647aa (D57: the app asks to resume only after the
extension stops reporting the tab's session, `pageState` in the auto-start vectors, the `documentChanged`
watchdog frame for a fast reload's dead spans, and `keepOnNavigation` on the resume Start), on top of
protocol PR #33, 941a82cb, which adds vectors
only (a frame arriving at the 45 s deadline is too late; other-generation rows
drive a lost recording's grace timers) to #32's D52.5 rules (ask-once resume, no
second recording, the 45 s PCM_STALE_AFTER and its watchdog vectors), on top of #31's
heartbeat-v1 and audio transport liveness (D52.4). Companion 0.2.18 answers the
app's control pings (0.2.9), adds the result codes (0.2.10), the resume `requestId` (0.2.11),
the D61 track fields (0.2.12), real-time capture contexts (D68.1, 0.2.13) and the render-stall
re-anchor (D61.1, 0.2.14) and steady-drift handling (D61.1, 0.2.15); see
[call-lifecycle.md](call-lifecycle.md). Conformance
runs give every case a private ZIRMETO_LIBRARY_DIR, which
tests/conformance_host.py requires.

Selecting a browser category permanently includes already discovered sources,
even one that failed before declaring a track. Rejected selection changes roll
back that expectation. Periodic WAV flush/fsync failures retire only that writer
and checkpoint every healthy writer. Manifest and directory durability errors
remain fatal; they are never downgraded into a per-source response.

### Broker lifecycle: the service updates itself (D-1406)

GNOME follows SPEC-CONTROL "Host and broker lifecycle". One broker serves the
user across installations: the one listening wins, and a candidate that loses
the `.lock` election exits without touching it. Clients (the app's one
pushed link, Settings, setup, BuildRefresh and the thin native hosts) only
connect, or start a broker when none listens. The app checks one integer
app↔service protocol, now 3 (`broker_lifecycle.PROTOCOL`), in its link's
`ready` reply and in `ensure_service`, never the broker's build identity, and
never terminates a compatible broker. A broker speaking another protocol is
kept; the app reports it as `brokerStale` ("Couldn’t connect. The connection
service isn’t available right now.") until a compatible broker answers. The
thin hosts relay frames and judge nothing (D-1441).

The broker alone ends itself: on SIGTERM/SIGINT, on its idle timeout, and once
idle after its **own** installation changed. Every 10 s, off the accept loop, it
compares the build it loaded (status `identity`, diagnostic only) with its own
`build-info.json` (a Flatpak asks the host for its current deployment, as the
app's own update check does). An update still being installed is not a change
yet. Unfinished captures, Starts in flight (browser or PipeWire fallback) and
Record batches defer the exit, decided under the same lock as Start; a Start
that takes the lock after that decision starts nothing. An update to another installation has no bearing on it.

A broker from before protocol 3 cannot update itself. A newer client asks it,
only while its status is idle, to close through its own `shutdown` request,
which that broker rechecks under its lock; the client then waits for its lock
before starting one replacement. That happens once and only goes up, so two
installations settle. Protocol 3 brokers refuse `shutdown` and still report
`idleShutdown`, so older clients ask (and are refused) rather than signal them.
Brokers from before 2026-11-06 (no `idleShutdown`) are no longer signalled:
they are reported incompatible until they exit. SIGTERM takes the broker's
normal capture-finalization path. BuildRefresh checks broker activity before
restarting the app, and leaves the broker running.

Native messaging hosts never start or retire a broker (D-1440): the control
host and the audio host only connect. With no broker listening, the control host
exits cleanly and the companion reconnects with its own backoff; an independent
Start or resume is refused. The app starts the broker. A status reply reads each
capture's last published snapshot when a checkpoint holds the capture lock.

### Browser loss evidence

A lost Stop keeps its optional bounded ASCII `cause` and the first 1,000
characters of its `problem` on the committed `othersSource` event as `cause` and
`detail`. Unknown future identifiers remain opaque; malformed diagnostic causes
are ignored. The fields do not alter fallback, selection or Stop policy. An audio
transport EOF records `transportClosed`. Cleanup after an earlier loss does not
replace that loss's evidence, and a normal explicit Stop adds no loss evidence.

## Extension health in GNOME (D72)

The broker projects each reconciled control peer’s optional hello diagnostics and
`status.browserHealth` without inferring meeting readiness. Setup completes only
when connected profiles support multi-stream capture and none explicitly reports
`filesOk: false`. Missing, pending or malformed self-check diagnostics remain
unknown and do not block Done or request file repair. Only explicit false shows
the files-missing line. Version comparison is diagnostic wording; recording
remains capability-gated.
Only an extension-reported, non-idle `reloadRequired` tab gets reload guidance.
The explicit app `reload-tab` request is scoped by `browserId` and `tabId`; the
broker rechecks capability, health and busy state before sending `reloadTab`.
Acknowledgement does not mark a tab healthy: fresh extension status must do that.
Details renders a saved loss cause only for a committed browser-to-system fallback;
legacy, unknown and lifecycle causes use the catalog’s neutral `other` wording.
