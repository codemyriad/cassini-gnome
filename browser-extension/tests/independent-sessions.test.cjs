// SPDX-License-Identifier: GPL-3.0-or-later
const {activeKey, sessionsKey} = require('./support/session-keys.cjs');
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const root = path.resolve(__dirname, '../..');
const contract = fs.existsSync(path.join(root, 'conformance/control/independent-vectors.json')) ? root : path.join(root, 'browser-protocol');
const { setup, until } = require('./support/app-control-harness.cjs');
const command = (id, action, tabId, extra = {}) => ({type:'command',requestId:id,action,tabId,mode:'tracks',independent:true,...extra});
async function twoMeetings() {
  const app = await setup();
  app.tabs.set(3,{id:3,title:'Second meeting',url:'https://meet.example/second'});
  app.frame(3,2);
  return app;
}
test('independent capability starts two tabs, routes packets and stops only one', async () => {
  const app = await twoMeetings();
  try {
    assert.deepEqual(Array.from(app.ports[0].sent[0].capabilities), ['independent-sessions-v1', 'calls-v2', 'whole-tab-service-v1', 'page-state-v1', 'multi-stream-v1', 'resume-capture-v1', 'heartbeat-v1', 'tab-readiness-v1', 'sender-me-v1', 'popup-record-v1']);
    assert.equal((await app.command(command('one','start',2,{captureLocal:false,microphone:true}))).ok,true);
    const second = await app.command(command('two','start',3,{captureLocal:true,microphone:false}));
    assert.equal(second.ok,true);assert.equal(app.audio.length,2);
    assert.deepEqual(second.status.sessions.map(s=>s.tabId).sort(),[2,3]);
    assert.equal(app.audio[0].sent[0].microphone,true);assert.equal(app.audio[1].sent[0].microphone,false);
    assert.ok(app.audio.every(port=>port.sent[0].independent && Number.isSafeInteger(port.sent[0].timelineOriginMs)));
    assert.deepEqual(app.pages.map(frame=>frame.sent.find(m=>m.type==='start').captureLocal),[false,true]);
    // The native start tells the app whether the page records Me, so it opens its own microphone only when not.
    assert.deepEqual(app.audio.map(port=>port.sent[0].captureLocal),[false,true]);
    app.pages[1].onMessage.emit({type:'packet',request:0,packet:{type:'track',id:'opaque',kind:'remote',sampleRate:48000,channels:1}});
    await until(()=>app.pages[1].sent.some(m=>m.type==='ack'&&m.request===0));
    const packet={type:'audio',id:'opaque',pcm:'AAA=',sequence:0,offsetMs:0};
    app.pages[1].onMessage.emit({type:'packet',request:1,packet});
    await until(()=>app.audio[1].sent.some(m=>m.type==='audio'&&m.id==='opaque'));
    assert.ok(!app.audio[0].sent.some(m=>m.id==='opaque'));
    const stopped=await app.command(command('stop-one','stop',2));
    assert.equal(stopped.ok,true);assert.equal(stopped.status.recording,false);
    assert.deepEqual(stopped.status.sessions.map(s=>s.tabId),[3]);
    assert.equal(app.audio[0].closed,true);assert.equal(app.audio[1].closed,false);
    assert.equal((await app.command(command('stop-again','stop',2))).ok,true);
    assert.equal(app.audio[1].closed,false);
    await app.command(command('stop-two','stop',3));
  } finally {app.close();}
});
test('duplicate start is refused without a second host; losing a tab leaves the other recording',async()=>{
  const app=await twoMeetings();
  try {
    await app.command(command('one','start',2));await app.command(command('two','start',3));
    assert.equal((await app.command(command('duplicate','start',2))).ok,false);assert.equal(app.audio.length,2);
    app.chrome.tabs.onRemoved.emit(2);
    await until(()=>app.audio[0].closed);
    assert.equal(app.audio[1].closed,false);
    assert.deepEqual(Array.from(app.api.controlStatus().sessions, s=>s.tabId),[3]);
    assert.equal(app.audio[0].sent.find(m=>m.type==='stop').failureReason,'lost');
    await app.command(command('stop','stop',3));
  } finally {app.close();}
});
test('a pending lookup reserves only its own tab in independent mode',async()=>{
  const app=await twoMeetings();let release;
  try {
    const get=app.chrome.tabs.get;let entered=false;
    const gate=new Promise(resolve=>release=resolve);
    app.chrome.tabs.get=async id=>{if(id===2){entered=true;await gate;}return get(id);};
    const first=app.api.start('tracks',2,{independent:true});await until(()=>entered);
    await app.api.start('tracks',3,{independent:true});assert.equal(app.audio.length,1);
    await assert.rejects(app.api.start('tracks',2,{independent:true}),/already running/);
    release();await first;assert.equal(app.audio.length,2);
    await app.command(command('stop-one','stop',2));await app.command(command('stop-two','stop',3));
  } finally {release?.();app.close();}
});

test('Stop cancels its pending independent lookup and never creates a late host',async()=>{
  const app=await setup();let release;
  try {
    const get=app.chrome.tabs.get;let entered=false;
    const gate=new Promise(resolve=>release=resolve);
    app.chrome.tabs.get=async id=>{entered=true;await gate;return get(id);};
    const start=app.command(command('pending','start',2));await until(()=>entered);
    const stop=app.command(command('cancel','stop',2));
    release();assert.equal((await start).ok,false);assert.equal((await stop).ok,true);
    assert.equal(app.audio.length,0);assert.equal(app.api.controlStatus().sessions.length,0);
  } finally {release?.();app.close();}
});
test('worker recovery reports all interrupted paths and never recreates capture',async()=>{
  const app=await twoMeetings();let next;
  try {
    await app.command(command('one','start',2));await app.command(command('two','start',3));
    const stored=JSON.parse(JSON.stringify(await app.chrome.storage.session.get()));
    assert.equal(stored[sessionsKey].length,2);
    assert.notEqual(stored[sessionsKey][0].captureId,stored[sessionsKey][1].captureId);
    await app.command(command('s1','stop',2));await app.command(command('s2','stop',3));
    next=await setup(3,stored);
    const status=next.api.controlStatus();
    assert.equal(status.sessions.length,0);assert.equal(status.interrupted.length,2);
    assert.equal(next.audio.length,0);assert.ok(status.interrupted.every(s=>s.recording===false));
  } finally {next?.close();app.close();}
});
for(const vector of JSON.parse(fs.readFileSync(path.join(contract, 'conformance/control/independent-vectors.json'))))test('independent conformance: '+vector.name,async()=>{
  const app=await twoMeetings();
  try {
    for(const [index,input] of vector.commands.entries()){
      const result=await app.command({type:'command',requestId:'vector-'+index,...input});
      const expected=vector.expected[index];assert.equal(result.ok,expected.ok);
      assert.deepEqual(Array.from(app.api.controlStatus().sessions,s=>s.tabId),expected.tabs);
      assert.equal(app.audio.length,expected.hosts);
    }
  } finally {app.close();}
});

test('control commands for a healthy tab run while another tab lookup is pending', async () => {
  const app = await twoMeetings(); let release;
  try {
    const get = app.chrome.tabs.get; let entered = false;
    const gate = new Promise(resolve => release = resolve);
    app.chrome.tabs.get = async id => { if (id === 2) { entered = true; await gate; } return get(id); };
    const port = app.ports[0];
    port.onMessage.emit(command('held-lookup', 'start', 2));
    await until(() => entered);
    // Exercise the real management path, not the exported start() test hook.
    const second = await app.command(command('healthy-start', 'start', 3));
    assert.equal(second.ok, true);
    assert.equal(app.audio.length, 1);
    assert.equal((await app.command(command('healthy-stop', 'stop', 3))).ok, true);
    assert.equal(app.audio[0].closed, true);
    assert.ok(!port.sent.some(m => m.type === 'result' && m.requestId === 'held-lookup'));
    release();
    await until(() => port.sent.some(m => m.type === 'result' && m.requestId === 'held-lookup'));
    await app.command(command('release-stop', 'stop', 2));
  } finally { release?.(); app.close(); }
});

test('a held independent Stop does not hold another tab Stop', async () => {
  const app = await twoMeetings(); let release;
  try {
    await app.command(command('start-a', 'start', 2));
    await app.command(command('start-b', 'start', 3));
    const frame = app.pages[0], post = frame.postMessage;
    let entered = false;
    frame.postMessage = function (message) {
      if (message.type === 'stop') { entered = true; release = () => this.onMessage.emit({type:'stopped'}); }
      else post.call(this, message);
    };
    const port = app.ports[0];
    port.onMessage.emit(command('held-stop', 'stop', 2));
    await until(() => entered);
    assert.equal((await app.command(command('other-stop', 'stop', 3))).ok, true);
    assert.equal(app.audio[1].closed, true);
    assert.equal(app.audio[0].closed, false);
    release();
    await until(() => port.sent.some(m => m.type === 'result' && m.requestId === 'held-stop'));
  } finally { release?.(); app.close(); }
});

test('legacy commands remain global barriers between independent tab commands', async () => {
  const app = await twoMeetings(); let release;
  try {
    const get = app.chrome.tabs.get; let entered = false;
    const gate = new Promise(resolve => release = resolve);
    app.chrome.tabs.get = async id => { if (id === 2) { entered = true; await gate; } return get(id); };
    const port = app.ports[0];
    port.onMessage.emit(command('before-barrier', 'start', 2));
    await until(() => entered);
    port.onMessage.emit(command('legacy-barrier', 'start', 3, {independent:false}));
    port.onMessage.emit(command('after-barrier', 'start', 3));
    // Drain runnable microtasks: the legacy barrier and following start must wait.
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(app.audio.length, 0);
    release();
    await until(() => port.sent.some(m => m.type === 'result' && m.requestId === 'after-barrier'));
    const results = port.sent.filter(m => m.type === 'result');
    assert.deepEqual(results.map(m => [m.requestId,m.ok]),
      [['before-barrier',true],['legacy-barrier',false],['after-barrier',true]]);
    await app.command(command('stop-before', 'stop', 2));
    await app.command(command('stop-after', 'stop', 3));
  } finally { release?.(); app.close(); }
});

for (const stage of ['relay', 'storage']) test('unexpected '+stage+' startup failure preserves an independent native owner', async () => {
  const app = await twoMeetings();
  try {
    await app.command(command('healthy','start',3));
    if (stage === 'relay') {
      const frame = app.pages[0], post = frame.postMessage;
      frame.postMessage = function (message) {
        if (message.type === 'start') throw Error('Generated relay disconnection');
        return post.call(this,message);
      };
    } else {
      const set = app.chrome.storage.session.set;
      app.chrome.storage.session.set = async value => {
        if (value[sessionsKey]?.some(session => session.tabId === 2)) throw Error('Generated storage failure');
        return set(value);
      };
    }
    const result = await app.command(command('failed','start',2));
    assert.equal(result.ok,false);
    const failedHost = app.audio[1];
    assert.equal(failedHost.sent[0].type,'start');
    assert.equal(failedHost.sent.find(packet => packet.type === 'stop')?.failureReason,'lost');
    assert.equal(failedHost.closed,true);
    assert.equal(app.audio[0].closed,false);
    assert.deepEqual(Array.from(app.api.controlStatus().sessions,session => session.tabId),[3]);
    await app.command(command('stop-healthy','stop',3));
  } finally { app.close(); }
});
test('explicit Stop during startup finalizes instead of requesting native fallback',async () => {
  const app = await setup(); let release;
  try {
    const set = app.chrome.storage.session.set; let entered = false;
    const gate = new Promise(resolve => release = resolve);
    app.chrome.storage.session.set = async value => { entered = true; await gate; return set(value); };
    const starting = app.api.start('tracks',2,{independent:true});
    await until(() => entered);
    const stopping = app.api.stop();
    release();
    await assert.rejects(starting,/could not start/);
    await stopping;
    assert.equal(app.audio.length,1);
    assert.equal(app.audio[0].sent.find(packet => packet.type === 'stop')?.failureReason,undefined);
    assert.equal(app.audio[0].closed,true);
  } finally { release?.(); app.close(); }
});

test('a frozen connect expires and the same tab can stop and restart with an unresponsive subframe', async () => {
  const app = await setup();
  try {
    app.frame(2, 1, 7);
    let deadline, frozen = true;
    const probes = [];
    app.api.relayTimers.later = (fn, ms) => (deadline = {fn, ms});
    app.api.relayTimers.cancel = timer => { if (deadline === timer) deadline = null; };
    app.chrome.tabs.sendMessage = (id, message, target) => {
      probes.push([id, message.type, target?.frameId]);
      if (frozen || target?.frameId !== 0) return new Promise(() => {});
      return Promise.resolve({connected:true});
    };
    const first = app.command(command('frozen', 'start', 2));
    await until(() => deadline);
    assert.equal(deadline.ms, 2500);
    deadline.fn();
    const result = await first;
    assert.equal(result.code, 'pageUnreachable');
    assert.equal(deadline, null);
    assert.equal(app.audio.length, 0);

    frozen = false;
    const [stop, restart] = await Promise.all([
      app.command(command('stop', 'stop', 2)), app.command(command('retry', 'start', 2))
    ]);
    assert.ok(stop.ok && restart.ok);
    assert.deepEqual(probes, [[2, 'zirmeto-connect', 0], [2, 'zirmeto-connect', 0]]);
    assert.equal(app.audio.length, 1);
    assert.ok((await app.command(command('finish', 'stop', 2))).ok);
  } finally { app.close(); }
});

for (const independent of [true, false]) {
  for (const phase of ['lookup', 'storage', 'badge']) {
    test(`Stop releases a stalled ${phase} through the ${independent ? 'per-tab' : 'legacy'} command queue`, async () => {
      const app = await setup();
      let entered = false, release, deadline, badge = '';
      const gate = new Promise(resolve => { release = resolve; });
      const hold = async () => { entered = true; await gate; };
      const get = app.chrome.tabs.get, set = app.chrome.storage.session.set;
      app.chrome.tabs.get = async id => { if (phase === 'lookup') await hold(); return get(id); };
      app.chrome.storage.session.set = async value => {
        if (phase === 'storage' && value[activeKey]) await hold();
        return set(value);
      };
      app.chrome.action.setBadgeBackgroundColor = async () => { if (phase === 'badge') await hold(); };
      app.chrome.action.setBadgeText = async value => { badge = value.text; };
      app.api.sessionTimers.later = (fn, ms) => (deadline = {fn, ms});
      app.api.sessionTimers.cancel = () => { deadline = null; };
      const send = (id, action, extra) => app.command(command(id, action, 2, {independent, ...extra}));
      try {
        const starting = send('one', 'start');
        await until(() => entered);
        const captureId = app.audio[0]?.sent[0].captureId;
        const stopping = send('stop', 'stop', {captureId});
        await until(() => deadline?.ms === 15000);
        deadline.fn();
        const [start, stop] = await Promise.all([starting, stopping]);
        assert.equal(start.ok, false);
        assert.equal(start.code, undefined);
        assert.equal(stop.ok, true);
        assert.equal(app.audio.length, phase === 'lookup' ? 0 : 1);
        if (app.audio.length) {
          const packet = app.audio[0].sent.find(packet => packet.type === 'stop');
          assert.ok(packet);
          assert.equal(packet.failureReason, undefined);
          assert.equal(app.audio[0].closed, true);
        }
        release();
        await new Promise(resolve => setImmediate(resolve));
        assert.equal(badge, '');
        assert.equal((await app.chrome.storage.session.get())[activeKey], undefined);
        assert.equal((await send('retry', 'start')).ok, true);
        assert.equal((await send('finish', 'stop')).ok, true);
      } finally { release(); app.close(); }
    });
  }
}

test('a queued legacy Stop for a resumed capture still bounds lookup and succeeds', async () => {
  const app = await setup();
  let deadline;
  app.api.sessionTimers.later = (fn, ms) => (deadline = {fn, ms});
  app.api.sessionTimers.cancel = () => { deadline = null; };
  app.chrome.tabs.get = () => new Promise(() => {});
  try {
    const starting = app.command(command('one', 'start', 2, {callGeneration:'call-2', resumeCapture:{captureId:'resume', timelineOriginMs:10}}));
    const stopping = app.command(command('two', 'stop', 2, {independent:false, captureId:'resume'}));
    await until(() => deadline?.ms === 15000);
    deadline.fn();
    assert.equal((await starting).ok, false);
    assert.equal((await stopping).ok, true);
    assert.equal(app.audio.length, 0);
  } finally { app.close(); }
});

test('a queued independent Stop cancels Start even after a busy legacy Stop', async () => {
  const app = await twoMeetings();
  try {
    assert.ok((await app.command(command('other', 'start', 3))).ok);
    const starting = app.command(command('one', 'start', 2));
    const legacy = app.command(command('legacy', 'stop', 2, {independent:false}));
    const stopping = app.command(command('cancel', 'stop', 2));
    app.pages[0].onDisconnect.emit();
    const result = await starting;
    assert.equal(result.ok, false);
    assert.equal(result.code, undefined);
    assert.equal((await legacy).code, 'busy');
    assert.ok((await stopping).ok);
    assert.equal(app.audio.length, 1);
    assert.ok((await app.command(command('finish', 'stop', 3))).ok);
  } finally { app.close(); }
});

test('Stop after control reconnect waits for the old lookup to release its slot', async () => {
  const app = await setup();
  const lookup = app.chrome.tabs.get;
  let entered = false, deadline;
  app.chrome.tabs.get = id => {
    app.chrome.tabs.get = lookup;
    entered = true;
    return new Promise(() => {});
  };
  app.api.sessionTimers.later = (fn, ms) => (deadline = {fn, ms});
  app.api.sessionTimers.cancel = () => {};
  try {
    app.ports[0].onMessage.emit(command('old', 'start', 2));
    await until(() => entered);
    const port = await app.reconnect();
    const stopping = app.command(command('cancel', 'stop', 2));
    await until(() => deadline?.ms === 15000);
    assert.ok(!port.sent.some(m => m.requestId === 'cancel'));
    deadline.fn();
    assert.ok((await stopping).ok);
    assert.ok((await app.command(command('retry', 'start', 2))).ok);
    assert.ok((await app.command(command('finish', 'stop', 2))).ok);
  } finally { app.close(); }
});
