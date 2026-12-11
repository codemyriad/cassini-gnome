// UX11 through the actual loaded extension, Library dialog and private Pulse.
import assert from 'node:assert/strict';
import {execFile, execFileSync, spawn} from 'node:child_process';
import {createWriteStream} from 'node:fs';
import {readFile} from 'node:fs/promises';
import path from 'node:path';
import {promisify} from 'node:util';

export function savedCapture(current, reason) {
 if (current.manifest.state === 'recording') return false;
 const diagnostic = JSON.stringify({state: current.manifest.state, problem: current.manifest.problem,
  problemKind: current.manifest.problemKind, events: current.manifest.events,
  tracks: current.tracks.map(({kind, frames, ended, gapFrames, captureOutcome}) => ({kind, frames, ended, gapFrames, captureOutcome}))});
 assert.ok(['completed', 'interrupted'].includes(current.manifest.state), diagnostic);
 assert.equal(current.manifest.events.at(-1)?.reason, reason, diagnostic);
 assert.ok(current.tracks.every(track => track.ended === true), diagnostic);
 if (current.manifest.state === 'interrupted') {
  // D33 keeps the explicit stop cause after a recorded input-gap warning.
  // Do not mistake a saved warning for an active call, or accept IO/capture
  // failures. Sample, tone and bleed assertions stay in their existing gates.
  assert.equal(current.manifest.problemKind, 'gap', diagnostic);
  assert.ok(current.tracks.some(track => Number.isSafeInteger(track.gapFrames) && track.gapFrames > 0), diagnostic);
 }
 return current;
}

export async function run({context, call, join, record, recording, samples, power, poll, automatic, id, artifacts, evidence, senderMe}) {
 // Me is the page's sender track with a sender-me-v1 companion, else the app's OS microphone copy.
 const me = senderMe ? 'local' : 'microphone';
 const {constants} = JSON.parse(await readFile(path.resolve(import.meta.dirname, '../../browser-protocol/conformance/multistream/lifecycle.json')));
 let producer;
 async function choose(directory, me, others) {
  await call({action: 'selection', path: directory, me, others});
  await poll(async () => {
   const status = await call();
   const active = status.statuses.find(s => s.path === directory && s.recording);
   const selected = active?.events?.filter(e => e.type === 'selection').at(-1);
   return !status.sourceChangePending && selected?.me === me && selected?.others === others;
  }, 'real source dialog applies choice');
  await call({action: 'sources-done'});
 }
 try {
  // A normal hang-up keeps the tab/companion reachable. It must save the
  // meeting after the call-end grace, without ever starting system capture.
  const hungUp = await join('Hang-up with tab still open', 770, 1100, id);
  await record();
  const hungUpDirectory = await recording('Hang-up with tab still open');
  await poll(async () => (await call()).meetings.some(m => m.title === 'Hang-up with tab still open' && m.heard),
   'remote audio evidence arms the call-end policy before hang-up');
  await hungUp.meeting.evaluate(() => meeting.pc.close());
  const savedHangup = await poll(async () => {
   const current = await samples(hungUpDirectory);
   evidence.hangup = {directory: hungUpDirectory, state: current.manifest.state,
    problem: current.manifest.problem, problemKind: current.manifest.problemKind,
    tracks: current.tracks.map(t => ({kind: t.kind, frames: t.frames, ended: t.ended}))};
   assert.ok(!current.tracks.some(t => t.kind === 'system'), 'hang-up never falls back while waiting');
   return savedCapture(current, 'callEnded');
  }, 'hang-up saves after the shared others-gone grace while the tab remains open', constants.OTHERS_GONE_GRACE + 20000);
  assert.ok(!hungUp.meeting.isClosed());
  assert.ok(!savedHangup.tracks.some(t => t.kind === 'system'), 'hang-up never falls back');
  evidence.scenarios.push({name: 'hang-up-tab-open-stops-without-fallback', directory: hungUpDirectory});
  assert.equal(savedHangup.manifest.events.at(-1).reason, 'callEnded');
  const closed = await join('Browser-confirmed closed tab', 770, 1100, id);
  await record();
  const closedDirectory = await recording('Browser-confirmed closed tab');
  await closed.meeting.close();
  const savedClosed = await poll(async () => {
   const current = await samples(closedDirectory);
   return savedCapture(current, 'tabClosed');
  }, 'confirmed closed tab saves after call-end grace');
  assert.equal(savedClosed.manifest.events.at(-1).reason, 'tabClosed');
  assert.ok(!savedClosed.tracks.some(t => t.kind === 'system'), 'closed tab never starts fallback');
  evidence.scenarios.push({name: 'closed-tab-stops-with-end-reason-and-no-fallback', directory: closedDirectory});
  const first = await join('Fallback browser meeting', 440, 880, id);
  await join('Unaffected browser meeting', 550, 990, id);
  await record();
  const directory = await recording('Fallback browser meeting');
  const otherDirectory = await recording('Unaffected browser meeting');
  const initial = await samples(directory);
  const initialMic = initial.tracks.find(t => t.kind === me);
  const initialRemote = initial.tracks.find(t => t.kind === 'remote');
  await choose(directory, false, true);
  const frozenMic = (await samples(directory)).tracks.find(t => t.file === initialMic.file).frames;
  const otherBefore = (await samples(otherDirectory)).tracks.find(t => t.kind === me).frames;
  await poll(async () => (await samples(otherDirectory)).tracks.find(t => t.kind === me).frames >= otherBefore + 48000, 'other meeting microphone continues');
  assert.equal((await samples(directory)).tracks.find(t => t.file === initialMic.file).frames, frozenMic);
  await choose(directory, true, false);
  const frozenRemote = (await samples(directory)).tracks.find(t => t.file === initialRemote.file).frames;
  const micBefore = (await samples(directory)).tracks.findLast(t => t.kind === me && !t.ended).frames;
  await poll(async () => (await samples(directory)).tracks.findLast(t => t.kind === me && !t.ended).frames >= micBefore + 48000, 'Me continues while browser packets are discarded');
  assert.equal((await samples(directory)).tracks.find(t => t.file === initialRemote.file).frames, frozenRemote);
  await choose(directory, true, true);
  await poll(async () => (await samples(directory)).tracks.some(t => t.kind === 'remote' && t.file !== initialRemote.file && t.frames >= 96000), 'new browser span has two seconds');
  const resumed = await samples(directory);
  const remote = resumed.tracks.find(t => t.kind === 'remote' && t.file !== initialRemote.file);
  assert.equal(initialRemote.sourceTrackId, remote.sourceTrackId);
  assert.ok(remote.sourceTrackId && remote.id !== initialRemote.id && remote.startOffsetMs > initialRemote.startOffsetMs);
  const wanted = power(remote, 880), bleed = power(remote, 990);
  assert.ok(wanted > .001 && bleed < wanted * .01, JSON.stringify({wanted, bleed}));
  await automatic(true);
  await call({action: 'close-window'});
  execFileSync('pactl', ['--server', process.env.PULSE_SERVER, 'set-sink-mute', 'cassini_desktop', '0']);
  const virtualMic = path.resolve(import.meta.dirname, 'virtual-microphone.py');
  producer = spawn('/usr/bin/python3', [virtualMic, 'produce', '--sink', 'cassini_desktop', '--hz', '1210', '--channels', '2'], {stdio: ['ignore', 'ignore', 'pipe']});
  producer.stderr.pipe(createWriteStream(path.join(artifacts, 'system-fallback-producer.log')));
  // Observe real 1210 Hz PCM on cassini_desktop.monitor before triggering tab-loss fallback.
  try {
   const {stdout} = await promisify(execFile)('/usr/bin/python3', [virtualMic, 'probe', '--sink', 'cassini_desktop', '--hz', '1210'], {timeout: 18000, killSignal: 'SIGKILL'});
   evidence.systemFallbackReady = JSON.parse(stdout);
  } catch (error) {
   throw new Error(`Virtual desktop fixture failed before fallback capture: ${error.message}. See system-fallback-producer.log and pulse-server.log.`, {cause: error});
  }
  const beforeLoss = await samples(directory);
  const mic = beforeLoss.tracks.findLast(t => t.kind === me && !t.ended);
  const independentBefore = (await samples(otherDirectory)).tracks.find(t => t.kind === 'remote').frames;
  await first.meeting.reload();
  const fallback = await poll(async () => {
   const current = await samples(directory);
   return current.tracks.some(t => t.kind === 'system' && t.frames >= 96000) && current;
  }, 'tab reload falls back to actual system audio');
  const event = fallback.manifest.events.filter(e => e.type === 'othersSource').at(-1);
  const system = fallback.tracks.find(t => t.kind === 'system');
  assert.equal(event.source, 'system'); assert.equal(event.reason, 'lost');
  assert.equal(system.startOffsetMs, event.atMs);
  if (senderMe) {
   // The page's Me left with the page: it has a gap, never an OS microphone stand-in.
   assert.ok(!fallback.tracks.some(t => t.kind === 'microphone'), 'Me never falls back to the OS microphone');
  } else {
   assert.ok(fallback.tracks.find(t => t.file === mic.file).frames > mic.frames + 48000, 'microphone continues in the same WAV');
  }
  assert.ok((await samples(otherDirectory)).tracks.find(t => t.kind === 'remote').frames > independentBefore + 48000);
  assert.ok(!(await samples(otherDirectory)).tracks.some(t => t.kind === 'system'), 'loss must affect only its own meeting');
  const systemWanted = power(system, 1210), microphoneBleed = power(system, 660);
  assert.ok(systemWanted > .001 && microphoneBleed < systemWanted * .01, JSON.stringify({systemWanted, microphoneBleed}));
  const notification = await poll(async () => (await call()).notifications.recording, 'fallback hidden notification');
  assert.ok(notification.body.includes('Recording the others from this computer’s sound.'));
  // D33: the same tab returns on its retained native connection. It must
  // restore browser PCM, keeping the folder and the original microphone WAV.
  await first.meeting.click('#join');
  await first.meeting.evaluate(async () => {document.title = 'Fallback browser meeting'; await window.join(440, 'processed');});
  await first.remote.evaluate(async () => {meeting.pc.close(); await window.join(880);});
  const offer = await first.meeting.evaluate(async () => {
   await meeting.pc.setLocalDescription(await meeting.pc.createOffer()); return meeting.description();
  });
  const answer = await first.remote.evaluate(async offer => {
   await meeting.pc.setRemoteDescription(offer);
   await meeting.pc.setLocalDescription(await meeting.pc.createAnswer()); return meeting.description();
  }, offer);
  await first.meeting.evaluate(answer => meeting.pc.setRemoteDescription(answer), answer);
  const returned = await poll(async () => {
   const current = await samples(directory);
   return current.manifest.events.some(e => e.reason === 'restored') &&
    current.tracks.some(t => t.kind === 'remote' && !t.ended && t.frames >= 96000) && current;
  }, 'same-tab browser return restores a fresh span in the original folder');
  const returnedRemote = returned.tracks.find(t => t.kind === 'remote' && !t.ended);
  const restoredWanted = power(returnedRemote, 880), systemBleed = power(returnedRemote, 1210);
  assert.ok(restoredWanted > .001 && systemBleed < restoredWanted * .01,
   JSON.stringify({restoredWanted, systemBleed}));
  assert.equal(returned.manifest.state, 'recording');
  if (senderMe) {
   // The returned page sends a 440 Hz tone; Me records it again from the page sender.
   const returnedMe = await poll(async () => (await samples(directory)).tracks.find(t => t.kind === 'local' && !t.ended && t.frames >= 48000 && power(t, 440) > .001),
    'returned page sender records Me again');
   assert.ok(power(returnedMe, 660) < power(returnedMe, 440) * .01, 'restored Me is the page sender tone, not the earlier microphone');
   assert.ok(!(await samples(directory)).tracks.some(t => t.kind === 'microphone'), 'Me never falls back to the OS microphone');
  } else {
   assert.ok(returned.tracks.find(t => t.file === mic.file && !t.ended));
  }
  assert.ok(returned.tracks.find(t => t.file === system.file).ended);
  assert.equal((await call()).statuses.filter(s => s.path === directory && s.recording).length, 1);
  assert.ok((await samples(otherDirectory)).tracks.find(t => t.kind === 'remote').frames > independentBefore + 96000);
  evidence.scenarios.push({name: 'same-tab-return-restores-browser-in-same-folder', directory,
   originalMic: mic?.file, restoredWanted, systemBleed});
  // Lose the page again before the separate worker-recovery/expiry proof.
  await first.meeting.reload();
  await poll(async () => {
   const current = await samples(directory);
   return current.tracks.filter(t => t.kind === 'system').length === 2 &&
    current.manifest.events.filter(e => e.type === 'othersSource').at(-1).source === 'system';
  }, 'second reload creates its own fallback span');
  // A worker restart loses every browser audio connection. The fallback that
  // already exists must be rebound, never duplicated or switched back.
  const oldIds = new Set((await call()).statuses.filter(s => s.recording).map(s => s.id));
  const lifecycle = await context.newCDPSession(first.meeting);
  await lifecycle.send('ServiceWorker.enable');
  await lifecycle.send('ServiceWorker.stopAllWorkers');
  await lifecycle.detach();
  // A new content-script connection wakes the terminated MV3 worker. Merely
  // clicking the fixture's Join button does not send an extension event.
  await first.meeting.reload();
  await poll(async () => {
   const current = await call();
   const active = current.statuses.filter(s => s.recording);
   return current.connected > 0 && active.length === 2 && active.every(s => oldIds.has(s.id) && [directory, otherDirectory].includes(s.path));
  }, 'worker reconnect retains exactly the same two capture folders');
  const afterRestart = await samples(directory);
  assert.equal(afterRestart.manifest.events.filter(e => e.type === 'othersSource').at(-1).source, 'system');
  assert.equal(afterRestart.tracks.filter(t => t.kind === 'system').length, 2);
  await poll(async () => savedCapture(await samples(directory), 'pageGone'),
   'fallback saves when no active call returns within two minutes', 135000);
  assert.equal((await samples(directory)).manifest.events.at(-1).reason, 'pageGone');
  assert.equal((await samples(otherDirectory)).manifest.state, 'recording');
  evidence.scenarios.push({name: 'reload-fallback-without-return-stops-at-bounded-grace', directory});
  await call({action: 'notification-stop'});
  await poll(async () => !(await call()).statuses.some(s => s.recording), 'hidden Stop saves all fallbacks');
  assert.ok(savedCapture(await samples(directory), 'pageGone'));
  assert.ok(savedCapture(await samples(otherDirectory), 'user'));
  await call({action: 'reopen'});
  await automatic(false);
  evidence.scenarios.push({name: 'source-dialog-off-on-tab-loss-native-fallback-hidden-worker-recovery-no-duplicates', directory, otherDirectory, wanted, bleed, systemWanted, microphoneBleed});
 } catch (error) {
  evidence.sourceFailure = await call().catch(failure => ({error: failure.message}));
  throw error;
 } finally {
  if (producer) {
   producer.kill();
   await new Promise(resolve => {if (producer.exitCode !== null || producer.signalCode !== null) resolve(); else producer.once('exit', resolve);});
  }
 }
}
