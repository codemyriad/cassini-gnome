// D-1278: exercise the shipped page hook with real RTC media and fake devices. Current Google Meet sends the
// microphone through a dedicated Worker: a MediaStreamTrackProcessor readable goes
// in, and the worker writes either a MediaStreamTrackGenerator (lowpass) or the
// encoded writable of a sender that has no track (WASM encoder). These are
// controlled models of that structure, not a live Meet session or app admission.
import assert from 'node:assert/strict';
import {createServer} from 'node:http';
import {readFile} from 'node:fs/promises';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
const {chromium}=await import(process.env.PLAYWRIGHT_MODULE||'playwright');
const root=path.resolve(path.dirname(fileURLToPath(import.meta.url)),'..');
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
const fixtures=['encoded-sender','lowpass-generator','encoded-split-workers','encoded-synthetic-processor','encoded-disabled-mic','generator-synthetic-processor','main-thread-pipe','getter-transfer-list'];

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

const browser = await chromium.launch({channel:'chromium',headless:true,args:[
  '--disable-audio-output','--autoplay-policy=no-user-gesture-required','--use-fake-device-for-media-stream',
  '--use-fake-ui-for-media-stream','--allow-loopback-in-peer-connection','--disable-features=WebRtcHideLocalIpsWithMdns',
]});
try {
  for (const fixture of fixtures.filter(name=>!process.env.CASSINI_RTC_CASE||name===process.env.CASSINI_RTC_CASE)) {
    const context=await browser.newContext({permissions:['microphone']});
    try {
      const page=await context.newPage();
      await page.addInitScript({path:path.join(root,'extension/page-hook.js')});
      await page.goto(`http://127.0.0.1:${server.address().port}/${fixture}`);
      await page.evaluate(()=>{
        const {port1,port2}=new MessageChannel();
        window.pipelinePort=port1;
        window.discovery=[];
        window.trackKinds=new Map();
        window.audioKinds=new Set();
        window.errors=[];
        port1.onmessage=({data})=>{
          if (data.type==='discovery') discovery.push(data);
          if (data.type==='stopped') window.stopped=true;
          if (data.type==='error'||data.type==='warning') errors.push(data.type);
          if (data.type==='packet') {
            const packet=data.packet;
            if (packet.type==='track') trackKinds.set(packet.id,packet.kind);
            if (packet.type==='audio'&&packet.pcm instanceof ArrayBuffer&&packet.pcm.byteLength)
              audioKinds.add(trackKinds.get(packet.id));
            port1.postMessage({type:'ack',token:data.token,request:data.request});
          }
        };
        window.dispatchEvent(new MessageEvent('cassini-port',{ports:[port2]}));
      });
      await page.evaluate(build,fixture);
      await page.waitForFunction(()=>discovery.at(-1)?.callId&&discovery.at(-1).sourceCount>0);
      if (fixture==='lowpass-generator') {
        await page.evaluate(()=>pipelinePort.postMessage({type:'start',token:'fixture',captureLocal:true,origin:Date.now(),
          moduleURL:location.origin+'/capture.js',workletURL:location.origin+'/pcm-worklet.js'}));
        await page.waitForFunction(()=>audioKinds.has('local')&&audioKinds.has('remote'));
        await page.evaluate(()=>pipelinePort.postMessage({type:'stop',token:'fixture'}));
        await page.waitForFunction(()=>window.stopped);
        assert.deepEqual(await page.evaluate(()=>errors),[]);
      }
      await page.evaluate(()=>{for(const pc of fixturePeers)pc.close()});
      await page.waitForFunction(()=>discovery.at(-1)?.callId===null);
      console.log('PASS remote audio detection through worker pipeline',fixture);
    } finally { await context.close(); }
  }
} finally {
  await browser.close();
  await new Promise(resolve=>server.close(resolve));
}
