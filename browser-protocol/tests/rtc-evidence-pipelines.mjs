// D-1278: worker pipeline lineage in the native collector, with real RTC media and
// fake browser devices in a loaded extension. Current Google Meet sends the
// microphone through a dedicated Worker: a MediaStreamTrackProcessor readable goes
// in, and the worker writes either a MediaStreamTrackGenerator (lowpass) or the
// encoded writable of a sender that has no track (WASM encoder). These are
// controlled models of that structure, not a live Meet session or app admission.
import assert from 'node:assert/strict';
import {EventEmitter} from 'node:events';
import {createServer} from 'node:http';
import {generateKeyPairSync,createHash} from 'node:crypto';
import {cp,mkdtemp,readFile,writeFile,rm} from 'node:fs/promises';
import os from 'node:os';import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {eventValue} from './support/event-value.mjs';
const {chromium}=await import(process.env.PLAYWRIGHT_MODULE||'playwright');
const root=path.resolve(path.dirname(fileURLToPath(import.meta.url)),'..');
const temporary=await mkdtemp(path.join(os.tmpdir(),'cassini-rtc-pipelines-'));
const server=createServer(async(request,response)=>{
  if(request.url==='/capture.js'||request.url==='/pcm-worklet.js'){
    response.setHeader('Content-Type','text/javascript');
    response.end(await readFile(path.join(root,'extension',request.url.slice(1))));
    return;
  }
  response.setHeader('Content-Type','text/html');
  response.end('<!doctype html><title>Worker pipeline fixture</title>');
});
await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));
const positive=['encoded-sender','lowpass-generator','encoded-worker-overflow'];
const negative=['encoded-split-workers','encoded-synthetic-processor','encoded-disabled-mic','generator-synthetic-processor','main-thread-pipe','getter-transfer-list'];

// Runs in the page. Two loopback PCs carry the sent audio, so the receive half is
// always genuine; the cases differ only in how the sent audio is fed.
async function build(fixture) {
  const link=async(a,b)=>{
    a.onicecandidate=event=>event.candidate&&b.addIceCandidate(event.candidate);
    b.onicecandidate=event=>event.candidate&&a.addIceCandidate(event.candidate);
    await a.setLocalDescription(await a.createOffer());await b.setRemoteDescription(a.localDescription);
    await b.setLocalDescription(await b.createAnswer());await a.setRemoteDescription(b.localDescription);
  };
  const connected=pc=>pc.connectionState==='connected'?undefined:new Promise(resolve=>pc.addEventListener('connectionstatechange',()=>{if(pc.connectionState==='connected')resolve()}));
  // The worker drains processor readables, forwards encoded frames, and copies
  // AudioData from a processor into a generator, as the product workers do.
  const source=`onmessage=event=>{const {drain,from,to,audioFrom,audioTo}=event.data;
    if(drain){const reader=drain.getReader();(async()=>{for(;;){const {value,done}=await reader.read();if(done)break;value.close()}})()}
    if(from&&to)from.pipeTo(to).catch(()=>{});
    if(audioFrom&&audioTo)audioFrom.pipeTo(audioTo).catch(()=>{});
  }`;
  const url=URL.createObjectURL(new Blob([source],{type:'text/javascript'}));
  const workers=[new Worker(url),new Worker(url)];
  const audio=new AudioContext(),oscillator=audio.createOscillator(),synthetic=audio.createMediaStreamDestination();
  oscillator.connect(synthetic);oscillator.start();await audio.resume();
  const syntheticTrack=()=>synthetic.stream.getAudioTracks()[0].clone();
  const mic=fixture.endsWith('-synthetic-processor')?null:await navigator.mediaDevices.getUserMedia({audio:true});
  const micTrack=mic?mic.getAudioTracks()[0]:syntheticTrack();
  if(fixture==='encoded-disabled-mic')micTrack.enabled=false;
  const sender=new RTCPeerConnection({encodedInsertableStreams:fixture.startsWith('encoded-')||fixture==='main-thread-pipe'||fixture==='getter-transfer-list'}),receiver=new RTCPeerConnection();
  const peers=[sender,receiver];
  if(fixture.includes('generator')){
    const processor=new MediaStreamTrackProcessor({track:micTrack}),generator=new MediaStreamTrackGenerator({kind:'audio'});
    sender.addTransceiver(generator,{direction:'sendonly'});
    workers[0].postMessage({audioFrom:processor.readable,audioTo:generator.writable},{transfer:[processor.readable,generator.writable]});
  }else{
    // A separate encoded flow supplies genuine encoded frames for the trackless sender.
    const template=new RTCPeerConnection({encodedInsertableStreams:true}),sink=new RTCPeerConnection();peers.push(template,sink);
    const frames=template.addTransceiver(syntheticTrack(),{direction:'sendonly'}).sender.createEncodedStreams();
    const transceiver=sender.addTransceiver('audio',{direction:'sendonly',streams:[new MediaStream]});
    const encoded=transceiver.sender.createEncodedStreams();encoded.readable.cancel().catch(()=>{});
    const processor=new MediaStreamTrackProcessor({track:micTrack});
    if(fixture==='main-thread-pipe'){
      processor.readable.pipeTo(new WritableStream({write(frame){frame.close()}})).catch(()=>{});
      frames.readable.pipeTo(encoded.writable).catch(()=>{});
    }else if(fixture==='getter-transfer-list'){
      const list=[processor.readable,frames.readable,encoded.writable];
      workers[0].postMessage({drain:processor.readable,from:frames.readable,to:encoded.writable},{get transfer(){return list}});
    }else{
      workers[0].postMessage({drain:processor.readable},[processor.readable]);
      workers[fixture==='encoded-split-workers'?1:0].postMessage({from:frames.readable,to:encoded.writable},{transfer:[frames.readable,encoded.writable]});
    }
    await link(template,sink);
  }
  await link(sender,receiver);
  await Promise.all(peers.map(connected));
  Object.assign(window,{fixturePeers:peers,fixtureMic:micTrack,fixtureWorkers:workers,fixtureAudio:audio});
}

try{
  const extension=path.join(temporary,'extension');await cp(path.join(root,'extension'),extension,{recursive:true});
  const manifestPath=path.join(extension,'manifest.json'),manifest=JSON.parse(await readFile(manifestPath,'utf8'));
  const key=generateKeyPairSync('rsa',{modulusLength:2048}).publicKey.export({type:'spki',format:'der'});
  manifest.key=key.toString('base64');await writeFile(manifestPath,JSON.stringify(manifest));
  const id=[...createHash('sha256').update(key).digest('hex').slice(0,32)].map(c=>String.fromCharCode(97+parseInt(c,16))).join('');
  assert.notEqual(id,'pcafdaahfhjiolfpfnlhmljfgoabbaij');
  for(const fixture of [...positive,...negative].filter(name=>!process.env.CASSINI_RTC_CASE||name===process.env.CASSINI_RTC_CASE)){
    const context=await chromium.launchPersistentContext(path.join(temporary,'profile-'+fixture),{channel:'chromium',headless:true,
      permissions:['microphone'],args:['--disable-audio-output','--autoplay-policy=no-user-gesture-required',
      '--use-fake-device-for-media-stream','--use-fake-ui-for-media-stream','--allow-loopback-in-peer-connection','--disable-features=WebRtcHideLocalIpsWithMdns',
      `--disable-extensions-except=${extension}`,`--load-extension=${extension}`,`--allowlisted-extension-id=${id}`]});
    try{
      const page=await context.newPage();
      await page.goto(`http://127.0.0.1:${server.address().port}/${fixture}`);
      assert.equal(await page.evaluate(()=>__cassiniCallEvidenceV1.read()?.version),2,'collector installed at document start');
      await page.evaluate(build,fixture);
      if(positive.includes(fixture)){
        // Failure-only bound: the collector samples once per second.
        await page.waitForFunction(()=>{const value=__cassiniCallEvidenceV1.read();return value.cohortQualified&&value.capturedSendingPeers===1&&value.receivedPeers>=1&&value.sentVersion>0},null,{timeout:30000});
        if(fixture==='encoded-worker-overflow'){
          // After qualification the worker receives 17 more live microphones, past its 16-track bound.
          // Closing every peer and stopping the 16 it retained must not end the episode while the
          // seventeenth microphone is live: the qualified endpoint is the worker, with its overflow latch.
          await page.evaluate(()=>{
            const clones=Array.from({length:17},()=>fixtureMic.clone()),readables=clones.map(track=>new MediaStreamTrackProcessor({track}).readable);
            fixtureWorkers[0].postMessage({held:readables},readables);
            for(const pc of fixturePeers)pc.close();fixtureMic.stop();for(const track of clones.slice(0,15))track.stop();
            window.fixtureWatch={from:__cassiniCallEvidenceV1.read().revision,ended:false,live:clones.slice(15)};
          });
          await page.waitForFunction(()=>{
            const value=__cassiniCallEvidenceV1.read();if(value.ended)fixtureWatch.ended=true;
            return fixtureWatch.ended||value.revision>=fixtureWatch.from+4;
          },null,{timeout:30000});
          assert.deepEqual(await page.evaluate(()=>({ended:fixtureWatch.ended,live:fixtureWatch.live.map(track=>track.readyState)})),{ended:false,live:['live','live']},fixture);
          console.log('PASS worker pipeline overflow:',fixture,'— a worker past its microphone bound never ends the episode while a microphone it holds is live');
          continue;
        }
        if(fixture==='lowpass-generator'){
          // Qualified worker-generator topology must also emit local audio with captureLocal: true.
          const packets=[],errors=[],received=new EventEmitter();
          await page.exposeFunction('recordPacket',packet=>{packets.push(packet);received.emit('packet')});
          await page.exposeFunction('recordFailure',message=>errors.push(message));
          await page.evaluate(()=>{
            window.fixtureReady=false;window.fixtureStopped=false;
            window.addEventListener('message',async event=>{
              if(event.source!==window||event.data?.channel!=='cassini-page')return;
              const message=event.data;
              if(message.type==='packet'){
                await window.recordPacket(message.packet);
                window.postMessage({channel:'cassini-control',type:'ack',token:'fixture',request:message.request},'*');
              }else if(message.type==='ready')window.fixtureReady=true;
              else if(message.type==='stopped')window.fixtureStopped=true;
              else if(['error','warning'].includes(message.type))window.recordFailure(message.type);
            });
            window.postMessage({channel:'cassini-control',type:'start',token:'fixture',captureLocal:true,origin:Date.now(),
              moduleURL:location.origin+'/capture.js',workletURL:location.origin+'/pcm-worklet.js'},'*');
          });
          await page.waitForFunction(()=>window.fixtureReady,null,{timeout:30000});
          const pcmBytes=id=>packets.filter(p=>p.type==='audio'&&p.id===id).reduce((sum,p)=>sum+Buffer.from(p.pcm,'base64').length,0);
          await eventValue(changed=>{received.on('packet',changed);return()=>received.off('packet',changed)},()=>{
            const tracks=packets.filter(p=>p.type==='track');
            const local=tracks.find(p=>p.kind==='local'),remote=tracks.find(p=>p.kind==='remote');
            return local&&remote&&pcmBytes(local.id)>0&&pcmBytes(remote.id)>0;
          },{label:'local and remote worker-generator audio',timeout:30000});
          await page.evaluate(()=>window.postMessage({channel:'cassini-control',type:'stop',token:'fixture'},'*'));
          await page.waitForFunction(()=>window.fixtureStopped,null,{timeout:30000});
          assert.deepEqual(errors,[],'worker-generator capture emitted no errors or warnings');
          console.log('PASS worker pipeline capture:',fixture,'— captureLocal emits local and remote audio');
        }
        // The captured endpoint is the microphone: closing every peer and ending it ends the episode.
        await page.evaluate(()=>{for(const pc of fixturePeers)pc.close();fixtureMic.stop()});
        await page.waitForFunction(()=>__cassiniCallEvidenceV1.read().ended===true,null,{timeout:30000});
        console.log('PASS worker pipeline positive:',fixture,'— captured sender qualifies; ending the microphone ends it');
      }else{
        // Watch several fresh samples with genuine send and receive progress; none may qualify.
        await page.evaluate(()=>{window.fixtureWatch={from:__cassiniCallEvidenceV1.read().revision,qualified:false,received:false}});
        await page.waitForFunction(()=>{
          const value=__cassiniCallEvidenceV1.read();
          if(value.cohortQualified||value.capturedSendingPeers>0)fixtureWatch.qualified=true;
          if(value.receivedPeers>0&&value.receivedVersion>0)fixtureWatch.received=true;
          return fixtureWatch.qualified||(fixtureWatch.received&&value.revision>=fixtureWatch.from+4);
        },null,{timeout:30000});
        assert.deepEqual(await page.evaluate(()=>({qualified:fixtureWatch.qualified,received:fixtureWatch.received})),{qualified:false,received:true},fixture);
        const sent=await page.evaluate(async()=>{let packets=0;(await fixturePeers[0].getStats()).forEach(report=>{if(report.type==='outbound-rtp'&&report.kind==='audio')packets+=report.packetsSent});return packets});
        assert.ok(sent>0,`${fixture}: the sender really sent audio`);
        if(fixture==='encoded-disabled-mic'){
          await page.evaluate(()=>{fixtureMic.enabled=true});
          await page.waitForFunction(()=>__cassiniCallEvidenceV1.read().cohortQualified===true,null,{timeout:30000});
        }
        console.log('PASS worker pipeline negative:',fixture,'— sent audio without a worker-held microphone stays unqualified'+(fixture==='encoded-disabled-mic'?'; enabling the microphone qualifies':''));
      }
    }finally{await context.close()}
  }
}finally{await new Promise(resolve=>server.close(resolve));await rm(temporary,{recursive:true,force:true})}
