// PR #108 review findings: what the popup offers is what the worker accepts, its actions are bound to what it
// displayed, and only the open check (or Check again) touches the meeting page. VM fixtures only.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { setup, event, until } = require('./support/app-control-harness.cjs');

const popup = app => ({ id: 'extension', url: app.chrome.runtime.getURL('popup.html') });
const rpc = (app, message) => new Promise(resolve => app.chrome.runtime.onMessage.emit({ target: 'background', ...message }, popup(app), resolve));
const plain = value => JSON.parse(JSON.stringify(value));
function relayPort(app, tabId, { frameId = 0, documentId, url, trusted = true, ready = true } = {}) {
  const port = { name: 'cassini-frame', sender: { id: 'extension', tab: { id: tabId }, frameId, documentId, url: url || app.tabs.get(tabId)?.url },
    onMessage: event(), onDisconnect: event(), sent: [], postMessage(m) { this.sent.push(m); } };
  app.chrome.runtime.onConnect.emit(port);
  const hello = port.sent.find(m => m.type === 'relayHello');
  port.onMessage.emit({ ...hello, observerDocumentStart: trusted });
  port.onMessage.emit({ ...hello, type: ready ? 'relayReady' : 'relayUnavailable', observerDocumentStart: trusted });
  return port;
}
async function optIn(app) {
  const port = app.ports.at(-1);
  port.onMessage.emit({ type: 'recordRequests', enabled: true });
  await until(() => port.sent.some(m => m.type === 'recordRequestsConfigured'));
}

test('whole-tab Start names the displayed tab, never the active one', async () => {
  const app = await setup(0), requested = [];
  try {
    app.chrome.tabCapture.getMediaStreamId = async options => { requested.push(options.targetTabId); throw Error('stop here: no gesture in the fixture'); };
    const reply = await rpc(app, { type: 'start', mode: 'tab', tabId: 2 });
    assert.match(reply.error, /Open the extension on the meeting tab/);
    assert.deepEqual(requested, [2], 'tab 2 was rendered, tab 99 is the active tab');
  } finally { app.close(); }
});

test('a popup Stop names its tab and capture and never stops a different or newer recording', async () => {
  const app = await setup(1);
  try {
    const first = await app.command({ type: 'command', requestId: 's1', action: 'start', mode: 'tracks', tabId: 2, independent: true });
    assert.equal(first.ok, true);
    const firstId = (await rpc(app, { type: 'status', tabId: 2 })).captureId;
    assert.equal(typeof firstId, 'string');
    await app.command({ type: 'command', requestId: 'x1', action: 'stop', tabId: 2, independent: true });
    app.frame(99, 1);
    assert.equal((await app.command({ type: 'command', requestId: 's2', action: 'start', mode: 'tracks', tabId: 99, independent: true })).ok, true);
    const secondId = (await rpc(app, { type: 'status', tabId: 99 })).captureId;
    // A stale Stop click for tab 2's earlier capture must not stop tab 99's recording.
    assert.equal((await rpc(app, { type: 'stop', tabId: 2, captureId: firstId })).code, 'gone');
    assert.equal((await rpc(app, { type: 'stop', tabId: 99, captureId: firstId })).code, 'gone', 'a different capture id is refused');
    assert.equal(app.api.status().recording, true);
    assert.equal((await rpc(app, { type: 'stop', tabId: 99, captureId: secondId })).error, undefined);
  } finally { while (app.api.status().recording) await app.api.stop(); app.close(); }
});

test('whole-tab Start is reported as unavailable while another recording runs', async () => {
  const { popupState } = await import('../popup-state.mjs');
  const app = await setup(1);
  try {
    app.tabs.set(3, { id: 3, title: 'Other', url: 'https://other.example/call' });
    assert.equal((await app.command({ type: 'command', requestId: 's1', action: 'start', mode: 'tracks', tabId: 2, independent: true })).ok, true);
    const status = await rpc(app, { type: 'status', tabId: 3 });
    assert.equal(status.otherCapture, true);
    const view = popupState(status, app.tabs.get(3));
    assert.equal(view.fallback.enabled, false);
    assert.match(view.fallback.hint, /Another recording is running/);
    assert.equal((await rpc(app, { type: 'status', tabId: 2 })).otherCapture, false, 'the recording tab itself is not "another"');
  } finally { while (app.api.status().recording) await app.api.stop(); app.close(); }
});

test('open popups hear when the app connects, disconnects or changes the record opt-in', async () => {
  const app = await setup(0);
  try {
    const popupPort = { name: 'cassini-popup', sender: { id: 'extension', url: app.chrome.runtime.getURL('popup.html') }, onMessage: event(), onDisconnect: event(), sent: [], postMessage(m) { this.sent.push(m); } };
    app.chrome.runtime.onConnect.emit(popupPort);
    const before = popupPort.sent.length;
    await optIn(app);
    assert.ok(popupPort.sent.length > before, 'the record opt-in reaches the popup');
    const afterOptIn = popupPort.sent.length;
    app.ports.at(-1).onDisconnect.emit();
    assert.ok(popupPort.sent.length > afterOptIn, 'losing the app link reaches the popup');
  } finally { app.close(); }
});

test('popup can cancel whole-tab lookup without the app and immediately retry', async () => {
  const {popupState} = await import('../popup-state.mjs');
  const app = await setup();
  const lookup = app.chrome.tabs.get;
  let entered = false, deadline;
  app.chrome.tabs.get = () => {
    app.chrome.tabs.get = lookup;
    entered = true;
    return new Promise(() => {});
  };
  app.api.sessionTimers.later = (fn, ms) => (deadline = {fn, ms});
  app.api.sessionTimers.cancel = () => {};
  const view = async () => popupState(await rpc(app, {type:'status', tabId:2}), app.tabs.get(2));
  try {
    const starting = rpc(app, {type:'start', mode:'tab', tabId:2});
    await until(() => entered);
    const {record} = await view();
    assert.ok(record.enabled && record.direct);
    assert.equal(record.captureId, null);
    let answered = false;
    const stopping = rpc(app, {type:'stop', tabId:record.tabId}).then(reply => { answered = true; return reply; });
    await until(() => deadline?.ms === 15000);
    const cancelling = await view();
    assert.equal(cancelling.record.enabled, false);
    assert.equal(cancelling.title, 'Cancelling browser capture…');
    assert.equal(answered, false);
    deadline.fn();
    assert.equal((await stopping).error, undefined);
    assert.ok((await app.command({type:'command', requestId:'retry', action:'start', mode:'tracks', tabId:2})).ok);
    assert.match((await starting).error, /could not start/);
  } finally { await app.api.stop(); app.close(); }
});
