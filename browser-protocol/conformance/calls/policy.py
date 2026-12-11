"""calls-v2 (D-1441) oracle: the desktop app's automatic recording policy.

An independent reference for literal vectors, not production code. Times are monotonic
milliseconds. Each step is one input:

* `callStarted` / `callEnded`: the extension's pushed events ({tabId, callId[, reason]});
* `meetings`: a replacement snapshot, [{tabId, callId|null}] (initial, reconnect, update);
  it reconciles: a recording bound to a call whose row is missing, names no call or
  names another call has lost that call's end event (events are not replayed after a
  reconnect), so it stops, unless it is in a reload hold;
* `disconnected`: the control link dropped (never stops anything);
* `userRecord` (tabId), `userStop` / `userDiscard` (tabId or "pipewire");
* `remoteSpeech` (tabId or "pipewire"): the recording's others audio carried speech;
* `localSpeech` (tabId or "pipewire"): the recording's microphone track carried speech;
* `pipewire` ({mic, output}): whether the browser holds a microphone capture stream and
  an output stream (GNOME only; ignored on mac);
* `tick`: time only.

The browser route starts on a call (automatic recording on, not stopped by the user for
that call) and ends on that call's end signal: peersClosed -> callEnded, navigated ->
pageGone, tabClosed -> tabClosed. `reloaded` holds the recording RELOAD_GRACE_MS for the
same tab's next call, which continues it in the same folder; expiry ends it as pageGone.
Mute and silence are not inputs: nothing but these signals and the user ends a recording.

The Linux fallback records the browser's PipeWire output plus the microphone when no
recording runs and the browser has held a microphone and an output stream for
FALLBACK_START_MS; it ends when it has held neither for FALLBACK_END_MS. A hooked call
supersedes only a fallback that would be a false start: younger than FALSE_START_MS and
with no speech on either track. Any other fallback keeps the call, and the hooked call
is not recorded twice.

User Stop or Discard holds across routes until the browser has released both its
microphone and output stream: a Stop on either route blocks the fallback, and a Stop of
the fallback (which cannot tell which call it heard) also suppresses every call the hook
announces meanwhile. A Stop of a browser recording suppresses its own callId for good,
so a new call in the same tab may still start.

An automatic recording ended by a signal (not by the user) within FALSE_START_MS of its
start without remote speech is a false start: the app discards it.
"""
RELOAD_GRACE_MS = 30000
FALLBACK_START_MS = 2000
FALLBACK_END_MS = 10000
FALSE_START_MS = 60000
END_REASONS = {'peersClosed': 'callEnded', 'navigated': 'pageGone', 'tabClosed': 'tabClosed'}
PIPEWIRE = 'pipewire'


def run(case):
    auto, linux = case.get('autoRecord', True), case.get('platform', 'linux') == 'linux'
    recordings, suppressed, actions = {}, set(), []
    mic = output = False
    armed = quiet = None
    fallback_blocked = calls_blocked = False

    def act(now, action, key, **fields):
        value = {'atMs': now, 'action': action, 'route': PIPEWIRE if key == PIPEWIRE else 'browser'}
        if key != PIPEWIRE:
            value['tabId'] = key
        value.update(fields)
        actions.append(value)

    def start(now, key, call_id, automatic):
        recordings[key] = {'callId': call_id, 'since': now, 'automatic': automatic, 'speech': False,
                           'localSpeech': False, 'hold': None}
        fields = {'callId': call_id} if key != PIPEWIRE else {}
        act(now, 'start', key, automatic=automatic, **fields)

    def stop(now, key, reason):
        rec = recordings.pop(key)
        act(now, 'stop', key, reason=reason)
        if (reason not in ('user', 'superseded') and rec['automatic'] and not rec['speech']
                and now - rec['since'] < FALSE_START_MS) or reason == 'superseded':
            act(now, 'discard', key)

    def call_started(now, tab, call_id):
        rec = recordings.get(tab)
        if rec and rec['hold'] is not None:
            rec.update(callId=call_id, hold=None)
            act(now, 'continue', tab, callId=call_id)
            return
        if rec and rec['callId'] is None:
            rec['callId'] = call_id
            return
        if rec and rec['callId'] == call_id:
            return
        if rec:
            stop(now, tab, 'callEnded')
        if calls_blocked:
            suppressed.add((tab, call_id))
        if not auto or (tab, call_id) in suppressed:
            return
        fallback = recordings.get(PIPEWIRE)
        if fallback and fallback['automatic']:
            if fallback['speech'] or fallback['localSpeech'] or now - fallback['since'] >= FALSE_START_MS:
                suppressed.add((tab, call_id))
                return
            stop(now, PIPEWIRE, 'superseded')
        start(now, tab, call_id, True)

    def timers(now):
        due = []
        for key, rec in recordings.items():
            if rec['hold'] is not None:
                due.append((rec['hold'], 0, key))
        if PIPEWIRE in recordings and quiet is not None:
            due.append((quiet + FALLBACK_END_MS, 1, PIPEWIRE))
        if armed is not None:
            due.append((armed + FALLBACK_START_MS, 2, None))
        due = [item for item in due if item[0] <= now]
        return min(due) if due else None

    def eligible():
        return linux and auto and not recordings and mic and output and not fallback_blocked

    def settle(now):
        nonlocal armed, quiet, fallback_blocked, calls_blocked
        if not (mic or output):
            fallback_blocked = calls_blocked = False
        armed = (armed if armed is not None else now) if eligible() else None
        quiet = (quiet if quiet is not None else now) if PIPEWIRE in recordings and not (mic or output) else None

    for step in case['steps']:
        now = step['atMs']
        while True:
            fire = timers(now)
            if fire is None:
                break
            at, kind, key = fire
            if kind == 0:
                stop(at, key, 'pageGone')
            elif kind == 1:
                stop(at, PIPEWIRE, 'callEnded')
            else:
                start(at, PIPEWIRE, None, True)
            settle(at)
        if 'callStarted' in step:
            call_started(now, step['callStarted']['tabId'], step['callStarted']['callId'])
        elif 'callEnded' in step:
            event = step['callEnded']
            rec = recordings.get(event['tabId'])
            if rec and rec['callId'] == event['callId'] and rec['hold'] is None:
                if event['reason'] == 'reloaded':
                    rec['hold'] = now + RELOAD_GRACE_MS
                    act(now, 'hold', event['tabId'])
                else:
                    stop(now, event['tabId'], END_REASONS[event['reason']])
            elif rec and rec['hold'] is not None and event['reason'] == 'tabClosed':
                stop(now, event['tabId'], 'tabClosed')
        elif 'meetings' in step:
            rows = {row['tabId']: row.get('callId') for row in step['meetings']}
            for tab in [key for key in recordings if key != PIPEWIRE]:
                rec = recordings[tab]
                if tab not in rows:
                    if rec['hold'] is None:
                        stop(now, tab, 'pageGone')
                elif rows[tab] != rec['callId'] and rec['callId'] is not None and rec['hold'] is None:
                    stop(now, tab, 'callEnded')
            for tab, call_id in rows.items():
                if call_id is not None:
                    call_started(now, tab, call_id)
        elif 'userRecord' in step:
            tab = step['userRecord']
            if tab not in recordings:
                start(now, tab, step.get('callId'), False)
        elif 'userStop' in step or 'userDiscard' in step:
            key = step.get('userStop', step.get('userDiscard'))
            if key in recordings:
                rec = recordings[key]
                fallback_blocked = True
                if key == PIPEWIRE:
                    calls_blocked = True
                elif rec['callId'] is not None:
                    suppressed.add((key, rec['callId']))
                stop(now, key, 'user')
                if 'userDiscard' in step:
                    act(now, 'discard', key)
        elif 'remoteSpeech' in step:
            if step['remoteSpeech'] in recordings:
                recordings[step['remoteSpeech']]['speech'] = True
        elif 'localSpeech' in step:
            if step['localSpeech'] in recordings:
                recordings[step['localSpeech']]['localSpeech'] = True
        elif 'pipewire' in step:
            if linux:
                mic, output = step['pipewire']['mic'], step['pipewire']['output']
        elif not (step.get('tick') or step.get('disconnected')):
            raise ValueError(step)
        settle(now)
    return actions
