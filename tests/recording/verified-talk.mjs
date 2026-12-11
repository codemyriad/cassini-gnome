// SPDX-License-Identifier: GPL-3.0-or-later
// Real Talk (muted join) -> companion callStarted -> actual GNOME auto Start -> PCM.
import assert from 'node:assert/strict';
import {joinNextcloudTalk, talkMediaState} from '../../browser-protocol/scenarios/nextcloud-talk.mjs';

export async function run({context, remoteBrowser, call, automatic, poll, samples, startsSent, evidence}) {
 const url = process.env.CASSINI_TEST_TALK_URL;
 assert.ok(['127.0.0.1', 'localhost', '[::1]'].includes(new URL(url).hostname), 'disposable local Talk room required');
 // calls-v2 hooks meeting sites only: turn on call detection for this local Talk site first.
 const meeting = await context.newPage(), participants = [];
 try {
  await automatic(true);
  await joinNextcloudTalk(meeting, {url, name: 'Cassini automatic receiver', muted: true});
  for (const name of ['Cassini remote one', 'Cassini remote two']) {
   const guest = await remoteBrowser.newContext({permissions: ['microphone', 'camera']});
   participants.push(guest);
   await joinNextcloudTalk(await guest.newPage(), {url, name});
  }
  await poll(async () => (await talkMediaState(meeting)).remoteAudio >= 2, 'real Talk receives both remote peers');
  // calls-v2: a muted join is a call. The companion's callStarted starts the
  // recording; nothing else (no evidence cohort, no proof) is needed.
  const admitted = await poll(async () => {
   const state = await call();
   const inventory = state.meetings.find(row => row.url?.includes(new URL(url).pathname) && row.callGeneration);
   const capture = inventory && state.statuses.find(status => status.tabId === inventory.tabId && status.recording && status.automatic && status.path);
   return capture && {state, inventory, capture};
  }, 'callStarted automatically records the muted Talk join');
  assert.equal(admitted.inventory.hook, 'ready');
  assert.equal(admitted.inventory.service, 'Nextcloud Talk');
  const commands = await startsSent();
  assert.equal(commands.length, 1, 'exactly one real automatic Start');
  assert.equal(commands[0].tabId, admitted.inventory.tabId);
  assert.equal(commands[0].callGeneration, admitted.inventory.callGeneration);
  assert.ok(admitted.state.browserPeers.some(peer => peer.capabilities.includes('calls-v2')));
  const directory = admitted.capture.path;
  const audio = await poll(async () => {
   const audio = await samples(directory);
   return audio.tracks.filter(track => track.kind === 'remote' && track.frames >= track.sampleRate * 2).length === 2 && audio;
  }, 'automatic Talk records both remote PCM tracks');
  assert.equal(new Set(audio.tracks.filter(track => track.kind === 'remote').map(track => track.sourceTrackId)).size, 2);
  assert.ok(audio.tracks.filter(track => track.kind === 'remote').every(track => track.bytes.subarray(44).some(byte => byte !== 0)));
  await call({action: 'stop-all'});
  const saved = await poll(async () => {
   const audio = await samples(directory);
   return audio.manifest.state !== 'recording' && audio;
  }, 'user Stop finalizes automatically recorded Talk');
  assert.equal(saved.manifest.state, 'completed');
  assert.equal(saved.manifest.events.at(-1).reason, 'user');
  evidence.scenarios.push({name: 'real Talk muted join: callStarted automatic Start and separate remote PCM', directory, callId: admitted.inventory.callGeneration});
 } finally {
  await automatic(false);
  for (const guest of participants) await guest.close();
  await meeting.close();
 }
}
