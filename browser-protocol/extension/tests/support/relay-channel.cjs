// Synchronous MessagePorts for deterministic relay fixtures. The browser test
// exercises the cross-world handoff with Chromium's real MessageChannel.
module.exports = function relayChannel(window) {
  let receiver;
  window.dispatchEvent = () => {};
  class MessageChannel {
    constructor() {
      this.port1 = {postMessage: value => window.postMessage(value), close() {}};
      this.port2 = {};
      receiver = this.port1;
    }
  }
  return {MessageChannel, MessageEvent:class {}, ArrayBuffer, btoa,
    setTimeout: (fn, ms) => setTimeout(fn, ms).unref(), clearTimeout,
    deliver: data => receiver.onmessage({data})};
};
