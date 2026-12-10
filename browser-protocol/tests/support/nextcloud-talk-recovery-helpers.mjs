// Pure, deterministic helpers for tests/nextcloud-talk-recovery.mjs.
// Handles sanitized failure classification (no raw error.message, paths, URLs, or page text)
// and event-driven active-signal continuity observation (no fixed sampling sleeps).

export const ALLOWLISTED_PHASES = new Set([
  'init',
  'passive',
  'verified',
  'sustainedSilence',
  'remoteUnmuted',
  'localMute',
  'localUnmute',
  'controlReconnect',
  'longWindow',
  'manualAfterStop',
  'navigation',
]);

export const ALLOWLISTED_FAILURE_CODES = new Set([
  'timeout',
  'unexpected_withdrawal',
  'renewal_stall',
  'generation_changed',
  'signal_missing_tab',
  'assertion_failed',
  'io_error',
  'playwright_timeout',
  'unexpected_error',
]);

export const ALLOWLISTED_WAIT_KEYS = new Set([
  'rtc_topology_ready',
  'inventory_ready',
  'configured_ack',
  'record_requests_ack',
  'passive_collector_ready',
  'verified_active_after_unmute',
  'start_result',
  'duplicate_start_result',
  'captured_tracks_ready',
  'active_after_silence',
  'withdrawal_on_local_mute',
  'active_after_local_unmute',
  'control_reconnect_hello',
  'reconnected_configured_ack',
  'reconnected_active',
  'reconnected_inventory',
  'stop_result',
  'navigation_call_generation',
]);

const ALLOWLISTED_SIGNAL_STATES = new Set(['active', 'unknown', 'inactive']);
const ALLOWLISTED_REMOTE_AUDIO = new Set(['separated', 'mixed', 'none']);
const ALLOWLISTED_ASSERT_OPERATORS = new Set([
  '==', '===', '!=', '!==', 'strictEqual', 'notStrictEqual',
  'deepStrictEqual', 'notDeepStrictEqual', 'ok', 'match', 'doesNotMatch',
]);
const ALLOWLISTED_ERROR_NAMES = new Set([
  'Error', 'TypeError', 'RangeError', 'SyntaxError', 'ReferenceError', 'URIError', 'EvalError',
]);
const SAFE_REASON_RE = /^[a-zA-Z0-9_.-]{1,64}$/;
const SAFE_ALIAS_RE = /^(doc|srcdoc|call)-\d+$/;
const SAFE_ERRNO_RE = /^E[A-Z0-9_]{1,24}$/;

const NUMERIC_DETAIL_KEYS = new Set([
  'callElapsedMs',
  'gapMs',
  'deadlineMs',
  'renewalCount',
  'observedEvents',
  'withdrawalCount',
  'sequence',
  'tabCount',
  'sourceCount',
  'receivedPeers',
  'capturedSendingPeers',
]);

const BOOLEAN_DETAIL_KEYS = new Set(['cohortQualified', 'present']);

const ALIAS_DETAIL_KEYS = new Set([
  'docAlias',
  'srcDocAlias',
  'callAlias',
  'expectedDocAlias',
  'expectedCallAlias',
]);

export function sanitizeFailureDetails(raw) {
  if (!raw || typeof raw !== 'object') return null;
  const out = {};
  for (const [key, value] of Object.entries(raw)) {
    if (key === 'waitKey' && typeof value === 'string' && ALLOWLISTED_WAIT_KEYS.has(value)) {
      out.waitKey = value;
    } else if (key === 'state' && (value === null || (typeof value === 'string' && ALLOWLISTED_SIGNAL_STATES.has(value)))) {
      out.state = value;
    } else if (key === 'remoteAudio' && (value === null || (typeof value === 'string' && ALLOWLISTED_REMOTE_AUDIO.has(value)))) {
      out.remoteAudio = value;
    } else if (key === 'reason' && (value === null || (typeof value === 'string' && SAFE_REASON_RE.test(value)))) {
      out.reason = value;
    } else if (ALIAS_DETAIL_KEYS.has(key) && (value === null || (typeof value === 'string' && SAFE_ALIAS_RE.test(value)))) {
      out[key] = value;
    } else if (NUMERIC_DETAIL_KEYS.has(key) && typeof value === 'number' && Number.isFinite(value)) {
      out[key] = Math.round(value);
    } else if (BOOLEAN_DETAIL_KEYS.has(key) && typeof value === 'boolean') {
      out[key] = value;
    }
  }
  return Object.keys(out).length > 0 ? out : null;
}

export class RecoveryError extends Error {
  constructor(code, details = null) {
    const safeCode = ALLOWLISTED_FAILURE_CODES.has(code) ? code : 'unexpected_error';
    super(safeCode);
    this.name = 'RecoveryError';
    this.recoveryCode = safeCode;
    this.details = sanitizeFailureDetails(details);
  }
}

// Converts any thrown value into a sanitized divergence object with allowlisted codes/fields only.
// Never copies error.message, error.stack, error.path, error.actual, or error.expected.
export function classifyFailure(error, {phase, tMs} = {}) {
  const safePhase = typeof phase === 'string' && ALLOWLISTED_PHASES.has(phase) ? phase : 'unknown';
  const safeTMs = typeof tMs === 'number' && Number.isFinite(tMs) ? Math.max(0, Math.round(tMs)) : null;

  if (error instanceof RecoveryError || (error && typeof error === 'object' && typeof error.recoveryCode === 'string' && ALLOWLISTED_FAILURE_CODES.has(error.recoveryCode))) {
    const result = {phase: safePhase, tMs: safeTMs, code: error.recoveryCode};
    const details = sanitizeFailureDetails(error.details);
    if (details) result.details = details;
    return result;
  }

  if (error && typeof error === 'object') {
    if (error.code === 'ERR_ASSERTION' || error.name === 'AssertionError') {
      const result = {phase: safePhase, tMs: safeTMs, code: 'assertion_failed'};
      if (typeof error.operator === 'string' && ALLOWLISTED_ASSERT_OPERATORS.has(error.operator)) {
        result.operator = error.operator;
      }
      return result;
    }
    if (typeof error.code === 'string' && SAFE_ERRNO_RE.test(error.code)) {
      return {phase: safePhase, tMs: safeTMs, code: 'io_error', errno: error.code};
    }
    if (error.name === 'TimeoutError') {
      return {phase: safePhase, tMs: safeTMs, code: 'playwright_timeout'};
    }
    if (typeof error.name === 'string' && ALLOWLISTED_ERROR_NAMES.has(error.name)) {
      return {phase: safePhase, tMs: safeTMs, code: 'unexpected_error', errorName: error.name};
    }
  }

  return {phase: safePhase, tMs: safeTMs, code: 'unexpected_error'};
}

// Event-driven continuity gate for the >120 s ongoing active window.
// Inspects every incoming callSignals event in order (never skips intervening withdrawals)
// and enforces a failure-only renewal deadline (never uses fixed sampling sleeps).
export function observeActiveContinuity({
  events,
  startIndex,
  subscribe,
  targetTabId,
  expectedCallGen,
  expectedDocGen,
  callStartMs,
  incidentWindowMs,
  renewalDeadlineMs = 15000,
  diagnosticOnly = false,
  summarizeSignal,
  alias,
  now = () => Date.now(),
  setTimer = (fn, ms) => setTimeout(fn, ms),
  clearTimer = id => clearTimeout(id),
}) {
  return new Promise((resolve, reject) => {
    let cursor = startIndex;
    let settled = false;
    let deadlineTimer = null;
    let unsubscribe = () => {};

    let observedSignals = 0;
    let renewalCount = 0;
    let withdrawalCount = 0;
    let generationChangeCount = 0;
    let stallCount = 0;
    let lastRenewalAt = now();
    let maxRenewalGapMs = 0;
    let finalRenewal = null;

    function finish(result, error) {
      if (settled) return;
      settled = true;
      if (deadlineTimer !== null) {
        clearTimer(deadlineTimer);
        deadlineTimer = null;
      }
      unsubscribe();
      if (error) reject(error);
      else resolve(result);
    }

    function buildSummary(current) {
      return {
        callDurationMs: Math.max(0, Math.round(current - callStartMs)),
        observedSignals,
        renewalCount,
        maxRenewalGapMs,
        withdrawalCount,
        generationChangeCount,
        stallCount,
        anyWithdrawal: withdrawalCount > 0,
        finalRenewal,
        finalSignal: finalRenewal ? summarizeSignal(finalRenewal) : null,
      };
    }

    function armDeadline() {
      if (settled) return;
      if (deadlineTimer !== null) clearTimer(deadlineTimer);
      deadlineTimer = setTimer(() => {
        deadlineTimer = null;
        if (settled) return;
        stallCount++;
        const current = now();
        const gapMs = Math.max(0, Math.round(current - lastRenewalAt));
        const callElapsedMs = Math.max(0, Math.round(current - callStartMs));
        if (!diagnosticOnly) {
          finish(null, new RecoveryError('renewal_stall', {
            gapMs,
            deadlineMs: renewalDeadlineMs,
            renewalCount,
            observedEvents: observedSignals,
            callElapsedMs,
          }));
          return;
        }
        if (current - callStartMs >= incidentWindowMs) {
          finish(buildSummary(current), null);
          return;
        }
        armDeadline();
      }, renewalDeadlineMs);
    }

    function processPending() {
      if (settled) return;
      while (cursor < events.length) {
        const event = events[cursor++];
        if (!event || event.type !== 'callSignals') continue;
        observedSignals++;
        const current = now();
        const callElapsedMs = Math.max(0, Math.round(current - callStartMs));
        const tab = event.tabs?.find(t => t.tabId === targetTabId);

        if (!tab) {
          withdrawalCount++;
          if (!diagnosticOnly) {
            finish(null, new RecoveryError('signal_missing_tab', {
              callElapsedMs,
              observedEvents: observedSignals,
              renewalCount,
              sequence: event.sequence,
              tabCount: event.tabs?.length ?? 0,
            }));
            return;
          }
          if (current - callStartMs >= incidentWindowMs) {
            finish(buildSummary(current), null);
            return;
          }
          continue;
        }

        if (tab.callEvidence?.state !== 'active') {
          withdrawalCount++;
          if (!diagnosticOnly) {
            finish(null, new RecoveryError('unexpected_withdrawal', {
              callElapsedMs,
              observedEvents: observedSignals,
              renewalCount,
              sequence: event.sequence,
              state: tab.callEvidence?.state ?? null,
              reason: tab.callEvidence?.reason ?? null,
              docAlias: alias('doc', tab.documentGeneration),
              callAlias: alias('call', tab.callEvidence?.callGeneration),
            }));
            return;
          }
          if (current - callStartMs >= incidentWindowMs) {
            finish(buildSummary(current), null);
            return;
          }
          continue;
        }

        if (tab.callEvidence?.callGeneration !== expectedCallGen || tab.documentGeneration !== expectedDocGen) {
          generationChangeCount++;
          if (!diagnosticOnly) {
            finish(null, new RecoveryError('generation_changed', {
              callElapsedMs,
              observedEvents: observedSignals,
              renewalCount,
              sequence: event.sequence,
              docAlias: alias('doc', tab.documentGeneration),
              expectedDocAlias: alias('doc', expectedDocGen),
              callAlias: alias('call', tab.callEvidence?.callGeneration),
              expectedCallAlias: alias('call', expectedCallGen),
            }));
            return;
          }
          if (current - callStartMs >= incidentWindowMs) {
            finish(buildSummary(current), null);
            return;
          }
          continue;
        }

        const gapMs = Math.max(0, Math.round(current - lastRenewalAt));
        maxRenewalGapMs = Math.max(maxRenewalGapMs, gapMs);
        lastRenewalAt = current;
        renewalCount++;
        finalRenewal = event;
        armDeadline();

        if (current - callStartMs >= incidentWindowMs) {
          finish(buildSummary(current), null);
          return;
        }
      }
    }

    unsubscribe = subscribe(processPending);
    armDeadline();
    processPending();
  });
}
