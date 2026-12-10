import { capture } from "./capture.js";
let recording, stream, lastWarning;
let operations = Promise.resolve();
const fail = message => { void chrome.runtime.sendMessage({ target: "background", type: "error", message }); };
chrome.runtime.onMessage.addListener((message, _sender, respond) => {
  if (message.target !== "offscreen") return;
  operations = operations.then(async () => {
    if (message.type === "start") {
      if (recording) return {error:"A whole-tab recording is already running."};
      lastWarning = null;
      stream = await navigator.mediaDevices.getUserMedia({ audio: { mandatory: {
        chromeMediaSource: "tab", chromeMediaSourceId: message.streamId
      } }, video: false });
      for (const track of stream.getTracks()) track.addEventListener("ended", () => fail("Tab audio ended. The partial recording was saved."), { once: true });
      recording = await capture({ stream, id: crypto.randomUUID(), label: "Tab audio", kind: "tab", channels: 2,
        sourceTrackId: message.sourceTrackId, reportOutcomes: message.sourceOutcomes === true,
        origin: message.origin, workletURL: new URL("pcm-worklet.js", location.href).href, audible: true, fail,
        warn: (message, details) => {
          const warning = {message, audioBlocked:details?.audioBlocked === true, sourceTrackId:details?.sourceTrackId, recovered:details?.kind === "recovered", transient:["retry","recovered"].includes(details?.kind)};
          lastWarning = warning.recovered ? null : warning;
          void chrome.runtime.sendMessage({target:"background",type:"warning",...warning});
        },
        send: async packet => {
          const result = await chrome.runtime.sendMessage({ target: "background", type: "packet", packet });
          if (result?.error) throw Object.assign(new Error(result.error), {code: result.code, scope: result.scope, ...(result.retired === true ? {retired:true} : {})});
        } });
    } else if (message.type === "stop") {
      try {
        if (recording?.state === "retrying") await chrome.runtime.sendMessage({ target: "background", type: "warning", ...lastWarning, transient:false }).catch(() => {});
        await recording?.stop();
      }
      finally { stream?.getTracks().forEach(track => track.stop()); recording = null; stream = null; lastWarning = null; }
    }
    return {};
  }).then(respond, error => {
    stream?.getTracks().forEach(track => track.stop());
    stream = null;
    respond({ error: error.message });
  });
  return true;
});
