import { capture } from "./capture.js";
function base64(buffer) {
  const bytes = new Uint8Array(buffer);
  let text = "";
  // Convert bounded blocks: per-byte concatenation creates a string node for every
  // PCM byte. Keep each call below engine argument limits, including large buffers.
  for (let i = 0; i < bytes.length; i += 8192) {
    text += String.fromCharCode.apply(null, bytes.subarray(i, i + 8192));
  }
  return btoa(text);
}

let recording, stream, lastWarning;
let operations = Promise.resolve();
const fail = (message, extra = {}) => { void chrome.runtime.sendMessage({ target: "background", type: "error", message, ...extra }); };
chrome.runtime.onMessage.addListener((message, _sender, respond) => {
  if (message.target !== "offscreen") return;
  operations = operations.then(async () => {
    if (message.type === "start") {
      if (recording) return {error:"A whole-tab recording is already running."};
      lastWarning = null;
      stream = await navigator.mediaDevices.getUserMedia({ audio: { mandatory: {
        chromeMediaSource: "tab", chromeMediaSourceId: message.streamId
      } }, video: false });
      for (const track of stream.getTracks()) track.addEventListener("ended", () => fail("Tab audio ended. The partial recording was saved.", { ended: true }), { once: true });
      recording = await capture({ stream, id: crypto.randomUUID(), label: "Tab audio", kind: "tab", channels: 2,
        sourceTrackId: message.sourceTrackId, reportOutcomes: message.sourceOutcomes === true,
        origin: message.origin, workletURL: new URL("pcm-worklet.js", location.href).href, audible: true, fail,
        warn: (message, details) => {
          const warning = {message, audioBlocked:details?.audioBlocked === true, sourceTrackId:details?.sourceTrackId, recovered:details?.kind === "recovered", transient:["retry","recovered"].includes(details?.kind)};
          lastWarning = warning.recovered ? null : warning;
          void chrome.runtime.sendMessage({target:"background",type:"warning",...warning});
        },
        send: async packet => {
          if (packet.type === "audio") packet.pcm = base64(packet.pcm);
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
