// SPDX-License-Identifier: GPL-3.0-or-later
// calls-v2 (D-1443): the pinned companion's own call detection -> thin native
// hosts -> browser service -> GNOME. Nothing in the extension is replaced: a
// call is a connected peer receiving live audio on a built-in meeting site.
import assert from 'node:assert/strict';
import {createHash} from 'node:crypto';
import {execFile, spawn} from 'node:child_process';
import {createServer} from 'node:http';
import {mkdir, mkdtemp, readFile, writeFile, chmod, rm} from 'node:fs/promises';
import {createWriteStream} from 'node:fs';
import {createInterface} from 'node:readline';
import path from 'node:path';
import os from 'node:os';
import {promisify} from 'node:util';
import {chromium} from 'playwright';
import {callHistory} from './call-history.mjs';
assert.equal(process.env.CASSINI_ISOLATED_AUDIO, '1', 'Use the private recording harness');
assert.ok(!process.env.WAYLAND_DISPLAY);
assert.match(process.env.PULSE_SERVER || '', /^unix:\/tmp\/cassini-audio-/);
const root = path.resolve(import.meta.dirname, '../..');
const artifacts = process.env.CASSINI_TEST_ARTIFACTS;
process.env.CASSINI_LIBRARY_DIR = artifacts;
const extension = process.env.CASSINI_TEST_EXTENSION || path.join(root, 'browser-extension');
const profile = await mkdtemp(path.join(os.tmpdir(), 'cassini-calls-v2-'));
const fixture = await readFile(path.join(root, 'tests/recording/fixture.html'));
const server = createServer((_req, res) => {res.setHeader('Content-Type', 'text/html'); res.end(fixture);});
await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
const local = `http://127.0.0.1:${server.address().port}/`;
const site = 'https://meet.jit.si/';
// RELOAD_GRACE of the shared calls-v2 policy (browser-protocol/conformance/calls).
const {constants} = JSON.parse(await readFile(path.join(root, 'browser-protocol/conformance/calls/policy-vectors.json')));
const evidence = {scenarios: [], errors: [], console: []}, pending = [];
let context, remoteBrowser, ui, microphone;
async function until(check, label, timeout = 20000) {
 const deadline = Date.now() + timeout;
 while (true) {
  const value = await check(); if (value) return value;
  assert.ok(Date.now() < deadline, 'Timed out: ' + label);
  await new Promise(resolve => setTimeout(resolve, 100));
 }
}
function call(packet = {action: 'status'}) {
 return new Promise((resolve, reject) => {
  const timer = setTimeout(() => reject(Error('GNOME UI request timed out')), 12000);
  pending.push(value => {clearTimeout(timer); value.error ? reject(Error(value.error)) : resolve(value);});
  ui.stdin.write(JSON.stringify(packet) + '\n');
 });
}
async function automatic(enabled) {
 await call({action: 'show-settings'});
 await until(async () => (await call()).settingsReady, 'Settings reads the service preference');
 await call({action: 'auto', enabled});
 await until(async () => (await call()).auto === enabled, 'automatic recording ' + enabled);
}
async function manifest(directory) {
 return JSON.parse(await readFile(path.join(directory, 'session.json')));
}
async function frames(directory, kind = 'remote') {
 const value = await manifest(directory);
 let total = 0;
 for (const track of value.tracks.filter(t => t.kind === kind)) {
  const bytes = await readFile(path.join(directory, track.file));
  total += (bytes.length - 44) / (2 * track.channels);
 }
 return total;
}
// One side of a call: a page that joins with a tone, connected to a far end in another browser.
async function connect(meeting, remote, hz) {
 await meeting.click('#join'); await remote.click('#join');
 await meeting.evaluate(() => window.join(440, 'processed'));
 await remote.evaluate(hz => window.join(hz), hz);
 await remote.evaluate(() => {document.querySelector('audio').muted = true;});
 const offer = await meeting.evaluate(async () => {await meeting.pc.setLocalDescription(await meeting.pc.createOffer()); return meeting.description();});
 const answer = await remote.evaluate(async offer => {await meeting.pc.setRemoteDescription(offer); await meeting.pc.setLocalDescription(await meeting.pc.createAnswer()); return meeting.description();}, offer);
 await meeting.evaluate(answer => meeting.pc.setRemoteDescription(answer), answer);
}
async function open(url, title) {
 const meeting = await context.newPage(), remote = await remoteBrowser.newPage();
 meeting.on('pageerror', error => evidence.errors.push(error.message));
 await meeting.goto(url); await remote.goto(local);
 await meeting.evaluate(title => {document.title = title;}, title);
 return {meeting, remote};
}
const row = async title => (await call()).meetings.find(m => m.title === title);
try {
 await mkdir(artifacts, {recursive: true});
 const manifestJson = JSON.parse(await readFile(path.join(extension, 'manifest.json')));
 evidence.companionVersion = manifestJson.version;
 const id = [...createHash('sha256').update(Buffer.from(manifestJson.key, 'base64')).digest('hex').slice(0, 32)].map(c => String.fromCharCode(97 + parseInt(c, 16))).join('');
 await mkdir(path.join(profile, 'NativeMessagingHosts'), {recursive: true});
 for (const [name, module] of [['io.codemyriad.cassini.control', 'browser_control_host'], ['io.codemyriad.cassini', 'browser_host']]) {
  const script = path.join(profile, name + '.py');
  await writeFile(script, `#!/usr/bin/python3\nimport sys\nsys.path.insert(0,${JSON.stringify(root + '/src')})\nsys.stderr=open(${JSON.stringify(path.join(artifacts, name + '.log'))},'a',buffering=1)\nfrom cassini_talk.${module} import main\nsys.exit(main())\n`);
  await chmod(script, 0o700);
  await writeFile(path.join(profile, 'NativeMessagingHosts', name + '.json'), JSON.stringify({name, description: 'Private calls-v2 proof', path: script, type: 'stdio', allowed_origins: [`chrome-extension://${id}/`]}));
 }
 ui = spawn('/usr/bin/python3', [path.join(root, 'tests/recording/browser-ui.py'), '--build', process.env.CASSINI_TEST_BUILD], {stdio: ['pipe', 'pipe', 'pipe']});
 ui.stderr.pipe(createWriteStream(path.join(artifacts, 'gnome-ui.log')));
 createInterface({input: ui.stdout}).on('line', line => {try {pending.shift()?.(JSON.parse(line));} catch {evidence.console.push(line);}});
 await until(async () => (await call()).shortcutBound, 'private GNOME app ready');
 // The private Pulse server carries a real microphone tone before any browser starts.
 const virtualMic = path.join(root, 'tests/recording/virtual-microphone.py');
 microphone = spawn('/usr/bin/python3', [virtualMic, 'produce'], {stdio: ['ignore', 'ignore', 'pipe']});
 microphone.stderr.pipe(createWriteStream(path.join(artifacts, 'microphone-producer.log')));
 try {
  const {stdout} = await promisify(execFile)('/usr/bin/python3', [virtualMic, 'probe'], {timeout: 18000, killSignal: 'SIGKILL'});
  evidence.microphoneReady = JSON.parse(stdout);
 } catch (error) {
  throw new Error(`Virtual microphone fixture failed before browser capture: ${error.message}. See microphone-producer.log and pulse-server.log.`, {cause: error});
 }
 const flags = ['--no-sandbox', '--ozone-platform=x11', '--autoplay-policy=no-user-gesture-required', '--allow-loopback-in-peer-connection', '--disable-features=WebRtcHideLocalIpsWithMdns', '--use-fake-device-for-media-stream', '--use-fake-ui-for-media-stream'];
 context = await chromium.launchPersistentContext(profile, {channel: 'chromium', headless: false, ignoreDefaultArgs: ['--mute-audio'], args: [`--disable-extensions-except=${extension}`, `--load-extension=${extension}`, ...flags]});
 await context.route(site + '**', route => route.fulfill({status: 200, contentType: 'text/html', body: fixture}));
 remoteBrowser = await chromium.launch({headless: false, ignoreDefaultArgs: ['--mute-audio'], args: flags});
 const worker = context.serviceWorkers()[0] || await context.waitForEvent('serviceworker');
 worker.on('console', m => evidence.console.push(m.text()));
 await until(async () => (await call()).connected > 0, 'real companion native handshake');
 assert.ok((await call()).browserPeers.every(peer => peer.capabilities.includes('calls-v2')));
 await automatic(true);

 // 1. A meeting site playing audio without a call, and a real call on a page that
 // is no meeting site: neither is a call, so neither records. The companion's
 // producer is event-driven (a connected peer receiving live audio; no timer
 // starts a call), so once both fixtures confirm they are running, a call
 // started later in another tab is a barrier: the control link is ordered, so
 // any call these two announced is in the service's history before it.
 const callsBefore = (await callHistory('callStarted')).length;
 const passive = await context.newPage();
 await passive.goto(site + 'passive-playback');
 const playing = await passive.evaluate(async () => {
  document.title = 'Passive playback';
  const audio = new AudioContext(); await audio.resume();
  const oscillator = audio.createOscillator(); oscillator.connect(audio.destination); oscillator.start();
  return audio.state;
 });
 assert.equal(playing, 'running', 'the passive page plays audio');
 const outside = await open(local + '?not-a-meeting-site', 'Call outside meeting sites');
 await connect(outside.meeting, outside.remote, 880);
 await outside.meeting.waitForFunction(() => meeting.pc.connectionState === 'connected' &&
  meeting.pc.getReceivers().some(receiver => receiver.track?.kind === 'audio' && receiver.track.readyState === 'live'));
 const passiveRow = await until(async () => (await row('Passive playback'))?.hook === 'ready' && await row('Passive playback'), 'the meeting site is hooked');

 // 2. A reload ends the call with `reloaded`: the recording is held, and the same
 // tab's next call continues it in the same folder.
 const first = await open(site + 'reload-continues', 'Reload continues');
 await connect(first.meeting, first.remote, 880);
 const started = await until(async () => (await call()).statuses.find(s => s.recording && s.automatic && s.title === 'Reload continues' && s.path), 'callStarted records automatically');
 const directory = started.path;
 let state = await call();
 assert.equal((await callHistory('callStarted')).length, callsBefore + 1, 'only the meeting-site call announced a call');
 assert.equal(state.meetings.find(m => m.title === 'Passive playback').callGeneration, null, 'playback is not a call');
 assert.equal(passiveRow.callGeneration, null, 'playback is not a call');
 assert.ok(!state.meetings.some(m => m.title === 'Call outside meeting sites'), 'no hook outside meeting sites');
 assert.deepEqual(state.statuses.filter(s => s.recording || s.starting).map(s => s.path), [directory], 'nothing else records without a call');
 evidence.scenarios.push({name: 'passive meeting site and non-meeting call never record'});
 await passive.close(); await outside.meeting.close(); await outside.remote.close();

 await until(async () => await frames(directory) >= 48000, 'a second of remote audio');
 await first.meeting.reload();
 await first.meeting.evaluate(() => {document.title = 'Reload continues';});
 await first.remote.evaluate(() => meeting.pc.close());
 await first.remote.reload();
 await connect(first.meeting, first.remote, 990);
 await until(async () => (await row('Reload continues'))?.callGeneration && (await row('Reload continues')).callGeneration !== started.callGeneration, 'the reloaded tab starts its next call');
 const before = await frames(directory);
 await until(async () => await frames(directory) >= before + 48000, 'the held recording continues with the next call', 30000);
 state = await call();
 assert.deepEqual(state.statuses.filter(s => s.recording).map(s => s.path), [directory], 'the same folder, never a second recording');
 assert.equal((await manifest(directory)).state, 'recording');
 evidence.scenarios.push({name: 'reload held, next call continues the same folder', directory});

 // 3. A reload with no call back within the grace saves the recording (pageGone).
 await first.meeting.reload();
 await first.remote.evaluate(() => meeting.pc.close());
 const saved = await until(async () => {
  const value = await manifest(directory);
  return value.state !== 'recording' && value;
 }, 'the hold ends after RELOAD_GRACE', constants.RELOAD_GRACE_MS + 20000);
 // Saved: completed, or interrupted when the quiet hold left a recorded gap (savedCapture).
 assert.ok(['completed', 'interrupted'].includes(saved.state), saved.state);
 assert.equal(saved.events.filter(e => e.type === 'end').at(-1).reason, 'pageGone');
 // The manifest is final just before the service retires the capture from its status.
 await until(async () => !(await call()).statuses.some(s => s.recording), 'nothing else records', 10000);
 evidence.scenarios.push({name: 'reload without return stops with pageGone after the grace', directory});
 assert.deepEqual(evidence.errors, []);
 console.log('PASS calls-v2: passive pages never record; a reload holds the recording, continues it, or saves it after the grace');
} catch (error) {
 evidence.error = String(error);
 if (ui && ui.exitCode === null) evidence.app = await call().catch(e => ({error: String(e)}));
 throw error;
} finally {
 if (ui && ui.exitCode === null) {
  try {await call({action: 'quit'}); ui.stdin.end(); await Promise.race([new Promise(resolve => ui.once('exit', resolve)), new Promise(resolve => setTimeout(resolve, 4000))]);} catch {}
  if (ui.exitCode === null) ui.kill();
 }
 microphone?.kill();
 await context?.close(); await remoteBrowser?.close(); server.close();
 await writeFile(path.join(artifacts, 'call-signals-results.json'), JSON.stringify(evidence, null, 2));
 await rm(profile, {recursive: true, force: true});
}
