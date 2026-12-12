// UX11 through the actual loaded extension, Library dialog and private Pulse.
import assert from 'node:assert/strict';
import {execFile, execFileSync, spawn} from 'node:child_process';
import {createWriteStream} from 'node:fs';
import {readFile} from 'node:fs/promises';
import path from 'node:path';
import {promisify} from 'node:util';
import {callHistory} from './call-history.mjs';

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

export async function run({context, call, join, record, recording, samples, power, poll, automatic, id, artifacts, evidence}) {
 // Me is the page's sender track with a sender-me-v1 companion, else the app's OS microphone copy.
 const me = 'local'; // sender-me-v1: Me is the page's own sender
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
  // calls-v2: a reload ends the call with `reloaded`. The recording is held (the
  // companion keeps its audio link, so nothing stands in), and the same tab's
  // next call continues it in the same folder.
  const rejoin = async hz => {
   await first.meeting.click('#join');
   await first.meeting.evaluate(async () => {document.title = 'Fallback browser meeting'; await window.join(440, 'processed');});
   await first.remote.evaluate(async hz => {meeting.pc.close(); await window.join(hz);}, hz);
   const offer = await first.meeting.evaluate(async () => {
    await meeting.pc.setLocalDescription(await meeting.pc.createOffer()); return meeting.description();
   });
   const answer = await first.remote.evaluate(async offer => {
    await meeting.pc.setRemoteDescription(offer);
    await meeting.pc.setLocalDescription(await meeting.pc.createAnswer()); return meeting.description();
   }, offer);
   await first.meeting.evaluate(answer => meeting.pc.setRemoteDescription(answer), answer);
  };
  const independentBefore = (await samples(otherDirectory)).tracks.find(t => t.kind === 'remote').frames;
  const spansBefore = new Set((await samples(directory)).tracks.map(t => t.file));
  const holds = (await callHistory('held')).length;
  await first.meeting.reload();
  // The service has processed the reload once it records the hold, not before:
  // the recording was already 'recording', so only then does the check below mean anything.
  await poll(async () => (await callHistory('held')).length > holds, 'the service holds the reloaded call');
  const held = await samples(directory);
  assert.equal(held.manifest.state, 'recording', 'a reload holds the recording');
  assert.ok(!held.tracks.some(t => ['system', 'microphone'].includes(t.kind)), 'a held reload records no stand-in');
  await rejoin(880);
  const returned = await poll(async () => {
   const current = await samples(directory);
   return current.tracks.some(t => t.kind === 'remote' && !spansBefore.has(t.file) && !t.ended && t.frames >= 96000) && current;
  }, 'the next call continues in the original folder');
  const returnedRemote = returned.tracks.find(t => t.kind === 'remote' && !spansBefore.has(t.file) && !t.ended);
  const restoredWanted = power(returnedRemote, 880), restoredBleed = power(returnedRemote, 990);
  assert.ok(restoredWanted > .001 && restoredBleed < restoredWanted * .01, JSON.stringify({restoredWanted, restoredBleed}));
  // The returned page sends a 440 Hz tone; Me records it again from the page sender.
  const returnedMe = await poll(async () => (await samples(directory)).tracks.find(t => t.kind === 'local' && !spansBefore.has(t.file) && !t.ended && t.frames >= 48000 && power(t, 440) > .001),
   'returned page sender records Me again');
  assert.ok(power(returnedMe, 660) < power(returnedMe, 440) * .01, 'restored Me is the page sender tone, not the earlier microphone');
  assert.ok(!(await samples(directory)).tracks.some(t => ['system', 'microphone'].includes(t.kind)), 'Me never falls back to the OS microphone');
  assert.deepEqual((await call()).statuses.filter(s => s.recording).map(s => s.path).sort(), [directory, otherDirectory].sort(), 'no second folder');
  assert.ok((await samples(otherDirectory)).tracks.find(t => t.kind === 'remote').frames > independentBefore + 48000, 'the other meeting is unaffected');
  evidence.scenarios.push({name: 'reload-held-next-call-continues-same-folder', directory, restoredWanted, restoredBleed});
  // A reload with no call back within the grace saves the recording (pageGone).
  await first.meeting.reload();
  await poll(async () => savedCapture(await samples(directory), 'pageGone'),
   'a held reload without a call back saves after the grace', 30000 + 20000);
  assert.equal((await samples(otherDirectory)).manifest.state, 'recording');
  evidence.scenarios.push({name: 'reload-without-return-stops-after-grace', directory});
  // A worker restart closes every native link while the call goes on: the other
  // recording continues on the computer's sound, then the browser resumes it in
  // the same folder (D52.5), never a duplicate.
  await call({action: 'close-window'});
  execFileSync('pactl', ['--server', process.env.PULSE_SERVER, 'set-sink-mute', 'cassini_desktop', '0']);
  const virtualMic = path.resolve(import.meta.dirname, 'virtual-microphone.py');
  producer = spawn('/usr/bin/python3', [virtualMic, 'produce', '--sink', 'cassini_desktop', '--hz', '1210', '--channels', '2'], {stdio: ['ignore', 'ignore', 'pipe']});
  producer.stderr.pipe(createWriteStream(path.join(artifacts, 'system-fallback-producer.log')));
  try {
   const {stdout} = await promisify(execFile)('/usr/bin/python3', [virtualMic, 'probe', '--sink', 'cassini_desktop', '--hz', '1210'], {timeout: 18000, killSignal: 'SIGKILL'});
   evidence.systemFallbackReady = JSON.parse(stdout);
  } catch (error) {
   throw new Error(`Virtual desktop fixture failed before fallback capture: ${error.message}. See system-fallback-producer.log and pulse-server.log.`, {cause: error});
  }
  const lifecycle = await context.newCDPSession(first.meeting);
  await lifecycle.send('ServiceWorker.enable');
  await lifecycle.send('ServiceWorker.stopAllWorkers');
  await lifecycle.detach();
  const lost = await poll(async () => {
   const current = await samples(otherDirectory);
   return current.manifest.events.some(e => e.type === 'othersSource' && e.source === 'system' && e.reason === 'lost') && current;
  }, 'the lost browser link continues on the computer sound');
  // The computer sound is recorded meanwhile. Chrome may restart the worker on
  // its own and the resume may follow within a few hundred ms (0.3 s on CI),
  // so the gap only has to hold 0.1 s of the 1210 Hz desktop tone. The reload
  // then makes sure a content-script connection wakes the worker.
  const system = await poll(async () => (await samples(otherDirectory)).tracks.find(t => t.kind === 'system' && t.frames >= 4800), 'computer sound recorded meanwhile');
  await first.meeting.reload();
  const systemWanted = power(system, 1210), microphoneBleed = power(system, 660);
  assert.ok(systemWanted > .001, JSON.stringify({systemWanted, microphoneBleed}));
  const notification = await poll(async () => (await call()).notifications.recording, 'fallback hidden notification');
  evidence.fallbackNotification = notification;
  const restored = await poll(async () => {
   const current = await samples(otherDirectory);
   return current.manifest.events.filter(e => e.type === 'othersSource').at(-1)?.reason === 'restored' &&
    current.tracks.some(t => t.kind === 'remote' && !t.ended && t.startOffsetMs > lost.manifest.events.find(e => e.reason === 'lost').atMs && t.frames >= 48000) && current;
  }, 'the browser resumes the recording in the same folder', 60000);
  assert.equal(restored.manifest.state, 'recording');
  const after = await call();
  assert.ok(after.connected > 0);
  assert.deepEqual(after.statuses.filter(s => s.recording).map(s => s.path), [otherDirectory], 'the same capture, never a duplicate');
  evidence.scenarios.push({name: 'worker-restart-system-lost-then-resumed-same-folder', otherDirectory, systemWanted, microphoneBleed});
  await call({action: 'notification-stop'});
  await poll(async () => !(await call()).statuses.some(s => s.recording), 'hidden Stop saves');
  assert.ok(savedCapture(await samples(otherDirectory), 'user'));
  await call({action: 'reopen'});
  await automatic(false);
  evidence.scenarios.push({name: 'source-dialog-off-on-reload-hold-continue-worker-resume-no-duplicates', directory, otherDirectory, wanted, bleed});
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
