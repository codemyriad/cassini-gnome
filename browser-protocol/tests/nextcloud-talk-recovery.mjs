import {enableFixtureSite} from './support/enable-fixture-site.mjs';
// A muted observer joins four remote Talk participants. Check the same call ID
// across silence, local mute and a control reconnect, then verify the saved tracks.
import assert from 'node:assert/strict';
import {createServer} from 'node:net';
import {generateKeyPairSync,createHash} from 'node:crypto';
import {cp,mkdir,mkdtemp,readFile,writeFile,chmod,rm} from 'node:fs/promises';
import os from 'node:os';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {joinNextcloudTalk,talkMediaState} from '../scenarios/nextcloud-talk.mjs';
import {openPopupForTab,recheckPopup} from './support/popup-check.mjs';
import {RecoveryError,classifyFailure} from './support/nextcloud-talk-recovery-helpers.mjs';
import {installRtcTopologyProbe,waitRtcTopology} from './rtc-topology-probe.mjs';

const {chromium} = await import(process.env.PLAYWRIGHT_MODULE || 'playwright');
const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const callURL = process.env.NEXTCLOUD_TEST_CALL_URL;
assert.ok(callURL, 'NEXTCLOUD_TEST_CALL_URL must name a disposable local Talk room');
const room = new URL(callURL);
assert.ok(['127.0.0.1', 'localhost', '[::1]'].includes(room.hostname),
  'Automated recording tests must not join public or production rooms');
const otherCallURL = process.env.NEXTCLOUD_TEST_OTHER_CALL_URL;
assert.ok(otherCallURL, 'NEXTCLOUD_TEST_OTHER_CALL_URL must name another disposable room');
const otherRoom = new URL(otherCallURL);
assert.equal(otherRoom.origin, room.origin, 'navigation check requires the same disposable backend');
assert.notEqual(otherRoom.pathname, room.pathname, 'navigation check requires a different room');

const artifactName = process.env.CASSINI_RECOVERY_ARTIFACT || 'nextcloud-talk-recovery.json';
const incidentWindowMs = Number(process.env.CASSINI_INCIDENT_WINDOW_MS || 125000);
const silenceWindowMs = Number(process.env.CASSINI_SILENCE_WINDOW_MS || 40000);
const diagnosticOnly = process.env.CASSINI_RECOVERY_DIAGNOSTIC === '1';

const temporary = await mkdtemp(path.join(os.tmpdir(), 'cassini-nextcloud-recovery-'));
const extension = path.join(temporary, 'extension');
const profile = path.join(temporary, 'profile');
const audioRoot = path.join(temporary, 'recordings');
const hosts = path.join(profile, 'NativeMessagingHosts');
await cp(path.resolve(process.env.CASSINI_TEST_EXTENSION || path.join(root, 'extension')), extension, {recursive: true});
await Promise.all([mkdir(audioRoot), mkdir(hosts, {recursive: true}), mkdir(path.join(root, 'artifacts'), {recursive: true})]);

const manifestPath = path.join(extension, 'manifest.json');
const manifest = JSON.parse(await readFile(manifestPath, 'utf8'));
const {publicKey} = generateKeyPairSync('rsa', {modulusLength: 2048});
const key = publicKey.export({type: 'spki', format: 'der'});
manifest.key = key.toString('base64');
await writeFile(manifestPath, JSON.stringify(manifest));
const id = [...createHash('sha256').update(key).digest('hex').slice(0, 32)]
  .map(c => String.fromCharCode(97 + parseInt(c, 16))).join('');
assert.notEqual(id, 'pcafdaahfhjiolfpfnlhmljfgoabbaij');

// Opaque anonymizer for all identifiers so artifacts never contain raw IDs or URLs.
const aliasTables = new Map();
function alias(kind, value) {
  if (value == null || value === '') return null;
  let table = aliasTables.get(kind);
  if (!table) { table = new Map(); aliasTables.set(kind, table); }
  if (!table.has(value)) table.set(value, `${kind}-${table.size + 1}`);
  return table.get(value);
}

const t0 = Date.now();
const elapsed = () => Date.now() - t0;
let phase = 'init';
let control = null;
let controlEpoch = 0;
const events = [];
const controlListeners = new Set();
const transitions = [];
const pageErrors = [];
let targetTabId = null;
let lastMeetingKey = null;

function recordTransition(kind, details) {
  transitions.push({tMs: elapsed(), phase, kind, ...details});
  if (transitions.length > 600) transitions.shift();
}

function summarizeMeeting(event) {
  const row = targetTabId == null
    ? event.meetings?.[0]
    : event.meetings?.find(m => m.tabId === targetTabId);
  if (!row) return {present: false, meetingCount: event.meetings?.length ?? 0};
  return {
    present: true,
    sourceCount: row.sourceCount,
    heard: row.heard === true,
    sourceCountKnown: row.sourceCountKnown === true,
    pageState: row.pageState ?? null,
    doc: alias('doc', row.browserDocumentId),
    srcDoc: alias('srcdoc', row.documentGeneration),
    call: alias('call', row.callId),
  };
}

const socket = path.join(temporary, 'control.sock');
const server = createServer(peer => {
  control = peer;
  const epoch = ++controlEpoch;
  recordTransition('controlConnected', {epoch});
  let pending = '';
  peer.setEncoding('utf8');
  peer.on('data', data => {
    pending += data;
    for (let end; (end = pending.indexOf('\n')) >= 0;) {
      const msg = JSON.parse(pending.slice(0, end));
      msg._epoch = epoch;
      msg._at = elapsed();
      events.push(msg);
      if (msg.type === 'callStarted' || msg.type === 'callEnded') {
        recordTransition(msg.type, {call:alias('call',msg.callId), reason:msg.reason});
      } else if (msg.type === 'meetings') {
        const m = summarizeMeeting(msg);
        const key = JSON.stringify(m);
        if (key !== lastMeetingKey) {
          lastMeetingKey = key;
          recordTransition('meetings', m);
        }
      } else if (['hello', 'configured', 'recordRequestsConfigured'].includes(msg.type)) {
        recordTransition(msg.type, {
          epoch,
          capabilities: msg.capabilities ?? undefined,
          enabled: msg.enabled ?? undefined,
        });
      }
      pending = pending.slice(end + 1);
      for (const notify of [...controlListeners]) notify();
    }
  });
  peer.on('close', () => {
    if (control === peer) control = null;
    recordTransition('controlClosed', {epoch});
    for (const notify of [...controlListeners]) notify();
  });
});
await new Promise(resolve => server.listen(socket, resolve));

for (const [name, fixture] of [['io.codemyriad.cassini', 'browser_host_fixture.py'], ['io.codemyriad.cassini.control', 'control_host_fixture.py']]) {
  const host = path.join(temporary, name + '.py');
  await writeFile(host,
    `#!/usr/bin/env python3\nimport os,sys\n` +
    `os.environ['CASSINI_LIBRARY_DIR']=${JSON.stringify(audioRoot)}\n` +
    `os.environ['CASSINI_CONTROL_SOCKET']=${JSON.stringify(socket)}\n` +
    `sys.argv=[${JSON.stringify(path.join(root, 'tests', fixture))},${JSON.stringify(audioRoot)}]\n` +
    `exec(compile(open(sys.argv[0]).read(),sys.argv[0],'exec'))\n`);
  await chmod(host, 0o700);
  await writeFile(path.join(hosts, name + '.json'), JSON.stringify({
    name, description: 'Private Nextcloud recovery test host', path: host, type: 'stdio',
    allowed_origins: [`chrome-extension://${id}/`]
  }));
}

async function wave(frequency) {
  const rate = 48000, frames = rate * 8, data = Buffer.alloc(44 + frames * 2);
  data.write('RIFF'); data.writeUInt32LE(data.length - 8, 4);
  data.write('WAVEfmt ', 8); data.writeUInt32LE(16, 16);
  data.writeUInt16LE(1, 20); data.writeUInt16LE(1, 22);
  data.writeUInt32LE(rate, 24); data.writeUInt32LE(rate * 2, 28);
  data.writeUInt16LE(2, 32); data.writeUInt16LE(16, 34);
  data.write('data', 36); data.writeUInt32LE(frames * 2, 40);
  for (let i = 0; i < frames; i++) {
    const envelope = 0.3 + 0.7 * Math.sin(Math.PI * (i / rate % 1)) ** 2;
    data.writeInt16LE(Math.round(frequency ? 6000 * envelope * Math.sin(2 * Math.PI * frequency * i / rate) : 0), 44 + i * 2);
  }
  const file = path.join(temporary, 'input-' + frequency + '.wav');
  await writeFile(file, data);
  return file;
}

async function until(check, waitKey, timeout = 30000) {
  const deadline = Date.now() + timeout;
  while (Date.now() < deadline) {
    const value = await check();
    if (value) return value;
    await new Promise(resolve => setTimeout(resolve, 100));
  }
  throw new RecoveryError('timeout', {waitKey, deadlineMs: timeout});
}

function controlEvent(check, waitKey, timeout = 30000) {
  return new Promise((resolve, reject) => {
    const finish = (value, error) => { clearTimeout(timer); controlListeners.delete(changed); error ? reject(error) : resolve(value); };
    const changed = () => { try { const value = check(); if (value) finish(value); } catch (error) { finish(null, error); } };
    const timer = setTimeout(() => finish(null, new RecoveryError('timeout', {waitKey, deadlineMs: timeout})), timeout);
    controlListeners.add(changed);
    changed();
  });
}

const inventory = () => events.filter(e => e.type === 'meetings').at(-1)?.meetings || [];
const sharedArgs = ['--autoplay-policy=no-user-gesture-required', '--disable-audio-output', '--use-fake-device-for-media-stream', '--use-fake-ui-for-media-stream'];
const userAgent = 'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/150.0.0.0 Safari/537.36';

async function setTalkMuted(page, muted) {
  const pattern = muted ? /^Mute(?: audio)?(?: \(.*\))?$/i : /^Unmute(?: audio)?(?: \(.*\))?$/i;
  const button = page.getByRole('button', {name: pattern}).first();
  if (await button.isVisible().catch(() => false)) {
    await button.click();
  }
}

// Waits (failure-only bound) until Talk's own control shows the requested mute state.
async function confirmTalkMuted(page, muted) {
  const pattern = muted ? /^Unmute(?: audio)?(?: \(.*\))?$/i : /^Mute(?: audio)?(?: \(.*\))?$/i;
  await page.getByRole('button', {name: pattern}).first().waitFor({state: 'visible', timeout: 15000});
}

async function inspectPopup(popup) {
  await recheckPopup(popup);
  return popup.evaluate(() => ({
    status: document.getElementById('status')?.textContent || null,
    recordHidden: document.getElementById('record')?.hidden ?? null,
    recordDisabled: document.getElementById('record')?.disabled ?? null,
    recordAction: document.getElementById('record')?.dataset?.action || null,
    participantsCount: document.querySelectorAll('#participant-list li').length,
  }));
}

let observer, meeting, popup;
const participants = [];
const remotePages = [];
let success = false;
const report = {
  extensionVersion: manifest.version,
  diagnosticOnly,
  incidentWindowMs,
  silenceWindowMs,
  phases: {},
  cases: [],
  divergence: null,
};

try {
  // Launch observer with silent local mic (wave(0)) and 4 remote speaking participants.
  observer = await chromium.launchPersistentContext(profile, {
    channel: 'chromium', headless: true, userAgent, permissions: ['microphone', 'camera'],
    args: [...sharedArgs, `--disable-extensions-except=${extension}`, `--load-extension=${extension}`,
      `--allowlisted-extension-id=${id}`, `--use-file-for-fake-audio-capture=${await wave(0)}`]
  });
  await observer.addInitScript(installRtcTopologyProbe);
  await enableFixtureSite(observer,id,callURL);
  meeting = await observer.newPage();
  meeting.on('pageerror', error => pageErrors.push(error?.name || 'Error'));

  phase = 'passive';
  await joinNextcloudTalk(meeting, {url: callURL, name: 'Cassini observer', muted: true});
  for (const [name, frequency] of [['Peer One', 440], ['Peer Two', 660], ['Peer Three', 880], ['Peer Four', 1100]]) {
    const browser = await chromium.launch({
      channel: 'chromium', headless: true,
      args: [...sharedArgs, `--use-file-for-fake-audio-capture=${await wave(frequency)}`]
    });
    participants.push(browser);
    const context = await browser.newContext({permissions: ['microphone', 'camera'], userAgent});
    const page = await context.newPage();
    remotePages.push(page);
    await joinNextcloudTalk(page, {url: callURL, name, muted: false});
  }

  // Independent WebRTC proof that Talk is receiving live RTP from all 4 remote peers,
  // obtained before asserting any extension inventory or issuing a Start.
  const initialTopology = await waitRtcTopology(meeting, {receivingPeers: 4, timeout: 45000});
  const mediaState = await talkMediaState(meeting);
  recordTransition('rtcTopologyReady', {
    peerCount: initialTopology.length,
    remoteAudioDom: mediaState.remoteAudio,
  });

  const row = await controlEvent(() => inventory().find(m => m.sourceCount >= 4 && m.heard === true),
    'inventory_ready', 30000);
  targetTabId = row.tabId;
  recordTransition('phaseStart', {sourceCount: row.sourceCount, heard: row.heard});

  const configure = async () => {
    const index = events.length;
    control.write(JSON.stringify({type:'configure',capabilities:['calls-v2']})+'\n');
    return controlEvent(()=>events.slice(index).filter(e=>e.type==='meetings').at(-1)?.meetings.find(m=>m.tabId===targetTabId&&m.callId),'active_snapshot');
  };
  const initialCallGen = (await configure()).callId;
  popup = await openPopupForTab(observer,id,targetTabId);
  assert.equal((await inspectPopup(popup)).recordDisabled,false);
  // Start one separate-track recording (1 local + 4 remote).
  const startId = 'recovery-start-1';
  control.write(JSON.stringify({
    type: 'command', requestId: startId, action: 'start', tabId: targetTabId, mode: 'tracks',
    independent: true, captureLocal: true, microphone: false, keepOnNavigation: true, callGeneration: initialCallGen
  }) + '\n');
  const started = await controlEvent(() => events.find(e => e.type === 'result' && e.requestId === startId), 'start_result');
  assert.equal(started.ok, true, `start failed: ${started.code ?? 'unknown'}`);
  const callStartMs = Date.now();
  const directory = started.status.path;

  // Duplicate start must be refused as busy.
  const dupId = 'recovery-dup-start';
  control.write(JSON.stringify({
    type: 'command', requestId: dupId, action: 'start', tabId: targetTabId, mode: 'tracks',
    independent: true, captureLocal: true, microphone: false, keepOnNavigation: true, callGeneration: initialCallGen
  }) + '\n');
  const dupResult = await controlEvent(() => events.find(e => e.type === 'result' && e.requestId === dupId), 'duplicate_start_result');
  assert.equal(dupResult.ok, false, 'duplicate start must be refused');
  assert.equal(dupResult.code, 'busy', 'duplicate start must return busy');

  await setTalkMuted(meeting,false);
  await until(async () => {
    try {
      const m=JSON.parse(await readFile(path.join(directory,'session.json'),'utf8'));
      return m.tracks.filter(t=>t.kind==='remote').length>=4 && m.tracks.some(t=>t.kind==='local');
    } catch {return false;}
  },'captured_tracks_ready',30000);
  async function recordedMs(kind) {
    const saved = JSON.parse(await readFile(path.join(directory,'session.json'),'utf8'));
    const durations = saved.tracks.filter(t => t.kind === kind).map(t => 1000 * t.frames / t.sampleRate);
    report.phases[phase] = {kind, recordedMs: durations.map(Math.round), state: saved.state};
    return Math.max(0, ...durations);
  }
  phase = 'remoteSilence';
  for(const remote of remotePages) await setTalkMuted(remote,true);
  await Promise.all(remotePages.map(remote => confirmTalkMuted(remote, true)));
  // The generated local microphone supplies silent PCM while all remote mics are muted.
  const silenceTarget = await recordedMs('local') + silenceWindowMs;
  await until(async ()=>(await recordedMs('local'))>=silenceTarget,'sustained_remote_silence',silenceWindowMs+30000);
  await setTalkMuted(meeting,true);
  assert.equal((await configure()).callId,initialCallGen);
  phase = 'reconnect';
  const previous = controlEpoch;
  control.destroy();
  await controlEvent(()=>controlEpoch>previous && events.some(e=>e._epoch===controlEpoch && e.type==='hello'),'reconnect');
  assert.equal((await configure()).callId,initialCallGen);
  const beforeUnmute = await meeting.evaluate(() => cassiniRtcTopology());
  for(const remote of remotePages) await setTalkMuted(remote,false);
  await Promise.all(remotePages.map(remote => confirmTalkMuted(remote, false)));
  await waitRtcTopology(meeting, {previous: beforeUnmute, receivingPeers: 4});
  await setTalkMuted(meeting,false);
  assert.equal((await configure()).callId,initialCallGen);
  phase = 'continuedRecording';
  await until(async ()=>(await recordedMs('remote'))>=incidentWindowMs,'continued_remote_audio',incidentWindowMs+30000);
  // Stop recording and verify saved tracks + manual Start availability without reload.
  phase = 'manualAfterStop';
  const stopId = 'recovery-stop-1';
  control.write(JSON.stringify({type: 'command', requestId: stopId, action: 'stop', tabId: targetTabId, independent: true, reason: 'user'}) + '\n');
  const stopped = await controlEvent(() => events.find(e => e.type === 'result' && e.requestId === stopId), 'stop_result', 30000);
  assert.equal(stopped.ok, true, `stop failed: ${stopped.code ?? 'unknown'}`);
  const finalManifest = JSON.parse(await readFile(path.join(directory, 'session.json'), 'utf8'));
  const remoteTracks = finalManifest.tracks.filter(t => t.kind === 'remote');
  const localTracks = finalManifest.tracks.filter(t => t.kind === 'local');
  // Phase 2 intentionally mutes all 4 remote peers for the silence window, which can legitimately record
  // a silence/stall warning (state='interrupted', non-I/O) while keeping all 5 tracks and user stop reason.
  assert.ok(['completed', 'interrupted'].includes(finalManifest.state), `unexpected manifest state=${finalManifest.state}`);
  assert.notEqual(finalManifest.problemKind, 'io', 'saved session must not suffer an I/O failure');
  assert.equal(finalManifest.events?.at(-1)?.reason, 'user', 'recording must end with explicit user stop, never pageGone');
  assert.equal(remoteTracks.length, 4, 'saved recording must contain 4 remote tracks');
  assert.equal(localTracks.length, 1, 'saved recording must contain 1 local track');

  const postStopPopup = await inspectPopup(popup);
  assert.equal(postStopPopup.status, 'Interactive media session detected');
  assert.equal(postStopPopup.recordAction, 'start');
  assert.equal(postStopPopup.recordDisabled, false, 'manual Start must remain enabled after Stop without reload');

  assert.ok(!events.some(e=>e.type==='callEnded' && e.callId===initialCallGen));
  // Phase 8: Navigation to a different room -> no state borrowed across navigation.
  phase = 'navigation';
  const leaveButton = meeting.getByRole('button', {name: 'Leave call', exact: true});
  await leaveButton.click();
  await leaveButton.waitFor({state: 'hidden', timeout: 15000});
  await controlEvent(()=>events.find(e=>e.type==='callEnded'&&e.callId===initialCallGen),'leave_ends_call',15000);
  await joinNextcloudTalk(meeting,{url:otherCallURL,name:'Cassini observer',muted:true});
  assert.equal((await inspectPopup(popup)).status, 'No call in progress');
  assert.deepEqual(pageErrors, []);
  success = true;
  console.log(`PASS Nextcloud Talk ongoing-call recovery (${manifest.version}, ${Math.round((Date.now() - callStartMs) / 1000)} s call)`);
} catch (error) {
  report.divergence = classifyFailure(error, {phase, tMs: elapsed()});
  if (!diagnosticOnly) throw error;
  console.log(`DIAGNOSTIC DIVERGENCE (${manifest.version}): ${JSON.stringify(report.divergence)}`);
} finally {
  report.summary = {
    success,
    controlEpochs: controlEpoch,
    pageErrorCount: pageErrors.length,
  };
  report.transitions = transitions;
  await writeFile(path.join(root, 'artifacts', artifactName), JSON.stringify(report, null, 2));
  await Promise.allSettled(participants.map(browser => browser.close()));
  await observer?.close();
  control?.destroy();
  await new Promise(resolve => server.close(resolve));
  await rm(temporary, {recursive: true, force: true});
}
