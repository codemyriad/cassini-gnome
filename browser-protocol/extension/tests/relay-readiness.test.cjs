const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const vm=require('node:vm');
const {setup,event,until}=require('./support/app-control-harness.cjs');
const source=fs.readFileSync(path.join(__dirname,'../relay.js'),'utf8');
function relay() {
  const handlers=new Map(), controls=[], ports=[], timers=new Map();let alive=true,id=0;
  const runtime=event();
  const window={addEventListener(name,fn){if(!handlers.has(name))handlers.set(name,new Set());handlers.get(name).add(fn)},
    removeEventListener(name,fn){handlers.get(name)?.delete(fn)},postMessage:m=>controls.push(m)};
  const chrome={runtime:{id:'extension',getManifest(){if(!alive)throw Error('Extension context invalidated.');return {version:'0.2.17'}},getURL:p=>'extension://'+p,onMessage:runtime,
    connect(){const port={sent:[],onMessage:event(),onDisconnect:event(),disconnect(){this.disconnected=true},postMessage(m){if(!alive)throw Error('Extension context invalidated.');this.sent.push(m)}};ports.push(port);return port}}};
  const channel=require('./support/relay-channel.cjs')(window);
  const context=vm.createContext({...channel,window,chrome,setTimeout(fn,ms){const key=++id;timers.set(key,{fn,ms});return key},clearTimeout:key=>timers.delete(key)});
  const inject=()=>vm.runInContext(source,context);inject();
  const page=channel.deliver;
  return {ports,controls,handlers,runtime,timers,inject,page,context,invalidate(){alive=false}};
}
test('relay handshake belongs to the current worker instance; stale and incompatible replies never make it ready',()=>{
  const f=relay(),port=f.ports[0],responses=[];
  port.onMessage.emit({type:'relayHello',protocol:1,instanceId:'new-instance'});
  f.runtime.emit({type:'cassini-connect'},{},value=>responses.push(value));
  f.page({type:'hookReady',protocol:1,revision:5,instanceId:'old-instance'});
  f.page({type:'hookReady',protocol:2,revision:3,instanceId:'new-instance'});
  assert.equal(responses.length,0);
  f.page({type:'hookReady',protocol:1,revision:5,instanceId:'new-instance'});
  assert.equal(responses[0].connected,true);
  assert.equal(responses[0].instanceId,'new-instance');
  assert.equal(port.sent.filter(m=>m.type==='relayReady').length,1);
});
test('a MAIN hook installed after the isolated relay receives the pending worker handshake',()=>{
  const f=relay();
  f.ports[0].onMessage.emit({type:'relayHello',protocol:1,instanceId:'current'});
  const before=f.controls.length;
  for (const installed of f.handlers.get('cassini-hook-installed')) installed();
  assert.ok(f.controls.slice(before).some(message=>message.type==='handshake' && message.instanceId==='current'));
});
test('a hook from before the screen-share exclusion or WebAudio lineage (revision 1 or 2) is reload-required at once, never ready',()=>{
  const f=relay(),port=f.ports[0],responses=[];
  port.onMessage.emit({type:'relayHello',protocol:1,instanceId:'current'});
  f.runtime.emit({type:'cassini-connect'},{},value=>responses.push(value));
  // A page opened under 0.2.26 keeps that hook after an update: it answers without a revision.
  f.page({type:'hookReady',protocol:1,instanceId:'current'});
  assert.deepEqual(responses.map(r=>[r.connected,r.needsReload]),[[false,true]]);
  assert.equal(port.sent.filter(m=>m.type==='relayUnavailable').length,1);
  f.page({type:'hookReady',protocol:1,revision:1,instanceId:'current'});
  assert.equal(port.sent.some(m=>m.type==='relayReady'),false);
  // A page opened under 0.2.27 keeps a revision 2 hook without WebAudio microphone lineage.
  f.page({type:'hookReady',protocol:1,revision:2,instanceId:'current'});
  assert.equal(port.sent.some(m=>m.type==='relayReady'),false);
  assert.equal(port.sent.filter(m=>m.type==='relayUnavailable').length,1);
  assert.equal([...f.timers.values()].some(timer=>timer.ms===1500),false,'no handshake timer is left to fire');
});
test('an old hook times out explicitly and later probes receive reload-required without hanging',()=>{
  const f=relay(),port=f.ports[0],responses=[];
  port.onMessage.emit({type:'relayHello',protocol:1,instanceId:'current'});
  f.runtime.emit({type:'cassini-connect'},{},value=>responses.push(value));
  [...f.timers.values()].find(timer=>timer.ms===1500).fn();
  assert.equal(responses[0].needsReload,true);
  assert.equal(responses[0].connected,false);
  f.runtime.emit({type:'cassini-connect'},{},value=>responses.push(value));
  assert.equal(responses.length,2);
});
test('reinjection is idempotent, and an invalidated idle relay removes its listeners instead of swallowing the failure',()=>{
  const f=relay();f.inject();
  assert.equal(f.ports.length,1);
  for (const name of ['pagehide','pageshow','cassini-hook-installed']) assert.equal(f.handlers.get(name).size,1);
  f.invalidate();
  assert.doesNotThrow(()=>f.page({type:'discovery',sourceCount:1,callId:'call'}));
  assert.equal([...f.handlers.values()].reduce((n,set)=>n+set.size,0),0);
  assert.equal(f.ports[0].disconnected,true);
  assert.equal(f.context.__cassiniRelay.valid(),false);
});
test('invalidated recording relay drains both admitted and late requests before tearing down',()=>{
  const f=relay(),port=f.ports[0];port.onMessage.emit({type:'start',token:'old'});
  f.page({type:'packet',token:'old',request:1,packet:{type:'audio'}});
  f.invalidate();port.onDisconnect.emit();
  assert.equal(f.controls.filter(m=>m.type==='stop').length,1,'one stop for the departing token');
  f.page({type:'packet',token:'old',request:2,packet:{type:'audio'}});
  for(const request of [1,2])assert.ok(f.controls.some(m=>m.type==='ack'&&m.request===request&&m.error));
  f.page({type:'stopped',token:'old'});
  assert.equal([...f.handlers.values()].reduce((n,set)=>n+set.size,0),0);
});
test('the extension instance survives worker eviction and changes for a new extension load',async()=>{
  const first=await setup(0),stored=await first.chrome.storage.session.get();
  const next=await setup(0,stored,[],null,'worker-'),reloaded=await setup(0,{},[],null,'reload-');
  try {
    assert.equal(next.api.browserHealth().extensionInstance,first.api.browserHealth().extensionInstance);
    assert.notEqual(reloaded.api.browserHealth().extensionInstance,first.api.browserHealth().extensionInstance);
  } finally {first.close();next.close();reloaded.close()}
});

test('only Start publishes capture URLs and oversized requests receive a source refusal',()=>{
  const f=relay(),port=f.ports[0];
  port.onMessage.emit({type:'relayHello',protocol:1,instanceId:'current'});
  f.page({type:'hookReady',protocol:1,revision:5,instanceId:'current'});
  assert.ok(f.controls.every(m=>!('moduleURL' in m)&&!('workletURL' in m)));
  port.onMessage.emit({type:'start',token:'capture'});
  assert.match(f.controls.at(-1).moduleURL,/capture\.js$/);
  f.page({type:'packet',token:'capture',request:7,packet:{type:'audio',pcm:new ArrayBuffer(400000)}});
  const ack=f.controls.at(-1);
  assert.equal(ack.type,'ack');assert.equal(ack.request,7);assert.equal(ack.scope,'source');
  assert.equal(ack.token,'capture');assert.equal('moduleURL' in ack,false);
  f.page({type:'packet',token:'capture',request:8,packet:{type:'track',label:'A\u202eB\u0085C'}});
  assert.equal(port.sent.at(-1).packet.label,'ABC');
});

test('a silent worker settles every connect waiter even before relayHello', () => {
  const f = relay(), replies = [];
  const probe = () => f.runtime.emit({type:'cassini-connect'}, {}, reply => replies.push(reply.connected));
  probe();
  probe();
  assert.deepEqual(replies, []);
  const [timer] = f.timers.values();
  assert.equal(timer.ms, 1500);
  timer.fn();
  probe();
  assert.deepEqual(replies, [false, false, false]);
  assert.equal(f.ports[0].sent.filter(packet => packet.type === 'relayUnavailable').length, 1);
});

test('a disconnect after packet-send invalidation preserves the relay cleanup deadline', () => {
  const f = relay(), port = f.ports[0];
  port.onMessage.emit({type:'start', token:'old'});
  f.invalidate();
  f.page({type:'packet', token:'old', request:1, packet:{type:'track'}});
  port.onDisconnect.emit();
  const watchdog = [...f.timers.values()].find(timer => timer.ms === 10000);
  assert.ok(watchdog);
  watchdog.fn();
  for (const handlers of f.handlers.values()) assert.equal(handlers.size, 0);
  assert.equal(f.timers.size, 0);
});
