// Only describe evidence exposed by the current worker. A native port, a page
// hook, a recording request, and confirmed saved audio are different things.
import { tabEvidenceView } from './tab-evidence.mjs';
import { cleanParticipants } from './participants.mjs';

// popup-record-v1: Start/Stop asks the connected Zirmeto app. The button only
// reflects this tab's own capture state and says why it is unavailable.
export function recordControl(result, tab, current) {
  if (!result?.browserHealth || !tab || !/^https?:/.test(tab.url || '')) return null;
  const mine = result.tabId === tab.id;
  const app = ['available', 'disconnected', 'unsupported'].includes(result.appRecording) ? result.appRecording : 'unsupported';
  const request = mine && ['start', 'stop'].includes(result.recordRequest?.action) ? result.recordRequest : null;
  if (request) return {action: request.action, enabled: false, hint: '', label: request.action === 'start' ? 'Starting…' : 'Stopping…'};
  if (mine && (result.recording === true || result.starting === true)) {
    if (result.stopping === true) return {action: 'stop', enabled: false, hint: '', label: 'Saving…'};
    const hint = app === 'available' ? '' : app === 'disconnected' ?
      'Zirmeto is not connected. Stop the recording in the Zirmeto app.' :
      'This version of Zirmeto cannot stop recordings from the browser. Stop it in the Zirmeto app.';
    return {action: 'stop', enabled: !hint, hint, label: 'Stop recording'};
  }
  const hint = app === 'disconnected' ? 'Open Zirmeto to record from the browser.' :
    app === 'unsupported' ? 'This version of Zirmeto cannot start recordings from the browser. Update Zirmeto or use the Zirmeto app.' :
    current?.state === 'reloadRequired' ? 'Reload the tab before recording.' :
    current?.state === 'unavailable' ? 'Separate tracks are unavailable on this tab.' :
    current?.state === 'checking' ? 'Wait until the page check finishes.' :
    current?.state !== 'ready' ? 'Join the call first. You can record once meeting audio is available.' : '';
  return {action: 'start', enabled: !hint, hint, label: 'Start recording'};
}

// Whole-tab recording is always the person's explicit browser click: the app cannot obtain it.
// It records everything the tab plays, so it is offered next to, never instead of, Start recording.
function tabFallback(result, tab) {
  if (!result?.browserHealth || !tab || !/^https?:/.test(tab.url || '')) return null;
  if (result.tabId === tab.id && (result.recording === true || result.starting === true)) return null;
  if (result.recordRequest) return null;
  if (result.otherCapture === true) return {label: 'Record the whole tab instead', enabled: false,
    hint: 'Another recording is running. Stop it before recording this tab.'};
  return {label: 'Record the whole tab instead', enabled: true,
    hint: 'Records everything this tab plays as one stereo track, not separate participants. Your microphone is excluded unless the tab plays it back.'};
}

export function popupState(result, tab, reloadedTabId = null) {
  const status = popupStatus(result, tab, reloadedTabId);
  // Names describe this tab's call only, and only while no capture is being reported instead.
  const sourced = result?.browserHealth?.tabs?.find(item => item.tabId === tab?.id)?.state === 'ready';
  const participants = sourced && result?.tabEvidence?.tabId === tab?.id ? cleanParticipants(result.participants) : [];
  const view = {...status, participants};
  const health = result?.browserHealth;
  // Without a health row, this tab's own page evidence still says whether it
  // needs a reload or is being checked. Evidence-only `ready` is only a relay
  // handshake (no sources yet), so it never enables Start.
  const page = result?.tabEvidence?.tabId === tab?.id ? tabEvidenceView(result, tab?.id).transport.page : null;
  const current = health?.tabs?.find(item => item.tabId === tab?.id) ||
    (page === 'reloadRequired' || page === 'checking' ? {state: page} : null);
  let record = recordControl(result, tab, current);
  // A whole-tab capture is started by this popup's own click, so its Stop is direct too (no app ask).
  // Since 0.2.47, with an app that opted in, it runs as an independent service capture (D-1417); its Stop still never needs the app link.
  const wholeTab = result?.tabId === tab?.id && result?.mode === 'tab' && (result.recording === true || result.starting === true);
  if (record && wholeTab && record.action === 'stop' && result.stopping !== true) record = {action: 'stop', enabled: true, hint: '', label: 'Stop recording', direct: true, tabId: tab.id, captureId: typeof result.captureId === 'string' ? result.captureId : null};
  if (view.reloadTabId != null && result.siteAccess === false) {
    view.reloadTabId = null;
    view.title = 'Allow Zirmeto on this site';
    view.description = 'In the extension’s site access settings, choose Always allow on this site. Then reload the meeting tab when you are ready to rejoin.';
    if (record?.hint === 'Reload the tab before recording.') record.hint = 'Allow site access before reloading.';
  }
  const fallback = tabFallback(result, tab);
  const request = record && result.tabId === tab?.id ? result.recordRequest : null;
  if (request?.action === 'start') return {...view, record, fallback: null, reloadTabId: null, tone: 'neutral', title: 'Asking Zirmeto to start recording…',
    description: 'Zirmeto starts the recording with your settings for browser meetings. Waiting for it to confirm.', note: 'Recording is not yet confirmed'};
  if (request?.action === 'stop') return {...view, record, fallback: null, reloadTabId: null, title: 'Asking Zirmeto to stop recording…',
    description: 'Waiting for Zirmeto to stop and save this recording.'};
  return {...view, record, fallback};
}

function popupStatus(result, tab, reloadedTabId) {
  const health = result?.browserHealth;
  const current = health?.tabs?.find(item => item.tabId === tab?.id) ||
    (result?.tabEvidence?.tabId===tab?.id ? {state:tabEvidenceView(result,tab?.id).transport.page} : null);
  const capture = result?.recording === true && result.tabId === tab?.id;
  const view = {connected: health?.nativeControl === 'connected', fileIssue: health?.filesOk === false, tone: 'neutral', reloadTabId: null,
    note: 'Start recording asks the Zirmeto app on this computer to record this tab.'};
  if (!health) return {...view, title: 'Meeting detection is unavailable',
    description: 'The extension did not return connection details. Try reopening this popup.'};
  if (!tab || !/^https?:/.test(tab.url || '')) return {...view, title: 'This page isn’t supported',
    description: 'Open this popup on the browser tab where your meeting is running.'};
  if (result.starting === true && result.tabId === tab.id) return {...view,
    title: result.stopping ? 'Cancelling browser capture…' : 'Preparing browser capture…',
    description: result.stopping ? 'Waiting for the capture request to finish stopping.' :
      'Zirmeto has requested capture for this tab. Waiting for the browser to finish preparing it.',
    note: 'Audio capture is not yet confirmed'};
  if (capture) return {...view, tone: result.failedSources?.length ? 'warning' : 'good',
    title: result.stopping ? 'Finishing browser capture' : result.tracks > 0 ? 'Browser capture is active' : 'Waiting for browser audio',
    description: result.failedSources?.length ? (result.audioBlocked ? 'Click in the meeting page to allow audio. Zirmeto will retry.' : 'Some browser audio sources have a problem. Check the meeting in Zirmeto.') :
      result.tracks > 0 ? 'The extension is capturing audio for this tab. Check Zirmeto for the recording and its saved audio.' :
        'No audio tracks have been reported for this capture yet. Check the meeting in Zirmeto.',
    note: result.tracks > 0 ? `${result.tracks} browser audio ${result.tracks === 1 ? 'track' : 'tracks'} · stop here or in Zirmeto` : 'Waiting for browser audio tracks'};
  const sourcedRow = health?.tabs?.find(item => item.tabId === tab.id);
  if (reloadedTabId === tab.id && !sourcedRow) return {...view, title: 'Tab reloaded · rejoin your call',
    description: 'Waiting for fresh meeting sources. Reloading does not confirm that audio is available.'};
  if (current?.state === 'reloadRequired') return {...view, tone: 'warning', reloadTabId: tab.id,
    title: 'This tab needs to reload', description: 'Check that Zirmeto always has access to this site, then reload the tab and rejoin your call.'};
  if (sourcedRow?.state === 'unavailable') return {...view, tone: 'warning', title: 'Separate tracks are unavailable on this tab',
    description: 'You can record everything this tab plays as one stereo track.'};
  if (current?.state === 'checking') return {...view, title: 'Checking the page connection…',
    description: 'The extension is checking whether it can reach this meeting’s audio sources. Recording is not confirmed.'};
  if (result?.tabEvidence?.tabId === tab.id) {
    const evidence = tabEvidenceView(result,tab.id);
    if (evidence.callEvidence.state === 'inactive') return {...view, title: 'No call in progress',
      description: 'The call on this tab has ended or has not started. Join a call and it will be detected here.'};
    if (evidence.callEvidence.state === 'unknown' && evidence.transport.documentStart === false && sourcedRow?.state === 'ready') return {...view, tone: 'warning', reloadTabId: tab.id,
      title: 'Reload this tab for automatic detection',
      description: 'This tab was already open when the extension started, so Zirmeto cannot verify its call. Reload the tab, then rejoin your call. You can still start a recording manually.'};
    if (evidence.callEvidence.state === 'unknown' && sourcedRow?.state === 'ready' && result.tabEvidence.unverifiedMicSenderObserved === true)
      return {...view, title:'Interactive session is unverified',
        description:'Incoming audio is available. Zirmeto detected outgoing audio but could not verify its microphone source. Manual recording may omit your voice.'};
    if (evidence.callEvidence.state === 'unknown') return {...view, title:'Interactive session is unverified',
      description:sourcedRow?.state === 'ready' ?
        'Incoming meeting audio is available, but Zirmeto has not seen live audio both ways: your microphone may be muted or listen-only, or nobody else has spoken yet. Zirmeto will not start by itself until it has. You can record manually.' :
        'Zirmeto has not verified an interactive media session. Listen-only calls are not recorded automatically; start recording manually once meeting audio is available.'};
    if (evidence.callEvidence.state === 'active') return {...view, tone:'good', title:'Interactive media session detected',
      description:(evidence.captureCapability.kind === 'separated' ?
        'The extension can reach audio sources on this page.' :
        'An interactive media session is detected. Audio capture availability is checked separately in Zirmeto.') +
        // The call verdict comes from the page alone; only recording needs the app.
        (view.connected ? '' : ' Zirmeto’s app link is not connected, so the popup cannot ask it to record.')};
  }
  if (current?.state === 'ready') return {...view, tone: 'good', title: 'Meeting sources detected',
    description: view.connected ? 'The extension can reach audio sources on this page. You can start recording this tab.' :
      'The extension can reach audio sources on this page. Open Zirmeto to connect the app before recording.'};
  return {...view, title: 'No meeting sources detected',
    description: 'No meeting audio sources are currently reported for this tab. If your call is active, check the connection details. This does not confirm that the page connection is working.'};
}
