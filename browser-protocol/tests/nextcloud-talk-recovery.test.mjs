import assert from 'node:assert/strict';
import test from 'node:test';
import {
  RecoveryError,
  classifyFailure,
  observeActiveContinuity,
  observeSilenceWithdrawal,
  sanitizeFailureDetails,
} from './support/nextcloud-talk-recovery-helpers.mjs';

function makeFakeClock(startMs = 100000) {
  let currentMs = startMs;
  let nextId = 1;
  const timers = new Map();
  return {
    now: () => currentMs,
    setTimer(fn, ms) {
      const id = nextId++;
      timers.set(id, {at: currentMs + ms, fn});
      return id;
    },
    clearTimer(id) {
      timers.delete(id);
    },
    advance(ms) {
      const target = currentMs + ms;
      while (true) {
        let earliestId = null;
        let earliest = null;
        for (const [id, entry] of timers.entries()) {
          if (entry.at <= target && (!earliest || entry.at < earliest.at)) {
            earliest = entry;
            earliestId = id;
          }
        }
        if (!earliest) break;
        timers.delete(earliestId);
        currentMs = earliest.at;
        earliest.fn();
      }
      currentMs = target;
    },
    activeTimerCount: () => timers.size,
  };
}

function makeAlias() {
  const tables = new Map();
  return (kind, value) => {
    if (value == null || value === '') return null;
    let table = tables.get(kind);
    if (!table) { table = new Map(); tables.set(kind, table); }
    if (!table.has(value)) table.set(value, `${kind}-${table.size + 1}`);
    return table.get(value);
  };
}

function makeSignal(sequence, {tabId = 7, state = 'active', reason = 'activeCall', docGen = 'raw-doc-secret', callGen = 'raw-call-secret', omitTab = false} = {}) {
  return {
    type: 'callSignals',
    sequence,
    tabs: omitTab ? [] : [{
      tabId,
      documentGeneration: docGen,
      sourceDocumentGeneration: 'raw-srcdoc-secret',
      remoteAudio: 'separated',
      callEvidence: {
        state,
        reason,
        adapter: {version: '1'},
        callGeneration: callGen,
      },
    }],
  };
}

test('classifyFailure strips filesystem paths, URLs, page text, and assertion values', () => {
  const fsError = Object.assign(
    new Error("ENOENT: no such file or directory, open '/home/alice/private/recordings/session.json'"),
    {code: 'ENOENT', path: '/home/alice/private/recordings/session.json', syscall: 'open'},
  );
  const fsDiv = classifyFailure(fsError, {phase: 'verified', tMs: 1234.6});
  assert.deepEqual(fsDiv, {phase: 'verified', tMs: 1235, code: 'io_error', errno: 'ENOENT'});
  const fsJson = JSON.stringify(fsDiv);
  assert.equal(fsJson.includes('/home/alice'), false);
  assert.equal(fsJson.includes('session.json'), false);

  const pwTimeout = new Error(
    'locator.click: Timeout 15000ms exceeded.\nCall log:\n  - waiting for https://talk.example.invalid/call/secret-room-42 "Private Board Meeting"',
  );
  pwTimeout.name = 'TimeoutError';
  const pwTimeoutDiv = classifyFailure(pwTimeout, {phase: 'localMute', tMs: 5000});
  assert.deepEqual(pwTimeoutDiv, {phase: 'localMute', tMs: 5000, code: 'playwright_timeout'});
  assert.equal(JSON.stringify(pwTimeoutDiv).includes('talk.example.invalid'), false);
  assert.equal(JSON.stringify(pwTimeoutDiv).includes('Private Board Meeting'), false);

  const pwNavError = new Error('page.goto: net::ERR_CONNECTION_REFUSED at https://127.0.0.1:8443/index.php/call/secret99');
  const pwNavDiv = classifyFailure(pwNavError, {phase: 'navigation', tMs: 9000});
  assert.deepEqual(pwNavDiv, {phase: 'navigation', tMs: 9000, code: 'unexpected_error', errorName: 'Error'});
  assert.equal(JSON.stringify(pwNavDiv).includes('secret99'), false);

  let assertErr;
  try {
    assert.equal('/tmp/secret/path', 'https://talk.example.invalid/room', 'raw leak message');
  } catch (err) {
    assertErr = err;
  }
  const assertDiv = classifyFailure(assertErr, {phase: 'manualAfterStop', tMs: 42000});
  assert.deepEqual(assertDiv, {phase: 'manualAfterStop', tMs: 42000, code: 'assertion_failed', operator: 'strictEqual'});
  const assertJson = JSON.stringify(assertDiv);
  assert.equal(assertJson.includes('/tmp/secret'), false);
  assert.equal(assertJson.includes('talk.example.invalid'), false);
  assert.equal(assertJson.includes('raw leak message'), false);

  const thrownStringDiv = classifyFailure('https://secret.invalid/token /etc/passwd', {phase: 'bogusPhase', tMs: Number.NaN});
  assert.deepEqual(thrownStringDiv, {phase: 'unknown', tMs: null, code: 'unexpected_error'});
  assert.equal(JSON.stringify(thrownStringDiv).includes('secret.invalid'), false);
});

test('sanitizeFailureDetails keeps only allowlisted fields and drops raw strings', () => {
  const sanitized = sanitizeFailureDetails({
    waitKey: 'verified_active_after_unmute',
    state: 'unknown',
    reason: 'unverified',
    docAlias: 'doc-1',
    callAlias: 'raw-unaliased-secret',
    callElapsedMs: 45123.7,
    cohortQualified: false,
    message: '/tmp/must-not-appear',
    url: 'https://talk.example.invalid/call/abc',
    extra: 'drop-me',
  });
  assert.deepEqual(sanitized, {
    waitKey: 'verified_active_after_unmute',
    state: 'unknown',
    reason: 'unverified',
    docAlias: 'doc-1',
    callElapsedMs: 45124,
    cohortQualified: false,
  });

  const unsafeReason = sanitizeFailureDetails({reason: 'https://bad.invalid/path'});
  assert.equal(unsafeReason, null);
});

test('observeActiveContinuity rejects intervening unknown publications even when followed by active', async () => {
  const clock = makeFakeClock(10000);
  const alias = makeAlias();
  const events = [makeSignal(1)];
  const listeners = new Set();
  const emit = event => {
    events.push(event);
    for (const fn of [...listeners]) fn();
  };

  const promise = observeActiveContinuity({
    events,
    startIndex: events.length,
    subscribe: fn => { listeners.add(fn); return () => listeners.delete(fn); },
    targetTabId: 7,
    expectedCallGen: 'raw-call-secret',
    expectedDocGen: 'raw-doc-secret',
    callStartMs: clock.now(),
    incidentWindowMs: 125000,
    renewalDeadlineMs: 15000,
    summarizeSignal: e => ({state: e.tabs[0]?.callEvidence?.state ?? null, sequence: e.sequence}),
    alias,
    now: clock.now,
    setTimer: clock.setTimer,
    clearTimer: clock.clearTimer,
  });

  clock.advance(500);
  emit(makeSignal(2, {state: 'active'}));
  clock.advance(500);
  // Push two intervening unknown publications and an active recovery in the same tick.
  events.push(
    makeSignal(3, {state: 'unknown', reason: 'unverified'}),
    makeSignal(4, {state: 'unknown', reason: 'unverified'}),
    makeSignal(5, {state: 'active'}),
  );
  for (const fn of [...listeners]) fn();

  await assert.rejects(promise, error => {
    assert.ok(error instanceof RecoveryError);
    assert.equal(error.recoveryCode, 'unexpected_withdrawal');
    const div = classifyFailure(error, {phase: 'longWindow', tMs: 1000});
    assert.equal(div.code, 'unexpected_withdrawal');
    assert.equal(div.details.state, 'unknown');
    assert.equal(div.details.reason, 'unverified');
    assert.equal(div.details.sequence, 3);
    assert.equal(JSON.stringify(div).includes('raw-call-secret'), false);
    assert.equal(JSON.stringify(div).includes('raw-doc-secret'), false);
    return true;
  });
  assert.equal(clock.activeTimerCount(), 0);
  assert.equal(listeners.size, 0);
});

test('observeActiveContinuity rejects publication stalls when cached active is never renewed', async () => {
  const clock = makeFakeClock(20000);
  const alias = makeAlias();
  const events = [makeSignal(1)];
  const listeners = new Set();

  const promise = observeActiveContinuity({
    events,
    startIndex: events.length,
    subscribe: fn => { listeners.add(fn); return () => listeners.delete(fn); },
    targetTabId: 7,
    expectedCallGen: 'raw-call-secret',
    expectedDocGen: 'raw-doc-secret',
    callStartMs: clock.now(),
    incidentWindowMs: 125000,
    renewalDeadlineMs: 15000,
    summarizeSignal: e => ({state: e.tabs[0]?.callEvidence?.state ?? null, sequence: e.sequence}),
    alias,
    now: clock.now,
    setTimer: clock.setTimer,
    clearTimer: clock.clearTimer,
  });

  // One renewal arrives at +1s, then publications stall for 15s.
  clock.advance(1000);
  events.push(makeSignal(2, {state: 'active'}));
  for (const fn of [...listeners]) fn();

  clock.advance(14999);
  assert.equal(clock.activeTimerCount(), 1);
  clock.advance(1);

  await assert.rejects(promise, error => {
    assert.ok(error instanceof RecoveryError);
    assert.equal(error.recoveryCode, 'renewal_stall');
    const div = classifyFailure(error, {phase: 'longWindow', tMs: 16000});
    assert.equal(div.code, 'renewal_stall');
    assert.equal(div.details.deadlineMs, 15000);
    assert.equal(div.details.gapMs, 15000);
    assert.equal(div.details.renewalCount, 1);
    return true;
  });
  assert.equal(clock.activeTimerCount(), 0);
  assert.equal(listeners.size, 0);
});

test('observeActiveContinuity rejects generation changes and missing target tab', async () => {
  for (const kind of ['generation', 'missing']) {
    const clock = makeFakeClock(30000);
    const alias = makeAlias();
    const events = [];
    const listeners = new Set();

    const promise = observeActiveContinuity({
      events,
      startIndex: 0,
      subscribe: fn => { listeners.add(fn); return () => listeners.delete(fn); },
      targetTabId: 7,
      expectedCallGen: 'raw-call-1',
      expectedDocGen: 'raw-doc-1',
      callStartMs: clock.now(),
      incidentWindowMs: 125000,
      renewalDeadlineMs: 15000,
      summarizeSignal: e => ({state: e.tabs[0]?.callEvidence?.state ?? null, sequence: e.sequence}),
      alias,
      now: clock.now,
      setTimer: clock.setTimer,
      clearTimer: clock.clearTimer,
    });

    clock.advance(1000);
    events.push(kind === 'generation'
      ? makeSignal(1, {state: 'active', docGen: 'raw-doc-1', callGen: 'raw-call-2'})
      : makeSignal(1, {omitTab: true}));
    for (const fn of [...listeners]) fn();

    await assert.rejects(promise, error => {
      assert.ok(error instanceof RecoveryError);
      assert.equal(error.recoveryCode, kind === 'generation' ? 'generation_changed' : 'signal_missing_tab');
      const div = classifyFailure(error, {phase: 'longWindow', tMs: 1000});
      assert.equal(JSON.stringify(div).includes('raw-call-'), false);
      assert.equal(JSON.stringify(div).includes('raw-doc-'), false);
      return true;
    });
  }
});

test('observeActiveContinuity passes when continuous active renewals span the full incident window', async () => {
  const clock = makeFakeClock(50000);
  const alias = makeAlias();
  const events = [];
  const listeners = new Set();
  const emit = event => {
    events.push(event);
    for (const fn of [...listeners]) fn();
  };

  const promise = observeActiveContinuity({
    events,
    startIndex: 0,
    subscribe: fn => { listeners.add(fn); return () => listeners.delete(fn); },
    targetTabId: 7,
    expectedCallGen: 'raw-call-1',
    expectedDocGen: 'raw-doc-1',
    callStartMs: clock.now(),
    incidentWindowMs: 125000,
    renewalDeadlineMs: 15000,
    summarizeSignal: e => ({state: e.tabs[0]?.callEvidence?.state ?? null, sequence: e.sequence}),
    alias,
    now: clock.now,
    setTimer: clock.setTimer,
    clearTimer: clock.clearTimer,
  });

  // Deliver 125 renewals at 1s intervals (each well within the 15s failure-only deadline).
  for (let seq = 1; seq <= 125; seq++) {
    clock.advance(1000);
    emit(makeSignal(seq, {state: 'active', docGen: 'raw-doc-1', callGen: 'raw-call-1'}));
  }

  const result = await promise;
  assert.equal(result.callDurationMs, 125000);
  assert.equal(result.observedSignals, 125);
  assert.equal(result.renewalCount, 125);
  assert.equal(result.maxRenewalGapMs, 1000);
  assert.equal(result.withdrawalCount, 0);
  assert.equal(result.generationChangeCount, 0);
  assert.equal(result.stallCount, 0);
  assert.equal(result.anyWithdrawal, false);
  assert.equal(result.finalSignal.sequence, 125);
  assert.equal(clock.activeTimerCount(), 0);
  assert.equal(listeners.size, 0);
});

function startSilenceGate(clock, events, listeners, overrides = {}) {
  return observeSilenceWithdrawal({
    events,
    startIndex: events.length,
    subscribe: fn => { listeners.add(fn); return () => listeners.delete(fn); },
    targetTabId: 7,
    expectedCallGen: 'raw-call-secret',
    expectedDocGen: 'raw-doc-secret',
    silenceStartMs: clock.now(),
    withdrawalDeadlineMs: 40000,
    renewalDeadlineMs: 15000,
    summarizeSignal: e => ({state: e.tabs[0]?.callEvidence?.state ?? null, sequence: e.sequence}),
    alias: makeAlias(),
    now: clock.now,
    setTimer: clock.setTimer,
    clearTimer: clock.clearTimer,
    ...overrides,
  });
}

function emitter(events, listeners) {
  return (...batch) => {
    events.push(...batch);
    for (const fn of [...listeners]) fn();
  };
}

test('observeSilenceWithdrawal passes on held active renewals followed by a fresh unknown withdrawal', async () => {
  const clock = makeFakeClock(60000);
  const events = [makeSignal(1)];
  const listeners = new Set();
  const emit = emitter(events, listeners);
  const promise = startSilenceGate(clock, events, listeners);

  // The received-media hold renews active every 1.5 s for 30 s, then the producer withdraws.
  let seq = 2;
  for (let t = 1500; t <= 30000; t += 1500) {
    clock.advance(1500);
    emit(makeSignal(seq++));
  }
  clock.advance(2500);
  emit(makeSignal(seq, {state: 'unknown', reason: 'unverified', callGen: null}));

  const result = await promise;
  assert.equal(result.withdrawalMs, 32500);
  assert.equal(result.renewalCount, 20);
  assert.equal(result.observedSignals, 21);
  assert.equal(result.maxRenewalGapMs, 1500);
  assert.equal(result.withdrawal, events.at(-1));
  assert.equal(result.withdrawalSignal.state, 'unknown');
  assert.equal(clock.activeTimerCount(), 0);
  assert.equal(listeners.size, 0);
});

test('observeSilenceWithdrawal never accepts a pre-silence signal and fails when publication stalls', async () => {
  const clock = makeFakeClock(70000);
  // A withdrawn signal published before the mute must not satisfy the gate.
  const events = [makeSignal(1, {state: 'unknown', reason: 'unverified'})];
  const listeners = new Set();
  const promise = startSilenceGate(clock, events, listeners);

  clock.advance(14999);
  assert.equal(clock.activeTimerCount(), 2);
  clock.advance(1);
  await assert.rejects(promise, error => {
    assert.equal(error.recoveryCode, 'renewal_stall');
    const div = classifyFailure(error, {phase: 'sustainedSilence', tMs: 15000});
    assert.equal(div.phase, 'sustainedSilence');
    assert.equal(div.details.gapMs, 15000);
    assert.equal(div.details.renewalCount, 0);
    assert.equal(div.details.observedEvents, 0);
    assert.equal(div.details.silenceElapsedMs, 15000);
    return true;
  });
  assert.equal(clock.activeTimerCount(), 0);
  assert.equal(listeners.size, 0);
});

test('observeSilenceWithdrawal fails when active outlives the received-media hold', async () => {
  const clock = makeFakeClock(80000);
  const events = [];
  const listeners = new Set();
  const emit = emitter(events, listeners);
  const promise = startSilenceGate(clock, events, listeners);

  for (let seq = 1; seq <= 40; seq++) {
    clock.advance(1000);
    if (seq < 40) emit(makeSignal(seq));
  }
  await assert.rejects(promise, error => {
    assert.equal(error.recoveryCode, 'silence_withdrawal_missing');
    const div = classifyFailure(error, {phase: 'sustainedSilence', tMs: 40000});
    assert.equal(div.details.deadlineMs, 40000);
    assert.equal(div.details.renewalCount, 39);
    assert.equal(div.details.silenceElapsedMs, 40000);
    return true;
  });
  assert.equal(clock.activeTimerCount(), 0);
  assert.equal(listeners.size, 0);
});

test('observeSilenceWithdrawal rejects withdrawal without a held renewal, wrong states and identity changes', async () => {
  const cases = [
    ['silence_not_held', [makeSignal(1, {state: 'unknown', reason: 'unverified'})]],
    ['unexpected_state', [makeSignal(1), makeSignal(2, {state: 'inactive', reason: 'ended'})]],
    ['unexpected_state', [makeSignal(1), makeSignal(2, {state: 'unknown', reason: 'evidenceConflict'})]],
    ['signal_missing_tab', [makeSignal(1), makeSignal(2, {omitTab: true})]],
    ['generation_changed', [makeSignal(1, {callGen: 'raw-call-other'})]],
    ['generation_changed', [makeSignal(1), makeSignal(2, {state: 'unknown', reason: 'unverified', docGen: 'raw-doc-other'})]],
  ];
  for (const [code, batch] of cases) {
    const clock = makeFakeClock(90000);
    const events = [];
    const listeners = new Set();
    const emit = emitter(events, listeners);
    const promise = startSilenceGate(clock, events, listeners);
    clock.advance(1000);
    emit(...batch);
    await assert.rejects(promise, error => {
      assert.equal(error.recoveryCode, code);
      const div = classifyFailure(error, {phase: 'sustainedSilence', tMs: 1000});
      assert.equal(div.code, code);
      assert.equal(JSON.stringify(div).includes('raw-'), false);
      return true;
    });
    assert.equal(clock.activeTimerCount(), 0);
    assert.equal(listeners.size, 0);
  }
});

test('observeSilenceWithdrawal never counts signals from while peers were still being muted', async () => {
  // Reproduces the review case: active while the four mutes run, then unknown right
  // after the last mute. Those active signals came while some peers still sent audio,
  // so they are not held renewals and the gate must fail with silence_not_held.
  const clock = makeFakeClock(110000);
  const events = [makeSignal(1)];
  const muteStartIndex = events.length;
  events.push(makeSignal(2), {type: 'meetings', meetings: []}, makeSignal(3));
  const listeners = new Set();
  const emit = emitter(events, listeners);
  const promise = startSilenceGate(clock, events, listeners, {muteStartIndex});
  clock.advance(200);
  emit(makeSignal(4, {state: 'unknown', reason: 'unverified', callGen: null}));
  await assert.rejects(promise, error => {
    assert.equal(error.recoveryCode, 'silence_not_held');
    const div = classifyFailure(error, {phase: 'sustainedSilence', tMs: 200});
    assert.equal(div.details.renewalCount, 0);
    assert.equal(div.details.observedEvents, 1);
    return true;
  });
  assert.equal(clock.activeTimerCount(), 0);
  assert.equal(listeners.size, 0);

  // The same mute-window signals followed by a real held renewal pass, and are reported apart.
  const heldClock = makeFakeClock(120000);
  const heldEvents = [makeSignal(1)];
  heldEvents.push(makeSignal(2), makeSignal(3));
  const heldListeners = new Set();
  const heldEmit = emitter(heldEvents, heldListeners);
  const held = startSilenceGate(heldClock, heldEvents, heldListeners, {muteStartIndex: 1});
  let seq = 4;
  for (let t = 1500; t <= 30000; t += 1500) {
    heldClock.advance(1500);
    heldEmit(makeSignal(seq++));
  }
  heldClock.advance(2000);
  heldEmit(makeSignal(seq, {state: 'unknown', reason: 'unverified', callGen: null}));
  const result = await held;
  assert.equal(result.muteSignals, 2);
  assert.equal(result.renewalCount, 20);
  assert.equal(result.observedSignals, 21);
  assert.equal(result.withdrawalMs, 32000);
  assert.equal(heldClock.activeTimerCount(), 0);
});

test('observeSilenceWithdrawal rejects a withdrawal or a different call while peers were being muted', async () => {
  const cases = [
    ['unexpected_withdrawal', makeSignal(2, {state: 'unknown', reason: 'unverified'})],
    ['generation_changed', makeSignal(2, {callGen: 'raw-call-other'})],
    ['signal_missing_tab', makeSignal(2, {omitTab: true})],
  ];
  for (const [code, signal] of cases) {
    const clock = makeFakeClock(130000);
    const events = [makeSignal(1), signal];
    const listeners = new Set();
    const promise = startSilenceGate(clock, events, listeners, {muteStartIndex: 1});
    await assert.rejects(promise, error => {
      assert.equal(error.recoveryCode, code);
      assert.equal(JSON.stringify(classifyFailure(error, {phase: 'sustainedSilence', tMs: 0})).includes('raw-'), false);
      return true;
    });
    assert.equal(clock.activeTimerCount(), 0);
    assert.equal(listeners.size, 0);
  }
});
