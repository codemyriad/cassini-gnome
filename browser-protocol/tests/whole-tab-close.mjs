// D-1417: closing a tab under a whole-tab capture is an ordinary terminal Stop, never a loss.
// Real Chromium tabCapture and a real offscreen document: the captured track's `ended`
// (sent by offscreen.js) and tabs.onRemoved race in the worker. The fixture native host
// writes into a private Library; the worker's native port is observed, not replaced. A control
// connection (the fixture bridge to this script's socket) opts in to whole-tab-service-v1, as an
// app that admits the popup's independent whole-tab Start does; the last scenario opts out and
// checks the direct native capture an app without the opt-in (or no app) gets.
import assert from 'node:assert/strict';
import { createServer } from 'node:http';
import { createServer as unixServer } from 'node:net';
import { mkdtemp, mkdir, writeFile, chmod, readFile, rm } from 'node:fs/promises';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { EventEmitter } from 'node:events';
import { eventValue } from './support/event-value.mjs';
const { chromium } = await import(process.env.PLAYWRIGHT_MODULE || 'playwright');
const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const extension = path.resolve(process.env.CASSINI_TEST_EXTENSION || path.join(root, 'extension'));
const temporary = await mkdtemp(path.join(os.tmpdir(), 'cassini-whole-tab-close-'));
const profile = path.join(temporary, 'profile');
const server = createServer((_request, response) => response.end('<!doctype html><title>Whole-tab fixture</title><p>Fixture</p>'));
await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
const BOUND = 15000; // Failure-only bound: every wait below wakes on an event, never on a timer.

// The app side of the control connection: newline JSON over the fixture bridge's socket.
const socketPath = path.join(temporary, 'control.sock'), controlPackets = [], controlChanges = new EventEmitter();
let control = null;
const controlServer = unixServer(connection => {
  control = connection; let pending = '';
  connection.setEncoding('utf8');
  connection.on('data', data => {
    pending += data;
    for (let end; (end = pending.indexOf('\n')) >= 0;) { controlPackets.push(JSON.parse(pending.slice(0, end))); pending = pending.slice(end + 1); controlChanges.emit('packet'); }
  });
});
await new Promise(resolve => controlServer.listen(socketPath, resolve));
const controlValue = (label, read) => eventValue(changed => { controlChanges.on('packet', changed); return () => controlChanges.off('packet', changed); },
  () => read(controlPackets), { label, timeout: BOUND });
async function configure(capabilities) {
  const before = controlPackets.length;
  control.write(JSON.stringify({ type: 'configure', capabilities }) + '\n');
  const reply = await controlValue('configured ' + capabilities, packets => packets.slice(before).find(p => p.type === 'configured'));
  assert.deepEqual(reply.capabilities, capabilities);
}

// Waits on the worker's probe (installed below): subscribes first, then reads retained state.
const workerValue = (worker, label, read) =>
  worker.evaluate(`globalThis.__wholeTabProbe.value(${JSON.stringify(label)}, ${read.toString()})`);
// Waits in the popup, woken by the worker's own change notices on a popup port.
const popupValue = (popup, label, read) =>
  popup.evaluate(`globalThis.__wholeTabPopupValue(${JSON.stringify(label)}, ${read.toString()})`);

// Browser-level CDP over the profile's DevToolsActivePort. Target discovery is event-driven:
// listeners exist before Target.setDiscoverTargets replays the targets that already exist.
async function browserCdp(profile) {
  const [port, endpoint] = (await readFile(path.join(profile, 'DevToolsActivePort'), 'utf8')).split('\n');
  const socket = new WebSocket(`ws://127.0.0.1:${port}${endpoint}`);
  await new Promise((resolve, reject) => { socket.onopen = resolve; socket.onerror = reject; });
  let next = 0; const pending = new Map(); const targets = new Map(); const changes = new EventEmitter();
  socket.onmessage = event => {
    const message = JSON.parse(event.data);
    if (message.id) { pending.get(message.id)?.(message); pending.delete(message.id); return; }
    if (message.method === 'Target.targetCreated' || message.method === 'Target.targetInfoChanged')
      targets.set(message.params.targetInfo.targetId, message.params.targetInfo);
    else if (message.method === 'Target.targetDestroyed') targets.delete(message.params.targetId);
    else return;
    changes.emit('targets');
  };
  const send = (method, params = {}, sessionId) => new Promise((resolve, reject) => {
    const id = ++next; pending.set(id, reply => reply.error ? reject(new Error(method + ': ' + reply.error.message)) : resolve(reply.result));
    socket.send(JSON.stringify({ id, method, params, ...(sessionId ? { sessionId } : {}) }));
  });
  await send('Target.setDiscoverTargets', { discover: true });
  const target = (label, read) => eventValue(changed => { changes.on('targets', changed); return () => changes.off('targets', changed); },
    () => read([...targets.values()]), { label, timeout: BOUND });
  return { send, target, close: () => socket.close() };
}

let context, cdp;
try {
  const launch = extra => chromium.launchPersistentContext(profile, {
    channel: 'chromium', headless: true,
    args: [`--disable-extensions-except=${extension}`, `--load-extension=${extension}`, ...extra]
  });
  context = await launch([]);
  const initial = context.serviceWorkers()[0] || await context.waitForEvent('serviceworker');
  const id = new URL(initial.url()).host;
  await context.close();
  // The control host exists before the extension's first connection attempt.
  const hosts = path.join(profile, 'NativeMessagingHosts');
  await mkdir(hosts, { recursive: true });
  const controlHost = path.join(temporary, 'control.py');
  const controlFixture = path.join(root, 'tests/control_host_fixture.py');
  await writeFile(controlHost, `#!/usr/bin/env python3\nimport os,sys\nos.environ['CASSINI_CONTROL_SOCKET']=${JSON.stringify(socketPath)}\n` +
    `sys.argv=[${JSON.stringify(controlFixture)}]\nexec(compile(open(sys.argv[0]).read(),sys.argv[0],'exec'))\n`);
  await chmod(controlHost, 0o700);
  await writeFile(path.join(hosts, 'io.codemyriad.cassini.control.json'), JSON.stringify({ name: 'io.codemyriad.cassini.control', description: 'Cassini whole-tab close control', path: path.resolve(controlHost), type: 'stdio', allowed_origins: [`chrome-extension://${id}/`] }));
  context = await launch([`--allowlisted-extension-id=${id}`, '--remote-debugging-port=0']);
  const worker = context.serviceWorkers()[0] || await context.waitForEvent('serviceworker');
  cdp = await browserCdp(profile);
  const offscreenUrl = `chrome-extension://${id}/offscreen.html`;
  const library = path.join(temporary, 'Library');
  await mkdir(library);
  const fixture = path.join(root, 'tests/browser_host_fixture.py');
  const host = path.join(temporary, 'host.py');
  await writeFile(host, `#!/usr/bin/env python3\nimport os,sys\nos.environ['CASSINI_LIBRARY_DIR']=${JSON.stringify(library)}\n` +
    `sys.argv=[${JSON.stringify(fixture)},${JSON.stringify(library)}]\nexec(compile(open(sys.argv[0]).read(),sys.argv[0],'exec'))\n`);
  await chmod(host, 0o700);
  await writeFile(path.join(hosts, 'io.codemyriad.cassini.json'), JSON.stringify({ name: 'io.codemyriad.cassini', description: 'Cassini whole-tab close test', path: path.resolve(host), type: 'stdio', allowed_origins: [`chrome-extension://${id}/`] }));
  // Observe the recording host's packets, the offscreen document's errors and tab removal.
  // The same tested event helper runs in the worker's and the popup's fixture realms.
  await worker.evaluate('globalThis.fixtureEventValue=' + eventValue.toString());
  await worker.evaluate(bound => {
    const observers = new Set();
    const probe = globalThis.__wholeTabProbe = { native: [], events: [],
      value: (label, read) => fixtureEventValue(notify => { observers.add(notify); return () => observers.delete(notify); }, read, { label, timeout: bound }) };
    const changed = () => { for (const notify of [...observers]) notify(); };
    const connect = chrome.runtime.connectNative.bind(chrome.runtime);
    chrome.runtime.connectNative = name => {
      const port = connect(name);
      if (name !== 'io.codemyriad.cassini') return port;
      const post = port.postMessage.bind(port);
      port.postMessage = packet => {
        if (packet?.type !== 'audio') { probe.native.push(JSON.parse(JSON.stringify(packet))); changed(); }
        return post(packet);
      };
      return port;
    };
    chrome.runtime.onMessage.addListener((message, sender) => {
      if (message?.target === 'background' && message.type === 'error' && sender.url?.endsWith('/offscreen.html')) { probe.events.push(message.ended === true || /^Tab audio ended/.test(message.message) ? 'ended' : 'error'); changed(); }
    });
    chrome.tabs.onRemoved.addListener(() => { probe.events.push('removed'); changed(); });
  }, BOUND);
  const popup = await context.newPage();
  await popup.goto(`chrome-extension://${id}/popup.html`);
  await popup.evaluate('globalThis.fixtureEventValue=' + eventValue.toString());
  await popup.evaluate(bound => {
    globalThis.__wholeTabPopupValue = (label, read) => fixtureEventValue((notify, fail) => {
      const notices = chrome.runtime.connect({ name: 'cassini-popup' });
      notices.onMessage.addListener(message => { if (message?.type === 'changed') notify(); });
      notices.onDisconnect.addListener(() => fail(new Error('popup notices disconnected waiting for ' + label)));
      return () => notices.disconnect();
    }, read, { label, timeout: bound });
  }, BOUND);

  const hello = await controlValue('control hello', packets => packets.find(p => p.type === 'hello'));
  assert.ok(hello.capabilities.includes('whole-tab-service-v1'), JSON.stringify(hello.capabilities));
  await configure(['whole-tab-service-v1']);

  async function scenario(name, beforeClose, { independent = true } = {}) {
    const meeting = await context.newPage();
    await meeting.goto(`http://127.0.0.1:${server.address().port}/${name}`);
    const tabId = await worker.evaluate(async url => (await chrome.tabs.query({})).find(tab => tab.url === url).id, meeting.url());
    await worker.evaluate(() => { const probe = globalThis.__wholeTabProbe; probe.native.length = 0; probe.events.length = 0; });
    const started = await popup.evaluate(tabId => chrome.runtime.sendMessage({ target: 'background', type: 'start', mode: 'tab', tabId }), tabId);
    assert.ok(!started.error && started.recording, `${name}: whole-tab start: ${JSON.stringify(started)}`);
    const start = await workerValue(worker, 'native start', () => globalThis.__wholeTabProbe.native.find(p => p.type === 'start'));
    if (independent) {
      assert.equal(start.independent, true, `${name}: an app that opted in gets the service capture`);
      assert.equal(start.mode, 'tab');
      assert.equal(start.microphone, false);
      assert.equal(start.captureLocal, false);
      assert.equal(start.requestId, undefined, `${name}: a popup start answers no host ask`);
    } else {
      assert.equal(start.independent, undefined, `${name}: without the opt-in it stays the direct native capture`);
      assert.equal(start.mode, undefined);
    }
    await workerValue(worker, 'tab track', () => globalThis.__wholeTabProbe.native.some(p => p.type === 'track'));
    await beforeClose?.();
    await meeting.close();
    const stop = await workerValue(worker, 'native stop', () => globalThis.__wholeTabProbe.native.find(p => p.type === 'stop'));
    // The capture's offscreen ending must have reached the worker for the race to be exercised.
    const events = await workerValue(worker, 'offscreen ended and tab removal',
      () => { const e = globalThis.__wholeTabProbe.events; return e.includes('ended') && e.includes('removed') && [...e]; });
    const native = await worker.evaluate(() => globalThis.__wholeTabProbe.native);
    assert.equal(stop.reason, 'tabClosed', `${name}: ${JSON.stringify(stop)}`);
    assert.equal(stop.failureReason, undefined, `${name}: a closed tab is not a loss the app could fall back from`);
    assert.equal(stop.cause, undefined, name);
    assert.ok(!stop.problem, `${name}: an ordinary close carries no capture problem`);
    assert.equal(stop.captureId, start.captureId); // Both absent on the direct capture.
    // Native `sources` and `stop` packets carry source records in `discoveredSources`.
    const tab = native.flatMap(p => Array.isArray(p.discoveredSources) ? p.discoveredSources : []).filter(s => s.kind === 'tab');
    assert.ok(native.some(p => p.type === 'sources' && p.discoveredSources?.some(s => s.kind === 'tab' && s.failed === false)),
      `${name}: the tab source was declared: ${JSON.stringify(native)}`);
    assert.equal(new Set(tab.map(s => s.sourceTrackId)).size, 1, `${name}: one tab source`);
    assert.deepEqual(tab.map(s => s.failed), [false], `${name}: the tab source is never marked failed`);
    // The worker settles the capture and closes its offscreen document before the next start.
    // It notifies popups after both, so the wait wakes on that notice.
    const status = await popupValue(popup, 'capture settled', async () => {
      const status = await chrome.runtime.sendMessage({ target: 'background', type: 'status' });
      return !status.recording && !(await chrome.runtime.getContexts({ contextTypes: ['OFFSCREEN_DOCUMENT'] })).length && status;
    });
    assert.doesNotMatch(status.message || '', /ended|lost|missing/i, `${name}: ${status.message}`);
    await cdp.target('offscreen document target gone', targets => !targets.some(t => t.url === offscreenUrl));
    await rm(path.join(library), { recursive: true, force: true }); await mkdir(library);
    console.log(`PASS ${name}: real tab close -> tabClosed Stop, no loss (worker saw ${events.join(' -> ')})`);
  }

  // As the browser delivers it: tab removal and the captured track's ended, in whatever order.
  await scenario('browser-order');
  // The ended track reaches the worker first while the tab is still listed, then the tab closes.
  await scenario('ended-first', async () => {
    // CDP to the offscreen document (Playwright does not expose it as a page).
    const target = await cdp.target('offscreen document target', targets => targets.find(t => t.url === offscreenUrl));
    const { sessionId } = await cdp.send('Target.attachToTarget', { targetId: target.targetId, flatten: true });
    try {
      const send = (method, params) => cdp.send(method, params, sessionId);
      const { result: prototype } = await send('Runtime.evaluate', { expression: 'MediaStreamTrack.prototype' });
      const { objects } = await send('Runtime.queryObjects', { prototypeObjectId: prototype.objectId });
      const { result } = await send('Runtime.callFunctionOn', { objectId: objects.objectId, returnByValue: true,
        functionDeclaration: 'function () { const live = this.filter(track => track.kind === "audio" && track.readyState === "live"); for (const track of live) track.dispatchEvent(new Event("ended")); return live.length; }' });
      assert.ok(result.value >= 1, 'the offscreen document holds the live tab track');
    } finally { await cdp.send('Target.detachFromTarget', { sessionId }).catch(() => {}); }
    await workerValue(worker, 'offscreen ended before close', () => globalThis.__wholeTabProbe.events.includes('ended'));
  });
  // The app opts out (as an older app or no app): the same close on the direct native capture.
  await configure([]);
  await scenario('direct-capture', undefined, { independent: false });
} finally {
  control?.destroy(); controlServer.close();
  cdp?.close(); await context?.close(); server.close(); await rm(temporary, { recursive: true, force: true });
}
