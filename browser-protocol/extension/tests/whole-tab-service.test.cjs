// D-1417: the popup's whole-tab click starts an independent service capture with the
// microphone off, and only the tab (Stop, close, navigation) ends it, never call evidence.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { setup, until } = require('./support/app-control-harness.cjs');

const popup = app => ({ id: 'extension', url: app.chrome.runtime.getURL('popup.html') });
const rpc = (app, message) => new Promise(resolve => app.chrome.runtime.onMessage.emit({ target: 'background', ...message }, popup(app), resolve));
// The app opts in on its control connection (whole-tab-service-v1): only then is a popup
// whole-tab Start an independent service capture.
async function configure(app, capabilities = ['whole-tab-service-v1']) {
  const port = app.api.appControl.port; const before = port.sent.length;
  port.onMessage.emit({ type: 'configure', capabilities });
  await until(() => port.sent.slice(before).some(m => m.type === 'configured'));
  return port.sent.slice(before).find(m => m.type === 'configured').capabilities;
}
async function wholeTab(app, tabId = 2, onOffscreen = async () => ({}), { optIn = true } = {}) {
  if (optIn && !app.api.appControl.wholeTab) assert.deepEqual(await configure(app), ['whole-tab-service-v1']);
  const offscreen = [];
  app.chrome.tabCapture.getMediaStreamId = async ({ targetTabId }) => 'stream-' + targetTabId;
  app.chrome.offscreen.createDocument = async () => {};
  app.chrome.runtime.sendMessage = async message => { offscreen.push(message); return onOffscreen(message); };
  const before = app.audio.length;
  const reply = await rpc(app, { type: 'start', mode: 'tab', tabId });
  assert.equal(reply.error, undefined, JSON.stringify(reply));
  return { port: app.audio[before], offscreen };
}
const stopOf = port => port.sent.find(m => m.type === 'stop');
// An in-page call change as calls-v2 sees it: the page's discovery names another call.
let calls = 0;
function callChanged(app, tabId = 2) {
  const before = app.api.activeCalls.get(tabId);
  app.pages[0].onMessage.emit({ type: 'discovery', sourceCount: 1, callId: 'call-next-' + (++calls) });
  assert.notEqual(app.api.activeCalls.get(tabId), before, 'the page changed calls');
}

test('a whole-tab start on a page without a call is an independent capture with the microphone off', async () => {
  const app = await setup(0, {}, ['source-outcomes-v1']);
  try {
    const { port, offscreen } = await wholeTab(app);
    const start = port.sent[0];
    assert.equal(start.type, 'start');
    assert.equal(start.independent, true, 'the native host hands it to the browser service');
    assert.equal(start.mode, 'tab');
    assert.equal(start.microphone, false, 'whole-tab never opens the microphone');
    assert.equal(start.captureLocal, false);
    assert.equal(typeof start.captureId, 'string');
    assert.ok(offscreen.some(m => m.target === 'offscreen' && m.type === 'start' && m.streamId === 'stream-2'));
    const entry = app.api.controlStatus().sessions.find(s => s.tabId === 2);
    assert.equal(entry.mode, 'tab', 'the app can tell a whole-tab capture from a call');
    assert.equal(entry.captureId, start.captureId);
    // An in-page call change, then the call ending with zero sources, are not the end of a tab recording.
    callChanged(app);
    app.pages[0].onMessage.emit({ type: 'discovery', sourceCount: 0, callId: null });
    assert.equal(app.api.activeCalls.has(2), false, 'the call ended');
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(stopOf(port), undefined);
    assert.equal(app.api.status().recording, true);
    assert.equal((await app.api.meetings()).meetings.find(m => m.tabId === 2)?.sourceCount, 0);
    const reply = await rpc(app, { type: 'stop', tabId: 2, captureId: start.captureId });
    assert.equal(reply.error, undefined);
    assert.equal(stopOf(port).captureId, start.captureId);
    assert.equal(stopOf(port).reason, 'user');
    assert.equal(stopOf(port).failureReason, undefined);
  } finally { app.close(); }
});

test('a call change while a whole-tab start awaits the native host does not refuse it', async () => {
  const app = await setup(1, {}, ['source-outcomes-v1']);
  try {
    assert.equal(app.api.activeCalls.get(2), 'call-2', 'the page has a call when the start begins');
    const connect = app.chrome.runtime.connectNative.bind(app.chrome.runtime);
    let changed = false;
    app.chrome.runtime.connectNative = name => {
      const port = connect(name);
      if (name === 'io.codemyriad.cassini') { callChanged(app); changed = true; } // Mid-start, before the native reply.
      return port;
    };
    const { port } = await wholeTab(app);
    assert.ok(changed, 'the call changed during the start');
    assert.equal(port.sent[0].type, 'start');
    await settle();
    assert.equal(stopOf(port), undefined, 'a call change does not end a starting whole-tab capture');
    assert.equal(app.api.status().recording, true);
  } finally { while (app.api.status().recording) await app.api.stop(); app.close(); }
});

const settle = () => new Promise(resolve => setImmediate(resolve));
function assertPageGone(port) {
  assert.equal(stopOf(port).reason, 'pageGone');
  assert.equal(stopOf(port).failureReason, undefined, 'navigation is not a loss the app could fall back from');
}

test('navigating to another address ends a whole-tab capture as pageGone, not callEnded or a loss', async () => {
  const app = await setup(0, {}, ['source-outcomes-v1']);
  try {
    const { port } = await wholeTab(app);
    app.tabs.set(2, { id: 2, title: 'Next video', url: 'https://video.example/next' });
    app.chrome.tabs.onUpdated.emit(2, { url: 'https://video.example/next' });
    await until(() => stopOf(port));
    assertPageGone(port);
  } finally { app.close(); }
});

test('a hash-route navigation ends a whole-tab capture: the full URL is the address, fragment included', async () => {
  const app = await setup(0, {}, ['source-outcomes-v1']);
  try {
    const { port } = await wholeTab(app);
    app.chrome.tabs.onUpdated.emit(2, { url: 'https://meet.example/call#later' });
    await until(() => stopOf(port));
    assertPageGone(port);
  } finally { app.close(); }
});

test('navigation right after an in-page call change still ends a whole-tab capture', async () => {
  for (const url of ['https://meet.example/call#later', 'https://video.example/next']) {
    const app = await setup(0, {}, ['source-outcomes-v1']);
    try {
      const { port } = await wholeTab(app);
      callChanged(app); // The whole-tab boundary must not depend on call identity.
      await settle();
      assert.equal(stopOf(port), undefined, 'an in-page call change keeps recording');
      app.chrome.tabs.onUpdated.emit(2, { url });
      await until(() => stopOf(port));
      assertPageGone(port);
    } finally { app.close(); }
  }
});

test('a reload of the identical address keeps a whole-tab capture recording', async () => {
  const app = await setup(0, {}, ['source-outcomes-v1']);
  try {
    const { port } = await wholeTab(app);
    app.chrome.tabs.onUpdated.emit(2, { status: 'loading', url: 'https://meet.example/call' });
    app.chrome.tabs.onUpdated.emit(2, { status: 'complete' });
    await settle();
    assert.equal(stopOf(port), undefined);
    const entry = app.api.controlStatus().sessions.find(s => s.tabId === 2);
    assert.equal(entry.stopping, false);
    assert.equal(app.api.status().recording, true);
  } finally { while (app.api.status().recording) await app.api.stop(); app.close(); }
});

test('closing the tab ends a whole-tab capture with an ordinary tabClosed Stop', async () => {
  const app = await setup(0, {}, ['source-outcomes-v1']);
  try {
    const { port } = await wholeTab(app);
    app.chrome.tabs.onRemoved.emit(2);
    await until(() => stopOf(port));
    assertOrdinaryClose(port);
    await until(() => !app.api.status().recording);
  } finally { app.close(); }
});

// The offscreen document reports the captured track's `ended` when the tab closes; the
// worker may see it before or after tabs.onRemoved, and before or after Stop drains.
const fromOffscreen = (app, message) => new Promise(resolve => app.chrome.runtime.onMessage.emit({ target: 'background', ...message },
  { id: 'extension', url: app.chrome.runtime.getURL('offscreen.html') }, resolve));
const ended = app => fromOffscreen(app, { type: 'error', message: 'Tab audio ended. The partial recording was saved.', ended: true });
function assertOrdinaryClose(port) {
  const stop = stopOf(port);
  assert.equal(stop.reason, 'tabClosed');
  assert.equal(stop.failureReason, undefined, 'a closed tab is not a loss the app could fall back from');
  assert.equal(stop.cause, undefined);
  assert.equal(stop.problem, null, 'an ordinary close carries no capture problem');
  assert.deepEqual(tabSources(port), [false], 'the tab source is declared once and never marked failed');
}
// Every source record the worker sent the native host for the tab source, in order: its
// failed flags. Native `sources` (and `stop`) packets carry the records in `discoveredSources`.
function tabSources(port) {
  const records = port.sent.flatMap(m => Array.isArray(m.discoveredSources) ? m.discoveredSources : []);
  const tab = records.filter(s => s.kind === 'tab');
  assert.ok(tab.length, 'the tab source was declared: ' + JSON.stringify(port.sent.filter(m => m.type !== 'audio')));
  assert.equal(new Set(tab.map(s => s.sourceTrackId)).size, 1, 'one tab source');
  return tab.map(s => s.failed);
}

test('tab closed, then its track ends while Stop drains: still an ordinary tabClosed Stop', async () => {
  const app = await setup(0, {}, ['source-outcomes-v1']);
  try {
    const { port } = await wholeTab(app, 2, async message => {
      if (message.type === 'stop') { drained = true; await ended(app); } // The ended track lands mid-drain.
      return {};
    });
    let drained = false;
    app.chrome.runtime.getContexts = async () => [{ contextType: 'OFFSCREEN_DOCUMENT' }];
    app.tabs.delete(2);
    app.chrome.tabs.onRemoved.emit(2);
    await until(() => stopOf(port));
    assert.ok(drained, 'Stop drained the offscreen document');
    assertOrdinaryClose(port);
    await until(() => !app.api.status().recording);
  } finally { app.close(); }
});

test('track ends first while the tab is still listed, then the tab closes: an ordinary tabClosed Stop', async () => {
  const app = await setup(0, {}, ['source-outcomes-v1']);
  try {
    const { port } = await wholeTab(app);
    const reply = ended(app);
    await until(() => app.getCalls.filter(id => id === 2).length > 0 && app.api.controlStatus().sessions.length);
    await settle();
    assert.equal(stopOf(port), undefined, 'an ended track on a listed tab waits for the close');
    app.tabs.delete(2);
    app.chrome.tabs.onRemoved.emit(2);
    await reply;
    await until(() => stopOf(port));
    assertOrdinaryClose(port);
  } finally { app.close(); }
});

test('track ends after the browser dropped the tab, before onRemoved arrives: an ordinary tabClosed Stop', async () => {
  const app = await setup(0, {}, ['source-outcomes-v1']);
  try {
    const { port } = await wholeTab(app);
    app.tabs.delete(2);
    await ended(app);
    await until(() => stopOf(port));
    app.chrome.tabs.onRemoved.emit(2);
    assertOrdinaryClose(port);
  } finally { app.close(); }
});

test('track ends while the tab stays open: a capture loss', async () => {
  const app = await setup(0, {}, ['source-outcomes-v1']);
  try {
    const { port } = await wholeTab(app);
    await ended(app);
    await until(() => stopOf(port));
    assert.equal(stopOf(port).failureReason, 'lost');
    assert.equal(stopOf(port).cause, 'frameError');
    assert.equal(stopOf(port).reason, undefined);
    assert.deepEqual(tabSources(port), [false, true], 'a lost tab track marks the declared tab source failed');
  } finally { app.close(); }
});

test('whole-tab capture stays exclusive although it is independent', async () => {
  const app = await setup(1);
  try {
    assert.equal((await app.command({ type: 'command', requestId: 's1', action: 'start', mode: 'tracks', tabId: 2, independent: true })).ok, true);
    app.chrome.tabCapture.getMediaStreamId = async () => 'stream-99';
    const reply = await rpc(app, { type: 'start', mode: 'tab', tabId: 99 });
    assert.equal(reply.code, 'busy');
    assert.equal(app.audio.length, 1, 'no second native host');
  } finally { while (app.api.status().recording) await app.api.stop(); app.close(); }
});

// --- Review round 3: opt-in gating, page state and late offscreen reports ---

test('without the app opt-in, a popup whole-tab Start stays the direct native capture', async () => {
  const app = await setup(0, {}, ['source-outcomes-v1']);
  try {
    const { port } = await wholeTab(app, 2, undefined, { optIn: false });
    const start = port.sent[0];
    assert.equal(start.type, 'start');
    assert.equal(start.independent, undefined, 'an app that did not opt in never gets a start it would refuse');
    assert.equal(start.mode, undefined);
    assert.equal(start.microphone, undefined);
    assert.equal(start.requestId, undefined);
    assert.equal(app.api.controlStatus().sessions.find(s => s.tabId === 2)?.mode, 'tab');
    const reply = await rpc(app, { type: 'stop', tabId: 2, captureId: app.api.controlStatus().sessions[0].captureId });
    assert.equal(reply.error, undefined);
    assert.equal(stopOf(port).failureReason, undefined);
  } finally { app.close(); }
});

test('with Cassini closed, a popup whole-tab Start stays the direct native capture even after an earlier opt-in', async () => {
  const app = await setup(0, {}, ['source-outcomes-v1']);
  try {
    assert.deepEqual(await configure(app), ['whole-tab-service-v1']);
    app.ports[0].disconnect(); // The app quit: no control connection, no broker to admit it.
    assert.equal(app.api.browserHealth().nativeControl, 'disconnected');
    assert.equal(app.api.appControl.wholeTab, false, 'the opt-in belongs to the connection');
    const { port } = await wholeTab(app, 2, undefined, { optIn: false });
    assert.equal(port.sent[0].type, 'start');
    assert.equal(port.sent[0].independent, undefined, 'the standalone native host records it directly');
    assert.equal(port.sent[0].mode, undefined);
    assert.equal(app.api.status().recording, true);
  } finally { while (app.api.status().recording) await app.api.stop(); app.close(); }
});

test('whole-tab-service-v1 configures alongside calls-v2, never beside the call-signals pair', async () => {
  const app = await setup(0);
  try {
    assert.deepEqual(await configure(app, ['calls-v2', 'whole-tab-service-v1']), ['calls-v2', 'whole-tab-service-v1']);
    assert.equal(app.api.appControl.callsV2, true);
    assert.equal(app.api.appControl.wholeTab, true);
    assert.deepEqual(await configure(app, ['calls-v2']), ['calls-v2']);
    assert.equal(app.api.appControl.wholeTab, false, 'each configure replaces the set');
    const port = app.api.appControl.port, before = port.sent.length;
    for (const capabilities of [['calls-v2', 'call-signals-v1', 'whole-tab-service-v1'], ['whole-tab-service-v1', 'whole-tab-service-v1'], ['whole-tab-service-v2']])
      port.onMessage.emit({ type: 'configure', capabilities });
    await settle();
    assert.equal(port.sent.slice(before).some(m => m.type === 'configured'), false, 'invalid sets are ignored');
    assert.equal(app.api.appControl.callsV2, true);
  } finally { app.close(); }
});

const pageOf = app => app.api.controlStatus().sessions.find(s => s.tabId === 2)?.pageState;

test('a same-address reload of an unhooked page returns a whole-tab capture to pageState present', async () => {
  const app = await setup(0, {}, ['source-outcomes-v1']);
  try {
    const { port } = await wholeTab(app);
    assert.equal(pageOf(app), 'present');
    app.chrome.webNavigation.onCommitted.emit({ tabId: 2, frameId: 0, documentId: 'reloaded-2', url: 'https://meet.example/call' });
    app.chrome.tabs.onUpdated.emit(2, { status: 'loading', url: 'https://meet.example/call' });
    assert.equal(pageOf(app), 'navigating', 'the reload is in progress');
    app.chrome.tabs.onUpdated.emit(2, { status: 'complete' }); // No relay ever connects on this page.
    await settle();
    assert.equal(pageOf(app), 'present', 'the browser load completion ends navigating');
    assert.equal(stopOf(port), undefined);
  } finally { while (app.api.status().recording) await app.api.stop(); app.close(); }
});

test('a navigation committing while pageGone drains does not leave the next whole-tab capture navigating', async () => {
  const app = await setup(0, {}, ['source-outcomes-v1']);
  try {
    const first = await wholeTab(app);
    app.tabs.set(2, { id: 2, title: 'Video 2', url: 'https://video.example/2' });
    app.chrome.tabs.onUpdated.emit(2, { status: 'loading', url: 'https://video.example/2' });
    app.chrome.webNavigation.onCommitted.emit({ tabId: 2, frameId: 0, documentId: 'video-2', url: 'https://video.example/2' });
    await until(() => stopOf(first.port));
    assertPageGone(first.port);
    await until(() => !app.api.status().recording);
    app.chrome.tabs.onUpdated.emit(2, { status: 'complete' });
    const second = await wholeTab(app);
    assert.notEqual(second.port, first.port);
    assert.equal(pageOf(app), 'present', 'a loaded tab starts present');
    await settle();
    assert.equal(stopOf(second.port), undefined);
  } finally { while (app.api.status().recording) await app.api.stop(); app.close(); }
});

test('a whole-tab capture started on a still-loading tab starts navigating, then turns present on load', async () => {
  const app = await setup(0, {}, ['source-outcomes-v1']);
  try {
    app.tabs.set(2, { ...app.tabs.get(2), status: 'loading' });
    await wholeTab(app);
    assert.equal(pageOf(app), 'navigating');
    app.chrome.tabs.onUpdated.emit(2, { status: 'complete' });
    assert.equal(pageOf(app), 'present');
  } finally { while (app.api.status().recording) await app.api.stop(); app.close(); }
});

// A whole-tab capture on tab 99 beside an independent separate-tracks call on tab 2.
async function beside(app, onOffscreen) {
  const tab = await wholeTab(app, 99, onOffscreen);
  assert.equal((await app.command({ type: 'command', requestId: 'call', action: 'start', mode: 'tracks', tabId: 2, independent: true })).ok, true);
  const call = app.audio.at(-1);
  assert.notEqual(call, tab.port);
  return { tab: tab.port, call };
}

test('a late offscreen error after the whole-tab capture stopped never ends a concurrent call recording', async () => {
  const app = await setup(1, {}, ['source-outcomes-v1']);
  try {
    let drainError = null;
    const { tab, call } = await beside(app, async message => {
      if (message.type === 'stop') drainError = fromOffscreen(app, { type: 'error', message: 'Tab audio failed.' }); // Mid-drain.
      return {};
    });
    app.chrome.runtime.getContexts = async () => [{ contextType: 'OFFSCREEN_DOCUMENT' }];
    const captureId = app.api.controlStatus().sessions.find(s => s.tabId === 99).captureId;
    assert.equal((await rpc(app, { type: 'stop', tabId: 99, captureId })).error, undefined);
    await until(() => stopOf(tab));
    await drainError;
    assert.equal(stopOf(tab).reason, 'user', 'a draining Stop keeps its reason');
    assert.equal(stopOf(tab).failureReason, undefined);
    await until(() => !app.api.controlStatus().sessions.some(s => s.tabId === 99));
    // After the whole-tab session is gone, the still-open offscreen document reports again.
    await fromOffscreen(app, { type: 'error', message: 'Tab audio failed.' });
    await fromOffscreen(app, { type: 'error', message: 'Tab audio ended. The partial recording was saved.', ended: true });
    await fromOffscreen(app, { type: 'warning', message: 'Tab audio lost samples.', sourceTrackId: 'x' });
    await settle();
    assert.equal(stopOf(call), undefined, 'the call recording on another tab keeps recording');
    const entry = app.api.controlStatus().sessions.find(s => s.tabId === 2);
    assert.equal(entry?.stopping, false);
  } finally { while (app.api.status().recording) await app.api.stop(); app.close(); }
});

test('a track ending while a person Stop drains keeps reason user, with no failed tab source', async () => {
  const app = await setup(0, {}, ['source-outcomes-v1']);
  try {
    let drainEnded = null;
    const { port } = await wholeTab(app, 2, async message => {
      // The tab stays open; the drain lasts until the worker has handled the ended track.
      if (message.type === 'stop') { drainEnded = ended(app); await drainEnded; }
      return {};
    });
    app.chrome.runtime.getContexts = async () => [{ contextType: 'OFFSCREEN_DOCUMENT' }];
    const captureId = app.api.controlStatus().sessions[0].captureId;
    assert.equal((await rpc(app, { type: 'stop', tabId: 2, captureId })).error, undefined);
    await until(() => stopOf(port));
    await drainEnded;
    assert.equal(stopOf(port).reason, 'user');
    assert.equal(stopOf(port).failureReason, undefined);
    assert.equal(stopOf(port).cause, undefined);
    assert.deepEqual(tabSources(port), [false]);
  } finally { app.close(); }
});

test('a track ending just before a person Stop on an open tab keeps reason user', async () => {
  const app = await setup(0, {}, ['source-outcomes-v1']);
  try {
    let reply = null;
    // The drain outlasts the ended track's settle bound, so its verdict lands before the native Stop.
    const { port } = await wholeTab(app, 2, async message => { if (message.type === 'stop') await reply; return {}; });
    app.chrome.runtime.getContexts = async () => [{ contextType: 'OFFSCREEN_DOCUMENT' }];
    reply = ended(app); // Waits for a tab removal that never comes.
    await until(() => app.getCalls.filter(id => id === 2).length > 1);
    const captureId = app.api.controlStatus().sessions[0].captureId;
    assert.equal((await rpc(app, { type: 'stop', tabId: 2, captureId })).error, undefined);
    await reply; // The settle bound expires while the Stop drains.
    await until(() => stopOf(port));
    assert.equal(port.sent.filter(m => m.type === 'stop').length, 1);
    assert.equal(stopOf(port).reason, 'user');
    assert.equal(stopOf(port).failureReason, undefined);
    assert.deepEqual(tabSources(port), [false]);
  } finally { app.close(); }
});
