(() => {
  // A second injection in the same live isolated world must not duplicate
  // listeners or replace an active recording. Old extension realms fail valid().
  const previous = globalThis.__cassiniRelay;
  if (previous?.valid()) { previous.discover(); return; }
  previous?.retire();
  const protocol = 1;
  const hookRevision = 5;
  let instanceId = null, hookReady = false, handshakeComplete = false, draining = false, retired = false, handshakeTimer = null;
  let cleanupTimer = null;
  const waiters = new Set();
  const listeners = new Map();
  const listen = (name, fn) => { listeners.set(name, fn); window.addEventListener(name, fn); };
  const valid = () => { try { return !retired && !!chrome.runtime.id && (!chrome.runtime.getManifest || !!chrome.runtime.getManifest()); } catch { return false; } };
  const stripControlChars = (value, maxLength) => [...value.replace(/[\p{Cc}\p{Cf}]/gu, "")].slice(0, maxLength).join("");
  const utf8ByteLength = value => {
    let bytes = 0;
    for (const ch of value) {
      const code = ch.codePointAt(0);
      bytes += code <= 127 ? 1 : code <= 2047 ? 2 : code <= 65535 ? 3 : 4;
    }
    return bytes;
  };
  const moduleURL = chrome.runtime.getURL("capture.js"), workletURL = chrome.runtime.getURL("pcm-worklet.js");
  function settle() {
    const result = { connected: hookReady && valid(), protocol, instanceId, needsReload: !hookReady };
    for (const respond of waiters) respond(result);
    waiters.clear();
  }
  function cleanup() {
    clearTimeout(cleanupTimer);
    channel?.close();
    for (const [name, fn] of listeners) window.removeEventListener?.(name, fn);
    listeners.clear();
    try { chrome.runtime.onMessage.removeListener(runtimeMessage); } catch {}
    try { port?.disconnect(); } catch {}
    port = null;
  }
  function retire() {
    if (retired) return;
    retired = true; hookReady = false;
    clearTimeout(handshakeTimer); settle();
    // Resolve every admitted request before stopping the old hook. The draining
    // listener also rejects requests emitted by a scan already in flight.
    if (token || drainingToken) {
      if (token) {
        drainingToken = token; token = null;
        for (const request of pending) control({type:"ack",token:drainingToken,request,error:"The extension reloaded. Audio recorded so far was saved."});
        control({type:"stop",token:drainingToken});
      }
      cleanupTimer = setTimeout(cleanup, 10000);
    } else cleanup();
  }
  function send(message) {
    try { port?.postMessage(message); }
    catch { retire(); }
  }
  globalThis.__cassiniRelay = {valid, retire, discover: () => control({type:"discover"})};
  let port = null, token = null, drainingToken = null, pendingStart = null;
  const pending = new Set();
  let sourceCount, heard = false, hidden = false;
  let channel;
  function bind() {
    channel?.close();
    const {port1, port2} = new MessageChannel();
    channel = port1;
    channel.onmessage = receivePage;
    window.dispatchEvent(new MessageEvent("cassini-port", {ports:[port2]}));
  }
  const control = message => channel?.postMessage({...message,
    ...(message.type === "start" ? {moduleURL, workletURL} : {})});
  function armHandshake(ms) {
    clearTimeout(handshakeTimer);
    handshakeTimer = setTimeout(() => {
      if (!hookReady) { handshakeComplete = true; send({type:"relayUnavailable", protocol, instanceId}); settle(); }
    }, ms);
  }
  function receive(message) {
    if (message.type === "detach" && !token && !drainingToken) {
      control({type:"detach"});
      retire();
      return;
    }
    if (message.type === "relayHello") {
      if (message.protocol !== protocol || typeof message.instanceId !== "string") { retire(); return; }
      instanceId = message.instanceId; hookReady = false; handshakeComplete = false; draining = !!drainingToken;
      send({type:"relayHello", protocol, instanceId});
      if (draining) send({type:"relayDraining", protocol, instanceId});
      if (!channel) bind();
      control({type:"handshake", protocol, instanceId});
      armHandshake(draining ? 10000 : 1500);
      return;
    }
    if (message.type === "discover") { control({ type: "discover" }); return; }
    if (message.type === "start") {
      if (drainingToken) { pendingStart = message; return; }
      token = message.token;
    }
    if (message.type === "stop" && pendingStart?.token === message.token) {
      pendingStart = null; send({ type: "stopped" }); return;
    }
    if (!token) return;
    if (message.type === "ack") pending.delete(message.request);
    control(message);
  }
  function disconnected(connected) {
    if (port !== connected) return;
    if (token) {
      drainingToken = token;
      for (const request of pending) control({ type: "ack", token, request, error: "Cassini disconnected. Audio recorded so far was saved." });
      control({ type: "stop", token });
    }
    pending.clear(); pendingStart = null; token = null; port = null;
    hookReady = false; handshakeComplete = false; draining = false; instanceId = null;
    clearTimeout(handshakeTimer); settle();
    if (!valid()) retire();
    else if (heard && !hidden) connect();
  }
  function connect() {
    if (port || retired) return;
    let connected;
    try { connected = chrome.runtime.connect({ name: "cassini-frame" }); }
    catch { retire(); return; }
    port = connected;
    armHandshake(1500);
    connected.onMessage.addListener(receive);
    // Reconnect asks the hook for fresh evidence; never replay a stale latch.
    control({ type: "discover" });
    connected.onDisconnect.addListener(() => {
      try { void chrome.runtime.lastError; } catch {}
      disconnected(connected);
    });
  }
  function runtimeMessage(message, _sender, respond) {
    if (message.type !== "cassini-connect") return;
    if (!valid()) { retire(); return; }
    connect(); control({ type: "discover" });
    if (handshakeComplete) respond({connected:hookReady, protocol, instanceId, needsReload:!hookReady});
    else { waiters.add(respond); return true; }
  }
  chrome.runtime.onMessage.addListener(runtimeMessage);
  // Chromium can start the isolated world before MAIN. Offer a fresh port
  // when the hook installs, including a handshake already requested by the worker.
  listen("cassini-hook-installed", () => {
    if (hookReady || token || drainingToken || retired) return;
    bind();
    if (instanceId) control({type:"handshake", protocol, instanceId});
  });
  bind();
  connect();
  listen("pagehide", event => {
    if(event?.isTrusted!==true)return;
    hidden = true; sourceCount = 0; heard = false;
    send({ type: "pageState", state: "navigating" });

  });
  listen("pageshow", event => {
    if(event?.isTrusted!==true)return;
    hidden = false;
    // The cached realm may thaw before its queued onDisconnect runs. Never
    // send through that stale port or retire an otherwise valid relay for it.
    if (event?.persisted && port) {
      const stale = port;
      disconnected(stale);
      try { stale.disconnect(); } catch {}
    }
    connect();
    send({ type: "pageState", state: "present" });
    control({ type: "discover" });
  });
  function receivePage(event) {
    const { type, packet, request } = event.data;
    if (retired && !(drainingToken && event.data.token === drainingToken)) return;
    if (type === "hookDraining") {
      if (event.data.protocol !== protocol || event.data.instanceId !== instanceId || !instanceId) return;
      if (draining || hookReady || handshakeComplete || !(event.data.revision >= hookRevision)) return;
      draining = true;
      send({type:"relayDraining", protocol, instanceId});
      armHandshake(10000);
      return;
    }
    if (type === "hookReady") {
      if (event.data.protocol !== protocol || event.data.instanceId !== instanceId || !instanceId) return;
      if(hookReady&&handshakeComplete)return;
      if (!(event.data.revision >= hookRevision)) {
        if (handshakeComplete) return;
        handshakeComplete = true; clearTimeout(handshakeTimer);
        send({type:"relayUnavailable", protocol, instanceId}); settle(); return;
      }
      hookReady = true; handshakeComplete = true; clearTimeout(handshakeTimer);
      send({type:"relayReady", protocol, instanceId}); settle();
      control({type:"discover"}); return;
    }
    if (type === "discovery") {
      if (hidden) return;
      const count = event.data.sourceCount;
      if (Number.isInteger(count) && count >= 0 && count <= 64) {
        if (!port && !retired) connect();
        sourceCount = count;
        const callId = event.data.callId;
        if (callId !== null && (typeof callId !== "string" || !callId || utf8ByteLength(callId) > 200)) return;
        heard = !!callId;
        send({type, sourceCount, heard, callId});
      }
      return;
    }
    if (drainingToken && event.data.token === drainingToken && type === "packet") {
      control({ type: "ack", token: drainingToken, request, error: "Cassini disconnected. Audio recorded so far was saved." });
      return;
    }
    if (drainingToken && event.data.token === drainingToken && type === "stopped") {
      drainingToken = null;
      if (retired) { cleanup(); return; }
      const next = pendingStart; pendingStart = null;
      if (next && port) receive(next);
      return;
    }
    if (!token || event.data.token !== token) return;
    // Page code is untrusted. It may supply audio, never filesystem paths or host commands.
    if (type === "packet" && ["track", "audio", "trackEnd", "sources"].includes(packet?.type)) {
      if (packet.type === "track" && typeof packet.label === "string") packet.label = stripControlChars(packet.label, 200);
      try {
        if (packet.type === "audio") {
          if (!(packet.pcm instanceof ArrayBuffer) || packet.pcm.byteLength > 294912) throw new RangeError();
          const bytes = new Uint8Array(packet.pcm);
          let text = "";
          for (let i = 0; i < bytes.length; i += 8192) text += String.fromCharCode(...bytes.subarray(i, i + 8192));
          packet.pcm = btoa(text);
        }
      } catch {
        control({type:"ack", token, request, error:"Audio packet exceeds the transport limit.", code:"invalid", scope:"source"});
        return;
      }
      pending.add(request); send({ type, packet, request });
    } else if (["ready", "stopped", "error", "warning"].includes(type)) {
      const details = {};
      if (event.data.transient === true) details.transient = true;
      const source = event.data.sourceTrackId;
      if (typeof source === "string" && source.length > 0 && utf8ByteLength(source) <= 200) {
        details.sourceTrackId = source;
        if (event.data.audioBlocked === true) details.audioBlocked = true;
        if (event.data.recovered === true) details.recovered = true;
        if (typeof event.data.message === "string") details.message = stripControlChars(event.data.message, 2000);
      }
      if (Array.isArray(event.data.discoveredSources)) details.discoveredSources = event.data.discoveredSources.filter(s =>
        s && typeof s.sourceTrackId === "string" && s.sourceTrackId.length > 0 && s.sourceTrackId.length <= 200 &&
        ["local", "remote", "media", "tab"].includes(s.kind)).map(s => ({ sourceTrackId: s.sourceTrackId, kind: s.kind,
          label: typeof s.label === "string" ? stripControlChars(s.label, 200) : s.kind, ...(s.labelSource != null ? {labelSource:s.labelSource} : {}), failed: s.failed === true }));
      send({ type, ...details });
      if (type === "stopped") { token = null; pending.clear(); }
    }
  }
})();
