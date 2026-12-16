// An unpacked-extension reload is not a service-worker eviction. Keep the page
// and its MAIN-world WebRTC hook alive while replacing the extension context.
import assert from 'node:assert/strict';
import {generateKeyPairSync, createHash} from 'node:crypto';
import { createServer } from 'node:http';
import { mkdtemp, mkdir, rm, cp, readFile, writeFile } from 'node:fs/promises';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { connectReceiveSlots } from '../scenarios/product-topologies.mjs';
import {enableFixtureSite} from './support/enable-fixture-site.mjs';
import {openPopupForTab, recheckPopup} from './support/popup-check.mjs';
const { chromium } = await import(process.env.PLAYWRIGHT_MODULE || 'playwright');
const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const extensionSource = path.resolve(process.env.ZIRMETO_TEST_EXTENSION || path.join(root, 'extension'));
const temporary = await mkdtemp(path.join(os.tmpdir(), 'zirmeto-relay-reload-'));
const profile = path.join(temporary, 'profile'), extension = path.join(temporary, 'extension');
await cp(extensionSource, extension, {recursive:true});
// Installed native hosts allow only the product extension ID. A disposable key
// prevents this browser fixture from ever connecting to the user's app broker.
const manifestPath = path.join(extension,'manifest.json');
const manifest = JSON.parse(await readFile(manifestPath,'utf8'));
const {publicKey} = generateKeyPairSync('rsa',{modulusLength:2048});
const key = publicKey.export({type:'spki',format:'der'});
manifest.key = key.toString('base64');
await writeFile(manifestPath,JSON.stringify(manifest));
const fixtureId = [...createHash('sha256').update(key).digest('hex').slice(0,32)].map(c=>String.fromCharCode(97+parseInt(c,16))).join('');
assert.notEqual(fixtureId,'pcafdaahfhjiolfpfnlhmljfgoabbaij');
const server = createServer((_request, response) => response.end('<!doctype html><title>Meeting relay fixture</title><button>Join</button>'));
await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
async function observed(check, label) {
  const deadline = Date.now()+15000;
  while (true) {
    const value = await check();
    if (value) return value;
    assert.ok(Date.now()<deadline, `Timed out waiting for ${label}`);
    await new Promise(resolve=>setTimeout(resolve,25));
  }
}
async function receivedPCM(worker, label) {
  let timer;
  try {
    const deadline = new Promise((_, reject) => {
      timer = setTimeout(() => reject(new Error(`Timed out waiting for ${label}`)), 15000);
    });
    return await Promise.race([worker.evaluate(() => fixtureAudio), deadline]);
  } finally {
    clearTimeout(timer);
  }
}
let context;
try {
  context = await chromium.launchPersistentContext(profile, {
    channel: 'chromium', headless: true,
    args: [`--disable-extensions-except=${extension}`, `--load-extension=${extension}`,
      `--allowlisted-extension-id=${fixtureId}`, '--autoplay-policy=no-user-gesture-required', '--disable-audio-output', '--allow-loopback-in-peer-connection', '--disable-features=WebRtcHideLocalIpsWithMdns']
  });
  const worker = context.serviceWorkers()[0] || await context.waitForEvent('serviceworker');
  const id = new URL(worker.url()).host;
  assert.equal(id,fixtureId);
  const meeting = await context.newPage(), peer = await context.newPage();
  const url = `http://127.0.0.1:${server.address().port}/`;
  await enableFixtureSite(context,id,url);
  await meeting.goto(url); await peer.goto(url+'peer');
  await meeting.evaluate(() => {
    window.fixtureDocument = crypto.randomUUID();
    window.publicAudioPackets = 0;
    addEventListener('message', ({data}) => {
      if (data?.packet?.type === 'audio') publicAudioPackets++;
    });

  });
  const pageErrors = []; meeting.on('pageerror', error => pageErrors.push(error.message));
  const document = await meeting.evaluate(() => fixtureDocument);
  const tabId = await worker.evaluate(async url => (await chrome.tabs.query({})).find(tab => tab.url === url).id, url);
  const initialBridge = await worker.evaluate(tabId => chrome.tabs.sendMessage(tabId, {type:'zirmeto-connect'}), tabId);
  assert.equal(initialBridge.connected,true);
  const manager = await context.newPage();
  await manager.goto('chrome://extensions/');
  await manager.evaluate(() => chrome.developerPrivate.updateProfileConfiguration({inDeveloperMode:true}));
  async function reloadExtension(target = tabId) {
    // The reload callback can run before Chromium allows popup navigation.
    // Wait for the extension to load before touching its worker or popup.
    await manager.evaluate(id => {
      const api = chrome.developerPrivate;
      globalThis.fixtureLoaded = false;
      function loaded(event) {
        if (event.item_id !== id || event.event_type !== 'LOADED') return;
        api.onItemStateChanged.removeListener(loaded);
        globalThis.fixtureLoaded = true;
      }
      api.onItemStateChanged.addListener(loaded);
      return new Promise((resolve,reject) => api.reload(id,{failQuietly:false},()=>{
        chrome.runtime.lastError ? reject(Error(chrome.runtime.lastError.message)) : resolve();
      }));
    },id);
    await manager.waitForFunction(() => globalThis.fixtureLoaded,null,{timeout:15000});
    return openPopupForTab(context, id, target);
  }
  await worker.evaluate(() => { globalThis.fixtureOldWorker = true; });
  const popup = await reloadExtension();
  // Playwright may reuse the Worker object across an MV3 context restart.
  const fresh = await observed(async () => {
    const candidate = context.serviceWorkers().find(item => new URL(item.url()).host === id);
    return candidate && await candidate.evaluate(() => globalThis.fixtureOldWorker !== true).catch(() => false) && candidate;
  }, 'replacement extension worker realm');
  assert.equal(new URL(fresh.url()).host, id);
  await meeting.getByRole('button', {name:'Join'}).click();
  await connectReceiveSlots(meeting, peer, [[880]]);
  assert.equal(await meeting.evaluate(() => fixtureDocument), document, 'meeting tab was never reloaded');
  const bridge = await fresh.evaluate(async tabId => {
    try { return await chrome.tabs.sendMessage(tabId, {type:'zirmeto-connect'}); }
    catch (error) { return {error:error.message}; }
  }, tabId);
  assert.equal(bridge?.connected, true, `MAIN-world discovery survived, but the replacement worker has no live relay: ${JSON.stringify(bridge)}`);
  // A fixture native sink acknowledges production audio packets in memory.
  // It never invokes an installed app, microphone, filesystem writer or speaker.
  async function installAudioSink(targetWorker, minimumBytes) {
  await targetWorker.evaluate(({tabId, minimumBytes}) => {
    const pcm = [];
    let bytes = 0, complete;
    globalThis.fixtureAudio = new Promise(resolve => { complete = resolve; });
    const actualNative = chrome.runtime.connectNative.bind(chrome.runtime);
    chrome.runtime.connectNative = name => {
      if (name !== 'io.codemyriad.zirmeto') return actualNative(name);
      const event = () => { const listeners = []; return {addListener:fn=>listeners.push(fn),emit:m=>listeners.forEach(fn=>fn(m))}; };
      return {onMessage:event(),onDisconnect:event(),closed:false,
        postMessage(packet) {
          if (packet.type === 'audio' && packet.pcm && bytes < minimumBytes) {
            pcm.push(packet.pcm);
            bytes += atob(packet.pcm).length;
            if (bytes >= minimumBytes) complete(pcm);
          }
          queueMicrotask(() => this.onMessage.emit(packet.type === 'start' ? {type:'started',path:'/fixture/Meeting',features:packet.features || []} :
            packet.type === 'stop' ? {type:'stopped',path:'/fixture/Meeting'} : {type:'ack'}));
        }, disconnect() { if (!this.closed) { this.closed=true;this.onDisconnect.emit(); } }};
    };
    const actualQuery = chrome.tabs.query.bind(chrome.tabs);
    chrome.tabs.query = async query => query.active ? [await chrome.tabs.get(tabId)] : actualQuery(query);
  }, {tabId, minimumBytes});
  }
  await installAudioSink(fresh, 48000);
  const status = () => popup.evaluate(() => chrome.runtime.sendMessage({target:'background',type:'status'}));
  let current = await observed(async () => { const value = await status(); return value.browserHealth?.filesOk === undefined ? null : value; }, "packaged-file self-check");
  assert.equal(current.browserHealth.state, 'ready');
  assert.equal(current.browserHealth.filesOk,true);
  assert.equal(current.browserHealth.installType,'development');
  assert.equal(current.browserHealth.extensionVersion,manifest.version);
  assert.notEqual(current.browserHealth.extensionInstance,initialBridge.instanceId,'reload replaces the extension instance');
  assert.equal(current.browserHealth.tabs.find(tab => tab.tabId === tabId).relayAlive, true);
  // Repeated repair in a healthy realm must keep one relay and capture path.
  await fresh.evaluate(async tabId => {
    for (let i=0;i<2;i++) await chrome.scripting.executeScript({target:{tabId,allFrames:true},files:['relay.js'],world:'ISOLATED'});
  }, tabId);
  await meeting.evaluate(() => {
    window.captureLifecycle = [];
    const close = AudioContext.prototype.close;
    AudioContext.prototype.close = function() {
      captureLifecycle.push({type:'contextClose',state:this.state});
      return close.call(this);
    };
  });
  const readEvidence = () => popup.evaluate(tabId => chrome.runtime.sendMessage({target:'background',type:'status',tabId}), tabId);
  await observed(async () => (await readEvidence()).tabEvidence?.callEvidence.state === 'active', 'connected remote audio on repaired page');
  await recheckPopup(popup);
  assert.equal(await popup.locator('#status').textContent(), 'Interactive media session detected');
  assert.equal((await readEvidence()).tabEvidence.transport.page, 'ready');
  const started = await popup.evaluate(() => chrome.runtime.sendMessage({target:'background',type:'start',mode:'tracks'}));
  assert.equal(started.recording, true, JSON.stringify(started));
  const audio = await receivedPCM(fresh, 'PCM after idle reload');
  assert.equal(await meeting.evaluate(() => publicAudioPackets), 0, 'PCM must stay off the public window message bus');
  const pcm = Buffer.concat(audio.map(value => Buffer.from(value,'base64')));
  let power = 0;
  for (let i=0;i<pcm.length;i+=2) power += (pcm.readInt16LE(i)/32768)**2;
  assert.ok(power/(pcm.length/2) > 0.001, 'reconnected worker must receive non-silent remote audio');
  await popup.getByRole('heading',{name:'Browser capture is active',exact:true}).waitFor();
  assert.equal(await popup.locator('#reload').isVisible(),false);
  // The fixture host never opts in to popup-record-v1: Stop is offered for this
  // tab's capture, but disabled with a reason rather than asking anyone.
  const stopButton = popup.getByRole('button',{name:'Stop recording',exact:true});
  await stopButton.waitFor();
  assert.equal(await stopButton.isDisabled(),true);
  assert.match(await popup.locator('#record-hint').textContent(),/Stop (it|the recording) in the Zirmeto app/);
  await mkdir(path.join(root,'artifacts'),{recursive:true});
  await popup.locator('body').screenshot({path:path.join(root,'artifacts/popup-loaded-extension.png')});
  // Reload while production capture is active and the generated peer keeps
  // sending. The old relay must drain once before the same tab records again.
  const activeReloadPopup = await reloadExtension();
  await meeting.waitForFunction(()=>captureLifecycle.some(m=>m.type==='contextClose'),null,{timeout:15000});
  const lifecycle = await meeting.evaluate(() => captureLifecycle);
  assert.equal(lifecycle.length,1,'shared context closes once after flush');
  assert.equal(lifecycle[0].state,'running');
  const activeWorker = context.serviceWorkers().find(item=>new URL(item.url()).host===id);
  await observed(async()=>{
    const status=await activeReloadPopup.evaluate(tabId=>chrome.runtime.sendMessage({target:'background',type:'status',tabId}),tabId);
    return status.tabEvidence?.transport.page==='ready';
  },'replacement relay ready after active capture drains');
  await installAudioSink(activeWorker, 1);
  const restarted = await activeReloadPopup.evaluate(()=>chrome.runtime.sendMessage({target:'background',type:'start',mode:'tracks'}));
  assert.equal(restarted.recording,true,JSON.stringify(restarted));
  await receivedPCM(activeWorker, 'replacement capture PCM after active reload');
  const stopped = await activeReloadPopup.evaluate(() => chrome.runtime.sendMessage({target:'background',type:'stop'}));
  assert.equal(stopped.recording,false);
  assert.equal(await meeting.evaluate(() => fixtureDocument), document);
  assert.deepEqual(pageErrors, []);
  console.log('PASS unpacked extension reload: persistent meeting hook, versioned relay readiness, non-silent remote PCM reaches the replacement worker');
  console.log('PASS reload during active recording: single context close, drained hook readiness, same meeting records again without page errors');
  // Pin the 0.2.50 page boundary independently of the current build. Keep
  // worker messages current so only the in-page compatibility is under test.
  const hookPath = path.join(extension,'page-hook.js');
  const relayPath = path.join(extension,'relay.js');
  const compatibleHook = await readFile(hookPath,'utf8');
  const compatibleRelay = await readFile(relayPath,'utf8');
  function previousNames(source) {
    return source.replaceAll('__zirmetoPageHook', '__cassiniPageHook')
      .replaceAll('__zirmetoRelay', '__cassiniRelay')
      .replaceAll('zirmeto-port', 'cassini-port')
      .replaceAll('zirmeto-hook-installed', 'cassini-hook-installed');
  }
  await writeFile(hookPath,previousNames(compatibleHook));
  await writeFile(relayPath,previousNames(compatibleRelay));
  await writeFile(manifestPath,JSON.stringify({...manifest,version:'0.2.50'}));
  await reloadExtension();
  const live = await context.newPage(), livePeer = await context.newPage();
  await live.goto(url+'live'); await livePeer.goto(url+'live-peer');
  await live.getByRole('button',{name:'Join'}).click();
  await connectReceiveSlots(live,livePeer,[[770]]);
  const before = await openPopupForTab(context,id,live.url());
  const liveId = await before.evaluate(async url => (await chrome.tabs.query({})).find(tab=>tab.url===url).id,live.url());
  const waitForCall = (popup,version) => observed(() => popup.evaluate(async ({liveId,version}) => {
    const status = await chrome.runtime.sendMessage({target:'background',type:'status',tabId:liveId});
    return chrome.runtime.getManifest().version === version && status.tabEvidence?.callEvidence.state === 'active';
  }, {liveId,version}), 'active meeting on '+version);
  await waitForCall(before,'0.2.50');
  const original = await live.evaluateHandle(() => ({
    hook:window.__cassiniPageHook, peer:RTCPeerConnection, stats:RTCPeerConnection.prototype.getStats
  }));
  assert.equal(await original.evaluate(saved => saved.hook?.revision),5);
  await writeFile(hookPath,compatibleHook);
  await writeFile(relayPath,compatibleRelay);
  await writeFile(manifestPath,JSON.stringify(manifest));
  await waitForCall(await reloadExtension(liveId),manifest.version);
  assert.ok(await live.evaluate(saved => saved.hook === window.__cassiniPageHook &&
    saved.peer === RTCPeerConnection && saved.stats === RTCPeerConnection.prototype.getStats,
    original), 'update must preserve the original hook and WebRTC wrappers');
  await live.close(); await livePeer.close();
  console.log('PASS 0.2.50 upgrade: live call stays active with one revision-5 hook');
  // Upgrade a page whose MAIN hook predates the readiness protocol. Install a
  // no-handshake hook only in the disposable unpacked copy, then replace the
  // extension again. Reinjection must not wrap that live hook a second time.
  const legacyHook = compatibleHook.replace('message.protocol === 1', 'message.protocol === 0');
  assert.notEqual(legacyHook,compatibleHook);
  await writeFile(hookPath,legacyHook);
  await reloadExtension();
  const legacyMeeting = await context.newPage(), legacyPeer = await context.newPage();
  await legacyMeeting.goto(url+'legacy'); await legacyPeer.goto(url+'peer');
  await legacyMeeting.getByRole('button',{name:'Join'}).click();
  await connectReceiveSlots(legacyMeeting,legacyPeer,[[660]]);
  await writeFile(hookPath,compatibleHook);
  await reloadExtension();
  const recoveredPopup = await openPopupForTab(context,id,legacyMeeting.url());
  const legacyTabId = await recoveredPopup.evaluate(async url => (await chrome.tabs.query({})).find(tab=>tab.url===url).id,legacyMeeting.url());
  await observed(async () => {
    const status=await recoveredPopup.evaluate(tabId => chrome.runtime.sendMessage({target:'background',type:'status',tabId}),legacyTabId);
    return status.transitions?.some(event=>event.event==='hookUnavailable') && status.tabEvidence?.transport.page==='unavailable';
  }, 'incompatible live hook unavailable');
  await recheckPopup(recoveredPopup);
  assert.equal(await recoveredPopup.locator('#status').textContent(), 'Separate tracks are unavailable on this tab');
  assert.equal(await recoveredPopup.getByRole('button', {name:'Record the whole tab instead'}).isEnabled(), true);
  assert.equal(await recoveredPopup.locator('#reload').isVisible(), false);
  await legacyMeeting.reload();
  await legacyMeeting.getByRole('button',{name:'Join'}).click();
  await connectReceiveSlots(legacyMeeting,legacyPeer,[[660]]);
  await observed(() => recoveredPopup.evaluate(async tabId => {
    const status=await chrome.runtime.sendMessage({target:'background',type:'status',tabId});
    return status.tabEvidence?.callEvidence.state==='active';
  },legacyTabId), 'reloaded and rejoined meeting readiness');
  // Missing packaged files are self-check diagnostics, independent of tab
  // readiness. Mutate only the disposable unpacked copy, never the checkout.
  await rm(path.join(extension,'pcm-worklet.js'));
  const missingFilePopup = await reloadExtension();
  const missingFile = await observed(() => missingFilePopup.evaluate(async () => {
    const status = await chrome.runtime.sendMessage({target:'background',type:'status'});
    return status.browserHealth?.filesOk === false ? status.browserHealth : null;
  }), 'missing packaged worklet diagnostic');
  assert.equal(missingFile.installType,'development');
  assert.equal(missingFile.extensionVersion,manifest.version);
  console.log('PASS companion self-check: unpacked install, runtime version, healthy resources and missing worklet diagnostics');
} finally {
  await context?.close(); server.close(); await rm(temporary, {recursive:true,force:true});
}
