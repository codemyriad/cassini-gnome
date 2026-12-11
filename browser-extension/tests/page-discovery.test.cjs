const {test} = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const {setup} = require("./support/app-control-harness.cjs");
const root = path.resolve(__dirname, "../..");
const contract = fs.existsSync(path.join(root, "conformance/calls")) ? root : path.join(root, "browser-protocol");
const calls = path.join(contract, "conformance/calls");
const vectors = require(path.join(calls, "producer-vectors.json")).cases;
function hook(push, clock, uuid) {
  class Peer {
    constructor() { this.connectionState='new';this.iceConnectionState='new';this.signalingState='stable';this.senders=[];this.receivers=[];this.listeners=new Map(); }
    addEventListener(name,fn) { const list=this.listeners.get(name)||[];list.push(fn);this.listeners.set(name,list); }
    emit(name){for(const fn of this.listeners.get(name)||[])fn();}
    getTransceivers(){return this.receivers;}
    getSenders(){return this.senders;}
    getReceivers(){return this.receivers.map(slot=>slot.receiver);}
    close(){this.signalingState='closed';}
  }
  for(const method of ['getStats','createOffer','createAnswer','setLocalDescription','setRemoteDescription','addTrack','addTransceiver']) Peer.prototype[method]=()=>{};
  Peer.prototype.setRemoteDescription=()=>Promise.resolve();
  const window = {RTCPeerConnection:Peer, addEventListener(name, fn) { this.bind = fn; }};
  const realm = {window, navigator:{}, crypto:{randomUUID:uuid}, ...clock};
  vm.runInNewContext(fs.readFileSync(path.resolve(__dirname,"../page-hook.js"),"utf8"), realm);
  window.bind({ports:[{postMessage:push}],stopImmediatePropagation(){}});
  return window;
}
for (const vector of vectors) test("calls-v2: "+vector.name, async () => {
  const app = await setup(0);
  let page = app.pages[0], now = 0, ids = 0, timer;
  const events = [], control = app.ports[0], post = control.postMessage;
  control.postMessage = function(message) {
    if (["callStarted","callEnded"].includes(message.type)) events.push({atMs:now,event:message.type,
      callId:message.callId,...(message.reason ? {reason:message.reason} : {})});
    post.call(this,message);
  };
  control.onMessage.emit({type:"configure",capabilities:["calls-v2"]});
  const peers = new Map(), clock = {
    setTimeout(fn,ms){timer={fn,at:now+ms};return timer;},
    clearTimeout(){timer=null;}
  };
  const realm = () => hook(row => page.onMessage.emit(row),clock,()=>"call-"+(++ids));
  let window = realm();
  try {
    for (const step of vector.steps) {
      if (timer && timer.at <= step.atMs) { now=timer.at; const fn=timer.fn; timer=null; fn(); }
      now=step.atMs;
      if (step.pc) {
        if (!peers.has(step.pc)) peers.set(step.pc,new window.RTCPeerConnection());
        const pc=peers.get(step.pc);
        pc.connectionState=step.connection;
        pc.receivers=Array.from({length:step.remoteAudio},()=>({currentDirection:"recvonly",
          receiver:{track:{kind:"audio",readyState:"live"}}}));
        pc.emit("connectionstatechange");
      } else if (step.tabClosed) {
        app.chrome.tabs.onRemoved.emit(2); timer=null;
      } else if (step.navigate) {
        const url=step.navigate==="same"?app.tabs.get(2).url:"https://other.invalid/new";
        app.chrome.webNavigation.onCommitted.emit({tabId:2,frameId:0,documentId:"new",url});
        page=app.frame(2,0,0,"new"); peers.clear(); timer=null; window=realm();
      } else if (step.urlChanged) app.chrome.tabs.onUpdated.emit(2,{url:"https://meet.example/new"},app.tabs.get(2));
    }
    assert.deepEqual(events,vector.expect);
  } finally {app.close();}
});
test("meeting origin matcher consumes every shared URL",async()=>{
  const {meetingSite}=await import("../meeting-sites.mjs");
  const sites=require("../meeting-origins.json").sites;
  assert.deepEqual(fs.readFileSync(path.resolve(__dirname,"../meeting-origins.json")),
    fs.readFileSync(path.join(calls,"meeting-origins.json")));
  for(const vector of require(path.join(calls,"origin-vectors.json")).cases){
    const value=meetingSite(vector.url, sites, vector.userSites || []);
    assert.deepEqual(value?.id ? ["builtin",value.id] : value ? ["user",value.site] : null,vector.expect,vector.url);
  }
});
