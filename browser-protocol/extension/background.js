import { AppControl } from "./app-control.js";
import { readTalkParticipants, cleanParticipants } from "./participants.mjs";
import { browserProfileIdentity, SiteSignalAdapters, CallSignalProducer, GenericCallEvidenceProducer } from "./call-signals.js";

// --- Shared helpers & constants ---

const utf8Encoder = new TextEncoder();
const validTabId = value => Number.isSafeInteger(value) && value >= 0;
// Opaque identifiers (documentGeneration, sourceTrackId, call generations) are 1 to 200 UTF-8 bytes.
const validToken = value => typeof value === "string" && value.length > 0 && utf8Encoder.encode(value).length <= 200;
const stripControlChars = (value, maxLength) => [...value.replace(/[\p{Cc}\p{Cf}]/gu, "")].slice(0, maxLength).join("");

async function hasOffscreenDocument() {
  return (await chrome.runtime.getContexts({ contextTypes: ["OFFSCREEN_DOCUMENT"] })).length > 0;
}

const frames = new Set();
// A storage.session identity survives worker eviction, but Chrome clears it on
// extension reload/update. No content script can read this storage area.
const relayProtocol = 1;
const TAB_READY_DEADLINE_MS = 2500;
const DRAIN_READY_DEADLINE_MS = 10000;
const relayTimers = {later:(fn,ms)=>setTimeout(fn,ms), cancel:id=>clearTimeout(id)};
const extensionVersion = chrome.runtime.getManifest?.().version || "test";

async function raceWithTimeout(promise, ms, fallback = null, timers = relayTimers) {
  let deadline;
  try {
    return await Promise.race([
      promise,
      new Promise(resolve => { deadline = timers.later(() => resolve(fallback), ms); })
    ]);
  } finally { timers.cancel(deadline); }
}

// --- Companion diagnostics & profile identity ---
// A local-file check is diagnostic only. It never changes capability gating
// or retries a failed file read. Its deadline also bounds a stalled getSelf().
async function checkCompanion(runtime, management, fetchResource,
                              timers = {later:(fn,ms)=>setTimeout(fn,ms), cancel:id=>clearTimeout(id)}) {
  let installType = "unknown", filesOk = false, deadline;
  const controller = typeof AbortController === "undefined" ? null : new AbortController();
  const read = async name => {
    try {
      const response = await fetchResource(runtime.getURL(name), {cache:"no-store", ...(controller ? {signal:controller.signal} : {})});
      return response.ok === true && (await response.text()).length > 0;
    } catch { return false; }
  };
  const files = Promise.all([read("capture.js"),read("pcm-worklet.js")]).then(([capture,worklet]) => { filesOk = capture && worklet; });
  const installation = (async () => {
    try {
      const info = await management?.getSelf();
      if (["admin","development","normal","sideload","other"].includes(info?.installType)) installType = info.installType;
    } catch { /* Metadata can be unavailable without invalidating the files. */ }
  })();
  try {
    return await Promise.race([
      Promise.all([files,installation]).then(() => ({installType,filesOk})),
      new Promise(resolve => { deadline = timers.later(() => {
        controller?.abort(); resolve({installType,filesOk});
      }, 2500); })
    ]);
  } finally { timers.cancel(deadline); }
}
let companionDiagnostics = null;
const diagnosticsReady = checkCompanion(chrome.runtime, chrome.management, globalThis.fetch)
  .then(value => { companionDiagnostics = value; });
let extensionInstance;
const identityReady = (async () => {
  const stored = await chrome.storage.session.get("cassiniExtensionInstance");
  extensionInstance = typeof stored.cassiniExtensionInstance === "string" && stored.cassiniExtensionInstance.length > 0 && stored.cassiniExtensionInstance.length <= 128 ? stored.cassiniExtensionInstance : crypto.randomUUID();
  await chrome.storage.session.set({cassiniExtensionInstance:extensionInstance});
})().catch(() => { extensionInstance = crypto.randomUUID(); });
let browserInstance = null;
const browserIdentityReady = browserProfileIdentity(chrome.storage.local, () => crypto.randomUUID())
  .then(value => { browserInstance = value; });
const signalAdapters = new SiteSignalAdapters([]);
// --- Frame readiness & tab repair ---

const lostMeetings = new Map();
const tabRepairs = new Map();
const relayReady = frame => frame.relayAlive === true && frame.hookReady === true && !frame.obsolete;
// Handshake and browser-document verification may finish in either order.
// Neither can attach before the other, or attach twice to the same session.
function attachFrame(frame) {
  if (!frames.has(frame) || !relayReady(frame)) return;
  const current = sessions.get(frame.tabId);
  if (current?.ready && current.mode === "tracks" && !current.stopping && !current.frames.has(frame)) {
    current.frames.add(frame);
    frame.port.postMessage({type:"start",token:current.token,origin:current.origin,captureLocal:current.captureLocal,sourceOutcomes:current.sourceOutcomes});
  }
}
// One decision for health, idle inventory and new track captures. Undetected
// idle frames do not create a warning or change popup admission by themselves.
function tabReadiness(tabId) {
  const current = [...frames].filter(f => f.tabId === tabId && !f.obsolete);
  const relevant = current.filter(f => f.sourceCount > 0);
  // A lost frame stays lost until it is gone (browser-confirmed) or the same frame's
  // relay is back on a hook that answered this worker. A reconnected, ready relay is
  // reachable again: reporting its sources is discovery's job, not a reload's (D-1213).
  const lost = [...lostMeetings.values()].some(l => l.tabId === tabId &&
    !current.some(f => f.frameId === l.frameId && relayReady(f)));
  if (!lost && !relevant.length) return null;
  const ready = !lost && relevant.every(relayReady);
  const unavailable = relevant.some(f => f.relayAlive && !f.checking && !f.hookReady);
  const repairing = [...tabRepairs.keys()].some(key => key === tabId || String(key).startsWith(`${tabId}:`));
  const checking = !ready && !unavailable && (repairing || current.some(f => f.checking));
  return {tabId, state:ready ? "ready" : checking ? "checking" : "reloadRequired",
    hookSeen:current.some(f => f.hookSeen) || lost,
    relayAlive:current.some(f => f.relayAlive),
    ...(ready || checking ? {} : {message:"Reload the meeting tab so Cassini can record it.", action:"reloadMeetingTab"})};
}
function requireTrackReadiness(tabId) {
  const readiness = tabReadiness(tabId);
  if (readiness && readiness.state !== "ready")
    throw refused("Cassini cannot reach this page yet. Reload the meeting tab, then try again.", "pageUnreachable");
}
function browserHealth() {
  const candidates = new Set([...lostMeetings.values()].map(f => f.tabId).concat([...frames].filter(f => !f.obsolete && f.sourceCount > 0).map(f => f.tabId)));
  const tabs = [...candidates].map(tabReadiness).filter(Boolean).slice(0, 100);
  const state = tabs.some(t => t.state === "reloadRequired") ? "reloadRequired" : tabs.some(t => t.state === "checking") ? "checking" : tabs.length ? "ready" : "idle";
  return {worker:"ready", nativeControl:appControl.port ? "connected" : "disconnected",
    extensionVersion, extensionInstance, ...companionDiagnostics, state, tabs};
}
// A status-only loading event can occur without a document replacement. Only
// Chrome's current injection metadata may restore an obsolete port; a page's
// discovery generation is never proof of browser document identity.
function verifyCurrentFrame(frame) {
  if (!frame.obsolete || !frame.browserDocumentId || !chrome.scripting?.executeScript) return Promise.resolve(false);
  const epoch = frame.obsoleteEpoch;
  if (frame.documentCheck?.epoch === epoch) return frame.documentCheck.promise;
  const check = {epoch}; frame.documentCheck = check;
  check.promise = (async () => {
    try {
      const results = await raceWithTimeout(
        chrome.scripting.executeScript({target:{tabId:frame.tabId,frameIds:[frame.frameId]},world:"ISOLATED",func:()=>null}),
        TAB_READY_DEADLINE_MS
      );
      if (!frames.has(frame) || frame.obsoleteEpoch !== epoch || pageState(frame.tabId) === "closed" ||
          !results?.some(result => result.frameId === frame.frameId && result.documentId === frame.browserDocumentId)) return false;
      frame.obsolete = false;
      try { frame.port.postMessage({type:"discover"}); }
      catch { frame.obsolete = true; return false; }
      if (frame.frameId === 0) {
        setPageState(frame.tabId, "present");
        for (const sub of frames) if (sub.tabId === frame.tabId && sub.frameId !== 0 && relayReady(sub) && sub.observerDocumentStart === true && (!sub.nativeSourceVerified || sub.sourceCount === 0)) requestNativeDiscovery(sub);
      }
      attachFrame(frame);
      notifyControl();
      return true;
    } catch { return false; }
    finally {
      if (frame.documentCheck === check) delete frame.documentCheck;
    }
  })();
  return check.promise;
}
function verifyCurrentFrames(tabId, frameId = null) {
  return Promise.all([...frames].filter(frame => frame.tabId === tabId && (frameId === null || frame.frameId === frameId))
    .map(verifyCurrentFrame));
}
async function repairTab(tabId, frameId = null) {
  const key = frameId === null ? tabId : `${tabId}:${frameId}`;
  if (tabRepairs.has(key)) return tabRepairs.get(key);
  const repair = (async () => {
    await identityReady;
    await verifyCurrentFrames(tabId, frameId);
    const probe = () => raceWithTimeout(
      chrome.tabs.sendMessage(tabId, {type:"cassini-connect"}, frameId === null ? {} : {frameId}).catch(() => null),
      TAB_READY_DEADLINE_MS
    );
    const current = await probe();
    await verifyCurrentFrames(tabId, frameId);
    if ((current?.connected || current?.needsReload) && current.protocol === relayProtocol && current.instanceId === extensionInstance) return;
    // Never wrap RTCPeerConnection again on an already-running page. A fresh
    // isolated relay can reuse a compatible MAIN hook; older hooks require reload.
    try {
      await chrome.scripting.executeScript({target:frameId === null ? {tabId,allFrames:true} : {tabId,frameIds:[frameId]},func:()=>{globalThis.__cassiniRepairInjection=true;},world:"ISOLATED"});
      await chrome.scripting.executeScript({target:frameId === null ? {tabId,allFrames:true} : {tabId,frameIds:[frameId]},files:["relay.js"],world:"ISOLATED"});
      await probe();
    } catch (error) {
      // A browser-confirmed removed frame is gone, not a broken meeting relay.
      // A permission failure proves neither removal nor a new meeting.
      if (frameId !== null && /No frame with id|No tab with id|Frame with ID .* (removed|not found)/i.test(String(error.message)))
        lostMeetings.delete(`${tabId}:${frameId}`);
    }
  })().finally(() => { tabRepairs.delete(key); notifyControl(); });
  tabRepairs.set(key, repair);
  return repair;
}
// Display-only names from the meeting page's own cards; never part of diagnostics or admission.
async function readParticipants(tabId) {
  const frame = mainFrame(tabId);
  if (!frame || !relayReady(frame) || !(frame.sourceCount > 0) || typeof frame.browserDocumentId !== "string" || !frame.browserDocumentId || !chrome.scripting?.executeScript) return [];
  try {
    const results = await raceWithTimeout(
      chrome.scripting.executeScript({target:{tabId, documentIds:[frame.browserDocumentId]}, world:"ISOLATED", func:readTalkParticipants}),
      750
    );
    return Array.isArray(results) && results.length === 1 && results[0]?.documentId === frame.browserDocumentId ? cleanParticipants(results[0].result) : [];
  } catch { return []; }
}
const ON_DEMAND_CONNECT_MS = 2000;
// The last open/Check-again or finalized verified-signal reading of each tab's call evidence,
// bound to the Chrome document it came from.
const evidenceChecks = new Map();
function recordEvidenceSnapshot(snapshot) {
  if (!snapshot || !Array.isArray(snapshot.tabs)) return;
  let changed = false;
  for (const row of snapshot.tabs) {
    const current = mainFrame(row.tabId);
    if (!current || current.browserDocumentId !== row.documentGeneration) continue;
    const previous = evidenceChecks.get(row.tabId);
    const next = {document: current.browserDocumentId, row: {callEvidence: row.callEvidence, remoteAudio: row.remoteAudio}};
    if (previous?.document !== next.document ||
        previous.row.callEvidence?.state !== next.row.callEvidence?.state ||
        previous.row.callEvidence?.reason !== next.row.callEvidence?.reason ||
        previous.row.callEvidence?.callGeneration !== next.row.callEvidence?.callGeneration ||
        previous.row.remoteAudio !== next.row.remoteAudio) {
      evidenceChecks.delete(row.tabId);
      evidenceChecks.set(row.tabId, next);
      changed = true;
    }
  }
  while (evidenceChecks.size > 100) evidenceChecks.delete(evidenceChecks.keys().next().value);
  if (changed && popupPorts.size) notifyPopups();
}
async function connectTabOnDemand(tabId) {
  const live = () => { const frame = mainFrame(tabId); return !!frame && !frame.obsolete && frame.relayAlive === true; };
  // A capture or Start in progress already owns this tab's relay; never delay its status.
  if (sessions.has(tabId) || pendingStartFor(tabId)) return "busy";
  if (live()) return "live";
  try {
    // Frame 0 only: a healthy child answering a tab-wide probe must not hide a missing main relay.
    await raceWithTimeout(repairTab(tabId, 0), ON_DEMAND_CONNECT_MS);
    // The hello/ready handshake follows injection. Wait only while a main frame is actually checking.
    for (let waited = 0; waited < ON_DEMAND_CONNECT_MS && mainFrame(tabId)?.checking === true && !relayReady(mainFrame(tabId)); waited += 100)
      await new Promise(resolve => relayTimers.later(resolve, 100));
  } catch { return "failed"; }
  const frame = mainFrame(tabId);
  return frame && relayReady(frame) ? "connected" : live() ? "relay-only" : "none";
}
// Opening the popup retries each lost frame of this tab once more (bounded): a frame
// Chrome confirms removed is forgotten, and a re-injected relay supersedes the loss.
// Without this, one failed repair at disconnect time asked for a reload for the
// rest of a still-live call (D-1213).
async function retryLostFrames(tabId) {
  if (sessions.has(tabId) || pendingStartFor(tabId)) return;
  const lost = [...lostMeetings.values()].filter(f => f.tabId === tabId);
  if (!lost.length) return;
  try { await raceWithTimeout(Promise.all(lost.map(f => repairTab(tabId, f.frameId))), ON_DEMAND_CONNECT_MS); }
  catch { /* Readiness below still reports what is known. */ }
}
let repairingTabs;
function repairOpenTabs() {
  if (repairingTabs) return repairingTabs;
  repairingTabs = (async () => {
    await recovery;
    const tabs = await chrome.tabs.query({});
    await Promise.all(tabs.filter(t => !t.discarded && /^https?:/.test(t.url || "")).map(t => repairTab(t.id)));
  })().catch(() => {}).finally(() => { repairingTabs = null; });
  return repairingTabs;
}
chrome.runtime.onInstalled?.addListener(() => { void repairOpenTabs(); });
chrome.runtime.onStartup?.addListener(() => { void repairOpenTabs(); });
// --- Page lifecycle & call generations ---

// Browser-owned lifecycle evidence, never supplied by a page-posted packet.
const pageStates = new Map();
// The app stops a closed tab's retained session as tabClosed after its 2 s
// grace (SPEC-CONTROL), within its 10 s control reconnect grace. If it never
// does while the native port stays open, the extension finalizes the session
// itself after this bound so neither the capture nor its slot stays forever.
const CLOSED_SESSION_GRACE_MS = 30000;
const sessionTimers = { later: (fn, ms) => setTimeout(fn, ms), cancel: id => clearTimeout(id) };
function armClosedWatchdog(session) {
  if (session.closedWatchdog != null || session.stopping) return;
  session.closedWatchdog = sessionTimers.later(() => {
    session.closedWatchdog = null;
    if (sessions.get(session.tabId) === session && !session.stopping) void stop(session, "tabClosed");
  }, CLOSED_SESSION_GRACE_MS);
}
const pageState = tabId => pageStates.get(tabId) || "present";
function setPageState(tabId, value) {
  if (pageState(tabId) === "closed" && value !== "closed") return;
  if (pageStates.get(tabId) === value) return;
  pageStates.set(tabId, value);
  if (sessions.has(tabId)) {
    void persistSessions().catch(() => {});
    appControl.publishStatus(controlStatus());
  }
  // Idle pages do not retain unbounded tombstones; active sessions are <=100.
  if (pageStates.size > 100) for (const key of pageStates.keys()) {
    if (!sessions.has(key)) pageStates.delete(key);
    if (pageStates.size <= 100) break;
  }
  notifyControl();
}
// D58 (R79): an ok:false result may carry an open `code` classifying the
// refusal (SPEC-CONTROL "Result codes"). It travels as `resultCode`, never as
// `code`, which already holds the closed audio-plane code of a native error.
const refused = (message, resultCode) => Object.assign(new Error(message), { resultCode });
// Popup-only refusals (popup-record-v1) never become control result codes.
const popupRefusal = (message, code) => Object.assign(new Error(message), code ? { code } : {});
// D58 #11: an app Start for a tab that is already recording or starting is `busy`,
// before any other check (noSources, limit, invalid, ...). An app falls back to
// computer sound on other refusals, which would record that meeting twice.
function startBusy(command) {
  return command?.action === "start" && validTabId(command.tabId) &&
    ((command.independent !== true && (sessions.size > 0 || pendingStarts.size > 0)) ||
     sessions.has(command.tabId) || pendingStarts.has(command.tabId));
}
const sessions = new Map();
const pendingStarts = new Map();
const callGenerations = new Map();
let identitiesHydrated = false;
const callAddress = value => typeof value === "string" ? value.split("#", 1)[0] : null;
function callInfo(tabId) {
  if (!callGenerations.has(tabId)) callGenerations.set(tabId, { generation: crypto.randomUUID(), url: null });
  if (callGenerations.size > 200) for (const key of callGenerations.keys()) {
    if (key !== tabId && !sessions.has(key)) callGenerations.delete(key);
    if (callGenerations.size <= 200) break;
  }
  return callGenerations.get(tabId);
}
const mainFrame = tabId => [...frames].find(f => f.tabId === tabId && !f.obsolete && f.frameId === 0);
function documentFor(tabId) { return mainFrame(tabId)?.documentGeneration; }
async function addressFingerprint(url) {
  const digest = await crypto.subtle.digest("SHA-256", utf8Encoder.encode(callAddress(url)));
  return [...new Uint8Array(digest)].map(value => value.toString(16).padStart(2, "0")).join("");
}
function fenceBaseline(frame, info) {
  if (typeof info.documentGeneration === "string" && typeof info.hookGeneration === "string")
    frame.fencedGenerations.add(JSON.stringify([info.documentGeneration,info.hookGeneration]));
  frame.identitySeeded = true;
}
function callChanged(tabId, url = null) {
  const current = sessions.get(tabId);
  const info = callInfo(tabId);
  info.generation = crypto.randomUUID(); info.url = url; info.boundaryPending = true;
  delete info.addressHash;
  for (const frame of frames) if (frame.tabId === tabId) {
    if (frame.frameId === 0) fenceBaseline(frame, info);
    if (frame.callGeneration !== undefined) frame.fencedGenerations.add(JSON.stringify([frame.documentGeneration,frame.callGeneration]));
    frame.callGeneration = undefined; frame.sourceCount = 0; frame.heard = false;
  }
  if (current && !current.callChanged) { current.callChanged = true; void stop(current, "callEnded"); }
  void persistSessions().catch(() => {});
  notifyControl();
}

// --- Session persistence & worker recovery ---

const saved = new Map();
const interrupted = [];
const firstSession = () => sessions.values().next().value;
function sourceRecords(values) {
  if (!Array.isArray(values)) throw Object.assign(new Error("Invalid audio source records."), {scope: "command", code: "source"});
  return values.map(source => {
    if (!source || !validToken(source.sourceTrackId) ||
        !["local", "remote", "media", "tab", "application"].includes(source.kind) ||
        (source.failed !== undefined && typeof source.failed !== "boolean") ||
        (source.labelSource != null && !["browser", "dom"].includes(source.labelSource)))
      throw Object.assign(new Error("Invalid audio source record."), {scope: "command", code: "source"});
    return {sourceTrackId: source.sourceTrackId, kind: source.kind,
      label: typeof source.label === "string" ? stripControlChars(source.label, 200) : source.kind,
      ...(source.labelSource != null ? {labelSource:source.labelSource} : {}), failed: source.failed === true};
  });
}
async function recordSources(session, values) {
  const records = sourceRecords(values).map(source => {
    const previous = session.discoveredSources.get(source.sourceTrackId);
    source.failed ||= previous?.failed === true;
    session.discoveredSources.set(source.sourceTrackId, source);
    return source;
  });
  // Bound each UTF-8 native request, never the session's append-only ledger.
  const packets = []; let batch = [], bytes = 42;
  for (const source of records) {
    const size = utf8Encoder.encode(JSON.stringify(source)).length + 1;
    if (bytes + size > 400000 && batch.length) { packets.push({type: "sources", discoveredSources: batch}); batch = []; bytes = 42; }
    batch.push(source); bytes += size;
  }
  if (batch.length) packets.push({type: "sources", discoveredSources: batch});
  // Enqueue together: every request's existing ten-second deadline starts now,
  // rather than accumulating an unbounded chain of sequential Stop waits.
  const pending = Promise.all(packets.map(packet => session.host.send(packet)));
  session.sourceUpdates.add(pending);
  try { await pending; } finally { session.sourceUpdates.delete(pending); }
}
let lastStatus = { recording: false, message: "Ready. Choose Separate tracks or Whole tab." };
let storageTail = Promise.resolve();
function persistSessions() {
  if (!identitiesHydrated) return recovery.then(() => persistSessions());
  const write = async () => {
    const identities = [];
    for (const [tabId, snapshot] of [...callGenerations].map(([tabId, info]) => [tabId, {...info}])) {
      const {url, ...info} = snapshot;
      info.addressHash = url === null ? info.addressHash ?? null : await addressFingerprint(url);
      identities.push({tabId, ...info});
    }
    await chrome.storage.session.set({cassiniCallGenerations: identities});
    const values = [...sessions.values()].filter(s => s.path).map(s =>
      ({ recording: true, mode: s.mode, path: s.path, tabId: s.tabId, startedAt: s.origin, captureId: s.token, pageState: pageState(s.tabId) }));
    if (values.length) await chrome.storage.session.set({ cassiniActive: values[0], cassiniSessions: values });
    else { await chrome.storage.session.remove("cassiniActive"); await chrome.storage.session.remove("cassiniSessions"); }
  };
  storageTail = storageTail.then(write, write);
  return storageTail;
}
const recovery = (async () => {
  const stored = await chrome.storage.session.get(["cassiniActive", "cassiniSessions", "cassiniCallGenerations"]);
  const identities = stored.cassiniCallGenerations;
  if (Array.isArray(identities) && identities.length <= 200) for (const value of identities) {
    if (!value || !validTabId(value.tabId) || !validToken(value.generation) ||
        !(value.addressHash === null || typeof value.addressHash === "string" && /^[0-9a-f]{64}$/.test(value.addressHash))) continue;
    const info = {generation:value.generation, url:null, addressHash:value.addressHash};
    if (validToken(value.documentGeneration) && validToken(value.hookGeneration))
      Object.assign(info, {documentGeneration:value.documentGeneration, hookGeneration:value.hookGeneration});
    if (value.boundaryPending === true) info.boundaryPending = true;
    callGenerations.set(value.tabId, info);
    try {
      const tab = await chrome.tabs.get(value.tabId);
      if (typeof tab.url === "string" && /^https?:/.test(tab.url)) {
        if (info.addressHash !== null && await addressFingerprint(tab.url) !== info.addressHash)
          callChanged(value.tabId, callAddress(tab.url));
        else info.url = callAddress(tab.url);
      }
    } catch { /* A missing lookup cannot erase a retained call identity. */ }
  }
  const previous = Array.isArray(stored.cassiniSessions) ? stored.cassiniSessions.slice(0, 100) : stored.cassiniActive ? [stored.cassiniActive] : [];
  for (const value of previous) {
    pageStates.set(value.tabId, value.pageState === "closed" ? "closed" : "navigating");
    const status = { recording: false, tabId: value.tabId ?? null, path: value.path, captureId: value.captureId,
      message: "Recording was interrupted. Audio recorded so far was saved.", pageState: value.pageState || "navigating" };
    saved.set(value.tabId, status); interrupted.push(status); lastStatus = status;
    if (value.mode === "tab" && await hasOffscreenDocument()) await chrome.offscreen.closeDocument();
  }
  if (previous.length) {
    await chrome.storage.session.remove("cassiniActive"); await chrome.storage.session.remove("cassiniSessions");
    await chrome.action.setBadgeText({ text: "" });
  }
  identitiesHydrated = true;
})().catch(async () => {
  lastStatus = { recording: false, message: "Cassini could not check the previous recording status. Saved audio remains on this computer." };
  await chrome.action.setBadgeText({ text: "" }).catch(() => {});
  identitiesHydrated = true;
});

// --- Native audio host ---

class NativeHost {
  constructor(onFailure) {
    this.pending = [];
    this.closed = false;
    this.port = chrome.runtime.connectNative("io.codemyriad.cassini");
    this.port.onMessage.addListener(message => {
      const request = this.pending.shift();
      if (request) {
        clearTimeout(request.timer);
        message.type === "error" ? request.reject(Object.assign(new Error(message.message), { code: message.code, scope: message.scope, id: message.id, ...(message.retired === true ? {retired:true} : {}) })) : request.resolve(message);
      }
      if (message.type === "error" && !["source", "command"].includes(message.scope)) onFailure(message.message, "nativeHostError");
    });
    this.port.onDisconnect.addListener(() => {
      const message = chrome.runtime.lastError?.message || "Lost the connection to Cassini. Audio recorded so far was saved.";
      for (const request of this.pending.splice(0)) { clearTimeout(request.timer); request.reject(Object.assign(new Error(message), {lossCause:"transportClosed"})); }
      if (!this.closed) onFailure(message, "transportClosed");
    });
  }
  send(packet) {
    if (this.closed) return Promise.reject(new Error("Cassini is no longer connected."));
    if (this.pending.length >= 512) return Promise.reject(new Error("Cassini cannot keep up with the audio. Audio recorded so far was saved."));
    return new Promise((resolve, reject) => {
      const request = { resolve, reject, timer: setTimeout(() => {
        reject(Object.assign(new Error("Cassini stopped responding. Audio recorded so far was saved."), {lossCause:"nativeHostError"}));
        this.close();
      }, 10000) };
      this.pending.push(request);
      try { this.port.postMessage(packet); }
      catch (error) { clearTimeout(request.timer); this.pending.pop(); reject(Object.assign(error, {lossCause:"transportClosed"})); }
    });
  }
  close() {
    this.closed = true;
    for (const request of this.pending.splice(0)) { clearTimeout(request.timer); request.reject(new Error("Cassini is no longer connected.")); }
    this.port.disconnect();
  }
}

function sourceWarning(session, message, fallback) {
  const key = message.sourceTrackId;
  if (validToken(key) &&
      (message.recovered === true || typeof message.message === "string" && message.message.length > 0)) {
    session.sourceWarnings ??= new Map();
    if (message.audioBlocked === true && message.transient && !message.recovered) {
      (session.blockedAudioSources ??= new Set()).add(key);
    } else session.blockedAudioSources?.delete(key);
    if (message.recovered === true) session.sourceWarnings.delete(key);
    else {
      const error = stripControlChars(message.message, 2000);
      session.sourceWarnings.set(key, error);
      if (!message.transient) session.problem ??= error;
    }
  } else {
    session.warning = fallback;
    if (!message.transient) session.problem ??= fallback;
  }
  notifyControl();
}

function status(session = firstSession()) {
  return session ? { recording: true, captureId: session.token, timelineOriginMs: session.origin, documentGeneration: documentFor(session.tabId), callGeneration: session.callGeneration, stopping: session.stopping, tracks: session.tracks, tabId: session.tabId, mode: session.mode,
    pageState: pageState(session.tabId), failedSources: [...new Set([...session.discoveredSources].filter(([,s])=>s.failed).map(([id])=>id).concat([...(session.sourceWarnings?.keys() || [])]))], message: session.sourceWarnings?.values().next().value || session.warning || (!session.tracks ? "Waiting for audio. Join the call, or record the whole tab instead." : `${session.stopping ? "Saving" : "Recording"} ${session.mode === "tracks" ? "separate tracks" : "the whole tab"} · ${session.tracks} ${session.tracks === 1 ? "recorded track" : "recorded tracks"}`), path: session.path } : lastStatus;
}
// The trusted popup may select a browser-owned tab. Keep the legacy scalar
// status() unchanged for omitted-ID callers and native control consumers.
function popupTabStatus(tabId) {
  const session = sessions.get(tabId);
  const pending = pendingStartFor(tabId);
  const starting = pending || (!!session && !session.ready);
  const value = session ? status(session) : {tabId, path:null, tracks:0, stopping:false, failedSources:[],
    message:starting ? "Preparing browser capture." : "No browser capture is active for this tab."};
  const request = popupRecordRequest(tabId);
  return {...value, tabId, starting, audioBlocked:!!session?.blockedAudioSources?.size, recording:!!session?.ready && !starting, appRecording:appControl.recordAvailability(),
    ...(request ? {recordRequest:{action:request.action, state:request.state}} : {})};
}
const pendingStartRequest = tabId => [...pendingStarts].find(([key,request]) => key === tabId || request.tabId === tabId)?.[1];
const pendingStartFor = tabId => !!pendingStartRequest(tabId);

// --- Popup record requests ---

// popup-record-v1: the popup asks the connected app to Start/Stop this tab. The
// app answers and then records through its own ordinary control command, so its
// Library, manual-Stop memory and capture choices stay authoritative. An
// accepted ask is shown until this tab's capture state reflects it (bounded),
// the matching app command finishes, or the connection/opt-in it was made on
// ends.
const recordRequests = new Map();
const RECORD_REQUEST_SETTLE_MS = 10000;
function clearRecordRequest(tabId, { notify = false } = {}) {
  const request = recordRequests.get(tabId);
  if (!request) return false;
  if (request.timer != null) { sessionTimers.cancel(request.timer); request.timer = null; }
  recordRequests.delete(tabId);
  if (notify) notifyPopups();
  return true;
}
function pruneRecordRequests() {
  for (const [tabId, request] of [...recordRequests]) {
    if (request.state !== "pending" && (request.epoch !== appControl.recordEpoch || appControl.recordAvailability() !== "available"))
      clearRecordRequest(tabId);
  }
}
function popupRecordRequest(tabId) {
  const request = recordRequests.get(tabId);
  if (!request) return request;
  if (request.epoch !== appControl.recordEpoch || appControl.recordAvailability() !== "available") {
    if (request.state !== "pending") clearRecordRequest(tabId);
    return request.state === "pending" ? request : null;
  }
  if (request.state === "pending") return request;
  const session = sessions.get(tabId);
  const reflected = request.action === "start" ? !!session || pendingStartFor(tabId) : !session || session.stopping;
  if (reflected || Date.now() >= request.until) { clearRecordRequest(tabId); return null; }
  return request;
}
// The app's own start/stop command for a tab with a popup ask finished (either
// way). An accepted ask stops waiting; a still-unanswered one never becomes an
// accepted wait for a command that already completed or failed.
function settleRecordRequest(command) {
  const request = recordRequests.get(command.tabId);
  if (!request || request.action !== command.action) return;
  if (request.state === "pending") request.settled = true;
  else clearRecordRequest(command.tabId, { notify: true });
}
// Browser-owned facts the app needs to resolve and title a manual Start even
// when its verified inventory omits this tab (repaired or unverified frames).
// The ask stays bound to the call and document the tab metadata was read for:
// if either changed while publication drained, it is refused, never re-paired.
function recordStartBody(tabId, tab, identity = null) {
  if (sessions.has(tabId) || pendingStartFor(tabId)) throw refused("A recording is already running. Stop it before starting another.", "busy");
  const current = documentFor(tabId), callGeneration = callInfo(tabId).generation;
  const documentGeneration = typeof current === "string" && current ? current : undefined;
  if (identity && (identity.callGeneration !== callGeneration || identity.documentGeneration !== documentGeneration))
    throw refused("The meeting changed before Cassini could start. Try again.", "gone");
  requireTrackReadiness(tabId);
  if (![...frames].some(frame => frame.tabId === tabId && relayReady(frame) && frame.sourceCount > 0))
    throw refused("No audio is available from that meeting yet.", "noSources");
  const state = pageState(tabId);
  return { action: "start", tabId, callGeneration,
    title: [...(tab.title || "Meeting")].slice(0, 200).join(""), url: new URL(tab.url).href.slice(0, 2048),
    ...(documentGeneration ? { documentGeneration } : {}),
    ...(["present", "closed", "navigating"].includes(state) ? { pageState: state } : {}) };
}
async function requestRecording(action, tabId) {
  if (!["start", "stop"].includes(action)) throw refused("Unknown recording action.", "invalid");
  if (!validTabId(tabId)) throw refused("Choose a valid browser tab.", "invalid");
  if (recordRequests.get(tabId)?.state === "pending") throw refused("Cassini is still answering the previous request.", "busy");
  const unavailable = appControl.recordUnavailable();
  if (unavailable) throw unavailable;
  let build;
  if (action === "start") {
    let tab;
    try { tab = await chrome.tabs.get(tabId); }
    catch { throw refused("That meeting is no longer available.", "gone"); }
    if (!/^https?:/.test(tab?.url || "")) throw refused("Open the meeting tab first. Recording works on web pages only.", "notWebPage");
    const { callGeneration, documentGeneration } = recordStartBody(tabId, tab);
    build = () => recordStartBody(tabId, tab, { callGeneration, documentGeneration });
  } else {
    // Stop is bound to the capture (or pending start) the user clicked Stop
    // for. If it ended or was replaced while publication drained, the ask is
    // refused: it never names a newer recording in the same tab.
    const target = sessions.get(tabId) ?? pendingStartRequest(tabId);
    if (!target) throw refused("No recording is running in this tab.", "gone");
    build = () => {
      const session = "token" in target ? target : target.session; // a session, or the pending start's capture
      const current = session ? sessions.get(tabId) === session : [...pendingStarts.values()].includes(target);
      if (!current) throw refused("That recording already ended.", "gone");
      return { action, tabId, ...(session ? { captureId: session.token } : {}) };
    };
  }
  if (recordRequests.get(tabId)?.state === "pending") throw refused("Cassini is still answering the previous request.", "busy");
  clearRecordRequest(tabId);
  const request = { action, state: "pending", epoch: appControl.recordEpoch };
  recordRequests.set(tabId, request);
  try {
    const answer = await appControl.requestRecording(build);
    if (!answer.ok) throw popupRefusal(answer.error, answer.code);
    if (recordRequests.get(tabId) === request) {
      if (request.settled || request.epoch !== appControl.recordEpoch) clearRecordRequest(tabId);
      else {
        Object.assign(request, { state: "accepted", until: Date.now() + RECORD_REQUEST_SETTLE_MS });
        request.timer = sessionTimers.later(() => {
          if (recordRequests.get(tabId) !== request) return;
          request.timer = null;
          recordRequests.delete(tabId);
          notifyPopups();
        }, RECORD_REQUEST_SETTLE_MS);
      }
    }
  } catch (error) {
    if (recordRequests.get(tabId) === request) clearRecordRequest(tabId);
    throw error;
  }
  return popupTabStatus(tabId);
}
// --- Recording lifecycle (start / stop / packet forwarding) ---

function failure(message, session = firstSession(), cause = "lifecycle") {
  if (session) { session.problem ??= message; session.loss = true; session.lossCause ??= cause; notifyControl(); void stop(session); }
}
async function stop(session = firstSession(), reason = "user") {
  if (!session) { for (const request of pendingStarts.values()) request.cancelled = true; return; }
  if (session.stopPromise) return session.stopPromise;
  if (session.closedWatchdog != null) { sessionTimers.cancel(session.closedWatchdog); session.closedWatchdog = null; }
  session.stopping = true;
  notifyControl();
  session.stopPromise = (async () => {
    await session.starting?.catch(() => {});
    try {
      if (session.mode === "tracks") {
        await Promise.all([...session.frames].map(frame => new Promise(resolve => {
          const timer = setTimeout(() => { session.problem ??= "Part of the meeting page did not finish sending audio. Its last moments are missing from the recording."; resolve(); }, 15000);
          frame.finished = () => { clearTimeout(timer); frame.finished = null; resolve(); };
          try { frame.port.postMessage({ type: "stop", token: session.token }); }
          catch { frame.finished(); }
        })));
      } else if (await hasOffscreenDocument()) {
        const response = await chrome.runtime.sendMessage({ target: "offscreen", type: "stop" });
        if (response?.error) session.problem ??= response.error;
      }
      const packet = { type: "stop", problem: session.problem };
      if (session.independent) packet.captureId = session.token;
      if (session.sourceOutcomes) {
        await Promise.allSettled([...session.sourceUpdates]);
        packet.discoveredSources = []; // The acknowledged live batches are already durable.
      }
      if ((session.keepOnNavigation || session.sourceOutcomes) && !session.loss) packet.reason = reason;
      if (session.independent && session.loss) { packet.failureReason = "lost"; packet.cause = session.lossCause || "lifecycle"; }
      // A refused/unsupported resume never owns the target. Closing this
      // transport must not turn an attempted attachment into a Stop of it.
      const result = session.host && (!session.resumeTarget || session.resumed) ? await session.host.send(packet) : {};
      lastStatus = { recording: false, tabId: session.tabId, pageState: pageState(session.tabId), path: result.path, message: session.problem || result.problem || "Saved on this computer." };
    } catch (error) {
      lastStatus = { recording: false, tabId: session.tabId, pageState: pageState(session.tabId), path: session.path, message: session.problem || error.message };
    } finally {
      session.host?.close();
      if (sessions.get(session.tabId) === session) sessions.delete(session.tabId);
      saved.set(session.tabId, lastStatus);
      if (saved.size > 100) saved.delete(saved.keys().next().value);
      await persistSessions().catch(() => { lastStatus.message += " Cassini could not update recording status."; });
      if (session.mode === "tab" && await hasOffscreenDocument()) await chrome.offscreen.closeDocument();
      await chrome.action.setBadgeText({ text: sessions.size ? "REC" : "" });
      notifyControl();
    }
  })();
  return session.stopPromise;
}

async function start(mode, tabId = null, options = {}) {
  await recovery;
  if (options.resumeIntent?.cancelled) throw new Error("Recording could not start.");
  if ((!options.independent && (sessions.size || pendingStarts.size)) || sessions.has(tabId) || pendingStarts.has(tabId)) throw refused("A recording is already running. Stop it before starting another.", "busy");
  if (!["tracks", "tab"].includes(mode)) throw refused("Unknown recording mode.", "invalid");
  const request = { cancelled: false, resumeCapture: options.resumeCapture };
  const key = tabId ?? Symbol();
  if (sessions.size + pendingStarts.size >= 100) throw refused("Cassini has received too many commands. Reconnect and try again.", "limit");
  pendingStarts.set(key, request);
  try {
    let tab;
    if (tabId !== null) {
      if (!validTabId(tabId)) throw refused("Choose a meeting to record.", "invalid");
      try { tab = await chrome.tabs.get(tabId); }
      catch { throw refused("That meeting is no longer available.", "gone"); }
    } else [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
    if (request.cancelled || options.resumeIntent?.cancelled) throw new Error("Recording could not start.");
    if (!validTabId(tab?.id) || !/^https?:/.test(tab.url || "")) throw refused("Open the meeting tab first. Recording works on web pages only.", "notWebPage");
    if (sessions.has(tab.id)) throw refused("A recording is already running. Stop it before starting another.", "busy");
    request.tabId = tab.id; // A popup's Symbol reservation now has a browser-owned identity.
    if (mode === "tracks") requireTrackReadiness(tab.id);
    const identity = callInfo(tab.id);
    if (options.expectedCallGeneration !== undefined && options.expectedCallGeneration !== identity.generation)
      throw refused("That call is no longer active.", "gone");
    identity.url = callAddress(tab.url);
    const target = options.resumeCapture;
    const session = { callGeneration: identity.generation, mode, tabId: tab.id, independent: options.independent === true, captureLocal: options.captureLocal !== false, keepOnNavigation: options.keepOnNavigation === true, token: target?.captureId ?? crypto.randomUUID(), origin: target?.timelineOriginMs ?? Date.now(), resumeTarget: target,
      frames: new Set(), sourceFrames: new Set(), tracks: 0, trackIds: new Set(), trackReservations: new Set(), endedTrackIds: new Set(), trackSources: new Map(), discoveredSources: new Map(), sourceUpdates: new Set(), lastTab: tab, lastSourceCount: 0, stopping: false, problem: null };
    sessions.set(tab.id, session);
    request.session = session; // A popup Stop bound to this start follows it to its capture.
    notifyControl();
    const checkStarting = () => {
      // A call change or a closed tab stops the starting session; classify those
      // aborts (D58 `gone`). Only an explicit Stop or cancel stays unclassified.
      // callChanged() is the only place a live tab's generation changes.
      if (session.callChanged) throw refused("That call is no longer active.", "gone");
      if (session.stopping || sessions.get(session.tabId) !== session) {
        if (pageState(session.tabId) === "closed") throw refused("That meeting is no longer available.", "gone");
        throw new Error("Recording could not start.");
      }
    };
    session.starting = (async () => {
      let streamId;
      if (mode === "tracks") {
        await chrome.tabs.sendMessage(tab.id, { type: "cassini-connect" }).catch(() => {});
        const deadline = Date.now() + 500;
        while (!session.stopping && ![...frames].some(frame => frame.tabId === tab.id && relayReady(frame)) && Date.now() < deadline) {
          await new Promise(resolve => setTimeout(resolve, 50));
        }
        if (![...frames].some(frame => frame.tabId === tab.id && relayReady(frame))) throw refused("Cassini cannot reach this page yet. Reload the meeting tab, then try again.", "pageUnreachable");
        requireTrackReadiness(tab.id);
      } else {
        try { streamId = await chrome.tabCapture.getMediaStreamId({ targetTabId: tab.id }); }
        catch { throw refused("Open the extension on the meeting tab and click Record the whole tab instead again.", "pageUnreachable"); }
      }
      // No output folder exists until discovery or the invocation grant has succeeded.
      checkStarting();
      session.host = new NativeHost((message,cause) => failure(message, session, cause));
      const start = { type: "start", version: 1, title: tab.title || "Browser meeting", features: ["source-outcomes-v1"],
        callGeneration: session.callGeneration, documentGeneration: documentFor(tab.id) };
      if (session.independent) Object.assign(start, { independent: true, microphone: options.microphone !== false, captureLocal: session.captureLocal, captureId: session.token, timelineOriginMs: session.origin });
      // Preserve the originating control ask across delayed native handshakes.
      if (options.requestId !== undefined) start.requestId = options.requestId;
      if (target) {
        // A new native packet type fails closed on older hosts: an unknown
        // optional field on ordinary Start could create a second folder.
        start.type = "resume";
        start.features.push("resume-capture-v1");
        delete start.microphone; delete start.captureLocal; // The app retains its actual per-session selection.
      }
      const result = await session.host.send(start);
      if (target) {
        if (result.type !== "started" || typeof result.path !== "string" || !result.path.startsWith("/") ||
            result.resumed !== true || result.captureId !== session.token ||
            result.timelineOriginMs !== session.origin || result.callGeneration !== session.callGeneration ||
            !Array.isArray(result.features) || !result.features.includes("resume-capture-v1"))
          throw refused("That recording could not be resumed.", "resumeRefused");
        session.resumed = true;
      }
      session.path = result.path;
      session.sourceOutcomes = Array.isArray(result.features) && result.features.includes("source-outcomes-v1");
      notifyControl();
      checkStarting();
      await persistSessions();
      checkStarting();
      session.ready = true;
      if (mode === "tracks") {
        for (const frame of frames) if (frame.tabId === tab.id) attachFrame(frame);
      } else {
        if (session.sourceOutcomes) {
          session.tabSourceId = crypto.randomUUID();
          await recordSources(session, [{sourceTrackId:session.tabSourceId,kind:"tab",label:"Tab audio",failed:false}]);
          checkStarting();
        }
        if (await hasOffscreenDocument()) await chrome.offscreen.closeDocument();
        checkStarting();
        await chrome.offscreen.createDocument({ url: "offscreen.html", reasons: ["USER_MEDIA"], justification: "Record the selected tab audio locally while the popup is closed." });
        checkStarting();
        const response = await chrome.runtime.sendMessage({ target: "offscreen", type: "start", streamId, origin: session.origin,
          sourceTrackId: session.tabSourceId, sourceOutcomes: session.sourceOutcomes });
        if (response?.error) throw new Error(response.error);
      }
      checkStarting();
      await chrome.action.setBadgeBackgroundColor({ color: "#C62828" });
      await chrome.action.setBadgeText({ text: "REC" });
      notifyControl();
    })();
    try { await session.starting; } catch (error) {
      session.problem ??= error.message;
      if (session.sourceOutcomes && session.tabSourceId && !session.stopping && !session.host?.closed) {
        await recordSources(session, [{sourceTrackId:session.tabSourceId,kind:"tab",label:"Tab audio",failed:true}]).catch(() => {});
      }
      // Once the app owns a folder, an unexpected startup failure is browser
      // loss too. Preserve its native inputs/fallback just like a later relay
      // failure. An explicit Stop during startup must still finalize normally.
      if (session.independent && session.path && !session.stopping) { session.loss = true; session.lossCause ??= error.lossCause || "startupError"; }
      await stop(session);
      throw error;
    }
  } finally { if (pendingStarts.get(key) === request) pendingStarts.delete(key); }
}

// D61: a span's documentGeneration is the browser's record of the frame that
// sent it, never the page's: one in the packet is replaced, or dropped when the
// span has no known document (whole-tab spans have none). A main frame's span
// gets its own generation; a subframe's gets the generation of the main frame it
// was first discovered under, never a later one's, so a departing subframe's late
// span cannot name the next document.
const spanDocument = frame => frame.frameId === 0 ? frame.documentGeneration : frame.mainFrame?.documentGeneration;
function stampDocument(packet, documentGeneration) {
  if (packet?.type !== "track") return packet;
  const { documentGeneration: _ignored, ...track } = packet;
  return validToken(documentGeneration) ? { ...track, documentGeneration } : track;
}

// One admission path for page frames and whole-tab offscreen capture. A retired
// span is fenced locally: its late packets are not a failure of the live root.
async function forwardPacket(session, packet, documentGeneration) {
  packet = stampDocument(packet, documentGeneration);
  if (packet.type === "track" && packet.labelSource != null && !["browser", "dom"].includes(packet.labelSource))
    throw Object.assign(new Error("Invalid label provenance."), {scope:"source", code:"source"});
  if (session.callChanged && packet.type !== "trackEnd")
    throw Object.assign(new Error("This audio belongs to a different call."), { scope: "source", code: "callChanged" });
  if (["track", "audio", "trackEnd"].includes(packet.type) &&
      (session.endedTrackIds.has(packet.id) || packet.type !== "track" && !session.trackIds.has(packet.id)))
    throw Object.assign(new Error("This audio span is no longer active."), {code:"state",scope:"source",retired:true});
  if (JSON.stringify(packet).length > 400000) throw new Error("The meeting page sent an oversized audio chunk.");
  const reserve = packet.type === "track" && !session.trackIds.has(packet.id) && !session.trackReservations.has(packet.id);
  if (reserve && session.trackIds.size + session.trackReservations.size >= 64)
    throw Object.assign(new Error("This recording has reached its track limit."), { code: "limit", scope: "source" });
  if (reserve) session.trackReservations.add(packet.id);
  if (packet.type === "trackEnd") session.endedTrackIds.add(packet.id);
  try {
    if (packet.type === "sources") {
      if (!Array.isArray(packet.discoveredSources) || !packet.discoveredSources.length)
        throw Object.assign(new Error("Empty audio source update."), {scope:"command",code:"source"});
      await recordSources(session, packet.discoveredSources);
    }
    else await session.host.send(packet);
    if (packet.type === "track" && !session.trackIds.has(packet.id)) {
      session.trackIds.add(packet.id);
      session.trackSources.set(packet.id, packet.sourceTrackId || packet.id); session.tracks++; session.warning = null; notifyControl();
    }
  } catch (error) {
    if (error.scope === "source" && error.code === "state" && session.endedTrackIds.has(packet.id))
      error.retired = true; // Also fence in-flight replies from older hosts.
    // A refused physical span cannot accept more queued PCM. Keep its source
    // eligible for a fresh-span retry; the session and other sources stay live.
    if (error.scope === "source" && error.code !== "callChanged" &&
        (error.code !== "state" || error.retired) && ["track", "audio", "trackEnd"].includes(packet.type))
      session.endedTrackIds.add(packet.id);
    throw error;
  } finally { if (reserve) session.trackReservations.delete(packet.id); }
}

// --- Native discovery & frame port wiring ---

const discoveryTimers={now:()=>globalThis.performance?.now?.()??Date.now(),later:(fn,ms)=>setTimeout(fn,ms),cancel:id=>clearTimeout(id)};
function requestNativeDiscovery(frame, hint=null) {
  if (!frames.has(frame)) return;
  const state=frame.discoveryReadState ||= {lastAt:-Infinity,pending:false,timer:null,dirty:false,closed:false};
  if(state.closed)return;
  if(hint)state.hint=hint;
  state.dirty=true;
  if(state.pending || state.timer!==null)return;
  const remaining=1000-(discoveryTimers.now()-state.lastAt);
  if(remaining>0){state.timer=discoveryTimers.later(()=>{state.timer=null;if(!state.closed)requestNativeDiscovery(frame)},remaining);return}
  state.dirty=false;state.pending=true;state.lastAt=discoveryTimers.now();
  void genericProducer.read(frame).then(value=>{
    // An owned unavailable sentinel cannot authenticate facts. Preserve the
    // legacy/manual inventory only; verified inventory excludes this frame.
    if(value===null&&frame.nativeCollectorUnavailable===true&&state.hint&&!state.closed)adoptDiscovery(frame,state.hint);
  }).catch(()=>{}).finally(()=>{
    state.pending=false;
    if(state.dirty&&!state.closed)requestNativeDiscovery(frame);
  });
}
function retireNativeDiscovery(frame) {
  const state=frame.discoveryReadState;
  if(state){state.closed=true;discoveryTimers.cancel(state.timer);state.timer=null;state.dirty=false}
}

function adoptDiscovery(frame, message) {
  if (!frames.has(frame) || frame.obsolete || pageState(frame.tabId)==='closed') return;
  frame.hookSeen = true;
  lostMeetings.delete(`${frame.tabId}:${frame.frameId}`);
  // A subframe's spans belong to the main document it appeared under (D61).
  if (frame.frameId !== 0) frame.mainFrame ??= mainFrame(frame.tabId);
  const document = message.documentGeneration, generation = message.callGeneration;
  if (validToken(document) &&
      typeof generation === "string" && generation.length > 0 && generation.length <= 200) {
    const info = callInfo(frame.tabId);
    if (frame.frameId === 0 && !frame.identitySeeded) {
      frame.identitySeeded = true;
      if (info.boundaryPending) fenceBaseline(frame, info);
      else if (info.documentGeneration === document) {
        frame.documentGeneration = document; frame.callGeneration = info.hookGeneration;
      }
    }
    if (frame.fencedGenerations.has(JSON.stringify([document,generation]))) return;
    const changed = frame.frameId === 0 && frame.documentGeneration === document && frame.callGeneration !== undefined && frame.callGeneration !== generation;
    if (changed) callChanged(frame.tabId);
    frame.documentGeneration = document; frame.callGeneration = generation;
    if (frame.frameId === 0 && (info.documentGeneration !== document || info.hookGeneration !== generation)) {
      Object.assign(info, {documentGeneration:document, hookGeneration:generation, boundaryPending:false});
      void persistSessions().catch(() => {});
    }
  }
  if (frame.obsolete || pageState(frame.tabId) === "closed") return;
  if (Number.isInteger(message.sourceCount) && message.sourceCount >= 0 && message.sourceCount <= 64 &&
      (frame.sourceCount !== message.sourceCount || frame.heard !== (message.heard === true))) {
    frame.sourceCount = message.sourceCount;
    frame.heard = message.heard === true;
    notifyControl();
  }

}

chrome.runtime.onConnect.addListener(port => {
  if (port.name !== "cassini-frame" || port.sender?.id !== chrome.runtime.id || !port.sender.tab) return;
  const frame = { port, tabId: port.sender.tab.id, frameId: port.sender.frameId ?? 0, browserDocumentId:typeof port.sender.documentId === "string" ? port.sender.documentId : null, browserUrl:port.sender.url, obsoleteEpoch:0, sourceCount: 0, heard: false, checking:true, relayAlive:false, hookReady:false, fencedGenerations: new Set() };
  if (pageState(frame.tabId) === "closed") return;
  if (frame.frameId === 0) setPageState(frame.tabId, "present");
  frames.add(frame);
  if (!identitiesHydrated && frame.frameId === 0) void recovery.then(() => {
    if (frames.has(frame) && !frame.obsolete) setPageState(frame.tabId, "present");
  });

  const armHandshakeDeadline = ms => {
    relayTimers.cancel(frame.handshakeDeadline);
    frame.handshakeDeadline = relayTimers.later(() => {
      if (!frames.has(frame) || !frame.checking) return;
      frame.checking = false; notifyControl();
    }, ms);
  };
  port.onMessage.addListener(async message => {
    if (!identitiesHydrated) await recovery;
    if (!frames.has(frame)) return;
    if (message.type === "relayHello" || message.type === "relayDraining" || message.type === "relayReady" || message.type === "relayUnavailable") {
      if (message.protocol !== relayProtocol || message.instanceId !== extensionInstance) return;
      if (message.type === "relayDraining") {
        if (!frame.checking || frame.drainingDeadline) return;
        frame.drainingDeadline = true; frame.relayAlive = true; frame.observerDocumentStart = message.observerDocumentStart === true;
        armHandshakeDeadline(DRAIN_READY_DEADLINE_MS);
        return;
      }
      const trustedReady=frame.relayAlive&&frame.hookReady&&frame.observerDocumentStart===true;
      if(message.type==='relayReady'&&frame.relayAlive&&frame.hookReady&&frame.observerDocumentStart===(message.observerDocumentStart===true))return;
      frame.relayAlive = true;
      frame.observerDocumentStart = message.observerDocumentStart === true;
      if (message.type !== "relayHello") {
        frame.checking = false; relayTimers.cancel(frame.handshakeDeadline); frame.hookReady = message.type === "relayReady";
        frame.hookSeen ||= frame.hookReady;
      }
      // Cache matching readiness during verification, but do not publish or
      // admit an obsolete frame until Chrome proves its document identity.
      if (!frame.obsolete) {
        if(message.type==='relayReady'&&frame.observerDocumentStart===true&&!trustedReady){
          await genericProducer.read(frame);
          if(!frames.has(frame)||frame.obsolete)return;
        }
        if (message.type === "relayReady" && frame.frameId === 0)
          for (const sub of frames) if (sub.tabId === frame.tabId && sub.frameId !== 0 && relayReady(sub) && sub.observerDocumentStart === true && (!sub.nativeSourceVerified || sub.sourceCount === 0)) requestNativeDiscovery(sub);
        attachFrame(frame);notifyControl();
      }
      return;
    }
    if (message.type === "pageState") {
      if (!frame.obsolete && frame.frameId === 0 && ["present", "navigating"].includes(message.state)) {
        setPageState(frame.tabId, message.state);
        if (message.state === "navigating") { frame.sourceCount = 0; frame.heard = false; }
      }
      return;
    }
    if (message.type === "discovery") {
      if (!frame.relayAlive || frame.obsolete || pageState(frame.tabId) === "closed") return;
      if (frame.observerDocumentStart===true) {
        // Wakeup only. read() adopts the browser-bound native facts itself.
        requestNativeDiscovery(frame,message);
      } else if(frame.observerDocumentStart===false)adoptDiscovery(frame,message); // Explicitly legacy/manual-only repaired realm.
      return;
    }

    const session = sessions.get(frame.tabId);
    if (!session?.frames.has(frame)) return;
    if (session.keepOnNavigation && (frame.obsolete || pageState(frame.tabId) !== "present") &&
        ["stopped", "error"].includes(message.type) && !session.stopping) {
      session.frames.delete(frame); session.sourceFrames.delete(frame);
      frame.sourceCount = 0; frame.heard = false;
      frame.finished?.(); notifyControl(); return;
    }
    if (session.sourceOutcomes && Array.isArray(message.discoveredSources)) {
      if (message.discoveredSources.length) session.sourceFrames.add(frame);
      try { await recordSources(session, message.discoveredSources); }
      catch (error) { failure(error.message, session, error.lossCause || "nativeHostError"); return; }
    }
    if (message.type === "stopped") {
      const emptyChild = frame.frameId !== 0 && !session.sourceFrames.has(frame) &&
        (session.sourceFrames.size > 0 || [...frames].some(f => f !== frame && f.tabId === frame.tabId && relayReady(f) && f.sourceCount > 0));
      if (!session.stopping && emptyChild) { session.frames.delete(frame); frame.finished?.(); return; }
      if (!session.stopping) failure("The meeting page stopped sending audio. The recording so far was saved.", session, "lifecycle");
      frame.finished?.(); return;
    }
    if (message.type === "warning") {
      sourceWarning(session, message, "One track was interrupted and has a gap. The other tracks continue.");
      return;
    }
    if (message.type === "error") { failure("The meeting page could not record separate tracks. Record the whole tab instead. Audio recorded so far was saved.", session, "frameError"); return; }
    if (message.type !== "packet" || !["track", "audio", ...(session.sourceOutcomes ? ["trackEnd", "sources"] : [])].includes(message.packet?.type)) return;
    // Counted before the native ACK is awaited: a disconnect while the first track is in flight is a loss, not an empty child.
    if (message.packet.type === "track" || message.packet.type === "sources") session.sourceFrames.add(frame);
    try {
      await forwardPacket(session, message.packet, spanDocument(frame));
    } catch (error) {
      if (error.retired) { /* Already retired locally; keep other spans recording. */ }
      else if (error.code === "state" && ["source", "command"].includes(error.scope)) {
        void stop(session, "user"); // Native-first Stop already saved this capture.
      }
      else if (error.scope === "source" && error.code !== "callChanged") {
        const key = message.packet.sourceTrackId || session.trackSources.get(message.packet.id);
        if (session.sourceOutcomes && typeof key === "string") {
          const previous = session.discoveredSources.get(key);
          try { await recordSources(session, [{sourceTrackId:key,kind:previous?.kind || message.packet.kind || "remote",label:previous?.label || message.packet.label || "Audio",...(previous?.labelSource ? {labelSource:previous.labelSource} : {}),failed:true}]); }
          catch (recordError) { failure(recordError.message, session, recordError.lossCause || "nativeHostError"); }
        }
        session.warning = "One track was interrupted and has a gap. The other tracks continue."; session.problem ??= session.warning; notifyControl(); }
      else if (!["command", "source"].includes(error.scope)) failure(error.message, session, error.lossCause || "nativeHostError");
      try { port.postMessage({ type: "ack", token: session.token, request: message.request, error: error.message, code: error.code, scope: error.scope, ...(error.retired === true ? {retired:true} : {}) }); } catch {}
      return;
    }
    // The packet is durable. Its ACK is page transport only: a page that closed
    // or navigated while the native reply was in flight is not a capture failure.
    try { port.postMessage({ type: "ack", token: session.token, request: message.request }); } catch {}
  });
  port.onDisconnect.addListener(() => {
    retireNativeDiscovery(frame);
    // Chrome closes this channel when a page enters BFCache. Consume the
    // callback error before the existing cleanup/loss handling below.
    void chrome.runtime.lastError;
    if (frame.sourceCount > 0 && !frame.obsolete && pageState(frame.tabId) === "present") {
      lostMeetings.set(`${frame.tabId}:${frame.frameId}`, {tabId:frame.tabId,frameId:frame.frameId});
      if (lostMeetings.size > 100) lostMeetings.delete(lostMeetings.keys().next().value);
      void repairTab(frame.tabId, frame.frameId);
    }
    relayTimers.cancel(frame.handshakeDeadline);
    frames.delete(frame);
    notifyControl();
    frame.finished?.();
    const session = sessions.get(frame.tabId);
    if (session?.frames.has(frame)) {
      const contributed = session.sourceFrames.delete(frame);
      session.frames.delete(frame);
      const emptyChild = frame.frameId !== 0 && !contributed &&
        (session.sourceFrames.size > 0 || [...frames].some(f => f.tabId === frame.tabId && relayReady(f) && f.sourceCount > 0));
      if (!session.stopping && !session.keepOnNavigation && !emptyChild) failure("The meeting page closed or navigated away. The recording so far was saved.", session, "frameClosed");
      if (session.keepOnNavigation && ![...frames].some(f => f.tabId === frame.tabId && f.sourceCount > 0))
        setPageState(frame.tabId, "navigating");
    }
  });
  const hello = () => {
    if (!frames.has(frame)) return;
    armHandshakeDeadline(TAB_READY_DEADLINE_MS);
    port.postMessage({type:"relayHello",protocol:relayProtocol,instanceId:extensionInstance});
  };
  if (extensionInstance) hello(); else void identityReady.then(hello).catch(() => {});
});

// --- Runtime & tab event listeners ---

chrome.runtime.onMessage.addListener((message, sender, respond) => {
  if (message.target !== "background" || sender.id !== chrome.runtime.id) return;
  const popup = sender.url === chrome.runtime.getURL("popup.html");
  const offscreen = sender.url === chrome.runtime.getURL("offscreen.html");
  (async () => {
    await recovery;
    if (message.type === "status") {
      if (!popup) throw new Error("Only the extension popup can read recording status.");
      const scoped = Object.prototype.hasOwnProperty.call(message, "tabId");
      if (scoped && !validTabId(message.tabId))
        return {error:"Choose a valid browser tab.", code:"invalid"};
      // Opening the popup asks for a fresh look at this tab. A tab with no live relay
      // (it opened before the extension, or its port was lost) is reconnected now,
      // not left to the next install/startup repair. A relay whose hook is missing
      // needs a reload, which repair cannot provide, so it is not retried here.
      // Only the check made when the popup opens (`fresh`) touches the page; the popup's
      // refreshes read worker state alone and never run scripts in the meeting tab.
      const fresh = scoped && message.fresh === true;
      const repair = fresh ? await connectTabOnDemand(message.tabId) : null;
      if (fresh) await retryLostFrames(message.tabId);
      const result={...(scoped ? popupTabStatus(message.tabId) : status()),browserHealth:browserHealth()};
      if (scoped) {
        const frame=mainFrame(message.tabId),readiness=tabReadiness(message.tabId);
        // Call evidence reads the meeting page, so only the check made on open (or Check again) takes it. Change
        // pushes reuse that reading for the same document and show it as unknown for a replaced one.
        let row;
        if (fresh) {
          const snapshot=await genericProducer.snapshot({verified:true,preview:true,tabId:message.tabId});
          row=snapshot?.tabs.find(row=>row.tabId===message.tabId);
          const current=mainFrame(message.tabId);
          if (row && current) { evidenceChecks.delete(message.tabId); evidenceChecks.set(message.tabId,{document:current.browserDocumentId,row:{callEvidence:row.callEvidence,remoteAudio:row.remoteAudio,unverifiedMicSenderObserved:row.unverifiedMicSenderObserved}}); }
          else evidenceChecks.delete(message.tabId);
          if (evidenceChecks.size>100) evidenceChecks.delete(evidenceChecks.keys().next().value);
        } else {
          const checked=evidenceChecks.get(message.tabId);
          row=checked&&frame&&checked.document===frame.browserDocumentId?checked.row:undefined;
          // A remembered "active" is not repeated once the page reports no meeting sources: the call may have ended.
          // A remembered verdict names the call it saw; once the tab is in a different call (a rejoin or reconnect in
          // the same document), neither "active" nor "No call in progress" describes it.
          if (row?.callEvidence?.state==='active' && !(frame.sourceCount>0) ||
              ['active','inactive'].includes(row?.callEvidence?.state) && row.callEvidence.callGeneration!==callInfo(message.tabId).generation)
            row={...row,callEvidence:{state:'unknown',reason:'unverified'}};
        }
        const page=readiness?.state||(frame?(relayReady(frame)?'ready':frame.checking?'checking':'reloadRequired'):'unavailable');
        const kind=['separated','mixed'].includes(row?.remoteAudio)?row.remoteAudio:frame&&relayReady(frame)&&!readiness?'unavailable':'unknown';
        result.tabEvidence={tabId:message.tabId,...(row?.unverifiedMicSenderObserved ? {unverifiedMicSenderObserved:true} : {}),transport:{page,documentStart:frame&&relayReady(frame)?frame.observerDocumentStart===true:null,
          // Content-free counts and flags for "Connection details"; no URLs, titles or page text.
          detail:{frames:[...frames].filter(f=>f.tabId===message.tabId).length,main:!!frame,obsolete:[...frames].some(f=>f.tabId===message.tabId&&f.obsolete===true),
            relayAlive:frame?frame.relayAlive===true:null,hookReady:frame?frame.hookReady===true:null,checking:frame?frame.checking===true:null,
            sources:frame&&Number.isSafeInteger(frame.sourceCount)?Math.min(frame.sourceCount,64):null,nativeVerified:frame?frame.nativeSourceVerified===true:null,
            pageState:pageState(message.tabId),repair}},callEvidence:row?.callEvidence||{state:'unknown',reason:'unverified'},
          captureCapability:{kind,assurance:kind==='unknown'?'unknown':'observed'}};
        // Whole-tab Start is refused while any other recording runs; say so instead of offering it.
        result.otherCapture=!(sessions.has(message.tabId)||pendingStartFor(message.tabId))&&(sessions.size>0||pendingStarts.size>0);
        if (fresh) result.participants=await readParticipants(message.tabId);
      }
      return result;
    }
    if (offscreen) {
      const active = [...sessions.values()].find(s => s.mode === "tab");
      if (message.type === "warning" && active?.tabSourceId && typeof message.sourceTrackId === "string" && message.sourceTrackId !== active.tabSourceId) return {};
      if ((message.type === "error" || message.type === "warning" && !message.transient) && active?.sourceOutcomes && active.tabSourceId) {
        await recordSources(active, [{sourceTrackId:active.tabSourceId,kind:"tab",label:"Tab audio",failed:true}]);
      }
      if (message.type === "warning" && active) { sourceWarning(active, message, "Tab audio lost samples during a recording stall."); return {}; }
      if (message.type === "error") { failure(message.message, active, "frameError"); return {}; }
      if (message.type === "packet" && active?.mode === "tab" && ["track", "audio", ...(active.sourceOutcomes ? ["trackEnd"] : [])].includes(message.packet?.type)) {
        try { await forwardPacket(active, message.packet); }
        catch (error) {
          if (!error.retired && error.code === "state" && ["source", "command"].includes(error.scope))
            void stop(active, "user"); // The native app has already kept the capture.
          throw error;
        }
        return {};
      }
      throw new Error("No active tab recording.");
    }
    if (!popup) throw new Error("Only the extension popup can control recording.");
    if (message.type === "recordRequest") return {...await requestRecording(message.action, message.tabId), browserHealth:browserHealth()};
    if (message.type === "start") await start(message.mode, validTabId(message.tabId) ? message.tabId : null);
    else if (message.type === "stop") await stopFromPopup(message);
    else if (message.type === "reloadMeetingTab") await reloadMeetingTab(message.tabId, {repaired:true});
    else throw new Error("Unknown control message.");
    return {...status(), browserHealth:browserHealth()};
  })().then(respond, error => respond({ error: error.message, code: error.code ?? error.resultCode, scope: error.scope, ...(error.retired === true ? {retired:true} : {}) }));
  return true;
});
chrome.tabs.onRemoved.addListener(id => {
  evidenceChecks.delete(id);
  clearRecordRequest(id);
  for (const [key, value] of lostMeetings) if (value.tabId === id) lostMeetings.delete(key);
  if (!sessions.has(id) && ![...frames].some(f => f.tabId === id)) { notifyControl(); return; }
  setPageState(id, "closed");
  for (const frame of frames) if (frame.tabId === id) { frame.sourceCount = 0; frame.heard = false; }
  const session = sessions.get(id);
  if (session && !session.keepOnNavigation) failure("The meeting tab was closed. The recording so far was saved.", session, "tabClosed");
  if (session?.keepOnNavigation) for (const frame of [...session.frames]) {
    session.frames.delete(frame); frames.delete(frame); frame.obsolete = true; frame.finished?.();
  }
  if (session?.keepOnNavigation) armClosedWatchdog(session);
  notifyControl();
});
function tabUpdated(id, change) {
  if (!identitiesHydrated) { void recovery.then(() => tabUpdated(id, change)); return; }
  if (typeof change.url === "string" && callGenerations.has(id)) {
    const info = callInfo(id);
    if (info.url !== null && info.url !== callAddress(change.url)) callChanged(id, callAddress(change.url));
    info.url = callAddress(change.url);
  }
  if (change.status === "loading") {
    for (const [key, value] of lostMeetings) if (value.tabId === id) lostMeetings.delete(key);
    if (sessions.has(id) || [...frames].some(f => f.tabId === id)) setPageState(id, "navigating");
    for (const frame of frames) if (frame.tabId === id) { frame.sourceCount = 0; frame.heard = false; frame.obsolete = true; frame.obsoleteEpoch++; }
    void verifyCurrentFrames(id);
  } else if (change.status === "complete") void verifyCurrentFrames(id);
  if (change.status || change.title !== undefined || change.url !== undefined) notifyControl();
}
chrome.tabs.onUpdated.addListener(tabUpdated);

// --- Control plane & producers ---

function controlStatus(tabId = null) {
  const value = tabId === null ? status() : sessions.has(tabId) ? status(sessions.get(tabId)) : saved.get(tabId) || { recording: false, tabId, path: null, message: lastStatus.message };
  const packet = { type: "status", recording: value.recording, tabId: value.tabId ?? null,
    path: value.path ?? null, message: value.message, captureId: value.captureId, timelineOriginMs: value.timelineOriginMs, failedSources: value.failedSources, documentGeneration: value.documentGeneration,
    callGeneration: value.callGeneration, pageState: value.tabId == null ? undefined : value.pageState || pageState(value.tabId), tracks: value.tracks ?? 0, stopping: !!value.stopping };
  if (interrupted.length) packet.interrupted = interrupted;
  packet.sessions = [...sessions.values()].map(session => {
    const value = status(session);
    return { recording: true, tabId: session.tabId, path: session.path ?? null, captureId: session.token, timelineOriginMs: session.origin, tracks: session.tracks,
      stopping: session.stopping, message: value.message, pageState: pageState(session.tabId), failedSources: value.failedSources,
      documentGeneration: value.documentGeneration, callGeneration: session.callGeneration };
  });
  packet.browserHealth = browserHealth();
  return packet;
}
async function meetings({verified=false}={}) {
  const counts = new Map();
  for (const frame of frames) if (relayReady(frame) && frame.sourceCount > 0) counts.set(frame.tabId, Math.min(4096, (counts.get(frame.tabId) || 0) + frame.sourceCount));
  for (const session of sessions.values()) if (!counts.has(session.tabId)) counts.set(session.tabId, 0);
  const tabs = await Promise.all([...counts].sort(([a], [b]) => Number(sessions.has(b)) - Number(sessions.has(a)) || a - b).slice(0, 100).map(async ([tabId]) => {
    try { return [tabId, await chrome.tabs.get(tabId)]; }
    catch { return [tabId, null]; }
  }));
  const found = tabs.map(([tabId, tab]) => {
    try {
      const session = sessions.get(tabId);
      if (!session && tabReadiness(tabId)?.state !== "ready") return null;
      const known = !!tab && /^https?:/.test(tab.url || "");
      if (!known) tab = session?.lastTab;
      if (!tab || !/^https?:/.test(tab.url || "")) return null;
      if (session && known) session.lastTab = { ...tab };
      if (known && callInfo(tabId).url === null) callInfo(tabId).url = callAddress(tab.url);
      // A can reload after its lookup finishes while B's is still pending.
      // Collect every row's current evidence synchronously after ALL lookups.
      const current = [...frames].filter(frame => frame.tabId === tabId && relayReady(frame) && frame.sourceCount > 0 &&
        (!verified || frame.observerDocumentStart===true && frame.nativeSourceVerified===true &&
          (frame.frameId===0 || frame.mainFrame===mainFrame(tabId))));
      const sourceCount = known ? Math.min(4096, current.reduce((total, frame) => total + frame.sourceCount, 0)) : session.lastSourceCount;
      if (session && known) session.lastSourceCount = sourceCount;
      if (!sourceCount && !sessions.has(tabId)) return null;
      const heard = current.some(frame => frame.heard);
      return { tabId, title: [...(tab.title || "Meeting")].slice(0, 200).join(""), url: new URL(tab.url).href.slice(0, 2048), sourceCount, heard, sourceCountKnown: known, ...(verified ? {browserDocumentId:mainFrame(tabId)?.browserDocumentId} : {}), documentGeneration: documentFor(tabId), callGeneration: callInfo(tabId).generation, pageState: pageState(tabId) };
    } catch { return null; }
  });
  return { type: "meetings", meetings: found.filter(Boolean) };
}
// What the popup offers as "reload" must be exactly what the worker accepts: a broken meeting row, a relay
// whose hook never answered (incompatible or missing), or a healthy relay injected after the page loaded
// (observerDocumentStart false) on a tab that really carries meeting sources.
const repairedRelay = tabId => { const frame = mainFrame(tabId); return !!frame && relayReady(frame) && frame.observerDocumentStart === false && frame.sourceCount > 0; };
const hooklessRelay = tabId => { const frame = mainFrame(tabId); return !!frame && frame.relayAlive === true && !frame.checking && !relayReady(frame); };
// A popup Stop names the tab and capture it displayed; it never stops a different or newer recording.
async function stopFromPopup(message) {
  if (!Number.isSafeInteger(message.tabId)) return stop(); // Legacy untargeted Stop (fixtures).
  const session = sessions.get(message.tabId);
  if (!session || (typeof message.captureId === "string" && session.token !== message.captureId)) throw refused("That recording already ended.", "gone");
  return stop(session);
}
async function reloadMeetingTab(tabId, {repaired = false} = {}) {
  if (sessions.has(tabId) || pendingStarts.has(tabId)) throw refused("Stop and save the recording before reloading its tab.", "busy");
  if (popupRecordRequest(tabId)) throw refused("Wait for the recording request to finish before reloading its tab.", "busy");
  const health = browserHealth().tabs.find(tab => tab.tabId === tabId);
  if (health?.state !== "reloadRequired" && !(repaired && (repairedRelay(tabId) || hooklessRelay(tabId)))) throw refused("That meeting tab does not need a reload.", "gone");
  await chrome.tabs.reload(tabId);
  tabUpdated(tabId, {status:"loading"});
}
async function controlCommand(command, intent = {}) {
  if (command.action !== "start" && command.action !== "stop") return controlCommandBody(command, intent);
  try { return await controlCommandBody(command, intent); }
  finally { settleRecordRequest(command); }
}
async function controlCommandBody(command, intent = {}) {
  await recovery;
  if (intent.cancelled) throw new Error("Recording could not start.");
  if (command.action === "reloadTab") {
    await reloadMeetingTab(command.tabId);
    return controlStatus();
  }
  if (command.action === "start") {
    if (startBusy(command)) throw refused("A recording is already running. Stop it before starting another.", "busy");
    requireTrackReadiness(command.tabId);
    if (![...frames].some(frame => frame.tabId === command.tabId && relayReady(frame) && frame.sourceCount > 0))
      throw refused("No audio is available from that meeting yet.", "noSources");
    await start("tracks", command.tabId, { independent: command.independent === true,
      captureLocal: command.captureLocal, microphone: command.microphone, keepOnNavigation: command.keepOnNavigation, expectedCallGeneration: command.callGeneration, resumeCapture: command.resumeCapture, requestId: command.requestId, resumeIntent: intent });
  } else {
    if (!command.independent && firstSession() && firstSession().tabId !== command.tabId) throw refused("A recording is already running. Stop it before starting another.", "busy");
    const session = sessions.get(command.tabId);
    if (command.captureId !== undefined && session?.token !== command.captureId && !(intent.cancelledResume && !session))
      throw refused("That recording is no longer active.", "gone");
    if (session) await stop(session, command.reason);
    else if (pendingStarts.has(command.tabId)) pendingStarts.get(command.tabId).cancelled = true;
  }
  return controlStatus(command.independent ? command.tabId : null);
}
function cancelPendingStart(command) {
  const request = pendingStarts.get(command.tabId);
  if (command.captureId !== undefined && sessions.get(command.tabId)?.token !== command.captureId &&
      request?.resumeCapture?.captureId !== command.captureId) return;
  if (request) request.cancelled = true;
  const session = sessions.get(command.tabId);
  if (session && !session.ready) session.stopping = true;
}
// Open popups hear about worker state changes instead of polling for them.
const popupPorts = new Set();
chrome.runtime.onConnect.addListener(port => {
  if (port.name !== "cassini-popup" || port.sender?.id !== chrome.runtime.id || port.sender.url !== chrome.runtime.getURL("popup.html")) return;
  popupPorts.add(port);
  port.onDisconnect.addListener(() => popupPorts.delete(port));
});
function notifyPopups() { for (const port of [...popupPorts]) { try { port.postMessage({type: "changed"}); } catch { popupPorts.delete(port); } } }
function notifyControl() { appControl.publish(); notifyPopups(); }
const signalProducer = new CallSignalProducer({identity:()=>browserInstance,tabs:chrome.tabs,frames:()=>frames,
  current:frame=>frames.has(frame) && mainFrame(frame.tabId) === frame && relayReady(frame) && pageState(frame.tabId) === 'present',adapters:signalAdapters});
const genericProducer = new GenericCallEvidenceProducer({identity:()=>browserInstance,tabs:chrome.tabs,frames:()=>frames,
  current:frame=>frames.has(frame)&&mainFrame(frame.tabId)===frame&&relayReady(frame)&&pageState(frame.tabId)==='present',
  currentSource:frame=>frames.has(frame)&&relayReady(frame)&&pageState(frame.tabId)==='present'&&
    (frame.frameId===0?mainFrame(frame.tabId)===frame:!!mainFrame(frame.tabId)&&(!frame.mainFrame||frame.mainFrame===mainFrame(frame.tabId))),
  executeScript:request=>chrome.scripting.executeScript(request),callIdentity:frame=>callInfo(frame.tabId).generation,
  onNativeRead:(frame,native)=>{frame.nativeSourceVerified=true;adoptDiscovery(frame,{documentGeneration:native.documentGeneration,callGeneration:native.hookGeneration,
    sourceCount:native.sourceCount,heard:native.heard})}});
const controlCapabilities = ["independent-sessions-v1", "call-evidence-v1", "page-state-v1", "multi-stream-v1", "resume-capture-v1", "heartbeat-v1", "tab-readiness-v1", "sender-me-v1", "popup-record-v1"];
const appControl = new AppControl({
  changed: () => { pruneRecordRequests(); notifyPopups(); },
  runtime: chrome.runtime, alarms: chrome.alarms, busy: startBusy, capabilities: controlCapabilities, signalSnapshot:options=>options.verified?genericProducer.snapshot(options):signalProducer.snapshot(), identity: () => ({extensionVersion,extensionInstance,...companionDiagnostics}), cancelPending: cancelPendingStart,
  signalFinalize:(value,options)=>{
    if (!options.verified) return value;
    const finalized = genericProducer.finalize(value);
    recordEvidenceSnapshot(finalized);
    return finalized;
  },
  snapshot: async options => { await recovery; return [await meetings(options), controlStatus()]; },
  command: controlCommand,
  // D-1401: the reconnect churn budget outlives an evicted worker (Chrome clears it with the browser session).
  budgetStore: { load: async () => (await chrome.storage.session.get("cassiniControlBudget")).cassiniControlBudget,
                 save: value => chrome.storage.session.set({cassiniControlBudget: value}) }
});
void Promise.all([identityReady,diagnosticsReady,browserIdentityReady]).then(() => {
  if (browserInstance) controlCapabilities.push('call-signals-v1','verified-auto-admission-v1');
  appControl.start();
});
