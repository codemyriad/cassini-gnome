// D52 production page-hook; generated peers only, no desktop or real devices.
const {test}=require('node:test');
const assert=require('node:assert/strict');
const fixture=require('./support/page-capture-harness.cjs');

test('remote span waits for a connected peer and a positive packet delta',()=>fixture(async f=>{
 const remote=f.remote();f.peer.connectionState='new';f.peer.iceConnectionState='new';
 await f.tick();await f.start();assert.equal(f.captures.length,0);
 f.peer.connectionState='connected';await f.tick();await f.scan();assert.equal(f.captures.length,0,'first appearance establishes only a baseline');
 remote.packets=1;await f.tick();await f.scan();assert.equal(f.captures.length,1);
 assert.ok(f.captures[0].sourceTrackId);
}));
test('the page relays capture clock facts as declared and never names the document itself',()=>fixture(async f=>{
 // D61: the background stamps documentGeneration from the sending frame; the page adds none.
 const remote=f.remote();await f.tick();remote.packets=10;await f.tick();await f.start();
 const track=f.messages.find(m=>m.type==='packet'&&m.packet.type==='track').packet;
 assert.deepEqual([track.clockMethod,track.clockUncertaintyMs,track.clockClampMs],['roundTrip',9,3]);
 assert.equal('documentGeneration' in track,false);
}));
test('equal labels have different identities; a receiver replacement retains its root identity',()=>fixture(async f=>{
 const a=f.remote(),b=f.remote();await f.tick();a.packets=b.packets=10;await f.tick();await f.start();
 assert.equal(f.captures.length,2);assert.notEqual(f.captures[0].sourceTrackId,f.captures[1].sourceTrackId);
 const first=f.captures[0];a.receiver.track={...a.receiver.track,id:'replacement'};
 await f.scan();assert.equal(first.stopped,true);assert.equal(f.captures.length,2,'replacement requires its own packet evidence');
 a.packets=20;await f.tick();await f.scan();assert.equal(f.captures.length,3);
 assert.equal(f.captures[2].sourceTrackId,first.sourceTrackId);assert.notEqual(f.captures[2].id,first.id);
 assert.equal(f.captures[1].stopped,false,'the other participant continues');
}));
test('sender replace/mute/restore keeps one source key without overlapping spans',()=>fixture(async f=>{
 const sender={track:(await f.navigator.mediaDevices.getUserMedia({audio:true})).getAudioTracks()[0],getParameters:()=>({encodings:[]})};
 f.peer.senders=[sender];await f.start();const first=f.captures[0];assert.ok(first);
 sender.track=null;await f.scan();assert.equal(f.captures.length,1);assert.equal(first.stopped,false);
 sender.track=(await f.navigator.mediaDevices.getUserMedia({audio:true})).getAudioTracks()[0];await f.scan();
 assert.equal(first.stopped,true);assert.equal(f.captures.length,2);assert.equal(f.captures[1].sourceTrackId,first.sourceTrackId);
}));

test('an in-page call switch retires A and never opens a B source under A token',()=>fixture(async f=>{
 const a=f.remote();await f.tick();a.packets=10;await f.tick();await f.start('A');const first=f.captures[0];
 f.window.location.href='https://meet.test/call-B';
 const next=new f.window.RTCPeerConnection(),b=f.remote('Guest',next);
 await f.tick();b.packets=10;await f.tick();await f.scan();
 assert.equal(first.stopped,true);assert.equal(f.captures.length,1,'old token cannot admit the new call');
 await f.stop();await f.start('B');assert.equal(f.captures.length,2);
 assert.notEqual(f.captures[1].sourceTrackId,first.sourceTrackId);
 assert.deepEqual(f.messages.filter(m=>m.type==='packet'&&m.packet.type==='track').map(m=>m.token),['A','B']);
 assert.equal(f.peer.signalingState,'stable','old A peer deliberately closes late');
}));


test('a reused peer needs a fresh applied remote description and fresh RTP in the new call',()=>fixture(async f=>{
 const a=f.remote();await f.tick();a.packets=10;await f.tick();await f.start('A');
 const first=f.captures[0];f.window.location.href='https://meet.test/call-B';
 await f.tick();await f.scan();assert.equal(first.stopped,true);
 await f.stop();await f.start('B');a.packets=20;await f.tick();await f.scan();
 assert.equal(f.captures.length,1,'old connected peer stays fenced without new negotiation');
 await f.peer.setRemoteDescription({type:'answer',sdp:'B'});await f.tick();await f.scan();
 assert.equal(f.captures.length,1,'a fresh stats baseline alone is not audio evidence');
 a.packets=30;await f.tick();await f.scan();
 assert.equal(f.captures.length,2,'a reused receiver can record the new call');
 assert.equal(f.captures[1].sourceTrackId,first.sourceTrackId);
 assert.notEqual(f.captures[1].id,first.id);
 assert.deepEqual(f.messages.filter(m=>m.type==='packet'&&m.packet.type==='track').map(m=>m.token),['A','B']);
}));

test('an old remote-description completion cannot rebind an old peer to the new call',()=>fixture(async f=>{
 const a=f.remote();await f.tick();a.packets=10;await f.tick();await f.start('A');
 let release;f.peer.descriptionTask=new Promise(resolve=>release=resolve);
 const pending=f.peer.setRemoteDescription({type:'answer',sdp:'old-A'});
 f.window.location.href='https://meet.test/call-B';await f.tick();release();await pending;
 await f.scan();await f.stop();await f.start('B');a.packets=20;await f.tick();await f.scan();
 assert.equal(f.captures.length,1,'delayed old negotiation remains fenced');
 f.peer.descriptionTask=Promise.reject(new Error('new negotiation failed'));
 await assert.rejects(f.peer.setRemoteDescription({type:'answer',sdp:'failed-B'}));
 a.packets=30;await f.tick();await f.scan();
 assert.equal(f.captures.length,1,'failed new negotiation cannot rebind the peer either');
}));

test('a late old peer sender is not recorded by the new call',()=>fixture(async f=>{
 f.peer.senders=[{track:(await f.navigator.mediaDevices.getUserMedia({audio:true})).getAudioTracks()[0],getParameters:()=>({encodings:[]})}];
 await f.start('A');assert.equal(f.captures.length,1);
 f.window.location.href='https://meet.test/call-B';await f.tick();await f.scan();
 await f.stop();await f.start('B');
 assert.equal(f.captures.length,1,'old call sender cannot leak into B');
}));

test('discovery is acknowledged before an AudioContext attach failure and the failure is sent before Stop',()=>fixture(async f=>{
 const remote=f.remote();await f.tick();remote.packets=10;await f.tick();f.breakContext();
 await f.start('failed-source',{sourceOutcomes:true});await f.stop();
 const updates=f.messages.filter(m=>m.type==='packet'&&m.packet.type==='sources');
 assert.equal(updates.length,2);assert.equal(updates[0].packet.discoveredSources[0].failed,false);
 assert.equal(updates[1].packet.discoveredSources[0].failed,true);
 assert.equal(updates[0].packet.discoveredSources[0].sourceTrackId,updates[1].packet.discoveredSources[0].sourceTrackId);
 assert.equal(f.messages.filter(m=>m.type==='packet'&&m.packet.type==='track').length,0,'no WAV/track was opened');
 assert.ok(f.messages.indexOf(updates[1])<f.messages.findIndex(m=>m.type==='stopped'));
 assert.equal(f.messages.find(m=>m.type==='stopped').discoveredSources,undefined,'Stop is not the only discovery carrier');
}));

test('257 discovered sources are announced without a diagnostic cap; only 64 WAV spans are opened',()=>fixture(async f=>{
 const slots=Array.from({length:257},()=>f.remote());await f.tick();for(const slot of slots)slot.packets=10;
 await f.tick();await f.start('many-sources',{sourceOutcomes:true});
 const before=f.messages.filter(m=>m.type==='packet'&&m.packet.type==='sources').length;
 await f.scan();assert.equal(f.messages.filter(m=>m.type==='packet'&&m.packet.type==='sources').length,before,'unchanged refused sources do not create repeated durable writes');
 await f.stop();
 const sources=new Map();for(const message of f.messages.filter(m=>m.type==='packet'&&m.packet.type==='sources'))
  for(const source of message.packet.discoveredSources)sources.set(source.sourceTrackId,source);
 assert.equal(sources.size,257);assert.equal(f.captures.length,64);
 assert.equal([...sources.values()].filter(s=>s.failed).length,193);
 assert.ok(f.messages.filter(m=>m.type==='packet'&&m.packet.type==='sources').every(m=>m.packet.discoveredSources.length===1));
}));

test('native-first Stop refuses a late discovery without creating a retry or false source failure',()=>fixture(async f=>{
 const remote=f.remote();await f.tick();remote.packets=10;await f.tick();f.nativeStopFirst();
 await f.start('native-finished',{sourceOutcomes:true});await f.stop();
 const sources=f.messages.filter(m=>m.type==='packet'&&m.packet.type==='sources');
 assert.equal(sources.length,1);assert.equal(sources[0].packet.discoveredSources[0].failed,false);
 assert.equal(f.captures.length,0);
 assert.deepEqual(f.messages.filter(m=>m.type==='warning'||m.type==='error'),[]);
}));

test('retry ids before a successful track ACK cannot exhaust the WAV allocation budget',()=>fixture(async f=>{
 const remote=f.remote();await f.tick();remote.packets=10;await f.tick();await f.start('retry-before-track',{sourceOutcomes:true});
 const ids=Array.from({length:70},()=>f.captures[0].nextSpanId());
 assert.ok(ids.every(id=>typeof id==='string'&&id.length>0));assert.equal(new Set(ids).size,70);
 assert.equal(f.messages.filter(m=>m.type==='packet'&&m.packet.type==='track').length,1);
}));

for(const cloned of [false,true])test(`rendered receiver ${cloned?'clone':'alias'} never bypasses connected/RTP admission`,()=>fixture(async f=>{
 const slot=f.remote();f.render(cloned?slot.receiver.track.clone():slot.receiver.track);
 f.peer.connectionState='new';f.peer.iceConnectionState='new';await f.tick();await f.start('rendered',{sourceOutcomes:true});
 assert.equal(f.captures.length,0,'rendering an unconnected receiver is not a standalone media source');
 f.peer.connectionState='connected';f.peer.iceConnectionState='connected';await f.tick();await f.scan();
 assert.equal(f.captures.length,0,'zero-packet receiver aliases remain excluded');
 slot.packets=10;await f.tick();await f.scan();assert.equal(f.captures.length,1);assert.equal(f.captures[0].kind,'remote');
 const root=f.captures[0].sourceTrackId;f.peer.close();await f.scan();
 assert.equal(f.captures.length,1,'a closed receiver cannot return through its rendered alias');
 assert.equal(f.captures[0].sourceTrackId,root);assert.equal(f.captures[0].stopped,true);
}));

test('starting after an address change refreshes the call generation before the first scan',()=>fixture(async f=>{
 f.window.location.href='https://meet.test/call-B';
 f.peer.senders=[{track:(await f.navigator.mediaDevices.getUserMedia({audio:true})).getAudioTracks()[0],getParameters:()=>({encodings:[]})}];
 // Bind the existing peer to B, but deliberately do not run discovery first.
 await f.peer.setRemoteDescription({type:'answer',sdp:'B'});
 await f.start('B',{sourceOutcomes:true});assert.equal(f.captures.length,1);
 assert.equal(f.messages.find(m=>m.type==='packet'&&m.packet.type==='track').token,'B');
}));

test('a replacement relay is ready only after the departing capture token drains',()=>fixture(async f=>{
 const remote=f.remote();await f.tick();remote.packets=10;await f.tick();await f.start('departing');
 await f.receive({type:'handshake',protocol:1,instanceId:'replacement'});
 assert.equal(f.messages.some(m=>m.type==='hookReady'),false);
 await f.stop();
 assert.equal(f.messages.find(m=>m.type==='hookReady').instanceId,'replacement');
 assert.equal(f.messages.find(m=>m.type==='hookReady').revision,4,'the relay accepts only a hook with microphone provenance and WebAudio lineage');
 await f.start('replacement-capture');
 assert.equal(f.captures.length,2,'the same live peer can record through the replacement relay');
}));


test('duplicate stops during a flush cannot close the shared context or announce replacement readiness early',async()=>{
 let release,entered,closeCount=0,stopCount=0;
 const flushing=new Promise(resolve=>release=resolve),stopping=new Promise(resolve=>entered=resolve);
 class Context {state='running';async close(){assert.equal(this.state,'running');this.state='closed';closeCount++}}
 await fixture(async f=>{
  const remote=f.remote();await f.tick();remote.packets=10;await f.tick();await f.start('departing');
  await f.receive({type:'handshake',protocol:1,instanceId:'replacement'});
  const first=f.stop();
  try {
   await stopping;
   await f.receive({type:'stop',token:'departing'});
   assert.equal(stopCount,1,'one recorder stop owns the flush');
   assert.equal(closeCount,0,'context remains open through the flush');
   assert.equal(f.messages.some(m=>m.type==='stopped'||m.type==='hookReady'),false);
  } finally {release();await first}
  assert.equal(closeCount,1);
  assert.equal(f.messages.filter(m=>m.type==='stopped').length,1);
  assert.equal(f.messages.filter(m=>m.type==='hookReady').length,1);
  assert.ok(f.messages.findIndex(m=>m.type==='stopped')<f.messages.findIndex(m=>m.type==='hookReady'));
  await f.start('replacement');
  assert.equal(f.captures.length,2,'replacement starts only after the old flush');
 },{Context,capture:async options=>{
  options.getSharedContext();let ending=false;
  return {async stop(){stopCount++;if(ending)return;ending=true;entered();await flushing}};
 }});
});


test('a cached-constructor receiver observed through its getter is captured once after inbound progress',()=>fixture(async f=>{
 const pc=f.cachedPeer(),remote=f.remote('Remote source',pc);f.render(remote.receiver.track);
 pc.getReceivers();await f.tick();await f.start('getter-recovery');
 assert.equal(f.captures.length,0,'a live rendered receiver without inbound progress is not admitted');
 remote.packets=10;await f.tick();await f.scan();
 assert.equal(f.captures.length,1);assert.equal(f.captures[0].kind,'remote');
 await f.scan();assert.equal(f.captures.length,1,'DOM alias does not duplicate the receiver span');
}));


test('internal capture scans and sender checks use original getters',()=>fixture(async f=>{
 const remote=f.remote();await f.tick();remote.packets=10;await f.tick();
 const sender={track:(await f.navigator.mediaDevices.getUserMedia({audio:true})).getAudioTracks()[0],getParameters:()=>({encodings:[]})};
 f.peer.senders=[sender];
 for(const name of ['getTransceivers','getSenders','getReceivers'])f.peer[name]=()=>{throw Error('library getter '+name+' must not be called internally');};
 await f.start();assert.equal(f.captures.length,2);
 assert.equal(f.captures.find(c=>c.kind==='local').enabled(),true);
 await f.scan();assert.equal(f.captures.length,2);
 f.peer.close();await f.scan();assert.ok(f.captures.every(c=>c.stopped));
}));

test('closed connection with stale connected ICE stops capture and cannot return through teardown',()=>fixture(async f=>{
 const remote=f.remote();await f.tick();remote.packets=10;await f.tick();await f.start();
 assert.equal(f.captures.length,1);f.render(remote.receiver.track);
 f.peer.connectionState='closed';await f.scan();
 assert.equal(f.captures[0].stopped,true);
 for(const name of ['getReceivers','getSenders','getTransceivers','getStats','close'])f.peer[name]();
 f.peer.connectionState='connected';f.peer.signalingState='stable';remote.packets=20;await f.tick();await f.scan();
 assert.equal(f.captures.length,1,'terminal peer cannot open a replacement span');
}));

test('display-share audio senders and previews are excluded while call microphone senders record as local',()=>fixture(async f=>{
 const [mic]=(await f.navigator.mediaDevices.getUserMedia({audio:true})).getAudioTracks();
 const [display]=(await f.navigator.mediaDevices.getDisplayMedia({video:true,audio:true})).getAudioTracks();
 const preExistingDisplay=new f.Track({id:'pre-display',label:'Shared screen',kind:'audio',readyState:'live',
  enabled:true,muted:false,getSettings:()=>({displaySurface:'monitor'})});
 f.render(display);
 f.render(preExistingDisplay);
 f.peer.senders=[
  {track:mic,getParameters:()=>({encodings:[]})},
  {track:display.clone(),getParameters:()=>({encodings:[]})},
  {track:preExistingDisplay,getParameters:()=>({encodings:[]})}
 ];
 await f.start('local-only',{captureLocal:true,sourceOutcomes:true});
 assert.equal(f.captures.length,1);
 assert.equal(f.captures[0].kind,'local');
 assert.equal(f.captures[0].label,'local: Headset Microphone');
}));

const micSender=(track,extra={})=>({track,getParameters:()=>({encodings:[]}),...extra});
test('display-share audio cloned through MediaStream.clone() is never recorded as Me or page media',()=>fixture(async f=>{
 const [mic]=(await f.navigator.mediaDevices.getUserMedia({audio:true})).getAudioTracks();
 const shared=await f.navigator.mediaDevices.getDisplayMedia({video:true,audio:true});
 const [streamClone]=shared.clone().getAudioTracks();
 assert.notEqual(streamClone,shared.getAudioTracks()[0]);
 f.render(streamClone);
 f.peer.senders=[micSender(mic),micSender(streamClone)];
 await f.start('local-only',{captureLocal:true,sourceOutcomes:true});
 assert.deepEqual(f.captures.map(c=>c.label),['local: Headset Microphone']);
}));

// Microsoft Teams sends a WebAudio output (getUserMedia -> source -> nodes -> destination).
async function webAudioSenders(f,inputs){
 const audio=new f.AudioContext(),mixer=audio.createGain(),output=audio.createMediaStreamDestination(),sources={};
 for(const [name,stream] of Object.entries(inputs))(sources[name]=name==='element'?audio.createMediaElementSource({srcObject:stream}):audio.createMediaStreamSource(stream)).connect(mixer);
 mixer.connect(output);
 const [track]=output.stream.getAudioTracks();f.peer.senders.push(micSender(track));
 return {audio,mixer,output,sources,track};
}
test('a microphone processed through WebAudio is recorded as Me, also when shared-screen sound is mixed in',()=>fixture(async f=>{
 const mic=await f.navigator.mediaDevices.getUserMedia({audio:true}),screen=await f.navigator.mediaDevices.getDisplayMedia({video:true,audio:true});
 const g=await webAudioSenders(f,{mic:mic.clone(),screen});
 await f.start('local-only',{captureLocal:true,sourceOutcomes:true});
 assert.deepEqual(f.captures.map(c=>[c.kind,c.label]),[['local','local: MediaStreamAudioDestinationNode']]);
 assert.equal(f.captures[0].enabled(),true);
 // With the microphone disconnected, only shared-screen audio reaches the output: not Me.
 g.sources.mic.disconnect();await f.scan();
 assert.equal(f.captures[0].stopped,true,'the output that now carries only screen audio leaves Me');
 assert.equal(f.captures.length,1,'nor does it reappear as page media');
}));
test('a mixed output leaves Me once its microphone is stopped, disabled, routed off port 0 or its context stops rendering',()=>fixture(async f=>{
 for(const change of ['stopped','disabled','muted','suspended','port']){
  f.peer.senders=[];
  const mic=await f.navigator.mediaDevices.getUserMedia({audio:true}),screen=await f.navigator.mediaDevices.getDisplayMedia({video:true,audio:true});
  const g=await webAudioSenders(f,{mic,screen});
  const [track]=mic.getAudioTracks();
  if(change==='stopped')track.readyState='ended';
  if(change==='disabled')track.enabled=false;
  if(change==='muted')track.muted=true;
  if(change==='suspended')g.audio.state='suspended';
  if(change==='port'){g.sources.mic.disconnect(g.mixer);g.sources.mic.connect(g.mixer,0,1);}
  const before=f.captures.length;
  await f.start('mixed-'+change,{captureLocal:true,sourceOutcomes:true});
  assert.equal(f.captures.length,before,change+': only shared-screen audio still reaches the output, so it is not Me');
  await f.stop();
 }
}));
test('a stream holding shared-screen audio and a microphone, or screen audio chained past the walk limit, is not Me',()=>fixture(async f=>{
 const screen=await f.navigator.mediaDevices.getDisplayMedia({video:true,audio:true}),mic=await f.navigator.mediaDevices.getUserMedia({audio:true});
 // A MediaStreamAudioSourceNode renders one track of its stream: the screen track may be the one.
 const Stream=mic.constructor;
 await webAudioSenders(f,{both:new Stream([...screen.getAudioTracks(),...mic.getAudioTracks()])});
 // Ten chained contexts exceed the walk depth: unknown is never Me.
 let stream=await f.navigator.mediaDevices.getDisplayMedia({video:true,audio:true});
 for(let level=0;level<10;level++){const audio=new f.AudioContext(),output=audio.createMediaStreamDestination();audio.createMediaStreamSource(stream).connect(output);stream=output.stream;}
 f.peer.senders.push(micSender(stream.getAudioTracks()[0]));
 await f.start('limits',{captureLocal:true,sourceOutcomes:true});
 assert.deepEqual(f.captures.map(c=>c.label),[]);
}));
test('screen audio split back out of a nested mixed output is not Me; the microphone port of that output is',()=>fixture(async f=>{
 for(const [port,me] of [[1,false],[0,true]]){
  f.peer.senders=[];
  const mic=await f.navigator.mediaDevices.getUserMedia({audio:true}),screen=await f.navigator.mediaDevices.getDisplayMedia({video:true,audio:true});
  // Merge the microphone into channel 0 and the screen into channel 1 of an inner output,
  // then split one channel of that output into the sent one.
  const inner=new f.AudioContext(),merger=inner.createGain(),mixed=inner.createMediaStreamDestination();
  inner.createMediaStreamSource(mic).connect(merger,0,0);inner.createMediaStreamSource(screen).connect(merger,0,1);merger.connect(mixed);
  const outer=new f.AudioContext(),splitter=outer.createGain(),sent=outer.createMediaStreamDestination();
  outer.createMediaStreamSource(mixed.stream).connect(splitter);splitter.connect(sent,port);
  f.peer.senders.push(micSender(sent.stream.getAudioTracks()[0]));
  const before=f.captures.length;
  await f.start('nested-'+port,{captureLocal:true,sourceOutcomes:true});
  assert.equal(f.captures.length-before,me?1:0,'splitter output '+port);
  await f.stop();
 }
}));
test('shared-screen audio processed through WebAudio, from a stream or a media element, is never recorded as Me',()=>fixture(async f=>{
 for(const kind of ['screen','element']){
  const screen=await f.navigator.mediaDevices.getDisplayMedia({video:true,audio:true});
  const g=await webAudioSenders(f,{[kind]:screen});f.render(g.track);
 }
 const [mic]=(await f.navigator.mediaDevices.getUserMedia({audio:true})).getAudioTracks();
 f.peer.senders.push(micSender(mic));
 await f.start('local-only',{captureLocal:true,sourceOutcomes:true});
 assert.deepEqual(f.captures.map(c=>c.label),['local: Headset Microphone']);
}));

test('one microphone track sent on two peers stays audible while either sends, through peer close and null mute',()=>fixture(async f=>{
 const [mic]=(await f.navigator.mediaDevices.getUserMedia({audio:true})).getAudioTracks();
 const second=new f.window.RTCPeerConnection();
 const first=micSender(mic),later=micSender(mic);
 f.peer.senders=[first];second.senders=[later];
 await f.start('mesh',{captureLocal:true,sourceOutcomes:true});
 assert.equal(f.captures.length,1,'one Me source for one microphone');
 const me=f.captures[0];assert.equal(me.enabled(),true);
 later.track=null;await f.scan();
 assert.equal(me.enabled(),true,'the first peer still transmits the microphone');
 later.track=mic;await f.scan();
 second.close();await f.scan();
 assert.equal(f.captures.length,1);assert.equal(me.stopped,false);
 assert.equal(me.enabled(),true,'closing one peer keeps Me while the other still sends');
 first.track=null;await f.scan();
 assert.equal(me.enabled(),false,'muted on every remaining peer is silence');
 first.track=mic;await f.scan();
 assert.equal(me.enabled(),true);assert.equal(f.captures.length,1);
}));

test('microphone clones sent on several peers record one Me source, switching to a clone that still transmits',()=>fixture(async f=>{
 const [mic]=(await f.navigator.mediaDevices.getUserMedia({audio:true})).getAudioTracks();
 const second=new f.window.RTCPeerConnection();
 const a=micSender(mic.clone()),b=micSender(mic.clone());
 f.peer.senders=[a];second.senders=[b];
 await f.start('mesh',{captureLocal:true,sourceOutcomes:true});
 assert.equal(f.captures.length,1,'clones of one microphone are one voice');
 const sourceTrackId=f.captures[0].sourceTrackId;
 a.track.enabled=false;await f.scan();
 const live=f.captures.filter(c=>!c.stopped);
 assert.equal(live.length,1);assert.equal(live[0].sourceTrackId,sourceTrackId,'the same Me source continues');
 assert.equal(live[0].enabled(),true,'Me follows the clone the other peer still transmits');
 const announced=f.messages.filter(m=>m.type==='packet'&&m.packet.type==='sources').flatMap(m=>m.packet.discoveredSources);
 assert.deepEqual([...new Set(announced.filter(s=>s.kind==='local').map(s=>s.sourceTrackId))],[sourceTrackId]);
}));

test('a restarted capture keeps the same Me source identity with fresh spans',()=>fixture(async f=>{
 const [mic]=(await f.navigator.mediaDevices.getUserMedia({audio:true})).getAudioTracks();
 f.peer.senders=[micSender(mic)];
 await f.start('before-loss',{captureLocal:true,sourceOutcomes:true});
 const first=f.captures[0];await f.stop();
 await f.start('resumed',{captureLocal:true,sourceOutcomes:true});
 assert.equal(f.captures.length,2);
 assert.equal(f.captures[1].sourceTrackId,first.sourceTrackId,'resume continues the same Me source');
 assert.notEqual(f.captures[1].id,first.id);
}));

test('replacing a sender track with a clone of another sender microphone converges on one Me source',()=>fixture(async f=>{
 const [headset]=(await f.navigator.mediaDevices.getUserMedia({audio:true})).getAudioTracks();
 const [desk]=(await f.navigator.mediaDevices.getUserMedia({audio:true})).getAudioTracks();
 const second=new f.window.RTCPeerConnection();
 const a=micSender(headset),b=micSender(desk);
 f.peer.senders=[a];second.senders=[b];
 await f.start('mesh',{captureLocal:true,sourceOutcomes:true});
 assert.equal(f.captures.length,2,'two microphones are two sources');
 b.track=headset.clone();await f.scan();
 const live=f.captures.filter(c=>!c.stopped);
 assert.equal(live.length,1,'the same microphone is never recorded twice');
 assert.equal(live[0].enabled(),true);
}));

test('a sender that switches from a shared microphone to another one records the new microphone as its own Me source',()=>fixture(async f=>{
 const [headset]=(await f.navigator.mediaDevices.getUserMedia({audio:true})).getAudioTracks();
 const [desk]=(await f.navigator.mediaDevices.getUserMedia({audio:true})).getAudioTracks();
 const second=new f.window.RTCPeerConnection();
 const a=micSender(headset),b=micSender(headset.clone());
 f.peer.senders=[a];second.senders=[b];
 await f.start('mesh',{captureLocal:true,sourceOutcomes:true});
 assert.equal(f.captures.length,1,'one shared microphone is one Me source');
 const shared=f.captures[0];
 b.track=desk;await f.scan();
 const live=f.captures.filter(c=>!c.stopped);
 assert.equal(live.length,2,'the switched sender microphone is recorded too');
 const switched=live.find(c=>c!==shared);
 assert.ok(switched,'the shared microphone capture continues');
 assert.equal(shared.stopped,false);
 assert.notEqual(switched.sourceTrackId,shared.sourceTrackId,'two microphones are two Me sources');
 assert.equal(shared.enabled(),true);assert.equal(switched.enabled(),true);
 b.track=headset.clone();await f.scan();
 const after=f.captures.filter(c=>!c.stopped);
 assert.deepEqual(after.map(c=>c.sourceTrackId),[shared.sourceTrackId],'switching back converges on the shared Me source');
}));

test('a sender that switched microphones between captures is its own Me source after resume',()=>fixture(async f=>{
 const [headset]=(await f.navigator.mediaDevices.getUserMedia({audio:true})).getAudioTracks();
 const [desk]=(await f.navigator.mediaDevices.getUserMedia({audio:true})).getAudioTracks();
 const second=new f.window.RTCPeerConnection();
 const a=micSender(headset),b=micSender(headset);
 f.peer.senders=[a];second.senders=[b];
 await f.start('before-loss',{captureLocal:true,sourceOutcomes:true});
 const shared=f.captures[0].sourceTrackId;await f.stop();
 b.track=desk;
 await f.start('resumed',{captureLocal:true,sourceOutcomes:true});
 const live=f.captures.filter(c=>!c.stopped);
 assert.equal(live.length,2,'both microphones record after resume');
 assert.ok(live.some(c=>c.sourceTrackId===shared),'the shared microphone keeps its Me source');
}));

test('whichever sender switches away from a shared microphone, the shared one keeps its Me source',()=>fixture(async f=>{
 const [headset]=(await f.navigator.mediaDevices.getUserMedia({audio:true})).getAudioTracks();
 const [desk]=(await f.navigator.mediaDevices.getUserMedia({audio:true})).getAudioTracks();
 const second=new f.window.RTCPeerConnection();
 const a=micSender(headset.clone()),b=micSender(headset);
 f.peer.senders=[a];second.senders=[b];
 await f.start('mesh',{captureLocal:true,sourceOutcomes:true});
 const shared=f.captures[0].sourceTrackId;
 a.track=desk;await f.scan();
 const live=f.captures.filter(c=>!c.stopped);
 assert.equal(live.length,2,'both microphones record');
 assert.equal(new Set(live.map(c=>c.sourceTrackId)).size,2);
 const headsetCapture=live.find(c=>c.sourceTrackId===shared);
 assert.ok(headsetCapture,'the headset keeps the shared Me source');
 assert.equal(headsetCapture.enabled(),true);
}));

test('a microphone handed to another peer after its first peer closes keeps its Me source and stays audible',()=>fixture(async f=>{
 const [mic]=(await f.navigator.mediaDevices.getUserMedia({audio:true})).getAudioTracks();
 const second=new f.window.RTCPeerConnection();
 f.peer.senders=[micSender(mic)];
 await f.start('handoff',{captureLocal:true,sourceOutcomes:true});
 const me=f.captures[0];
 f.peer.close();second.senders=[micSender(mic)];await f.scan();
 const live=f.captures.filter(c=>!c.stopped);
 assert.equal(live.length,1,'one Me source after the handoff');
 assert.equal(live[0].sourceTrackId,me.sourceTrackId,'the handed-off microphone keeps its Me identity');
 assert.equal(live[0].enabled(),true,'Me is audible while the new peer sends it');
}));

test('generated page media keeps its identity when the page sends it',()=>fixture(async f=>{
 // A generated track (say a Web Audio voice changer) plays on the page before it is sent.
 const mic=new f.Track({id:'generated',label:'Processed voice',kind:'audio',readyState:'live',enabled:true,muted:false});
 f.render(mic);
 await f.start('preview-then-send',{captureLocal:true,sourceOutcomes:true});
 assert.deepEqual(f.captures.map(c=>c.kind),['media']);
 f.peer.senders=[micSender(mic)];await f.scan();
 const live=f.captures.filter(c=>!c.stopped);
 assert.deepEqual(live.map(c=>c.kind),['media']);
 assert.equal(live[0],f.captures[0]);
 assert.equal(live[0].enabled(),true);
}));

test('createMediaStreamTrackSource and MediaStreamTrackAudioSourceNode keep Me lineage and exclude display audio',()=>fixture(async f=>{
 for(const build of [(audio,track)=>audio.createMediaStreamTrackSource(track),(audio,track)=>new f.MediaStreamTrackAudioSourceNode(audio,{mediaStreamTrack:track})]){
  f.peer.senders=[];
  const [mic]=(await f.navigator.mediaDevices.getUserMedia({audio:true})).getAudioTracks();
  const [screen]=(await f.navigator.mediaDevices.getDisplayMedia({video:true,audio:true})).getAudioTracks();
  const audioMic=new f.AudioContext(),outMic=audioMic.createMediaStreamDestination();
  build(audioMic,mic).connect(outMic);
  const audioScreen=new f.AudioContext(),outScreen=audioScreen.createMediaStreamDestination();
  build(audioScreen,screen).connect(outScreen);
  f.peer.senders=[micSender(outMic.stream.getAudioTracks()[0]),micSender(outScreen.stream.getAudioTracks()[0])];
  const before=f.captures.length;
  await f.start('track-source',{captureLocal:true,sourceOutcomes:true});
  const added=f.captures.slice(before);
  assert.equal(added.length,1,'only the microphone track source is recorded as Me');
  assert.equal(added[0].kind,'local');
  await f.stop();
 }
}));

test('a rendered WebAudio receiver alias is recorded once and a processed mic preview stays out',()=>fixture(async f=>{
 const remote=f.remote(),mic=await f.navigator.mediaDevices.getUserMedia({audio:true});
 const context=new f.AudioContext();
 for(const track of [remote.receiver.track,mic.getAudioTracks()[0]]){
   const output=context.createMediaStreamDestination();
   context.createMediaStreamTrackSource(track).connect(output);
   f.render(output.stream.getAudioTracks()[0]);
 }
 await f.tick();remote.packets=10;await f.tick();await f.start();
 assert.deepEqual(f.captures.map(c=>c.kind),['remote']);
}));

test('a mixed Me span survives input mute and gates the shared audio during mute',()=>fixture(async f=>{
 const mic=await f.navigator.mediaDevices.getUserMedia({audio:true});
 const screen=await f.navigator.mediaDevices.getDisplayMedia({audio:true,video:true});
 await webAudioSenders(f,{mic,screen});await f.start();
 const me=f.captures[0];assert.ok(me.enabled());
 mic.getAudioTracks()[0].enabled=false;await f.scan();
 assert.equal(me.enabled(),false);assert.equal(me.stopped,false);
 mic.getAudioTracks()[0].enabled=true;await f.scan();
 assert.equal(me.enabled(),true);assert.deepEqual(f.captures,[me]);
}));

test('a worker-processed microphone keeps Me lineage, gates PCM on input mute, and excludes display/synthetic/split workers',()=>fixture(async f=>{
 const [mic]=(await f.navigator.mediaDevices.getUserMedia({audio:true})).getAudioTracks();
 const [screen]=(await f.navigator.mediaDevices.getDisplayMedia({audio:true,video:true})).getAudioTracks();
 const synthetic=new f.Track({id:'synthetic',label:'Oscillator',kind:'audio',readyState:'live',enabled:true,muted:false});
 const workerMic=new f.Worker(),workerScreen=new f.Worker(),workerSynth=new f.Worker(),workerSplitIn=new f.Worker(),workerSplitOut=new f.Worker();
 const micProc=new f.MediaStreamTrackProcessor({track:mic}),micGen=new f.MediaStreamTrackGenerator({kind:'audio'});
 workerMic.postMessage({in:micProc.readable,out:micGen.writable},{transfer:[micProc.readable,micGen.writable]});
 const screenProc=new f.MediaStreamTrackProcessor({track:screen}),screenGen=new f.MediaStreamTrackGenerator({kind:'audio'});
 workerScreen.postMessage({in:screenProc.readable,out:screenGen.writable},{transfer:[screenProc.readable,screenGen.writable]});
 const synthProc=new f.MediaStreamTrackProcessor({track:synthetic}),synthGen=new f.MediaStreamTrackGenerator({kind:'audio'});
 workerSynth.postMessage({in:synthProc.readable,out:synthGen.writable},{transfer:[synthProc.readable,synthGen.writable]});
 const splitProc=new f.MediaStreamTrackProcessor({track:mic.clone()}),splitGen=new f.MediaStreamTrackGenerator({kind:'audio'});
 workerSplitIn.postMessage({in:splitProc.readable},[splitProc.readable]);
 workerSplitOut.postMessage({out:splitGen.writable},[splitGen.writable]);
 f.peer.senders=[micSender(micGen),micSender(screenGen),micSender(synthGen),micSender(splitGen)];
 f.render(screenGen);
 await f.start('worker-lineage',{captureLocal:true,sourceOutcomes:true});
 assert.equal(f.captures.length,1,'only the worker-processed microphone is recorded as Me');
 const me=f.captures[0];
 assert.equal(me.kind,'local');
 assert.equal(me.enabled(),true);
 mic.enabled=false;await f.scan();
 assert.equal(me.enabled(),false,'muting the input microphone gates worker-generator PCM');
 assert.equal(me.stopped,false,'the Me span survives input mute');
 mic.enabled=true;await f.scan();
 assert.equal(me.enabled(),true,'unmuting resumes PCM on the same Me span');
 assert.deepEqual(f.captures,[me]);
}));

test('a failed span stop reports the affected source rather than dropping source identity',()=>fixture(async f=>{
 const remote=f.remote();await f.tick();remote.packets=10;await f.tick();
 await f.start('stop-fail',{sourceOutcomes:true});
 const entry=f.captures[0];
 remote.receiver.track.readyState='ended';
 await f.scan();
 const warning=f.messages.find(m=>m.type==='warning');
 assert.equal(warning.transient,false);
 assert.equal(warning.sourceTrackId,entry.sourceTrackId);
 assert.equal(warning.message,'span stop flush timed out');
 const lastSources=f.messages.filter(m=>m.type==='packet'&&m.packet.type==='sources').at(-1).packet.discoveredSources;
 assert.equal(lastSources.find(s=>s.sourceTrackId===entry.sourceTrackId)?.failed,true);
},{capture:async()=>({failed:false,async stop(){throw new Error('span stop flush timed out');}})}));
