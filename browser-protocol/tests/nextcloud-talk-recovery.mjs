// Real Nextcloud Talk + signaling ongoing-call recovery regression (D-1363).
// Drives the real Talk UI and shipped extension on a disposable local stack
// (never a production room or real audio) with 1 local + 4 remote sources across:
//   - passive/muted join (no false admission; manual Start available)
//   - unmute -> verified active admission + recording start (no duplicate start)
//   - sustained remote silence: the 30 s received-media hold renews active, then withdraws
//   - remote speech return -> same-call recovery
//   - local mute/unmute -> withdrawal and same-call recovery
//   - control socket reconnect on the same document
//   - >120 s ongoing incident window with continuous renewals
//   - Stop -> manual recording still available without reload/rejoin
//   - navigation to a different room -> no state borrowed across navigation
// Records sanitized transitions only (no URLs, titles, names, raw IDs, paths or audio).
import assert from 'node:assert/strict';
import {createServer} from 'node:net';
import {generateKeyPairSync,createHash} from 'node:crypto';
import {cp,mkdir,mkdtemp,readFile,writeFile,chmod,rm} from 'node:fs/promises';
import os from 'node:os';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {joinNextcloudTalk,talkMediaState} from '../scenarios/nextcloud-talk.mjs';
import {openPopupForTab,recheckPopup} from './support/popup-check.mjs';
import {RecoveryError,classifyFailure,observeActiveContinuity,observeSilenceWithdrawal} from './support/nextcloud-talk-recovery-helpers.mjs';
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
// Failure-only bound from remote mute to unknown: 30 s received-media hold + 5 s producer
// withdrawal bound + 5 s sampling/click slack (SPEC-CONTROL "Received-media hold").
const silenceWithdrawalDeadlineMs = Number(process.env.CASSINI_SILENCE_WITHDRAWAL_DEADLINE_MS || 40000);
const renewalDeadlineMs = Number(process.env.CASSINI_RENEWAL_DEADLINE_MS || 15000);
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
let lastSignalKey = null;
let lastMeetingKey = null;
let lastActiveAt = null;
let maxActiveGapMs = 0;
let activeRenewals = 0;
let withdrawalCount = 0;

function recordTransition(kind, details) {
  transitions.push({tMs: elapsed(), phase, kind, ...details});
  if (transitions.length > 600) transitions.shift();
}

function summarizeSignal(event) {
  const tab = targetTabId == null
    ? event.tabs?.find(t => t.remoteAudio === 'separated') || event.tabs?.[0]
    : event.tabs?.find(t => t.tabId === targetTabId);
  if (!tab) return {present: false, tabCount: event.tabs?.length ?? 0};
  return {
    present: true,
    sequence: event.sequence,
    state: tab.callEvidence?.state ?? null,
    reason: tab.callEvidence?.reason ?? null,
    remoteAudio: tab.remoteAudio ?? null,
    adapterVersion: tab.callEvidence?.adapter?.version ?? null,
    doc: alias('doc', tab.documentGeneration),
    srcDoc: alias('srcdoc', tab.sourceDocumentGeneration),
    call: alias('call', tab.callEvidence?.callGeneration),
  };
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
    call: alias('call', row.callGeneration),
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
      if (msg.type === 'callSignals') {
        const s = summarizeSignal(msg);
        if (s.state === 'active') {
          activeRenewals++;
          if (lastActiveAt !== null) maxActiveGapMs = Math.max(maxActiveGapMs, msg._at - lastActiveAt);
          lastActiveAt = msg._at;
        }
        const key = JSON.stringify({...s, sequence: undefined});
        if (key !== lastSignalKey) {
          if (lastSignalKey && JSON.parse(lastSignalKey).state === 'active' && s.state !== 'active') {
            withdrawalCount++;
          }
          lastSignalKey = key;
          recordTransition('callSignals', s);
        }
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

async function readCollector(page) {
  return page.evaluate(() => {
    const v = globalThis.__cassiniCallEvidenceV1?.read?.();
    if (!v) return null;
    return {
      version: v.version,
      hookGeneration: v.hookGeneration,
      revision: v.revision,
      ageMs: Math.round(v.ageMs),
      cohortQualified: v.cohortQualified,
      sourceCount: v.sourceCount,
      heard: v.heard,
      receivedPeers: v.receivedPeers,
      capturedSendingPeers: v.capturedSendingPeers,
      samePeerCount: v.samePeerCount,
      unverifiedMicSenderObserved: v.unverifiedMicSenderObserved,
      receivedVersion: v.receivedVersion,
      sentVersion: v.sentVersion,
      ended: v.ended,
    };
  });
}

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
  silenceWithdrawalDeadlineMs,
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

  // Negotiate verified capabilities and popup-record-v1 so we can verify manual Start availability.
  const cfgIdx = events.length;
  control.write(JSON.stringify({type: 'configure', capabilities: ['call-signals-v1', 'verified-auto-admission-v1']}) + '\n');
  control.write(JSON.stringify({type: 'recordRequests', enabled: true}) + '\n');
  await controlEvent(() => events.slice(cfgIdx).find(e => e.type === 'configured'), 'configured_ack');
  await controlEvent(() => events.slice(cfgIdx).find(e => e.type === 'recordRequestsConfigured' && e.enabled === true), 'record_requests_ack');

  const passiveCollector = await until(async () => {
    const c = await readCollector(meeting);
    return c && c.receivedPeers >= 4 ? c : null;
  }, 'passive_collector_ready', 15000);
  assert.equal(passiveCollector.cohortQualified, false, 'muted observer must not qualify as interactive');
  assert.equal(passiveCollector.capturedSendingPeers, 0, 'muted observer must have 0 captured sending peers');

  popup = await openPopupForTab(observer, id, targetTabId);
  const passivePopup = await inspectPopup(popup);
  assert.equal(passivePopup.status, 'Interactive session is unverified');
  assert.equal(passivePopup.recordAction, 'start');
  assert.equal(passivePopup.recordDisabled, false, 'manual Start must be available when 4 sources are ready');
  report.phases.passive = {collector: passiveCollector, popup: passivePopup};
  report.cases.push('passive muted join with 4 remotes stays unverified while manual Start is enabled');

  // Phase 1: Unmute local mic -> verified detection + start separate-track recording.
  phase = 'verified';
  const unmuteIdx = events.length;
  await setTalkMuted(meeting, false);
  const qualifiedSignal = await controlEvent(() => events.slice(unmuteIdx).find(e =>
    e.type === 'callSignals' && e.tabs.some(t => t.tabId === targetTabId && t.callEvidence.state === 'active')),
    'verified_active_after_unmute', 30000);
  const qualifiedTab = qualifiedSignal.tabs.find(t => t.tabId === targetTabId);
  const initialCallGen = qualifiedTab.callEvidence.callGeneration;
  const initialDocGen = qualifiedTab.documentGeneration;
  const initialSrcDocGen = qualifiedTab.sourceDocumentGeneration;
  assert.equal(qualifiedTab.remoteAudio, 'separated');
  const verifiedCollector = await readCollector(meeting);
  assert.equal(verifiedCollector.cohortQualified, true);
  assert.ok(verifiedCollector.receivedPeers >= 4);
  assert.equal(verifiedCollector.capturedSendingPeers, 1);

  const verifiedPopup = await inspectPopup(popup);
  assert.equal(verifiedPopup.status, 'Interactive media session detected');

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

  await until(async () => {
    try {
      const m = JSON.parse(await readFile(path.join(directory, 'session.json'), 'utf8'));
      return m.tracks.filter(t => t.kind === 'remote').length >= 4 && m.tracks.some(t => t.kind === 'local') && m;
    } catch { return null; }
  }, 'captured_tracks_ready', 30000);
  report.phases.verified = {
    doc: alias('doc', initialDocGen), srcDoc: alias('srcdoc', initialSrcDocGen), call: alias('call', initialCallGen),
    collector: verifiedCollector, popup: verifiedPopup, duplicateRefused: dupResult.code
  };
  report.cases.push('5-source Talk call verified and recording started; duplicate start refused as busy');

  // Phase 2: Sustained silence (mute all 4 remote peers; local stays unmuted with silent wave(0) mic).
  // Event-driven: every callSignals published after the mute must show the received-media hold
  // renewing same-call active, then a fresh unknown/unverified withdrawal once the hold lapses.
  // The silence boundary is taken only after every remote peer's Talk control confirms the
  // mute: signals from while some peers were still sending must stay same-call active but
  // never count as held renewals. The deadlines fail the phase, they never pace it.
  phase = 'sustainedSilence';
  const muteStartIdx = events.length;
  for (const page of remotePages) await setTalkMuted(page, true);
  for (const page of remotePages) await confirmTalkMuted(page, true);
  const silenceStartIdx = events.length;
  const silenceStart = Date.now();
  const silence = await observeSilenceWithdrawal({
    events,
    muteStartIndex: muteStartIdx,
    startIndex: silenceStartIdx,
    subscribe: listener => {
      controlListeners.add(listener);
      return () => controlListeners.delete(listener);
    },
    targetTabId,
    expectedCallGen: initialCallGen,
    expectedDocGen: initialDocGen,
    silenceStartMs: silenceStart,
    withdrawalDeadlineMs: silenceWithdrawalDeadlineMs,
    renewalDeadlineMs,
    summarizeSignal,
    alias,
  });
  const silenceWithdrawalIdx = events.indexOf(silence.withdrawal);
  report.phases.sustainedSilence = {
    withdrawalMs: silence.withdrawalMs,
    muteSignals: silence.muteSignals,
    observedSignals: silence.observedSignals,
    heldRenewals: silence.renewalCount,
    maxRenewalGapMs: silence.maxRenewalGapMs,
    withdrawalSignal: silence.withdrawalSignal,
    endCollector: await readCollector(meeting),
  };
  report.cases.push(`remote silence: received-media hold renewed active ${silence.renewalCount} times, then withdrew to unknown`);

  // Phase 3: Unmute all 4 remote peers -> verify same-call active detection returns after the withdrawal.
  phase = 'remoteUnmuted';
  const remoteUnmuteIdx = events.length;
  for (const page of remotePages) await setTalkMuted(page, false);
  assert.equal(events.slice(silenceWithdrawalIdx + 1, remoteUnmuteIdx).some(e =>
    e.type === 'callSignals' && e.tabs.some(t => t.tabId === targetTabId && t.callEvidence.state === 'active')), false,
    'active must not return while every remote peer is still muted');
  const afterSilenceActive = await controlEvent(() => events.slice(remoteUnmuteIdx).find(e =>
    e.type === 'callSignals' && e.tabs.some(t => t.tabId === targetTabId && t.callEvidence.state === 'active')),
    'active_after_silence', 30000);
  const afterSilenceTab = afterSilenceActive.tabs.find(t => t.tabId === targetTabId);
  assert.equal(afterSilenceTab.callEvidence.callGeneration, initialCallGen, 'callGeneration must stay identical after silence');
  assert.equal(afterSilenceTab.documentGeneration, initialDocGen, 'documentGeneration must stay identical after silence');
  report.phases.remoteUnmuted = {
    recoveredMs: afterSilenceActive._at - (events[remoteUnmuteIdx - 1]?._at ?? 0),
    signal: summarizeSignal(afterSilenceActive),
    collector: await readCollector(meeting),
  };
  report.cases.push('same-call active detection present after sustained remote silence');

  // Phase 4: Local mute -> withdrawal; local unmute -> same-call recovery without reload/rejoin.
  phase = 'localMute';
  const muteIdx = events.length;
  await setTalkMuted(meeting, true);
  const mutedSignal = await controlEvent(() => events.slice(muteIdx).find(e =>
    e.type === 'callSignals' && e.tabs.some(t => t.tabId === targetTabId && t.callEvidence.state === 'unknown')),
    'withdrawal_on_local_mute', 15000);
  const mutedInv = inventory().find(m => m.tabId === targetTabId);
  assert.ok(mutedInv && mutedInv.sourceCount >= 4, '4 remote sources must remain visible while locally muted');
  report.phases.localMute = {
    signal: summarizeSignal(mutedSignal),
    sourceCount: mutedInv.sourceCount,
    collector: await readCollector(meeting),
  };

  phase = 'localUnmute';
  const reUnmuteIdx = events.length;
  await setTalkMuted(meeting, false);
  const unmutedSignal = await controlEvent(() => events.slice(reUnmuteIdx).find(e =>
    e.type === 'callSignals' && e.tabs.some(t => t.tabId === targetTabId && t.callEvidence.state === 'active')),
    'active_after_local_unmute', 20000);
  const unmutedTab = unmutedSignal.tabs.find(t => t.tabId === targetTabId);
  assert.equal(unmutedTab.callEvidence.callGeneration, initialCallGen, 'callGeneration must survive mute/unmute');
  assert.equal(unmutedTab.documentGeneration, initialDocGen, 'documentGeneration must survive mute/unmute');
  report.phases.localUnmute = {
    signal: summarizeSignal(unmutedSignal),
    collector: await readCollector(meeting),
  };
  report.cases.push('local mute withdraws active and unmute recovers same-call detection without reload');

  // Phase 5: Control reconnect on the same document.
  phase = 'controlReconnect';
  const prevEpoch = controlEpoch;
  control.destroy();
  await controlEvent(() => control && controlEpoch > prevEpoch && events.some(e => e._epoch === controlEpoch && e.type === 'hello'),
    'control_reconnect_hello', 20000);
  const reCfgIdx = events.length;
  control.write(JSON.stringify({type: 'configure', capabilities: ['call-signals-v1', 'verified-auto-admission-v1']}) + '\n');
  control.write(JSON.stringify({type: 'recordRequests', enabled: true}) + '\n');
  await controlEvent(() => events.slice(reCfgIdx).find(e => e.type === 'configured'), 'reconnected_configured_ack');
  const reconnectedActive = await controlEvent(() => events.slice(reCfgIdx).find(e =>
    e.type === 'callSignals' && e.tabs.some(t => t.tabId === targetTabId && t.callEvidence.state === 'active')),
    'reconnected_active', 20000);
  const reconnectedTab = reconnectedActive.tabs.find(t => t.tabId === targetTabId);
  assert.equal(reconnectedTab.callEvidence.callGeneration, initialCallGen, 'callGeneration must survive control reconnect');
  assert.equal(reconnectedTab.documentGeneration, initialDocGen, 'documentGeneration must survive control reconnect');
  const reconnectedInv = await controlEvent(() => inventory().find(m => m.tabId === targetTabId && m.sourceCount >= 4),
    'reconnected_inventory', 15000);
  report.phases.controlReconnect = {
    epoch: controlEpoch,
    signal: summarizeSignal(reconnectedActive),
    sourceCount: reconnectedInv.sourceCount,
    collector: await readCollector(meeting),
  };
  report.cases.push('control reconnect restores verified active and 4-source inventory on the same callGeneration');

  // Phase 6: Exercise the >120 s incident window with event-driven continuity observation.
  // Inspects every callSignals event after reconnectedActive and enforces a failure-only renewal deadline.
  phase = 'longWindow';
  const continuityStartIdx = events.indexOf(reconnectedActive) + 1;
  const continuity = await observeActiveContinuity({
    events,
    startIndex: continuityStartIdx,
    subscribe: listener => {
      controlListeners.add(listener);
      return () => controlListeners.delete(listener);
    },
    targetTabId,
    expectedCallGen: initialCallGen,
    expectedDocGen: initialDocGen,
    callStartMs,
    incidentWindowMs,
    renewalDeadlineMs,
    diagnosticOnly,
    summarizeSignal,
    alias,
  });
  report.phases.longWindow = {
    callDurationMs: continuity.callDurationMs,
    observedSignals: continuity.observedSignals,
    renewalCount: continuity.renewalCount,
    maxRenewalGapMs: continuity.maxRenewalGapMs,
    withdrawalCount: continuity.withdrawalCount,
    generationChangeCount: continuity.generationChangeCount,
    stallCount: continuity.stallCount,
    anyWithdrawal: continuity.anyWithdrawal,
    finalSignal: continuity.finalSignal,
    finalCollector: await readCollector(meeting),
  };
  report.cases.push(`sustained >120 s call (${Math.round(continuity.callDurationMs / 1000)} s, ${continuity.renewalCount} renewals) kept same-call active renewals`);

  // Phase 7: Stop recording and verify saved tracks + manual Start availability without reload.
  phase = 'manualAfterStop';
  const stopId = 'recovery-stop-1';
  control.write(JSON.stringify({type: 'command', requestId: stopId, action: 'stop', tabId: targetTabId, independent: true, reason: 'user'}) + '\n');
  const stopped = await controlEvent(() => events.find(e => e.type === 'result' && e.requestId === stopId), 'stop_result', 30000);
  assert.equal(stopped.ok, true, `stop failed: ${stopped.code ?? 'unknown'}`);
  const finalManifest = JSON.parse(await readFile(path.join(directory, 'session.json'), 'utf8'));
  const remoteTracks = finalManifest.tracks.filter(t => t.kind === 'remote');
  const localTracks = finalManifest.tracks.filter(t => t.kind === 'local');
  // Phase 2 intentionally mutes all 4 remote peers until the received-media hold lapses, which can legitimately record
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

  // Mute again after Stop: the already-open popup must update automatically (without clicking Check again)
  // to unverified while keeping manual Start enabled.
  await setTalkMuted(meeting, true);
  await popup.getByRole('heading', {name: 'Interactive session is unverified', exact: true}).waitFor({timeout: 15000});
  const postStopMutedPopup = await popup.evaluate(() => ({
    status: document.getElementById('status')?.textContent || null,
    recordHidden: document.getElementById('record')?.hidden ?? null,
    recordDisabled: document.getElementById('record')?.disabled ?? null,
    recordAction: document.getElementById('record')?.dataset?.action || null,
  }));
  assert.equal(postStopMutedPopup.status, 'Interactive session is unverified');
  assert.equal(postStopMutedPopup.recordAction, 'start');
  assert.equal(postStopMutedPopup.recordDisabled, false, 'manual Start must remain enabled while unverified');

  // Unmute again after Stop: the already-open popup must recover automatically to active
  // on the same call without reload, rejoin, or manual Check again.
  await setTalkMuted(meeting, false);
  await popup.getByRole('heading', {name: 'Interactive media session detected', exact: true}).waitFor({timeout: 15000});
  const postStopRecoveredPopup = await popup.evaluate(() => ({
    status: document.getElementById('status')?.textContent || null,
    recordHidden: document.getElementById('record')?.hidden ?? null,
    recordDisabled: document.getElementById('record')?.disabled ?? null,
    recordAction: document.getElementById('record')?.dataset?.action || null,
  }));
  assert.equal(postStopRecoveredPopup.status, 'Interactive media session detected');
  assert.equal(postStopRecoveredPopup.recordAction, 'start');
  assert.equal(postStopRecoveredPopup.recordDisabled, false);
  report.phases.manualAfterStop = {
    savedState: finalManifest.state,
    problemKind: finalManifest.problemKind ?? null,
    remoteTrackCount: remoteTracks.length,
    localTrackCount: localTracks.length,
    minTrackSec: Math.round(Math.min(...finalManifest.tracks.map(t => t.frames / t.sampleRate)) * 10) / 10,
    postStopPopup,
    postStopMutedPopup,
    postStopRecoveredPopup,
  };
  report.cases.push('post-stop open popup automatically tracks mute withdrawal and same-call recovery with manual Start enabled');

  // Phase 8: Navigation to a different room -> no state borrowed across navigation.
  phase = 'navigation';
  const leaveButton = meeting.getByRole('button', {name: 'Leave call', exact: true});
  await leaveButton.click();
  await leaveButton.waitFor({state: 'hidden', timeout: 15000});
  const navIdx = events.length;
  await meeting.bringToFront();
  await joinNextcloudTalk(meeting, {url: otherCallURL, name: 'Cassini observer', muted: true});
  const navInv = await controlEvent(() => {
    const row = inventory().find(m => m.tabId === targetTabId);
    return row && row.callGeneration !== initialCallGen ? row : null;
  }, 'navigation_call_generation', 20000).catch(() => null);
  const navSignals = events.slice(navIdx).filter(e => e.type === 'callSignals');
  const borrowedActive = navSignals.some(e => e.tabs.some(t =>
    t.tabId === targetTabId && t.callEvidence.state === 'active' && t.documentGeneration !== initialDocGen));
  assert.equal(borrowedActive, false, 'active admission must never be borrowed across navigation');
  const navPopup = await inspectPopup(popup);
  assert.notEqual(navPopup.status, 'Interactive media session detected', 'muted room after navigation must not show active');
  report.phases.navigation = {
    newCallAlias: navInv ? alias('call', navInv.callGeneration) : null,
    borrowedActive,
    popup: navPopup,
  };
  report.cases.push('navigation to a different room does not borrow active state');

  assert.deepEqual(pageErrors, []);
  success = true;
  console.log(`PASS Nextcloud Talk ongoing-call recovery (${manifest.version}, ${Math.round((Date.now() - callStartMs) / 1000)} s call, ${activeRenewals} renewals)`);
} catch (error) {
  report.divergence = classifyFailure(error, {phase, tMs: elapsed()});
  if (!diagnosticOnly) throw error;
  console.log(`DIAGNOSTIC DIVERGENCE (${manifest.version}): ${JSON.stringify(report.divergence)}`);
} finally {
  report.summary = {
    success,
    activeRenewals,
    maxActiveGapMs,
    withdrawalCount,
    controlEpochs: controlEpoch,
    pageErrorCount: pageErrors.length,
    finalCollector: meeting && !meeting.isClosed() ? await readCollector(meeting).catch(() => null) : null,
  };
  report.transitions = transitions;
  await writeFile(path.join(root, 'artifacts', artifactName), JSON.stringify(report, null, 2));
  await Promise.allSettled(participants.map(browser => browser.close()));
  await observer?.close();
  control?.destroy();
  await new Promise(resolve => server.close(resolve));
  await rm(temporary, {recursive: true, force: true});
}
