// Real extension -> thin native hosts -> browser service (calls-v2) -> Library, using private devices only.
import assert from 'node:assert/strict';
import {createHash} from 'node:crypto';
import {spawn, execFile, execFileSync} from 'node:child_process';
import {promisify} from 'node:util';
import {createServer} from 'node:http';
import {mkdtemp, mkdir, readFile, writeFile, chmod, rm} from 'node:fs/promises';
import path from 'node:path';
import os from 'node:os';
import {createInterface} from 'node:readline';
import {createWriteStream} from 'node:fs';
import {chromium} from 'playwright';
assert.equal(process.env.CASSINI_ISOLATED_AUDIO, '1', 'Use private recording harness');
assert.ok(!process.env.WAYLAND_DISPLAY);
assert.match(process.env.PULSE_SERVER || '', /^unix:\/tmp\/cassini-audio-/);
const root = path.resolve(import.meta.dirname, '../..');
const artifacts = process.env.CASSINI_TEST_ARTIFACTS;
process.env.CASSINI_LIBRARY_DIR = artifacts;
const extension = process.env.CASSINI_TEST_EXTENSION || path.join(root, 'browser-extension');
const build = process.env.CASSINI_TEST_BUILD || path.join(root, '_build');
const profile = await mkdtemp(path.join(os.tmpdir(), 'cassini-app-control-'));
const fixture = await readFile(path.join(root, 'tests/recording/fixture.html'));
const server = createServer((_req, res) => {res.setHeader('Content-Type', 'text/html'); res.end(fixture);});
await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
const evidence = {scenarios: [], console: []}, pending = [], pairs = [];
let context, remoteBrowser, ui, microphone;
// Meetings open on a built-in meeting site (Jitsi), so companion 0.2.46+ hooks them
// (calls-v2 hooks meeting sites only); the far end stays an ordinary local page.
const site = 'https://meet.jit.si/';
// The meeting page's microphone: Chromium's fake capture device plays this
// 660 Hz tone, the same tone the private OS microphone carries.
async function microphoneTone(file, frequency=660) {
 const rate = 48000, frames = rate, data = Buffer.alloc(44 + frames * 2);
 data.write('RIFF'); data.writeUInt32LE(data.length - 8, 4); data.write('WAVEfmt ', 8); data.writeUInt32LE(16, 16);
 data.writeUInt16LE(1, 20); data.writeUInt16LE(1, 22); data.writeUInt32LE(rate, 24); data.writeUInt32LE(rate * 2, 28);
 data.writeUInt16LE(2, 32); data.writeUInt16LE(16, 34); data.write('data', 36); data.writeUInt32LE(frames * 2, 40);
 // A whole number of cycles per second loops without a seam.
 for (let i=0; i<frames; i++) data.writeInt16LE(Math.round(6000 * Math.sin(2 * Math.PI * frequency * i / rate)), 44 + i * 2);
 await writeFile(file, data);
 return file;
}
async function poll(check, label, timeout=20000) {
 const end = Date.now() + timeout;
 while (Date.now() < end) {const value = await check(); if (value) return value; await new Promise(r => setTimeout(r, 100));}
 throw new Error(`Timed out: ${label}`);
}
function call(packet={action: 'status'}) {
 return new Promise((resolve, reject) => {
  const timer = setTimeout(() => reject(new Error('GNOME UI request timed out')), 12000);
  pending.push(value => {clearTimeout(timer); value.error != null ? reject(new Error(value.error || 'GNOME UI request failed')) : resolve(value);});
  ui.stdin.write(JSON.stringify(packet) + '\n');
 });
}
async function hostManifest(name, script, id) {
 const file = path.join(profile, name + '.py'); await writeFile(file, script); await chmod(file, 0o700);
 await writeFile(path.join(profile, 'NativeMessagingHosts', name + '.json'), JSON.stringify({name, description: 'Isolated app test', path: file, type: 'stdio', allowed_origins: [`chrome-extension://${id}/`]}));
}
async function samples(directory) {
 const manifest = JSON.parse(await readFile(path.join(directory, 'session.json'))), tracks = [];
 for (const track of manifest.tracks) {
  const bytes = await readFile(path.join(directory, track.file));
  tracks.push({...track, frames: (bytes.length - 44) / (track.channels * 2), bytes});
 }
 return {manifest, tracks};
}
function power(track, frequency) {
 const count = Math.min(track.frames, 48000), start = track.frames - count;
 let real = 0, imaginary = 0;
 for (let i=0; i<count; i++) {
  const sample = track.bytes.readInt16LE(44 + (start + i) * track.channels * 2) / 32768;
  const angle = 2 * Math.PI * frequency * i / track.sampleRate;
  real += sample * Math.cos(angle); imaginary += sample * Math.sin(angle);
 }
 return (real * real + imaginary * imaginary) / (count * count);
}
async function join(title, localHz, remoteHz, id, {silent = false} = {}) {
 const meeting = await context.newPage(), remote = await remoteBrowser.newPage();
 pairs.push({meeting, remote});
 for (const [page, url] of [[meeting, site + encodeURIComponent(title)], [remote, `http://127.0.0.1:${server.address().port}/`]]) {
  await page.addInitScript(() => {
   window.cassiniDiscoveryEvidence = [];
   window.addEventListener('message', event => {
    if (event.source === window && event.data?.channel === 'cassini-page' && event.data.type === 'discovery') {
     cassiniDiscoveryEvidence.push({sourceCount: event.data.sourceCount, heard: event.data.heard});
     if (cassiniDiscoveryEvidence.length > 8) cassiniDiscoveryEvidence.shift();
    }
   });
  });
  await page.goto(url); await page.click('#join');
 }
 await meeting.evaluate(async ({title, localHz}) => {document.title = title; await window.join(localHz, true);}, {title, localHz});
 await remote.evaluate(hz => window.join(hz), remoteHz);
 if (silent) await remote.evaluate(() => meeting.mute(true)); // the far end never speaks
 // The far end is another computer: its speaker playing our Me must not reach this desktop's sink.
 await remote.evaluate(() => {document.querySelector('audio').muted = true;});
 const offer = await meeting.evaluate(async () => {await meeting.pc.setLocalDescription(await meeting.pc.createOffer()); return meeting.description();});
 const answer = await remote.evaluate(async offer => {await meeting.pc.setRemoteDescription(offer); await meeting.pc.setLocalDescription(await meeting.pc.createAnswer()); return meeting.description();}, offer);
 await meeting.evaluate(answer => meeting.pc.setRemoteDescription(answer), answer);
 await poll(async () => (await call()).meetings.some(m => m.title === title && m.callGeneration), `app sees the call in ${title}`);
 const worker = context.serviceWorkers().find(worker => worker.url().includes(id)) || await context.waitForEvent('serviceworker');
 await worker.evaluate(async title => {const tab = (await chrome.tabs.query({})).find(tab => tab.title === title); await chrome.tabs.update(tab.id, {muted: true});}, title);
 return {meeting, remote};
}
async function automatic(enabled) {
 await call({action: 'show-settings'});
 await poll(async () => (await call()).settingsReady, 'Settings reads real browser preference');
 await call({action: 'auto', enabled});
 await poll(async () => (await call()).auto === enabled, 'automatic preference applied');
}
async function record() {
 await poll(async () => (await call()).recordReady, 'previous capture fully saved before Record starts');
 await call({action: 'record'});
}
async function startsSent() {
 let data;
 try {data = await readFile(path.join(artifacts, 'host-commands.jsonl'), 'utf8');}
 catch (error) {if (error.code === 'ENOENT') return []; throw error;}
 return data.trim().split('\n').filter(Boolean).map(line => JSON.parse(line))
  .filter(packet => packet.type === 'command' && packet.action === 'start');
}
async function recording(title) {
 const status = await poll(async () => (await call()).statuses.find(s => s.recording && s.title === title && s.path), `recording ${title}`);
 await poll(async () => (await samples(status.path)).tracks.some(t => t.kind === 'remote' && t.frames >= t.sampleRate * 2), `two seconds of ${title}`);
 return status.path;
}
try {
 const manifest = JSON.parse(await readFile(path.join(extension, 'manifest.json')));
 assert.ok(manifest.key, 'the companion has a pinned key');
 evidence.companionVersion = manifest.version;
 const id = [...createHash('sha256').update(Buffer.from(manifest.key, 'base64')).digest('hex').slice(0, 32)].map(c => String.fromCharCode(97 + parseInt(c, 16))).join('');
 assert.equal(id, 'pcafdaahfhjiolfpfnlhmljfgoabbaij');
 await mkdir(path.join(profile, 'NativeMessagingHosts'), {recursive: true});
 // Both hosts are thin relays to the service the app starts; the control relay
 // also logs every frame it hands Chrome, so commands are checked as sent.
 await hostManifest('io.codemyriad.cassini', `#!/usr/bin/python3\nimport sys\nsys.path.insert(0,${JSON.stringify(root + '/src')})\nsys.stderr=open(${JSON.stringify(path.join(artifacts, 'audio-host.log'))},'a',buffering=1)\nfrom cassini_talk.browser_host import main\nsys.exit(main())\n`, id);
 await hostManifest('io.codemyriad.cassini.control', `#!/usr/bin/python3\nimport sys\nsys.path.insert(0,${JSON.stringify(root + '/src')})\nsys.stderr=open(${JSON.stringify(path.join(artifacts, 'control-host.log'))},'a',buffering=1)\nfrom cassini_talk import browser_host as relay, browser_control_host as host\nwrite=relay._write_all\ndef trace(fd,data):\n if fd==1:\n  with open(${JSON.stringify(path.join(artifacts, 'host-commands.jsonl'))},'a') as log: log.write(data[4:].decode()+'\\n')\n write(fd,data)\nrelay._write_all=trace\nsys.exit(host.main())\n`, id);
 ui = spawn('/usr/bin/python3', [path.join(root, 'tests/recording/browser-ui.py'), '--build', build], {stdio: ['pipe', 'pipe', 'pipe'], env: {...process.env}});
 ui.stderr.pipe(createWriteStream(path.join(artifacts, 'gnome-ui.log')));
 createInterface({input: ui.stdout}).on('line', line => {try {pending.shift()?.(JSON.parse(line));} catch {evidence.console.push(line);}});
 ui.on('exit', code => {evidence.uiExit = code;});
 await poll(async () => (await call()).shortcutBound, 'private portal shortcut bound before browser startup');
 const virtualMic = path.join(root, 'tests/recording/virtual-microphone.py');
 microphone = spawn('/usr/bin/python3', [virtualMic, 'produce'], {stdio: ['ignore', 'ignore', 'pipe']});
 microphone.stderr.pipe(createWriteStream(path.join(artifacts, 'microphone-producer.log')));
 execFileSync('pactl', ['--server', process.env.PULSE_SERVER, 'set-sink-mute', 'cassini_desktop', '1']);
 assert.match(execFileSync('pactl', ['--server', process.env.PULSE_SERVER, 'get-sink-mute', 'cassini_desktop'], {encoding: 'utf8'}), /yes/);
 // Observe real PCM through an independent Pulse client before opening any call.
 try {
  const {stdout} = await promisify(execFile)('/usr/bin/python3', [virtualMic, 'probe'], {timeout: 18000, killSignal: 'SIGKILL'});
  evidence.microphoneReady = JSON.parse(stdout);
 } catch (error) {
  throw new Error(`Virtual microphone fixture failed before browser capture: ${error.message}. See microphone-producer.log and pulse-server.log.`, {cause: error});
 }
 const flags = ['--no-sandbox', '--ozone-platform=x11', '--autoplay-policy=no-user-gesture-required', '--allow-loopback-in-peer-connection', '--disable-features=WebRtcHideLocalIpsWithMdns', '--use-fake-device-for-media-stream', '--use-fake-ui-for-media-stream'];
 const pageMicrophone = await microphoneTone(path.join(profile, 'page-microphone-660.wav'));
 context = await chromium.launchPersistentContext(profile, {channel: 'chromium', headless: false, ignoreDefaultArgs: ['--mute-audio'], args: [`--disable-extensions-except=${extension}`, `--load-extension=${extension}`, ...flags, `--use-file-for-fake-audio-capture=${pageMicrophone}`]});
 await context.route(site + '**', route => route.fulfill({status: 200, contentType: 'text/html', body: fixture}));
 const worker = context.serviceWorkers()[0] || await context.waitForEvent('serviceworker');
 assert.equal(new URL(worker.url()).host, id);
 worker.on('console', message => evidence.console.push(message.text()));
 await poll(async () => (await call()).connected > 0, 'actual companion handshake in Library');
 assert.ok((await call()).browserPeers.every(peer => peer.capabilities.includes('calls-v2')), 'the pinned companion negotiates calls-v2');
 remoteBrowser = await chromium.launch({headless: false, ignoreDefaultArgs: ['--mute-audio'], args: flags});
 if (process.env.CASSINI_TEST_TALK_URL) {
  await (await import('./verified-talk.mjs')).run({context, remoteBrowser, call, automatic, poll, samples, startsSent, evidence});
 } else {
 await join('First browser meeting', 440, 880, id);
 await join('Second browser meeting', 550, 990, id);
 const distraction = await context.newPage(); await distraction.goto(`http://127.0.0.1:${server.address().port}/?not-a-meeting`); await distraction.bringToFront();
 await record(); // The real Library Record action snapshots both calls.
 const directories = [await recording('First browser meeting'), await recording('Second browser meeting')];
 assert.notEqual(...directories);
 const powers = [];
 for (let i=0; i<directories.length; i++) {
  const audio = await samples(directories[i]);
  // sender-me-v1: Me is the page's own sender track, and Cassini opens no OS microphone.
  const microphone = audio.tracks.find(t => t.kind === 'local'), remote = audio.tracks.find(t => t.kind === 'remote');
  assert.ok(microphone && remote && !audio.tracks.some(t => t.kind === 'microphone'), 'page sender Me plus browser remote, without an OS microphone copy');
  const wanted = power(remote, [880, 990][i]), bleed = power(remote, [990, 880][i]), mic = power(microphone, 660);
  assert.ok(wanted > .001 && bleed < wanted * .01 && mic > .001, `muted source/mic isolation: ${JSON.stringify({wanted, bleed, mic})}`);
  powers.push({wanted, bleed, mic});
  const live = await poll(async () => (await call()).library.find(m => m.path === directories[i] && m.lifecycle === 'recording'), 'real live Library row');
  assert.equal(live.interruptedAtMs, null); assert.equal(live.header, 'live');
 }
 await join('Later call stays manual', 770, 1210, id);
 const manual = await call();
 assert.equal(manual.meetings.length, 3);
 assert.ok(manual.meetings.every(m => m.hook === 'ready' && m.service === 'Jitsi Meet' && m.callGeneration), 'each hooked call reports its callId');
 assert.equal(manual.statuses.filter(s => s.recording).length, 2, 'a later call must not join manual Record');
 await call({action: 'reopen'});
 execFileSync('import', ['-window', 'root', path.join(artifacts, 'app-recording.png')]);
 await call({action: 'stop', path: directories[0]});
 await poll(async () => (await call()).library.some(m => m.path === directories[0] && m.lifecycle === 'saved'), 'individual page Stop saves only first');
 const frozen = (await samples(directories[0])).tracks.map(t => t.frames);
 const secondFrames = (await samples(directories[1])).tracks.find(t => t.kind === 'remote').frames;
 await poll(async () => (await samples(directories[1])).tracks.find(t => t.kind === 'remote').frames >= secondFrames + 48000, 'other session keeps receiving a full second');
 assert.deepEqual((await samples(directories[0])).tracks.map(t => t.frames), frozen);
 await call({action: 'stop-all'});
 await poll(async () => !(await call()).statuses.some(s => s.recording), 'global pill stops remaining session');
 for (const directory of directories) {
  const saved = await samples(directory);
  assert.equal(saved.manifest.state, 'completed');
  const ends=(saved.manifest.events || []).filter(event => event.type === 'end');
  assert.equal(ends.length,1,'manual Stop checkpoints exactly one terminal session event');
  assert.equal(ends[0].reason,'user');
  assert.ok(saved.manifest.tracks.every(track=>track.endOffsetMs===null || ends[0].atMs>=track.endOffsetMs),'terminal event follows every finalized known track end');
  await poll(async () => {
   try {
    const metadata = JSON.parse(await readFile(path.join(directory, 'meeting.json')));
    return metadata.recordingDetails?.end?.reason === 'user' && metadata.recordingDetails.end.atMs > 0;
   } catch (error) {if (error.code === 'ENOENT') return false; throw error;}
  }, 'manual browser Stop saves app-owned end facts');
 }
 evidence.scenarios.push({name: 'library-records-two-active-calls-muted-tab-and-sink-independent-mic-stop', directories, powers});
 // calls-v2: turning automatic recording on picks up the call already running
 // that the user never stopped; the two calls the user stopped stay stopped.
 const startsBeforeAutomatic = (await startsSent()).length;
 await automatic(true);
 const picked = await poll(async () => {
  const active = (await call()).statuses.filter(s => s.recording);
  return active.length === 1 && active[0].automatic && active[0].title === 'Later call stays manual' && active[0];
 }, 'automatic recording picks up the call in progress');
 // Turning it on decides every call at once: a Start for a stopped call would be
 // 'starting' (queued or awaiting the browser) or already sent by now.
 assert.deepEqual((await call()).statuses.filter(s => s.recording || s.starting).map(s => s.title), ['Later call stays manual'], 'user-stopped calls stay stopped');
 assert.deepEqual((await startsSent()).slice(startsBeforeAutomatic).map(packet => packet.tabId), [picked.tabId], 'no Start for a user-stopped call');
 const automaticStarts = (await startsSent()).filter(packet => packet.tabId === picked.tabId);
 assert.equal(automaticStarts.length, 1, 'the service sends one automatic Start through the real control relay');
 assert.equal(automaticStarts[0].callGeneration, (await call()).meetings.find(m => m.title === 'Later call stays manual').callGeneration);
 // Every automatic start has its own notification, with Stop and Move to Trash.
 const notice = await poll(async () => (await call()).notifications['automatic-' + path.basename(picked.path)], 'a Stop/Discard notification for the automatic start');
 assert.deepEqual(notice.buttons.map(button => button.action).sort(), ['app.discard-browser-recording', 'app.stop-browser-recording']);
 assert.ok(notice.body.includes('Later call stays manual'));
 await poll(async () => (await call()).recordingToStop.length > 0, 'app Record toggle offers Stop');
 await call({action: 'shortcut'});
 await poll(async () => !(await call()).statuses.some(s => s.recording), 'actual portal shortcut stops all sessions');
 // The user stopped these calls: they stay stopped while the same calls go on.
 // Retitling them makes the companion send a fresh snapshot of the running
 // calls; once the service shows the new titles it has decided on them again.
 const startsAtStop = (await startsSent()).length;
 for (const pair of pairs) await pair.meeting.evaluate(() => {document.title += ' (still running)';});
 await poll(async () => {
  const meetings = (await call()).meetings;
  return meetings.length === 3 && meetings.every(m => m.title.endsWith(' (still running)') && m.callGeneration);
 }, 'the service sees the calls still running after the Stop');
 assert.ok(!(await call()).statuses.some(s => s.recording || s.starting), 'a user Stop is not undone by the call still running');
 assert.equal((await startsSent()).length, startsAtStop, 'no Start after the user Stop');
 await poll(async () => !Object.keys((await call()).notifications).some(key => key.startsWith('automatic-')), 'notifications withdrawn after Stop');
 // Hang up every call; a new call then records automatically while the window is hidden.
 for (const pair of pairs) {await pair.meeting.evaluate(() => meeting.pc.close()); await pair.remote.evaluate(() => meeting.pc.close());}
 await poll(async () => (await call()).meetings.every(m => !m.callGeneration), 'every call ends (callEnded)');
 await call({action: 'close-window'});
 await poll(async () => (await call()).status === 'Window closed', 'desktop approves background capture');
 const hiddenCall = await join('New hidden meeting', 550, 1100, id);
 const hiddenDirectory = await recording('New hidden meeting');
 const nextHidden = await poll(async () => (await call()).notifications['automatic-' + path.basename(hiddenDirectory)], 'new call auto-records without visible window');
 assert.ok(nextHidden.body.includes('New hidden meeting'));
 // Hang-up: the companion's callEnded (peersClosed) stops the recording, which
 // heard remote speech, so it is saved.
 await hiddenCall.meeting.evaluate(() => meeting.pc.close());
 const ended = await poll(async () => {
  const current = await samples(hiddenDirectory);
  return current.manifest.state === 'completed' && current;
 }, 'hang-up saves the automatic recording', 30000);
 assert.equal(ended.manifest.events.filter(e => e.type === 'end').at(-1).reason, 'callEnded');
 await call({action: 'reopen'});
 // A false start: an automatic recording that ends within a minute, with no
 // remote speech, goes to the trash by itself.
 const silent = await join('Silent false start', 550, 1320, id, {silent: true});
 const silentDirectory = await poll(async () => (await call()).statuses.find(s => s.recording && s.title === 'Silent false start' && s.path)?.path, 'silent call auto-records');
 await silent.meeting.evaluate(() => meeting.pc.close());
 await poll(async () => {
  const state = await call();
  return !state.statuses.some(s => s.path === silentDirectory) && !state.library.some(m => m.path === silentDirectory);
 }, 'a silent automatic false start is moved to the trash', 30000);
 await poll(async () => {
  try {await readFile(path.join(silentDirectory, 'session.json')); return false;}
  catch (error) {if (error.code === 'ENOENT') return true; throw error;}
 }, 'its folder leaves the Library');
 assert.ok((await readFile(path.join(hiddenDirectory, 'session.json'))).length, 'the saved call stays');
 await automatic(false);
 for (const pair of pairs) {await pair.meeting.evaluate(() => meeting.pc.close()); await pair.remote.evaluate(() => meeting.pc.close());}
 // Release completed fixtures and their Web Audio graphs before the next scenario.
 for (const pair of pairs) {await pair.meeting.close(); await pair.remote.close();}
 pairs.length = 0;
 await poll(async () => !(await call()).meetings.length, 'inventory removes closed tabs');
 evidence.scenarios.push({name: 'calls-v2-auto-in-progress-notifications-user-stop-hidden-callEnded-false-start', hiddenDirectory, silentDirectory});

 await (await import('./source-changes.mjs')).run({context, call, join, record, recording, samples, power, poll, automatic, id, artifacts, evidence});
 }
 console.log('PASS real Library Record/individual Stop/global Stop; concurrent muted source capture; calls-v2 automatic start, notifications, user Stop, hang-up and false start');
} catch (error) {
 evidence.failure = error.stack;
 try {evidence.failureState = await call();} catch {}
 evidence.peerStates = [];
 for (const pair of pairs) for (const page of [pair.meeting, pair.remote]) {
  try {evidence.peerStates.push(await page.evaluate(() => ({
   connection: window.meeting?.pc?.connectionState, ice: window.meeting?.pc?.iceConnectionState,
   gathering: window.meeting?.pc?.iceGatheringState,
   receivers: window.meeting?.pc?.getReceivers().map(receiver => ({kind: receiver.track?.kind, state: receiver.track?.readyState})),
   hookWrapped: RTCPeerConnection.prototype.createOffer.toString().includes('remember'),
   discovery: window.cassiniDiscoveryEvidence
  })));} catch {}
 }
 throw error;
}
finally {
 if (ui && ui.exitCode === null) {
  try {await call({action: 'quit'}); ui.stdin.end(); await Promise.race([new Promise(resolve => ui.once('exit', resolve)), new Promise(resolve => setTimeout(resolve, 2000))]);} catch {}
  if (ui.exitCode === null) ui.kill();
 }
 microphone?.kill();
 await context?.close(); await remoteBrowser?.close(); server.close();
 await writeFile(path.join(artifacts, 'app-control-results.json'), JSON.stringify(evidence, null, 2));
 await rm(profile, {recursive: true, force: true});
}
