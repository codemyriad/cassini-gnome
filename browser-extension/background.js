import { AppControl } from "./app-control.js";
import { readTalkParticipants, cleanParticipants } from "./participants.mjs";
import { siteKey, meetingSite, registerSites } from "./meeting-sites.mjs";

// SPEC-CONTROL compatibility keys for recovery and reconnect throttling.
const budgetKey = "cassiniControlBudget";
const sessionsKey = "cassiniSessions";
const activeKey = "cassiniActive";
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
const STOP_DEADLINE_MS = 15000;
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
  const stored = await chrome.storage.session.get("zirmetoExtensionInstance");
  extensionInstance = typeof stored.zirmetoExtensionInstance === "string" && stored.zirmetoExtensionInstance.length > 0 && stored.zirmetoExtensionInstance.length <= 128 ? stored.zirmetoExtensionInstance : crypto.randomUUID();
  await chrome.storage.session.set({zirmetoExtensionInstance:extensionInstance});
})().catch(() => { extensionInstance = crypto.randomUUID(); });
let builtins = [], enabled = [];
const listed = new Map(), activeCalls = new Map(), documents = new Map();
const history = [], aliases = new Map();
let nextAlias = 0;
const unavailable = new Set();
const lookup = url => meetingSite(url, builtins, enabled);
let inventoryLoaded = false;
function rememberTab(tab) {
  const prior = listed.get(tab.id);
  if (!lookup(tab.url)) return listed.delete(tab.id);
  if (prior?.url === tab.url && prior.title === tab.title) return false;
  listed.set(tab.id, {id:tab.id, url:tab.url, title:tab.title});
  return true;
}
let inventoryWrite = Promise.resolve();
function persistInventory() {
  const write = () => chrome.storage.session.set({zirmetoMeetingTabs:[...listed.values()]});
  inventoryWrite = inventoryWrite.then(write, write).catch(() => {});
}
const sitesReady = (async () => {
  builtins = (await (await fetch(chrome.runtime.getURL("meeting-origins.json"))).json()).sites;
  const stored = await chrome.storage.local.get("enabledSites");
  enabled = [...new Set((Array.isArray(stored.enabledSites) ? stored.enabledSites : []).map(siteKey).filter(Boolean))].slice(0,100);
  await registerSites(chrome.scripting, builtins, enabled);
  // A reconnect alarm can wake a cold worker. Restore the event-maintained
  // inventory from session memory without enumerating the browser again.
  const {zirmetoMeetingTabs} = await chrome.storage.session.get("zirmetoMeetingTabs").catch(() => ({}));
  const cached = Array.isArray(zirmetoMeetingTabs);
  for (const tab of cached ? zirmetoMeetingTabs : await chrome.tabs.query({})) rememberTab(tab);
  inventoryLoaded = true;
  if (!cached) persistInventory();
})();
let siteChanges = sitesReady;
function changeSite(tabId, key, enable) {
  const change = siteChanges.then(async () => {
    const tab = await chrome.tabs.get(tabId);
    if (!key || key !== siteKey(tab.url) || typeof enable !== "boolean" || meetingSite(tab.url, builtins, []))
      throw refused("That meeting is no longer available.", "gone");
    const next = new Set(enabled);
    if (enable) next.add(key); else next.delete(key);
    if (next.size > 100) throw refused("You can enable up to 100 sites.", "limit");
    const values = [...next];
    await registerSites(chrome.scripting, builtins, values);
    try { await chrome.storage.local.set({enabledSites:values}); }
    catch (error) { await registerSites(chrome.scripting, builtins, enabled); throw error; }
    enabled = values;
    if (!enable) for (const frame of frames) {
      if (siteKey(frame.browserUrl) !== key || lookup(frame.browserUrl)) continue;
      frame.disabled = true;
      if (!sessions.has(frame.tabId)) { try { frame.port.postMessage({type:"detach"}); } catch {} }
    }
    if (enable) for (const frame of frames) if (lookup(frame.browserUrl)) frame.disabled = false;
    for (const other of await chrome.tabs.query({url:key+"/*"})) {
      rememberTab(other);
      if (enable) await connectTabOnDemand(other.id);
    }
    persistInventory();
    notifyControl();
  });
  siteChanges = change.catch(() => {});
  return change;
}
function transition(tabId, event, reason) {
  if (!aliases.has(tabId)) aliases.set(tabId, ++nextAlias);
  history.push({atMs:Math.round(performance.now()), tab:aliases.get(tabId), event, ...(reason ? {reason} : {})});
  if (history.length > 32) history.shift();
}
function updateCall(tabId, next, reason) {
  const last = activeCalls.get(tabId);
  if (last === next) return;
  const publish = (type, callId, end) => {
    transition(tabId, type, end);
    if (appControl.port && appControl.callsV2) appControl.send(appControl.port,
      {type, tabId, callId, ...(end ? {reason:end} : {})});
  };
  if (last) {
    publish("callEnded", last, reason);
    const pending = pendingStarts.get(tabId)?.session;
    // D-1417: a whole-tab capture follows the tab, not a call: a call change never ends it.
    if (pending && !pending.ready && pending.mode !== "tab" && pending.callGeneration === last) pending.callChanged = true;
  }
  if (next) { activeCalls.set(tabId, next); publish("callStarted", next); }
  else activeCalls.delete(tabId);
}
function refreshCall(tabId) {
  const current = [...frames].filter(frame => frame.tabId === tabId && relayReady(frame) && frame.callId);
  const chosen = current.find(frame => frame.frameId === 0) || current.find(frame => frame.callId === activeCalls.get(tabId)) || current[0];
  updateCall(tabId, chosen?.callId, "peersClosed");
}
const relayReady = frame => frame.relayAlive === true && frame.hookReady === true && !frame.obsolete;
// Handshake and browser-document verification may finish in either order.
// Neither can attach before the other, or attach twice to the same session.
function attachFrame(frame) {
  if (!frames.has(frame) || !relayReady(frame)) return;
  const current = sessions.get(frame.tabId);
  if (current?.ready && current.mode === "tracks" && !current.stopping && !current.frames.has(frame)) {
    frame.topDocumentId = documentFor(frame.tabId);
    current.frames.add(frame);
    frame.port.postMessage({type:"start",token:current.token,origin:current.origin,captureLocal:current.captureLocal,sourceOutcomes:current.sourceOutcomes});
  }
}
function tabReadiness(tabId) {
  const frame = mainFrame(tabId);
  if (!frame) return null;
  const state = relayReady(frame) ? "ready" : frame.relayAlive && !frame.checking ? "unavailable" : "checking";
  return {tabId, state, hookSeen:frame.hookReady, relayAlive:frame.relayAlive};
}
function browserHealth() {
  const tabs = [...new Set([...frames].map(frame => frame.tabId))].map(tabReadiness).filter(Boolean).slice(0,100);
  const state = ["ready","checking","unavailable"].find(state => tabs.some(tab => tab.state === state)) || "idle";
  return {worker:"ready", nativeControl:appControl.port ? "connected" : "disconnected", extensionVersion, extensionInstance,
    ...companionDiagnostics, state, tabs};
}
function eligibleFrame(entry, entries) {
  while (entry) {
    if (lookup(entry.url)) return true;
    if (!["about:blank","about:srcdoc"].includes(entry.url) || entry.parentFrameId < 0) return false;
    entry = entries.find(parent => parent.frameId === entry.parentFrameId);
  }
  return false;
}
async function connectTabOnDemand(tabId) {
  await sitesReady;
  const entries = await chrome.webNavigation.getAllFrames({tabId}).catch(() => []);
  for (const entry of entries || []) {
    if (!entry.documentId || !eligibleFrame(entry, entries) || [...frames].some(frame => !frame.obsolete && frame.browserDocumentId === entry.documentId)) continue;
    const target = {tabId, documentIds:[entry.documentId]};
    try {
      await chrome.scripting.executeScript({target, world:"MAIN", files:["page-hook.js"]});
      await chrome.scripting.executeScript({target, world:"ISOLATED", files:["relay.js"]});
    } catch { unavailable.add(tabId); transition(tabId,"hookUnavailable"); }
  }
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
let identitiesHydrated = false;
const callAddress = url => url?.split("#", 1)[0];
const mainFrame = tabId => [...frames].find(f => f.tabId === tabId && !f.obsolete && f.frameId === 0);
const documentFor = tabId => mainFrame(tabId)?.browserDocumentId;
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
    const values = [...sessions.values()].filter(s => s.path).map(s =>
      ({ recording: true, mode: s.mode, path: s.path, tabId: s.tabId, startedAt: s.origin, captureId: s.token, pageState: pageState(s.tabId) }));
    if (values.length) await chrome.storage.session.set({ [activeKey]: values[0], [sessionsKey]: values });
    else { await chrome.storage.session.remove(activeKey); await chrome.storage.session.remove(sessionsKey); }
  };
  storageTail = storageTail.then(write, write);
  return storageTail;
}
const recovery = (async () => {
  const stored = await chrome.storage.session.get([activeKey, sessionsKey]);
  const previous = Array.isArray(stored[sessionsKey]) ? stored[sessionsKey].slice(0, 100) : stored[activeKey] ? [stored[activeKey]] : [];
  for (const value of previous) {
    pageStates.set(value.tabId, value.pageState === "closed" ? "closed" : "navigating");
    const status = { recording: false, tabId: value.tabId ?? null, path: value.path, captureId: value.captureId,
      message: "Recording was interrupted. Audio recorded so far was saved.", pageState: value.pageState || "navigating" };
    saved.set(value.tabId, status); interrupted.push(status); lastStatus = status;
    if (value.mode === "tab" && await hasOffscreenDocument()) await chrome.offscreen.closeDocument();
  }
  if (previous.length) {
    await chrome.storage.session.remove(activeKey); await chrome.storage.session.remove(sessionsKey);
    await chrome.action.setBadgeText({ text: "" });
  }
  identitiesHydrated = true;
})().catch(async () => {
  lastStatus = { recording: false, message: "Zirmeto could not check the previous recording status. Saved audio remains on this computer." };
  await chrome.action.setBadgeText({ text: "" }).catch(() => {});
  identitiesHydrated = true;
});

// --- Native audio host ---

const captureHost = "io.codemyriad.zirmeto";
const legacyCaptureHost = "io.codemyriad.cassini";

class NativeHost {
  constructor(onFailure) {
    this.pending = [];
    this.closed = false;
    this.connect(captureHost, onFailure);
  }
  connect(name, onFailure) {
    const port = this.port = chrome.runtime.connectNative(name);
    port.onMessage.addListener(message => {
      if (port !== this.port) return;
      const request = this.pending.shift();
      if (request) {
        clearTimeout(request.timer);
        message.type === "error" ? request.reject(Object.assign(new Error(message.message), { code: message.code, scope: message.scope, id: message.id, ...(message.retired === true ? {retired:true} : {}) })) : request.resolve(message);
      }
      if (message.type === "error" && !["source", "command"].includes(message.scope)) onFailure(message.message, "nativeHostError");
    });
    port.onDisconnect.addListener(() => {
      const message = chrome.runtime.lastError?.message || "Lost the connection to Zirmeto. Audio recorded so far was saved.";
      if (port !== this.port || this.closed) return;
      // Only a missing registration guarantees the handshake was never delivered.
      // Keep its original deadline. Never replay a refusal, crash or live session.
      const [first] = this.pending;
      if (name === captureHost && message === "Specified native messaging host not found." &&
          this.pending.length === 1 && first.handshake) {
        try {
          this.connect(legacyCaptureHost, onFailure);
          this.port.postMessage(first.handshake);
          return;
        } catch { /* Fail the existing request below. */ }
      }
      for (const request of this.pending.splice(0)) { clearTimeout(request.timer); request.reject(Object.assign(new Error(message), {lossCause:"transportClosed"})); }
      if (!this.closed) onFailure(message, "transportClosed");
    });
  }
  send(packet) {
    if (this.closed) return Promise.reject(new Error("Zirmeto is no longer connected."));
    if (this.pending.length >= 512) return Promise.reject(new Error("Zirmeto cannot keep up with the audio. Audio recorded so far was saved."));
    return new Promise((resolve, reject) => {
      const request = { resolve, reject, handshake: ["start", "resume"].includes(packet.type) ? packet : null, timer: setTimeout(() => {
        reject(Object.assign(new Error("Zirmeto stopped responding. Audio recorded so far was saved."), {lossCause:"nativeHostError"}));
        this.close();
      }, 10000) };
      this.pending.push(request);
      try { this.port.postMessage(packet); }
      catch (error) { clearTimeout(request.timer); this.pending.pop(); reject(Object.assign(error, {lossCause:"transportClosed"})); }
    });
  }
  close() {
    this.closed = true;
    for (const request of this.pending.splice(0)) { clearTimeout(request.timer); request.reject(new Error("Zirmeto is no longer connected.")); }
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
  const pending = pendingStartRequest(tabId);
  const starting = !!pending || (!!session && !session.ready);
  const value = session ? status(session) : {tabId, path:null, tracks:0, mode:pending?.mode, stopping:pending?.timer != null || !!pending?.cancelled, failedSources:[],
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
  const pending = pendingStartRequest(tabId);
  const reflected = request.action === "start" ? !!session || !!pending :
    session ? session.stopping : !pending || pending.cancelled || pending.timer != null;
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
async function requestRecording(action, tabId) {
  if (!["start", "stop"].includes(action)) throw refused("Unknown recording action.", "invalid");
  if (!validTabId(tabId)) throw refused("Choose a valid browser tab.", "invalid");
  if (popupRecordRequest(tabId)) throw refused("Zirmeto is still answering the previous request.", "busy");
  const unavailable = appControl.recordUnavailable();
  if (unavailable) throw unavailable;
  // Reserve the tab before Chrome can yield to another popup or a tab removal.
  const target = action === "stop" ? sessions.get(tabId) ?? pendingStartRequest(tabId) : null;
  if (action === "stop" && !target) throw refused("No recording is running in this tab.", "gone");
  const request = { action, state: "pending", epoch: appControl.recordEpoch };
  recordRequests.set(tabId, request);
  try {
    let build;
    if (action === "start") {
      const callId = activeCalls.get(tabId);
      const documentId = documentFor(tabId);
      // A committed top document can have only embedded relays, or none yet.
      const topDocument = () => documents.get(tabId)?.id ?? documentFor(tabId);
      const topDocumentId = topDocument();
      let tab;
      try { tab = await chrome.tabs.get(tabId); }
      catch { throw refused("That meeting is no longer available.", "gone"); }
      if (appControl.recordEpoch !== request.epoch) throw appControl.recordConnectionLost();
      if (!/^https?:/.test(tab?.url || "")) throw refused("Open the meeting tab first. Recording works on web pages only.", "notWebPage");
      if (!appControl.callsV2 && ![...frames].some(frame => frame.tabId === tabId && relayReady(frame) && frame.sourceCount > 0))
        throw refused("No audio is available from that meeting yet.", "noSources");
      const checkMeeting = () => {
        const eligible = (listed.has(tabId) && lookup(tab.url)) || [...frames].some(frame => frame.tabId === tabId && !frame.obsolete);
        if (recordRequests.get(tabId) !== request || pageState(tabId) === "closed" || !eligible ||
            sessions.has(tabId) || pendingStartFor(tabId) || activeCalls.get(tabId) !== callId ||
            topDocument() !== topDocumentId || documentFor(tabId) !== documentId)
          throw refused("The meeting changed before Zirmeto could start. Try again.", "gone");
      };
      checkMeeting();
      build = () => {
        checkMeeting();
        if (appControl.callsV2) return {action, tabId, ...(callId ? {callId} : {})};
        return {action, tabId, callGeneration:callId || documentId, documentGeneration:documentId, pageState:pageState(tabId), title:tab.title || "Meeting", url:tab.url};
      };
    } else {
      // Stop stays bound to the capture or pending start the user clicked.
      build = () => {
        const session = "token" in target ? target : target.session;
        const current = session ? sessions.get(tabId) === session : [...pendingStarts.values()].includes(target);
        if (!current || recordRequests.get(tabId) !== request) throw refused("That recording already ended.", "gone");
        return { action, tabId, ...(session ? { captureId: session.token } : {}) };
      };
    }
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

// An ended whole-tab track is a loss only while its tab stays open. The browser may report
// the ended track just before the tab's removal, so a still-listed tab gets a failure-only
// bound to be removed before the ended track counts as a capture failure.
const TAB_CLOSE_SETTLE_MS = 1500;
const tabRemovalWaiters = new Map();
async function tabClosing(tabId) {
  try { await chrome.tabs.get(tabId); }
  catch { return true; }
  return new Promise(resolve => {
    const waiters = tabRemovalWaiters.get(tabId) ?? new Set();
    const done = closed => { clearTimeout(timer); waiters.delete(done); if (!waiters.size && tabRemovalWaiters.get(tabId) === waiters) tabRemovalWaiters.delete(tabId); resolve(closed); };
    const timer = setTimeout(() => done(false), TAB_CLOSE_SETTLE_MS);
    waiters.add(done); tabRemovalWaiters.set(tabId, waiters);
  });
}
function failure(message, session = firstSession(), cause = "lifecycle") {
  if (session) { session.problem ??= message; session.loss = true; session.lossCause ??= cause; notifyControl(); void stop(session); }
}
function armStartDeadline(request, reason, cancelNow = true) {
  const cancel = () => {
    request.cancelled = true;
    request.stopReason ??= reason;
    if (request.session) request.session.stopping = true;
    notifyControl();
  };
  if (cancelNow) cancel();
  if (request.timer == null) {
    request.timer = sessionTimers.later(() => {
      cancel();
      request.expireStart();
    }, STOP_DEADLINE_MS);
    if (!cancelNow) notifyPopups();
  }
}
async function stop(session = firstSession(), reason = "user") {
  if (!session) {
    await Promise.all([...pendingStarts.values()].map(request => {
      armStartDeadline(request, reason);
      return request.settled;
    }));
    return;
  }
  if (session.stopPromise) return session.stopPromise;
  if (session.closedWatchdog != null) { sessionTimers.cancel(session.closedWatchdog); session.closedWatchdog = null; }
  session.stopping = true;
  notifyControl();
  session.stopPromise = (async () => {
    // Give in-flight startup work a chance to finish before draining. Expire
    // both waiters together so the original Start releases its queue slot too.
    const request = pendingStartRequest(session.tabId);
    if (request) armStartDeadline(request, reason);
    await session.starting?.catch(() => {});
    try {
      if (session.mode === "tracks") {
        await Promise.all([...session.frames].map(frame => new Promise(resolve => {
          const timer = setTimeout(() => { session.problem ??= "Part of the meeting page did not finish sending audio. Its last moments are missing from the recording."; resolve(); }, STOP_DEADLINE_MS);
          frame.finished = () => { clearTimeout(timer); frame.finished = null; resolve(); };
          try { frame.port.postMessage({ type: "stop", token: session.token }); }
          catch { frame.finished(); }
        })));
      } else if (await hasOffscreenDocument()) {
        const response = await raceWithTimeout(chrome.runtime.sendMessage({ target: "offscreen", type: "stop" }),
          STOP_DEADLINE_MS, {error: "Tab audio did not finish sending. Its last moments may be missing."}, sessionTimers);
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
      transition(session.tabId, "recordingStopped", reason);
      for (const frame of frames) if (frame.tabId === session.tabId && frame.disabled) {
        try { frame.port.postMessage({type:"detach"}); } catch {}
      }
      saved.set(session.tabId, lastStatus);
      if (saved.size > 100) saved.delete(saved.keys().next().value);
      // Keep the final write ordered behind startup, even when storage is stalled.
      const savedStatus = lastStatus;
      const persisted = persistSessions().catch(() => { savedStatus.message += " Zirmeto could not update recording status."; });
      if (request) await Promise.race([persisted, request.stopDeadline.catch(() => {})]);
      else await persisted;
      if (session.mode === "tab" && await hasOffscreenDocument()) await chrome.offscreen.closeDocument();
      const badge = chrome.action.setBadgeText({ text: sessions.size ? "REC" : "" });
      if (request) await Promise.race([badge, request.stopDeadline.catch(() => {})]);
      else await badge;
      notifyControl();
    }
  })();
  return session.stopPromise;
}

async function start(mode, tabId = null, options = {}) {
  await recovery;
  if (options.resumeIntent?.cancelled) throw new Error("Recording could not start.");
  // Whole-tab capture keeps its single offscreen document: it stays exclusive even as an independent capture.
  const exclusive = !options.independent || mode === "tab";
  if ((exclusive && (sessions.size || pendingStarts.size)) || sessions.has(tabId) || pendingStarts.has(tabId)) throw refused("A recording is already running. Stop it before starting another.", "busy");
  if (!["tracks", "tab"].includes(mode)) throw refused("Unknown recording mode.", "invalid");
  const request = { mode, cancelled: false, resumeCapture: options.resumeCapture };
  const key = tabId ?? Symbol();
  if (sessions.size + pendingStarts.size >= 100) throw refused("Zirmeto has received too many commands. Reconnect and try again.", "limit");
  request.stopDeadline = new Promise((_, reject) => {
    request.expireStart = () => reject(new Error("Recording could not start."));
  });
  let release;
  request.settled = new Promise(resolve => { release = resolve; });
  pendingStarts.set(key, request);
  for (const entry of options.resumeIntent?.stopEntries ?? []) {
    if (cancelPendingStart(entry.command)) entry.intent.cancelledStart = true;
  }
  try {
    let tab;
    if (tabId !== null) {
      if (!validTabId(tabId)) throw refused("Choose a meeting to record.", "invalid");
      tab = await Promise.race([chrome.tabs.get(tabId).catch(() => {
        if (request.cancelled && pageState(tabId) !== "closed") throw new Error("Recording could not start.");
        throw refused("That meeting is no longer available.", "gone");
      }), request.stopDeadline]);
    } else [tab] = await Promise.race([chrome.tabs.query({ active: true, currentWindow: true }), request.stopDeadline]);
    if (request.cancelled || options.resumeIntent?.cancelled) throw new Error("Recording could not start.");
    if (!validTabId(tab?.id) || !/^https?:/.test(tab.url || "")) throw refused("Open the meeting tab first. Recording works on web pages only.", "notWebPage");
    if (sessions.has(tab.id)) throw refused("A recording is already running. Stop it before starting another.", "busy");
    request.tabId = tab.id; // A popup's Symbol reservation now has a browser-owned identity.
    const generation = activeCalls.get(tab.id) || documentFor(tab.id);
    if (options.expectedCallGeneration !== undefined && options.expectedCallGeneration !== generation)
      throw refused("That call is no longer active.", "gone");
    const target = options.resumeCapture;
    const session = { callGeneration: generation, mode, tabId: tab.id, address: tab.url, independent: options.independent === true, captureLocal: options.captureLocal !== false, keepOnNavigation: options.keepOnNavigation === true, token: target?.captureId ?? crypto.randomUUID(), origin: target?.timelineOriginMs ?? Date.now(), resumeTarget: target,
      frames: new Set(), sourceFrames: new Set(), tracks: 0, trackIds: new Set(), trackReservations: new Set(), endedTrackIds: new Set(), trackSources: new Map(), discoveredSources: new Map(), sourceUpdates: new Set(), lastTab: tab, lastSourceCount: 0, stopping: false, problem: null };
    sessions.set(tab.id, session);
    // A whole-tab page usually has no relay to report itself present, so a previous capture's
    // or navigation's "navigating" must not leak into this one: start from the tab's own load state.
    if (mode === "tab") { const page = tab.status === "loading" ? "navigating" : "present"; if (pageState(tab.id) !== page) setPageState(tab.id, page); }
    request.session = session; // A popup Stop bound to this start follows it to its capture.
    notifyControl();
    const checkStarting = () => {
      // A call change or a closed tab stops the starting session; classify those
      // aborts (D58 `gone`). Only an explicit Stop or cancel stays unclassified.
      // callChanged() is the only place a live tab's generation changes.
      if (session.callChanged && pageState(session.tabId) !== "closed") throw refused("That call is no longer active.", "gone");
      if (session.stopping || sessions.get(session.tabId) !== session) {
        if (pageState(session.tabId) === "closed") throw refused("That meeting is no longer available.", "gone");
        throw new Error("Recording could not start.");
      }
    };
    const startup = (async () => {
      let streamId;
      if (mode === "tracks") {
        // An absent top-level receiver can still have a ready meeting iframe.
        // A message that never returns must release the command queue.
        const timedOut = Symbol();
        const response = await raceWithTimeout(
          chrome.tabs.sendMessage(tab.id, { type: "zirmeto-connect" }, { frameId: 0 }).catch(() => null),
          TAB_READY_DEADLINE_MS, timedOut
        );
        checkStarting();
        const deadline = Date.now() + 500;
        while (response !== timedOut && !session.stopping && ![...frames].some(frame => frame.tabId === tab.id && relayReady(frame)) && Date.now() < deadline) {
          await new Promise(resolve => setTimeout(resolve, 50));
        }
        checkStarting();
        if (response === timedOut || ![...frames].some(frame => frame.tabId === tab.id && relayReady(frame))) throw refused("Zirmeto cannot reach this page yet. Try again from the meeting tab.", "pageUnreachable");

      } else {
        try { streamId = await chrome.tabCapture.getMediaStreamId({ targetTabId: tab.id }); }
        catch { throw refused("Open the extension on the meeting tab and click Record the whole tab instead again.", "pageUnreachable"); }
      }
      // No output folder exists until discovery or the invocation grant has succeeded.
      checkStarting();
      session.host = new NativeHost((message,cause) => failure(message, session, cause));
      const start = { type: "start", version: 1, title: tab.title || "Browser meeting", features: ["source-outcomes-v1"],
        callGeneration: session.callGeneration, documentGeneration: documentFor(tab.id) };
      if (session.independent) Object.assign(start, { independent: true, mode, microphone: options.microphone !== false, captureLocal: session.captureLocal, captureId: session.token, timelineOriginMs: session.origin });
      // Preserve the originating control ask across delayed native handshakes.
      if (options.requestId !== undefined) start.requestId = options.requestId;
      if (target) {
        // A new native packet type fails closed on older hosts: an unknown
        // optional field on ordinary Start could create a second folder.
        start.type = "resume";
        start.features.push("resume-capture-v1");
        delete start.microphone; delete start.captureLocal; // The app retains its actual per-session selection.
        delete start.mode; // Resume joins a separate-tracks capture; its packet shape is unchanged.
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
      transition(tab.id, "recordingStarted");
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
      checkStarting();
      await chrome.action.setBadgeText({ text: "REC" });
      checkStarting();
      notifyControl();
    })();
    session.starting = Promise.race([startup, request.stopDeadline]);
    try { await session.starting; } catch (error) {
      session.problem ??= error.message;
      if (session.sourceOutcomes && session.tabSourceId && !session.stopping && !session.host?.closed) {
        await recordSources(session, [{sourceTrackId:session.tabSourceId,kind:"tab",label:"Tab audio",failed:true}]).catch(() => {});
      }
      // Once the app owns a folder, an unexpected startup failure is browser
      // loss too. Preserve its native inputs/fallback just like a later relay
      // failure. An explicit Stop during startup must still finalize normally.
      if (session.independent && session.path && !session.stopping) { session.loss = true; session.lossCause ??= error.lossCause || "startupError"; }
      await stop(session, request.stopReason);
      throw error;
    }
  } finally {
    if (request.timer != null) sessionTimers.cancel(request.timer);
    pendingStarts.delete(key);
    release();
    notifyControl();
  }
}

// D61: a span's documentGeneration is the browser's record of the frame that
// sent it, never the page's: one in the packet is replaced, or dropped when the
// span has no known document (whole-tab spans have none). A main frame's span
// gets its own generation; a subframe's gets the generation of the main frame it
// was first discovered under, never a later one's, so a departing subframe's late
// span cannot name the next document.
const spanDocument = frame => frame.topDocumentId;
function stampDocument(packet, documentGeneration) {
  if (packet?.type !== "track") return packet;
  const track = { ...packet };
  if (validToken(documentGeneration)) track.documentGeneration = documentGeneration;
  else delete track.documentGeneration;
  return track;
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
  if (packet.type === "audio" && (typeof packet.pcm !== "string" || packet.pcm.length > 393216)) throw new Error("The meeting page sent an oversized audio chunk.");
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

chrome.runtime.onConnect.addListener(port => {
  if (port.name !== "zirmeto-frame" || port.sender?.id !== chrome.runtime.id || !port.sender.tab) return;
  const frame = { port, tabId: port.sender.tab.id, frameId: port.sender.frameId ?? 0, browserDocumentId:typeof port.sender.documentId === "string" ? port.sender.documentId : null, browserUrl:port.sender.url, sourceCount: 0, heard: false, checking:true, relayAlive:false, hookReady:false };
  if (pageState(frame.tabId) === "closed") return;
  if (port.sender.documentLifecycle && port.sender.documentLifecycle !== "active") return;
  const known = documents.get(frame.tabId);
  let frameCheck;
  function admitFrame() {
    for (const prior of frames) if (prior !== frame && prior.tabId === frame.tabId && prior.frameId === frame.frameId) {
      prior.obsolete = true;
      if (frame.frameId !== 0 && prior.callId && prior.browserDocumentId !== frame.browserDocumentId)
        refreshCall(frame.tabId);
    }
    frame.obsolete = false;
    if (frame.frameId === 0) {
      replaceDocument(frame.tabId,frame.browserDocumentId,frame.browserUrl);
      setPageState(frame.tabId, "present");
    }
  }
  frames.add(frame);
  if (frame.frameId === 0 && known && known.id !== frame.browserDocumentId && chrome.webNavigation.getFrame) {
    // A delayed port can arrive on either side of onCommitted. Ask Chrome
    // about this one document before replacing the current call owner.
    frame.obsolete = true;
    frameCheck = chrome.webNavigation.getFrame({tabId:frame.tabId,frameId:0}).then(current => {
      if (frames.has(frame) && current?.documentId === frame.browserDocumentId && pageState(frame.tabId) !== "closed") admitFrame();
    }).catch(() => {});
  } else admitFrame();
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
    if (frameCheck) await frameCheck;
    if (!frames.has(frame)) return;
    if (message.type === "relayHello" || message.type === "relayDraining" || message.type === "relayReady" || message.type === "relayUnavailable") {
      if (message.protocol !== relayProtocol || message.instanceId !== extensionInstance) return;
      if (message.type === "relayDraining") {
        if (!frame.checking || frame.drainingDeadline) return;
        frame.drainingDeadline = true; frame.relayAlive = true;
        armHandshakeDeadline(DRAIN_READY_DEADLINE_MS);
        return;
      }
      frame.relayAlive = true;
      if (message.type !== "relayHello") {
        frame.checking = false; relayTimers.cancel(frame.handshakeDeadline); frame.hookReady = message.type === "relayReady";
        frame.hookSeen ||= frame.hookReady;
      }
      if (!frame.obsolete) {
        if (message.type === "relayReady") { unavailable.delete(frame.tabId); transition(frame.tabId, "hooked"); }
        if (message.type === "relayUnavailable") { unavailable.add(frame.tabId); transition(frame.tabId, "hookUnavailable"); }
        attachFrame(frame); notifyControl();
      }
      return;
    }
    if (message.type === "pageState") {
      if (!frame.obsolete && frame.frameId === 0 && ["present", "navigating"].includes(message.state)) {
        setPageState(frame.tabId, message.state);

      }
      return;
    }
    if (message.type === "discovery") {
      if (!frame.relayAlive || frame.obsolete || pageState(frame.tabId) === "closed") return;
      if (!Number.isInteger(message.sourceCount) || message.sourceCount < 0 || message.sourceCount > 64 ||
          (message.callId != null && !validToken(message.callId))) return;
      frame.sourceCount = message.sourceCount;
      frame.callId = message.callId || undefined;
      refreshCall(frame.tabId); notifyControl();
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

    // Chrome closes this channel when a page enters BFCache. Consume the
    // callback error before the existing cleanup/loss handling below.
    void chrome.runtime.lastError;
    relayTimers.cancel(frame.handshakeDeadline);
    frames.delete(frame);
    if (frame.disabled) {
      // The unlisted tab leaves the inventory. No fabricated peer-close edge.
      if (![...frames].some(other => other.tabId === frame.tabId && !other.disabled && !other.obsolete))
        activeCalls.delete(frame.tabId);
    } else if (frame.frameId !== 0 && frame.callId && !frame.obsolete) refreshCall(frame.tabId);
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
      // Probe once on open. Change notifications read cached frame state.
      const fresh = scoped && message.fresh === true;
      if (fresh) await connectTabOnDemand(message.tabId);
      const result={...(scoped ? popupTabStatus(message.tabId) : status()),browserHealth:browserHealth(), transitions:history};
      if (scoped) {
        const tab = listed.get(message.tabId) || mainFrame(message.tabId)?.port.sender.tab ||
          (fresh && !result.starting ? await chrome.tabs.get(message.tabId).catch(() => null) : null);
        const site = lookup(tab?.url), frame = mainFrame(message.tabId), callId = activeCalls.get(message.tabId);
        result.site = siteKey(tab?.url);
        result.siteEnabled = !!site;
        result.builtin = !!site?.id;
        result.tabEvidence = {tabId:message.tabId, transport:{page:frame && relayReady(frame) ? "ready" : "unavailable"},
          callEvidence:{state:callId ? "active" : "inactive", reason:callId ? "activeCall" : "nonCall"},
          captureCapability:{kind:callId ? "separated" : "unknown", assurance:callId ? "observed" : "unknown"}};
        // Whole-tab Start is refused while any other recording runs; say so instead of offering it.
        result.otherCapture=!(sessions.has(message.tabId)||pendingStartFor(message.tabId))&&(sessions.size>0||pendingStarts.size>0);
        if (fresh) result.participants=await readParticipants(message.tabId);
      }
      return result;
    }
    if (offscreen) {
      const active = [...sessions.values()].find(s => s.mode === "tab");
      if (message.type === "warning" && active?.tabSourceId && typeof message.sourceTrackId === "string" && message.sourceTrackId !== active.tabSourceId) return {};
      // Offscreen errors and warnings belong to the whole-tab capture alone: with none running
      // (its Stop already retired it) they must never fall through to another recording.
      if ((message.type === "error" || message.type === "warning") && !active) return {};
      // Closing the tab also ends its captured track, and the close and the ended track can
      // arrive in either order. Once the tab is closed, nothing from its draining capture is a loss.
      if (active?.tabClosed && (message.type === "error" || message.type === "warning")) return {};
      // A capture already stopping (person, app, navigation) keeps its terminal reason: its
      // track ending while it drains is the expected end of that Stop, not a loss.
      if (message.type === "error" && active.stopping) return {};
      if (message.type === "error" && message.ended === true) {
        const closed = await tabClosing(active.tabId);
        if (active.tabClosed || active.stopping || sessions.get(active.tabId) !== active) return {};
        if (closed) { active.tabClosed = true; void stop(active, "tabClosed"); return {}; }
      }
      if ((message.type === "error" || message.type === "warning" && !message.transient) && active?.sourceOutcomes && active.tabSourceId) {
        await recordSources(active, [{sourceTrackId:active.tabSourceId,kind:"tab",label:"Tab audio",failed:true}]);
      }
      if (message.type === "warning" && active) { sourceWarning(active, message, "Tab audio lost samples during a recording stall."); return {}; }
      if (message.type === "error") { if (sessions.get(active.tabId) === active) failure(message.message, active, "frameError"); return {}; }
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
    if (message.type === "detectSite") { await changeSite(message.tabId, message.site, message.enabled); return {}; }
    if (message.type === "recordRequest") return {...await requestRecording(message.action, message.tabId), browserHealth:browserHealth()};
    if (message.type === "start") await start(message.mode, validTabId(message.tabId) ? message.tabId : null, popupStartOptions(message.mode));
    else if (message.type === "stop") await stopFromPopup(message);
    else throw new Error("Unknown control message.");
    return {...status(), browserHealth:browserHealth()};
  })().then(respond, error => respond({ error: error.message, code: error.code ?? error.resultCode, scope: error.scope, ...(error.retired === true ? {retired:true} : {}) }));
  return true;
});
chrome.tabs.onRemoved.addListener(id => {
  for (const done of [...(tabRemovalWaiters.get(id) ?? [])]) done(true);
  updateCall(id, undefined, "tabClosed");
  aliases.delete(id); documents.delete(id); unavailable.delete(id);
  const forget = () => { if (listed.delete(id)) persistInventory(); };
  if (inventoryLoaded) forget(); else void sitesReady.then(forget);
  clearRecordRequest(id);
  if (!sessions.has(id) && ![...frames].some(f => f.tabId === id)) { notifyControl(); return; }
  setPageState(id, "closed");
  for (const frame of frames) if (frame.tabId === id) { frame.sourceCount = 0; frame.heard = false; }
  const session = sessions.get(id);
  // A closed tab ends a whole-tab capture as an ordinary terminal Stop, never as a loss the app could fall back from.
  if (session?.mode === "tab") { session.tabClosed = true; void stop(session, "tabClosed"); }
  else if (session && !session.keepOnNavigation) failure("The meeting tab was closed. The recording so far was saved.", session, "tabClosed");
  if (session?.keepOnNavigation) for (const frame of [...session.frames]) {
    session.frames.delete(frame); frames.delete(frame); frame.obsolete = true; frame.finished?.();
  }
  if (session?.keepOnNavigation) armClosedWatchdog(session);
  notifyControl();
});
// D-1417: the popup's whole-tab click is an independent service capture, so the app shows
// its live spectrogram, only when the connected app opted in (whole-tab-service-v1) and
// therefore admits a popup start that answers no host ask. The microphone stays off: the
// tab's own audio only. With Zirmeto closed, or an app that did not opt in, it stays the
// direct native capture it always was (the standalone host records it itself).
function popupStartOptions(mode) {
  if (mode !== "tab" || !appControl.port || !appControl.wholeTab) return {};
  return { independent: true, microphone: false, captureLocal: false };
}
// D-1417: a whole-tab capture ends as pageGone when its tab's full URL changes, fragment
// included. This is independent of call identity (callAddress() drops the fragment, and
// an in-page call change forgets the call URL); only an identical-address reload keeps it.
function tabNavigated(id, url) {
  const session = sessions.get(id);
  if (session?.mode !== "tab" || typeof url !== "string" || url === session.address) return;
  session.address = url;
  void stop(session, "pageGone");
}
function replaceDocument(tabId, id, url) {
  const prior = documents.get(tabId);
  if (prior?.id === id) return;
  if (activeCalls.has(tabId)) updateCall(tabId, undefined,
    callAddress(prior?.url ?? listed.get(tabId)?.url) === callAddress(url) ? "reloaded" : "navigated");
  documents.set(tabId,{id,url});
  if (sessions.has(tabId)) setPageState(tabId,"navigating");
  for (const frame of frames) if (frame.tabId === tabId && frame.browserDocumentId !== id) frame.obsolete = true;
}
chrome.webNavigation.onCommitted.addListener(details => {
  if (details.frameId !== 0) {
    for (const frame of frames) if (frame.tabId === details.tabId && frame.frameId === details.frameId &&
        frame.browserDocumentId !== details.documentId && !frame.obsolete) {
      frame.obsolete = true;
      if (frame.callId) refreshCall(details.tabId);
      notifyControl();
    }
    if (["about:blank","about:srcdoc"].includes(details.url)) void connectTabOnDemand(details.tabId);
    return;
  }
  replaceDocument(details.tabId, details.documentId, details.url);
  notifyControl();
});
chrome.webNavigation.onHistoryStateUpdated?.addListener(async details => {
  if (details.frameId !== 0) return;
  await sitesReady;
  const prior = documents.get(details.tabId);
  if (prior?.id === details.documentId) prior.url = details.url;
  if (lookup(details.url) && ![...frames].some(frame => frame.tabId === details.tabId &&
      frame.browserDocumentId === details.documentId && relayReady(frame))) await connectTabOnDemand(details.tabId);
});
chrome.tabs.onUpdated.addListener((id, change, tab) => {
  if (change.url || change.title !== undefined || change.status === "complete") {
    const changed = () => {
      if (tab && rememberTab(tab)) { persistInventory(); notifyControl(); }
      else if (sessions.has(id) || activeCalls.has(id)) notifyControl();
    };
    if (inventoryLoaded) changed(); else void sitesReady.then(changed);
  }
  if (change.audible === true) void connectTabOnDemand(id);
  // A whole-tab page (a video site) has no relay to report it present after a reload, so the
  // browser's own load completion does. setPageState keeps "closed" sticky.
  if (change.status === "complete" && sessions.get(id)?.mode === "tab" && pageState(id) === "navigating") setPageState(id, "present");
  if (typeof change.url === "string") {
    if (identitiesHydrated) tabNavigated(id, change.url); else void recovery.then(() => tabNavigated(id, change.url));
  }
});

// --- Control plane & producers ---

function controlStatus(tabId = null) {
  const value = tabId === null ? status() : sessions.has(tabId) ? status(sessions.get(tabId)) : saved.get(tabId) || { recording: false, tabId, path: null, message: lastStatus.message };
  const packet = { type: "status", recording: value.recording, tabId: value.tabId ?? null,
    path: value.path ?? null, message: value.message, captureId: value.captureId, timelineOriginMs: value.timelineOriginMs, failedSources: value.failedSources, documentGeneration: value.documentGeneration,
    callGeneration: value.callGeneration, pageState: value.tabId == null ? undefined : value.pageState || pageState(value.tabId), tracks: value.tracks ?? 0, stopping: !!value.stopping };
  if (interrupted.length) packet.interrupted = interrupted;
  packet.sessions = [...sessions.values()].map(session => {
    const value = status(session);
    return { recording: true, tabId: session.tabId, mode: session.mode, path: session.path ?? null, captureId: session.token, timelineOriginMs: session.origin, tracks: session.tracks,
      stopping: session.stopping, message: value.message, pageState: pageState(session.tabId), failedSources: value.failedSources,
      documentGeneration: value.documentGeneration, callGeneration: session.callGeneration };
  });
  packet.browserHealth = browserHealth();
  return packet;
}
async function meetings({callsV2 = false} = {}) {
  const rows = [];
  const ids = new Set([...sessions.keys(), ...listed.keys(), ...[...frames].filter(frame => !frame.obsolete).map(frame => frame.tabId)]);
  for (const tabId of ids) {
    const current = [...frames].filter(frame => !frame.obsolete && frame.tabId === tabId);
    const tab = listed.get(tabId) || current[0]?.port.sender.tab || sessions.get(tabId)?.lastTab;
    if (!tab?.url || pageState(tabId) === "closed" && !sessions.has(tabId)) continue;
    const site = lookup(tab.url) || lookup(current[0]?.browserUrl);
    const sourceCount = Math.min(4096, current.reduce((sum, frame) => sum + frame.sourceCount, 0));
    if (!callsV2 && !sourceCount && !sessions.has(tabId)) continue;
    const callId = activeCalls.get(tabId);
    const hook = mainFrame(tabId)?.hookReady ? "ready" : unavailable.has(tabId) ? "unavailable" : "pending";
    rows.push({tabId,title:[...(tab.title || "Meeting")].slice(0,200).join(""),url:tab.url.slice(0,2048),sourceCount,
      heard:!!callId, sourceCountKnown:true, pageState:pageState(tabId),
      ...(callsV2 ? {hook, ...(site?.service ? {service:site.service} : {}), ...(callId ? {callId} : {})} :
        {documentGeneration:documentFor(tabId), callGeneration:callId || documentFor(tabId)})});
    if (rows.length === 100) break;
  }
  return {type:"meetings", meetings:rows};
}
// A popup Stop names the tab and capture it displayed; it never stops a different or newer recording.
async function stopFromPopup(message) {
  if (!Number.isSafeInteger(message.tabId)) return stop(); // Legacy untargeted Stop (fixtures).
  const session = sessions.get(message.tabId);
  if (!session && message.captureId === undefined) {
    const request = pendingStartRequest(message.tabId);
    if (request) { armStartDeadline(request, "user"); return request.settled; }
  }
  if (!session || (typeof message.captureId === "string" && session.token !== message.captureId)) throw refused("That recording already ended.", "gone");
  return stop(session);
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
    throw refused("That meeting tab does not need a reload.", "gone");
  }
  if (command.action === "start") {
    if (startBusy(command)) throw refused("A recording is already running. Stop it before starting another.", "busy");

    if (![...frames].some(frame => frame.tabId === command.tabId && relayReady(frame) && (appControl.callsV2 || frame.sourceCount > 0)))
      throw refused("No audio is available from that meeting yet.", "noSources");
    await start("tracks", command.tabId, { independent: command.independent === true,
      captureLocal: command.captureLocal, microphone: command.microphone, keepOnNavigation: command.keepOnNavigation, expectedCallGeneration: command.callGeneration, resumeCapture: command.resumeCapture, requestId: command.requestId, resumeIntent: intent });
  } else {
    if (!command.independent && firstSession() && firstSession().tabId !== command.tabId) throw refused("A recording is already running. Stop it before starting another.", "busy");
    const session = sessions.get(command.tabId);
    if (command.captureId !== undefined && session?.token !== command.captureId && !(intent.cancelledStart && !session))
      throw refused("That recording is no longer active.", "gone");
    if (session) await stop(session, command.reason);
    else {
      const request = cancelPendingStart(command);
      if (request) {
        await request.settled;
        // A legacy Stop lets startup finish within its grace period.
        if (request.session && sessions.get(command.tabId) === request.session) await stop(request.session, command.reason);
      }
    }
  }
  return controlStatus(command.independent ? command.tabId : null);
}
function cancelPendingStart(command) {
  const request = pendingStartRequest(command.tabId);
  if (command.captureId !== undefined && sessions.get(command.tabId)?.token !== command.captureId &&
      request?.resumeCapture?.captureId !== command.captureId) return;
  if (!request || (!command.independent && firstSession() && firstSession().tabId !== command.tabId)) return false;
  // Legacy Start still completes first when it finishes within the grace period.
  armStartDeadline(request, command.reason, command.independent === true);
  return request;
}
// Open popups hear about worker state changes instead of polling for them.
const popupPorts = new Set();
chrome.runtime.onConnect.addListener(port => {
  if (port.name !== "zirmeto-popup" || port.sender?.id !== chrome.runtime.id || port.sender.url !== chrome.runtime.getURL("popup.html")) return;
  popupPorts.add(port);
  port.onDisconnect.addListener(() => popupPorts.delete(port));
});
function notifyPopups() { for (const port of [...popupPorts]) { try { port.postMessage({type: "changed"}); } catch { popupPorts.delete(port); } } }
function notifyControl() { appControl.publish(); notifyPopups(); }
const controlCapabilities = ["independent-sessions-v1", "calls-v2", "whole-tab-service-v1", "page-state-v1", "multi-stream-v1", "resume-capture-v1", "heartbeat-v1", "tab-readiness-v1", "sender-me-v1", "popup-record-v1"];
const appControl = new AppControl({
  changed: () => { pruneRecordRequests(); notifyPopups(); },
  runtime: chrome.runtime, alarms: chrome.alarms, busy: startBusy, capabilities: controlCapabilities, identity: () => ({extensionVersion,extensionInstance,...companionDiagnostics}), cancelPending: cancelPendingStart,
  snapshot: async options => { await recovery; return [await meetings(options), controlStatus()]; },
  command: controlCommand,
  // D-1401: the reconnect churn budget outlives an evicted worker (Chrome clears it with the browser session).
  budgetStore: { load: async () => (await chrome.storage.session.get(budgetKey))[budgetKey],
                 save: value => chrome.storage.session.set({[budgetKey]: value}) }
});
void Promise.all([identityReady,diagnosticsReady,sitesReady]).then(() => {
  appControl.start();
});
