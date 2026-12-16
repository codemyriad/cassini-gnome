# Browser calls and automatic recording (calls-v2, D-1443)

Shared protocol pin: `b65b2a12` (companion 0.2.51, `calls-v2`). The policy is the
shared one in `browser-protocol/conformance/calls` (README, `policy.py`,
`policy-vectors.json`); `tests/test_call_policy.py` runs GNOME's copy against
every vector.

## One path

```
Chrome ── io.codemyriad.zirmeto.control ─┐  thin relays (browser_control_host.py,
Chrome ── io.codemyriad.zirmeto (audio) ─┤  browser_host.py): native frames <-> JSON lines
                                         ▼
                              browser service (browser_service.py)
                 control links (browser_peer.py) · policy (call_policy.py)
                 recordings (browser_captures.py -> browser_capture.py)
                 history (call_history.py) · PipeWire (pipewire_watch.py)
                                         │ pushed state diffs
                                         ▼
                              the app (browser_watch.py, main.py)
```

The hosts import nothing from the app and keep no state. With no service
running they answer Chrome's first frame with a refusal, so a request fails at
once. Every recording is a service capture: the audio relay hands the
companion's native Start to the registry, which admits it only with the
requestId of the service's own command (or a whole-tab popup grant).

The app keeps one connection (`role: application`) and receives the service's
top-level state fields as they change. Nothing polls.

## Calls

The companion hooks built-in meeting sites (and sites the user enables). A call
is a connected peer receiving live audio. It sends:

- `meetings` rows: `tabId`, `title`, `url`, `hook` (`ready`, `pending`,
  `unavailable`), `service` and, during a call, `callId`. A row set replaces the
  last one and reconciles missed events.
- `callStarted{tabId, callId}` and `callEnded{tabId, callId, reason}` with
  `peersClosed`, `navigated`, `reloaded` or `tabClosed`.

An older companion (no `calls-v2`) records manually only.

## Policy

With automatic recording on:

- `callStarted` starts a recording of that tab, unless the user stopped that
  same call.
- `callEnded` stops it (`callEnded`, or `tabClosed`). `reloaded` holds it for
  RELOAD_GRACE (30 s): the same tab's next call continues it in the same folder,
  otherwise it stops with `pageGone`.
- Turning automatic recording on picks up calls already in progress.
- An automatic recording that ends within FALSE_START (60 s) without remote
  speech (at least 1 s of 20 ms frames at or above −50 dBFS, `speech_gate.py`)
  is discarded to the trash.
- Every automatic start shows a notification with Stop and Move to Trash.
- Losing the control link stops nothing; the next snapshot reconciles.

## PipeWire fallback (Linux)

`pipewire_watch.py` follows the sound server's stream events (`pactl subscribe`). When the
browser has a microphone stream and an output stream for FALLBACK_START (2 s)
with no hooked call recording, the service records the computer: Me from the
microphone and The others from the computer's sound. It ends FALLBACK_END (10 s)
after the browser releases both streams. PipeWire does not identify tabs, so the
watcher uses playback stream IDs and opening times. It prefers streams opened
within 2 s of microphone acquisition. If none qualify, it follows existing
playback unless a new stream appears in the first 10 s. Muting keeps the
recording alive while that playback remains open. A replacement stream opening
within 2 s either side of the old one closing counts as a handoff, even during
mute. These estimates apply only to automatic end detection. An explicit Stop
still blocks automatic resumption until all browser streams close.

Shared streams, simultaneous playback, or joining muted long before opening
the microphone can still delay the stop. A delayed handoff while muted can
also look like a call ending.

A hooked call's `callStarted`
supersedes a young fallback (which is discarded) and never records a call twice.

## Lost browser audio

If the audio link closes while the call goes on, the recording continues on the
computer's sound (`othersSource` system/lost). Once the companion has released
the tab, the service asks it once per loss and control connection to resume
(`start` with `resumeCapture{captureId, timelineOriginMs, lostAtMs}`, D52.5).
The companion's native `resume` attaches to the same capture (D52.3c), and the
first fresh PCM restores the browser source (`browser/restored`).

## Diagnostic history

`call_history.py` keeps 7 days of content-free transitions in the state
directory: time, event, reason code, route, tab id, recording id, automatic.
No titles, URLs, names or audio. A recording's entries are purged when it is
deleted or discarded.
