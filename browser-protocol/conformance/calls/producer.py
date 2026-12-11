"""calls-v2 (D-1441) oracle: the extension's call events for one tab.

Inputs are what the hook and the browser observe, in monotonic milliseconds:

* `pc`: one peer connection's `connectionState` and its count of live remote audio
  tracks (receiver track readyState "live" on a transceiver that can receive);
* `navigate`: the top document was replaced, `"same"` (same URL without fragment, e.g. a
  reload) or `"other"`; same-document URL changes are not inputs: they end nothing;
* `tabClosed`; `tick` (time only);
* anything else (`micMuted`, `micUnmuted`, `remoteSilent`, `remoteSpeaking`, `sending`,
  `tabAudible`...) is inert: mute and silence never start or end a call.

Start: a connection in state "connected" with at least one live remote audio track. No
packet, energy or sending-microphone evidence is required, so joining muted starts.
End, once started: every connection seen by the hook is "closed" for CALL_END_GRACE_MS
(any non-closed connection, even a new one, cancels it), a top-document navigation
(`reloaded` / `navigated`, at once) or the tab closing (`tabClosed`, at once).
Call ids are hook-generated opaque tokens; here they are "call-1", "call-2", ...
"""
CALL_END_GRACE_MS = 2000
INERT = ('micMuted', 'micUnmuted', 'remoteSilent', 'remoteSpeaking', 'sending', 'tabAudible', 'urlChanged')


def run(steps):
    peers, call, closing_since, calls, closed, events = {}, None, None, 0, False, []

    def advance(now):
        nonlocal call, closing_since
        if call and closing_since is not None and now >= closing_since + CALL_END_GRACE_MS:
            events.append({'atMs': closing_since + CALL_END_GRACE_MS, 'event': 'callEnded', 'callId': call, 'reason': 'peersClosed'})
            call, closing_since = None, None

    for step in steps:
        now = step['atMs']
        advance(now)
        if closed:
            continue
        if 'pc' in step:
            peers[step['pc']] = (step['connection'], step.get('remoteAudio', 0))
        elif 'navigate' in step:
            if call:
                events.append({'atMs': now, 'event': 'callEnded', 'callId': call,
                               'reason': 'reloaded' if step['navigate'] == 'same' else 'navigated'})
            peers, call, closing_since = {}, None, None
            continue
        elif step.get('tabClosed'):
            if call:
                events.append({'atMs': now, 'event': 'callEnded', 'callId': call, 'reason': 'tabClosed'})
            peers, call, closing_since, closed = {}, None, None, True
            continue
        elif not step.get('tick') and not any(key in step for key in INERT):
            raise ValueError(step)
        if call is None and any(state == 'connected' and audio > 0 for state, audio in peers.values()):
            calls += 1
            call = 'call-%d' % calls
            events.append({'atMs': now, 'event': 'callStarted', 'callId': call})
        if call:
            if peers and all(state == 'closed' for state, _ in peers.values()):
                if closing_since is None:
                    closing_since = now
            else:
                closing_since = None
        advance(now)
    return events
