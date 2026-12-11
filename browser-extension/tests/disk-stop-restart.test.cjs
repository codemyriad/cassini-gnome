// D-1213: after the app stops a live call's recording (disk full), the person
// frees space and records again from the popup without reloading the meeting tab.
// A frame loss that the worker can no longer confirm never keeps the tab
// reload-required while its live meeting frame is healthy. VM fixture only.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { setup, event, until } = require('./support/app-control-harness.cjs');

const popup = { id: 'extension', url: 'chrome-extension://extension/popup.html' };
const rpc = (app, message) => new Promise(resolve =>
  app.chrome.runtime.onMessage.emit({ target: 'background', ...message }, popup, resolve));
const sent = (port, type) => port.sent.filter(message => message.type === type);
const tabState = app => app.api.browserHealth().tabs.find(tab => tab.tabId === 2)?.state;
const view = import('../popup-state.mjs');
const meetingTab = { id: 2, title: 'Meeting B', url: 'https://meet.example/call' };

async function optIn(app) {
  const port = app.ports.at(-1);
  port.onMessage.emit({ type: 'recordRequests', enabled: true });
  await until(() => sent(port, 'recordRequestsConfigured').length);
}
// A relay that reconnects to this worker and whose hook answers, but which has
// not (yet) reported its sources again.
function reconnectedRelay(app, tabId, frameId) {
  const port = { name: 'cassini-frame', sender: { id: 'extension', tab: { id: tabId }, frameId }, onMessage: event(), onDisconnect: event(), sent: [],
    postMessage(message) { this.sent.push(message); if (message.type === 'stop') queueMicrotask(() => this.onMessage.emit({ type: 'stopped' })); } };
  app.chrome.runtime.onConnect.emit(port);
  const hello = port.sent.find(message => message.type === 'relayHello');
  port.onMessage.emit({ ...hello });
  port.onMessage.emit({ ...hello, type: 'relayReady' });
  return port;
}
async function popupAsk(app, answer) {
  const reply = rpc(app, { type: 'recordRequest', action: 'start', tabId: 2 });
  const port = app.ports.at(-1);
  await until(() => sent(port, 'recordRequest').some(ask => !ask.answered));
  const ask = sent(port, 'recordRequest').find(ask => !ask.answered); ask.answered = true;
  port.onMessage.emit({ type: 'recordRequestResult', requestId: ask.requestId, ...answer });
  return { ask, reply: await reply };
}

test('D-1213 (a): an app disk-full Stop on a live call leaves Start available; the app refusal is shown, then a later Start records', async () => {
  const app = await setup(1);
  try {
    const { popupState } = await view;
    await optIn(app);
    const start = requestId => app.command({ type: 'command', requestId, action: 'start', tabId: 2, mode: 'tracks', independent: true, keepOnNavigation: true });
    assert.equal((await start('app-1')).ok, true);
    // A remote-media subframe drops its port while the recording winds down,
    // and the browser neither confirms its removal nor lets the repair in.
    const remote = app.frame(2, 1, 5);
    app.chrome.scripting = { async executeScript() { throw Error('Cannot access contents of the page.'); } };
    remote.onDisconnect.emit();

    const stopped = await app.command({ type: 'command', requestId: 'app-disk', action: 'stop', tabId: 2, independent: true, reason: 'disk' });
    assert.equal(stopped.ok, true);
    assert.equal(app.api.status().recording, false);
    // The person frees space; the call goes on and the frame is gone from the page.
    app.chrome.scripting = { async executeScript() { throw Error('No frame with id 5 in tab 2.'); } };
    const opened = await rpc(app, { type: 'status', tabId: 2, fresh: true });
    assert.equal(opened.browserHealth.tabs.find(tab => tab.tabId === 2).state, 'ready');
    const record = popupState(opened, meetingTab).record;
    assert.deepEqual({ action: record.action, enabled: record.enabled, hint: record.hint }, { action: 'start', enabled: true, hint: '' });
    // The app still refuses (space not yet enough): its own reason comes back, nothing is stuck.
    const lowDisk = 'There is not enough free disk space to record. Free some space, then try again.';
    const refused = await popupAsk(app, { ok: false, error: lowDisk, code: 'disk' });
    assert.equal(refused.ask.tabId, 2);
    assert.equal(refused.reply.error, lowDisk);
    assert.equal(refused.reply.code, 'disk');
    const after = await rpc(app, { type: 'status', tabId: 2 });
    assert.equal(after.recordRequest, undefined, 'a refused ask never leaves Starting… behind');
    assert.equal(popupState(after, meetingTab).record.enabled, true);
    assert.equal(app.audio.length, 1, 'a refusal starts nothing');
    // Space freed: the next ask is accepted and the app records with its own command.
    const accepted = await popupAsk(app, { ok: true });
    assert.equal(accepted.reply.error, undefined);
    assert.equal((await start('app-2')).ok, true);
    assert.equal(app.api.status().recording, true);
    assert.equal(app.audio.length, 2);
    await app.api.stop();
  } finally { app.close(); }
});
