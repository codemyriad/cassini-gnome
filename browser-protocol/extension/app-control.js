// SPDX-License-Identifier: GPL-3.0-or-later
// Persistent app management, independent of the per-recording PCM connection.
export class AppControl {
  constructor({ runtime, alarms, snapshot, command, capabilities = [], identity = () => ({}), cancelPending = () => {}, connected = async () => {},
                later = (fn, ms) => setTimeout(fn, ms), cancel = id => clearTimeout(id), busy = () => false, signalSnapshot = null, signalFinalize = value => value,
               recordWaiting = () => {}, changed = () => {}, now = () => Date.now(), budgetStore = null, warn = message => console.warn(message) }) {
    Object.assign(this, { runtime, alarms, snapshot, command, capabilities, identity, cancelPending, connected, later, cancel, busy, signalSnapshot, signalFinalize, recordWaiting, changed, now, budgetStore, warn });
    // D-1401 churn budget (conformance/control/reconnect-budget-vectors.json): a host that
    // keeps going away must not be relaunched in a tight loop, even though each short-lived
    // connection's pings reset the ordinary retry delay. Persisted across worker restarts.
    this.budget = AppControl.budgetFresh();
    // With a store nothing may connect until the persisted budget is loaded: an alarm or
    // retry arriving during that read would otherwise launch inside an existing hold.
    this.budgetReady = !budgetStore;
    this.budgetLoading = null;
    this.port = null;
    this.resetSignals();
    this.ready = false;
    this.connecting = false;
    this.retry = null;
    this.delay = 1000;
    this.stopped = false;
    this.requests = new Map();
    this.completed = new Set();
    this.resumeIntents = new Map();
    this.tail = Promise.resolve();
    this.tabTails = new Map();
    // popup-record-v1: popup Start/Stop asks the app, which keeps owning policy.
    this.recordConfigured = false;
    this.recordRequests = new Map();
    this.recordSequence = 0;
    // Bumped whenever popup asks lose their footing (disconnect, reconnect,
    // revocation, close) so accepted-but-unreflected asks stop claiming progress.
    this.recordEpoch = 0;
    this.alarm = alarm => { if (alarm.name === 'cassini-app-control') this.resume(); };
  }
  static budgetFresh() { return { ends: [], strikes: 0, notBefore: 0 }; }
  static budgetLoad(value) {
    if (!value || typeof value !== 'object' || Array.isArray(value)) return AppControl.budgetFresh();
    const { ends, strikes, notBefore } = value;
    if (!Array.isArray(ends) || !ends.every(Number.isSafeInteger) || !Number.isSafeInteger(strikes) || strikes < 0 || !Number.isSafeInteger(notBefore))
      return AppControl.budgetFresh();
    return { ends: ends.slice(-AppControl.CHURN_LIMIT), strikes, notBefore };
  }
  // [state, hold in ms from now]; a backwards clock cannot stretch a hold past HOLD_MAX.
  static budgetCheck(state, now) {
    if (state.notBefore - now > AppControl.HOLD_MAX) state = { ...state, notBefore: now + AppControl.HOLD_MAX };
    return [state, Math.max(0, state.notBefore - now)];
  }
  static budgetEnded(state, now, lifetime) {
    const { CHURN_WINDOW, CHURN_LIMIT, HEALTHY_AFTER, HOLD_BASE, HOLD_MAX } = AppControl;
    if (lifetime >= HEALTHY_AFTER || (state.strikes && now - state.notBefore >= HEALTHY_AFTER)) state = AppControl.budgetFresh();
    if (lifetime >= HEALTHY_AFTER) return [state, 0];
    const ends = [...state.ends.filter(end => now - end >= 0 && now - end < CHURN_WINDOW), now];
    if (!state.strikes && ends.length < CHURN_LIMIT) return [{ ends, strikes: 0, notBefore: 0 }, 0];
    const strikes = state.strikes + 1, hold = Math.min(HOLD_BASE * 2 ** Math.min(strikes - 1, 16), HOLD_MAX);
    return [{ ends: ends.slice(-CHURN_LIMIT), strikes, notBefore: now + hold }, hold];
  }
  saveBudget() {
    const budget = this.budget;
    Promise.resolve().then(() => this.budgetStore?.save({ ...budget, ends: [...budget.ends] })).catch(() => {});
  }
  // Resolves once the persisted budget (if any) is in memory; read at most once per worker.
  loadBudget() {
    if (this.budgetReady) return Promise.resolve();
    return this.budgetLoading ??= Promise.resolve().then(() => this.budgetStore.load())
      .then(value => { this.budget = AppControl.budgetLoad(value); }, () => {})
      .then(() => { this.budgetReady = true; });
  }
  holdRemaining() {
    const [budget, hold] = AppControl.budgetCheck(this.budget, this.now());
    // A clamped deadline (backwards clock) is persisted, or the next worker reloads the
    // original far-future one and holds again from scratch.
    if (budget !== this.budget) { this.budget = budget; this.saveBudget(); }
    return hold;
  }
  ended(lifetime) {
    const [budget, hold] = AppControl.budgetEnded(this.budget, this.now(), lifetime);
    this.budget = budget;
    this.saveBudget();
    // One warning per episode, not one per reconnect.
    if (hold && budget.strikes === 1) this.warn(`Cassini: the app connection keeps closing; reconnecting at most every ${Math.round(hold / 1000)} s until it stays up.`);
    return hold;
  }
  // Connect now unless the churn budget is holding; then wait out the hold.
  resume() {
    if (this.stopped || this.port || !this.budgetReady) return;
    if (this.holdRemaining() > 0) this.reconnect();
    else this.connect();
  }
  start() {
    this.alarms.onAlarm.addListener(this.alarm);
    if (this.budgetReady) { this.resume(); return; }
    this.loadBudget().then(() => this.resume());
  }
  close() {
    this.stopped = true;
    this.resumeIntents.clear();
    this.failRecordRequests();
    this.cancel(this.retry);
    this.alarms.onAlarm.removeListener(this.alarm);
    this.alarms.clear('cassini-app-control').catch(() => {});
    const port = this.port; this.port = null; this.resetSignals(); this.ready = false; this.connecting = false;
    port?.disconnect();
  }
  reconnect() {
    if (this.stopped || this.retry !== null || !this.budgetReady) return;
    // Alarms also wake an idle MV3 worker after its short-lived timer disappears.
    this.alarms.create('cassini-app-control', { delayInMinutes: 1, periodInMinutes: 1 }).catch(() => {});
    this.retry = this.later(() => { this.retry = null; this.connect(); }, Math.max(this.delay, this.holdRemaining()));
    this.delay = Math.min(this.delay * 2, 30000);
  }
  send(port, message) {
    if (port !== this.port) return;
    try { port.postMessage(message); }
    catch { this.disconnected(port); }
  }
  disconnected(port) {
    if (port !== this.port) return;
    this.port = null;
    this.resetSignals();
    this.ready = false;
    this.connecting = false;
    this.changed(); // The popup shows app availability.
    const lifetime = this.now() - this.connectedAt;
    if (lifetime >= 30000) this.delay = 1000;
    this.ended(lifetime);
    try { port.disconnect(); } catch {}
    this.requests.clear(); this.completed.clear();
    this.resumeIntents.clear();
    this.failRecordRequests();
    this.reconnect();
  }
  connect() {
    if (this.stopped || this.port || !this.budgetReady) return;
    this.cancel(this.retry); this.retry = null;
    let port;
    try { port = this.runtime.connectNative('io.codemyriad.cassini.control'); }
    catch { this.ended(0); this.reconnect(); return; }
    this.port = port;
    this.resetSignals();
    this.ready = false;
    this.connecting = true;
    this.tabTails.clear();
    this.failRecordRequests();
    this.connectedAt = this.now();
    this.requests.clear(); this.completed.clear();
    port.onDisconnect.addListener(() => { void this.runtime.lastError; this.disconnected(port); });
    port.onMessage.addListener(message => this.receive(port, message));
    const hello = { type: 'hello', version: 1, ...this.identity() };
    if (this.capabilities.length) hello.capabilities = this.capabilities;
    this.send(port, hello);
    Promise.resolve().then(() => this.connected()).then(() => {
      if (port !== this.port) return;
      this.connecting = false;
      this.alarms.clear('cassini-app-control').catch(() => {});
      this.publish();
      this.changed();
    }).catch(() => {
      if (port !== this.port) return;
      this.connecting = false;
      this.publish();
    });
  }
  publishStatus(message) {
    // Lifecycle edges must not wait behind an asynchronous inventory refresh.
    const port = this.port;
    if (port && this.ready) this.send(port, message);
  }
  publish() {
    this.publishSignals();
    this.dirty = true;
    if (!this.port || this.connecting || this.publishing) return;
    this.publishing = (async () => {
      while (this.dirty && this.port && !this.connecting) {
        this.dirty = false;
        const port = this.port, epoch = this.signalEpoch;
        try {
          const messages = await this.snapshot({verified:this.verifiedConfigured});
          // A configure/revoke crossing an asynchronous inventory lookup must
          // not publish aliases belonging to the previous negotiated shape.
          if (epoch !== this.signalEpoch) { this.dirty = true; continue; }
          for (const message of messages) this.send(port, message);
          if (port === this.port) this.ready = true;
        }
        catch { /* A failed metadata refresh must never stop audio capture. */ }
      }
    })().finally(() => { this.publishing = null; if (this.dirty && this.port) this.publish(); });
  }
  resetSignals() {
    this.cancel(this.signalTimer);this.signalTimer=null;
    this.signalConnectionEpoch=(this.signalConnectionEpoch||0)+1;
    this.signalsConfigured = false;
    this.verifiedConfigured = false;
    this.signalEpoch = (this.signalEpoch || 0) + 1;
    this.signalSequence = 0;
    this.signalRun = null;
    this.signalDirty = false;
    this.lastSignals = null;
  }
  publishSignals() {
    if (!this.port || !this.signalsConfigured) return;
    this.signalDirty = true;
    if (this.connecting || this.signalRun) return;
    const run = this.signalRun = {startedAt:Date.now()};
    void (async () => {
      while (this.signalRun === run && this.signalDirty && this.port && this.signalsConfigured && !this.connecting) {
        this.signalDirty = false;
        const port = this.port, epoch = this.signalEpoch;
        try {
          let snapshot = await this.signalSnapshot({verified:this.verifiedConfigured,epoch:this.signalConnectionEpoch,configurationEpoch:this.signalEpoch});
          if (this.signalRun !== run || port !== this.port || epoch !== this.signalEpoch || !this.signalsConfigured) break;
          if (!snapshot) continue;
          snapshot=this.signalFinalize(snapshot,{verified:this.verifiedConfigured});
          if (!snapshot) continue;
          const serialized = JSON.stringify(snapshot);
          if (serialized === this.lastSignals && !this.verifiedConfigured) continue;
          this.lastSignals = serialized;
          this.send(port,{type:'callSignals',sequence:this.signalSequence++,...snapshot});
        } catch { /* Failed metadata is not an audio failure or a capture command. */ }
      }
    })().finally(() => {
      if (this.signalRun !== run) return;
      this.signalRun = null;
      if (this.signalDirty && this.signalsConfigured) this.publishSignals();
      else if (this.verifiedConfigured && this.port && this.signalTimer==null) this.signalTimer=this.later(()=>{
        this.signalTimer=null;this.publishSignals();
      },Math.max(0,500-(Date.now()-run.startedAt)));
    });
  }
  // What the popup can offer: the app must be connected, past its initial
  // snapshot, and have opted in to popup-record-v1 on this connection.
  recordAvailability() {
    if (!this.port || !this.ready) return 'disconnected';
    return this.recordConfigured ? 'available' : 'unsupported';
  }
  failRecordRequests() {
    this.recordConfigured = false;
    this.recordEpoch++;
    const pending = [...this.recordRequests.values()];
    this.recordRequests.clear();
    for (const request of pending) { this.cancel(request.timer); request.reject(request.lost()); }
  }
  recordUnavailable() {
    const unavailable = this.recordAvailability();
    if (unavailable === 'disconnected') return Object.assign(new Error('Cassini is not connected. Open Cassini, then try again.'), { code: 'appUnavailable' });
    if (unavailable === 'unsupported') return Object.assign(new Error('This version of Cassini cannot start or stop recordings from the browser. Use the Cassini app.'), { code: 'unsupported' });
    return null;
  }
  // Waits until every inventory/status change notified so far has been sent on
  // this connection, so an ask never overtakes the snapshot that introduces its
  // tab, callGeneration or captureId. Stops as soon as `live()` turns false; the
  // caller's deadline, not this loop, bounds a stalled or constantly busy page.
  async flushPublication(live = () => true) {
    while (live() && this.port && !this.connecting && (this.dirty || this.publishing)) {
      if (!this.publishing) this.publish();
      await this.publishing;
    }
  }
  // Sends one popup ask and resolves with the app's correlated answer. The app
  // performs any recording through its own ordinary control command. The ask is
  // registered (deadline and disconnect/revocation cancellation armed) before
  // pending publication is flushed; `build` then runs synchronously, so the ask
  // carries the same state the app was just told about. It may throw a refusal.
  requestRecording(build, timeoutMs = 10000) {
    const unavailable = this.recordUnavailable();
    if (unavailable) return Promise.reject(unavailable);
    const port = this.port, epoch = this.recordEpoch;
    const requestId = `popup-${this.connectedAt}-${++this.recordSequence}`;
    let request;
    const answer = new Promise((resolve, reject) => {
      request = { resolve, reject,
        lost: () => Object.assign(new Error('Cassini disconnected before answering. Check the Cassini app.'), { code: 'appUnavailable' }) };
    });
    const live = () => this.recordRequests.get(requestId) === request;
    const fail = error => {
      if (!live()) return;
      this.recordRequests.delete(requestId);
      this.cancel(request.timer);
      request.reject(error);
    };
    request.timer = this.later(() => fail(Object.assign(new Error('Cassini did not answer in time. Check the Cassini app.'), { code: 'timeout' })), timeoutMs);
    this.recordRequests.set(requestId, request);
    this.recordWaiting(requestId);
    void (async () => {
      await this.flushPublication(live);
      // Timed out, disconnected or revoked meanwhile: the ask is never sent.
      if (!live()) return;
      if (port !== this.port || epoch !== this.recordEpoch) return fail(request.lost());
      const refused = this.recordUnavailable();
      if (refused) return fail(refused);
      const body = typeof build === 'function' ? build() : build;
      this.send(port, { type: 'recordRequest', requestId, ...body });
    })().catch(fail);
    return answer;
  }
  static utf8ByteLength(value) {
    let bytes = 0;
    for (const ch of value) {
      const code = ch.codePointAt(0);
      bytes += code <= 127 ? 1 : code <= 2047 ? 2 : code <= 65535 ? 3 : 4;
    }
    return bytes;
  }
  static validTabId(value) {
    return Number.isSafeInteger(value) && value >= 0;
  }
  receive(port, message) {
    if (port !== this.port) return;
    switch (message?.type) {
      case 'recordRequests': this.handleRecordRequests(port, message); return;
      case 'recordRequestResult': this.handleRecordRequestResult(message); return;
      case 'configure': this.handleConfigure(port, message); return;
      case 'ping': this.handlePing(port, message); return;
      case 'command': this.handleCommand(port, message); return;
    }
  }
  handleRecordRequests(port, message) {
    if (typeof message.enabled !== 'boolean' || Object.keys(message).some(key => !['type','enabled'].includes(key))) return;
    const enabled = message.enabled && this.capabilities.includes('popup-record-v1');
    if (!enabled) this.failRecordRequests();
    this.recordConfigured = enabled;
    this.send(port, { type: 'recordRequestsConfigured', enabled });
    this.changed();
  }
  handleRecordRequestResult(message) {
    const request = typeof message.requestId === 'string' ? this.recordRequests.get(message.requestId) : undefined;
    if (!request || typeof message.ok !== 'boolean') return;
    this.recordRequests.delete(message.requestId);
    this.cancel(request.timer);
    if (message.ok) request.resolve({ ok: true });
    else request.resolve({ ok: false,
      error: typeof message.error === 'string' && message.error ? [...message.error].slice(0, 2000).join('') : 'Cassini could not do that. Check the Cassini app.',
      ...(typeof message.code === 'string' && /^[A-Za-z]{1,32}$/.test(message.code) ? { code: message.code } : {}) });
  }
  handleConfigure(port, message) {
    const values = message.capabilities;
    if (!Array.isArray(values) || values.length > 2 || new Set(values).size !== values.length ||
        values.some(value => !['call-signals-v1','verified-auto-admission-v1'].includes(value)) ||
        (values.includes('verified-auto-admission-v1') && !values.includes('call-signals-v1')) ||
        Object.keys(message).some(key => !['type','capabilities'].includes(key))) return;
    this.cancel(this.signalTimer); this.signalTimer = null;
    this.signalEpoch++;
    this.signalRun = null;
    this.lastSignals = null;
    this.signalsConfigured = values.includes('call-signals-v1') && this.capabilities.includes('call-signals-v1') && typeof this.signalSnapshot === 'function';
    this.verifiedConfigured = this.signalsConfigured && values.includes('verified-auto-admission-v1') && this.capabilities.includes('verified-auto-admission-v1');
    this.signalDirty = false;
    this.send(port,{type:'configured',capabilities:this.signalsConfigured ? ['call-signals-v1',...(this.verifiedConfigured ? ['verified-auto-admission-v1'] : [])] : []});
    this.publish();
  }
  // heartbeat-v1: answer at once, never through the command queues (a Stop
  // flush can legitimately hold them longer than the app's loss deadline).
  // A pong is only ever a reply; the extension sends no unsolicited types.
  handlePing(port, message) {
    if (!this.capabilities.includes('heartbeat-v1') || !Number.isSafeInteger(message.seq) || message.seq < 0) return;
    this.delay = 1000;
    this.send(port, { type: 'pong', seq: message.seq });
  }
  handleCommand(port, message) {
    this.delay = 1000;
    const id = message.requestId;
    if (!(typeof id === 'string' && id.length > 0 && [...id].length <= 128)
        && !(Number.isSafeInteger(id) && id >= 0)) return;
    const key = JSON.stringify(id);
    let result = this.requests.get(key);
    if (!result) {
      if (this.requests.size >= 128 && this.completed.size) {
        const oldest = this.completed.values().next().value;
        this.completed.delete(oldest); this.requests.delete(oldest);
      }
      if (this.requests.size >= 128) {
        // Never evict an in-flight command and accidentally execute its retry twice.
        // D58 #11: a Start for a busy tab says so even when the table is full.
        this.send(port, this.busy(message)
          ? { type: 'result', requestId: id, ok: false, error: 'A recording is already running. Stop it before starting another.', code: 'busy' }
          : { type: 'result', requestId: id, ok: false, error: 'Cassini has received too many commands. Reconnect and try again.', code: 'limit' });
        return;
      }
      const resume = message.resumeCapture;
      const validResume = resume === undefined || this.capabilities.includes('resume-capture-v1') &&
        message.action === 'start' && message.independent === true && resume !== null && typeof resume === 'object' &&
        typeof resume.captureId === 'string' && resume.captureId.length > 0 &&
        AppControl.utf8ByteLength(resume.captureId) <= 128 &&
        Number.isSafeInteger(resume.timelineOriginMs) && resume.timelineOriginMs >= 0 && resume.timelineOriginMs <= 253402300799000 &&
        typeof message.callGeneration === 'string' && message.callGeneration.length > 0;
      const validOptions = validResume && ['independent', 'captureLocal', 'microphone', 'keepOnNavigation'].every(key => message[key] === undefined || typeof message[key] === 'boolean')
        && (message.keepOnNavigation !== true || (message.action === 'start' && message.independent === true))
        && (message.callGeneration === undefined || (message.action === 'start' && typeof message.callGeneration === 'string' && message.callGeneration.length > 0 && message.callGeneration.length <= 200))
        && (message.captureId === undefined || (message.action === 'stop' && typeof message.captureId === 'string' && message.captureId.length > 0 &&
            AppControl.utf8ByteLength(message.captureId) <= 200))
        && (message.reason === undefined || (message.action === 'stop' &&
            ['user', 'callEnded', 'tabClosed', 'pageGone', 'disk', 'error', 'appQuit'].includes(message.reason)));
      const intent = { message, cancelled: false, cancelledResume: false };
      if (validOptions && resume !== undefined) this.resumeIntents.set(key, intent);
      if (message.independent === true && message.action === 'stop' && AppControl.validTabId(message.tabId) && validOptions) {
        for (const pending of this.resumeIntents.values()) {
          if (pending.message.tabId === message.tabId && (message.captureId === undefined || message.captureId === pending.message.resumeCapture.captureId)) {
            pending.cancelled = true;
            intent.cancelledResume = true;
          }
        }
        this.cancelPending(message);
      }
      // D58: `resultCode` carries the open result `code` (SPEC-CONTROL "Result
      // codes"). A Start this app cancelled itself is not classified.
      const invalid = message => Object.assign(new Error(message), { resultCode: 'invalid' });
      const execute = async () => {
        if (port !== this.port) return null;
        try {
          // D58 #11: `busy` wins over every other refusal of a Start for that tab.
          if (this.busy(message)) throw Object.assign(new Error('A recording is already running. Stop it before starting another.'), { resultCode: 'busy' });
          if ((!['start', 'stop'].includes(message.action) && !(message.action === 'reloadTab' && this.capabilities.includes('tab-readiness-v1'))) || !AppControl.validTabId(message.tabId))
            throw invalid('Choose a meeting to record.');
          if (message.action === 'start' && message.mode !== 'tracks')
            throw invalid('To record the whole tab, click Record the whole tab in the browser.');
          if (!validOptions) throw invalid('Choose a meeting to record.');
          if (intent.cancelled) throw new Error('Recording could not start.');
          const status = await this.command(message, intent);
          return { type: 'result', requestId: id, ok: true, status };
        } catch (error) {
          const result = { type: 'result', requestId: id, ok: false, error: String(error.message || error).slice(0, 2000) };
          if (typeof error?.resultCode === 'string' && /^[A-Za-z]{1,32}$/.test(error.resultCode)) result.code = error.resultCode;
          return result;
        }
      };
      // Independent tabs must not wait on another tab's lookup, audio host or
      // flush. Same-tab commands remain ordered; a legacy command is a global
      // barrier, preserving the original single-slot arrival-order behavior.
      const independent = message.independent === true && AppControl.validTabId(message.tabId) && validOptions;
      const predecessors = independent
        ? [this.tail, this.tabTails.get(message.tabId)]
        : [this.tail, ...this.tabTails.values()];
      result = Promise.all(predecessors).then(execute, execute);
      const tail = result.catch(() => {});
      if (independent) {
        this.tabTails.set(message.tabId, tail);
        tail.then(() => { if (this.tabTails.get(message.tabId) === tail) this.tabTails.delete(message.tabId); });
      } else this.tail = tail;
      this.requests.set(key, result);
      result.finally(() => { if (this.resumeIntents.get(key) === intent) this.resumeIntents.delete(key); });
      result.then(() => { if (port === this.port && this.requests.get(key) === result) this.completed.add(key); });
    }
    result.then(value => { if (value) this.send(port, value); });
  }
}
// D-1401 budget constants: conformance/control/reconnect-budget-vectors.json.
Object.assign(AppControl, { CHURN_WINDOW: 60000, CHURN_LIMIT: 3, HEALTHY_AFTER: 60000, HOLD_BASE: 30000, HOLD_MAX: 300000 });
