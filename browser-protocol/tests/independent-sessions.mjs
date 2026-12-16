import {enableFixtureSite} from './support/enable-fixture-site.mjs';
// SPDX-License-Identifier: GPL-3.0-or-later
// Loaded extension, real WebRTC and native framing; private fixture control broker.
// ZIRMETO_NATIVE_HOST/ZIRMETO_CONTROL_NATIVE_HOST can select the product adapters.
import assert from 'node:assert/strict';
import {EventEmitter} from 'node:events';
import {watch} from 'node:fs';
import {createServer as httpServer} from 'node:http';
import {createServer as unixServer} from 'node:net';
import {execFileSync} from 'node:child_process';
import {mkdtemp,mkdir,readFile,writeFile,chmod,rm,readdir} from 'node:fs/promises';
import path from 'node:path';import os from 'node:os';import {fileURLToPath} from 'node:url';
import {connectReceiveSlots} from '../scenarios/product-topologies.mjs';
import {eventValue} from './support/event-value.mjs';
const {chromium}=await import(process.env.PLAYWRIGHT_MODULE||'playwright');
const root=path.resolve(path.dirname(fileURLToPath(import.meta.url)),'..');
const extension=path.resolve(process.env.ZIRMETO_TEST_EXTENSION||path.join(root,'extension'));
const id='pcafdaahfhjiolfpfnlhmljfgoabbaij';
if(process.env.ZIRMETO_ISOLATED_AUDIO!=='1')throw Error('Use the private audio harness, never the desktop sound server.');
const pulse=process.env.PULSE_SERVER||'';
if(!/^unix:\/tmp\/zirmeto-audio-[^/]+\/pulse\.sock$/.test(pulse)&&!(process.env.CI==='true'&&/^unix:\/run\/user\/\d+\/pulse\/native$/.test(pulse)))throw Error('A private Pulse socket is required.');
function pactl(...args){return execFileSync('pactl',['--server='+pulse,...args],{encoding:'utf8'}).trim();}
const sink=pactl('get-default-sink');
assert.ok(['zirmeto_desktop','zirmeto_ci'].includes(sink));
const temporary=await mkdtemp(path.join(os.tmpdir(),'zirmeto-independent-'));
const profile=path.join(temporary,'profile'),audioRoot=path.join(temporary,'audio');
await mkdir(audioRoot);await mkdir(profile);
const socketPath=path.join(temporary,'control.sock'),events=[];
const packets=new EventEmitter();
let control,context,remoteBrowser;
const server=unixServer(connection=>{
 control=connection;
 let pending='';
 connection.setEncoding('utf8');
 connection.on('data',data=>{
  pending+=data;
  for(let end;(end=pending.indexOf('\n'))>=0;){
   events.push(JSON.parse(pending.slice(0,end)));
   pending=pending.slice(end+1);
   packets.emit('packet');
  }
 });
});
await new Promise(resolve=>server.listen(socketPath,resolve));
const web=httpServer((_req,response)=>response.end('<!doctype html><title>Zirmeto isolated source fixture</title><button>Join</button>'));
await new Promise(resolve=>web.listen(0,'127.0.0.1',resolve));
const address=`http://127.0.0.1:${web.address().port}/`;
function observePacket(read,label,timeout=20000){
 return eventValue(changed=>{
  packets.on('packet',changed);
  return ()=>packets.off('packet',changed);
 },read,{label,timeout});
}
let sequence=0;
async function command(action,tabId,extra={},timeout=20000){
 const requestId='independent-'+(++sequence);
 control.write(JSON.stringify({type:'command',requestId,action,tabId,mode:'tracks',independent:true,captureLocal:false,microphone:false,...extra})+'\n');
 const result=await observePacket(()=>events.find(e=>e.type==='result'&&e.requestId===requestId),requestId,timeout);
 assert.equal(result.ok,true,JSON.stringify(result));
 return result.status;
}
async function manifest(directory){return JSON.parse(await readFile(path.join(directory,'session.json')));}
async function count(directory){return (await manifest(directory)).tracks.reduce((n,t)=>n+t.frames,0);}
function waitForFrames(directory,minimum,label){
 return eventValue((changed,fail)=>{
  // Watch the directory so an atomic replacement of session.json wakes the read.
  const watcher=watch(directory,(_event,name)=>{if(!name||name==='session.json')changed();});
  watcher.on('error',fail);
  return ()=>watcher.close();
 },async()=>{
  try{return await count(directory)>=minimum;}
  catch(error){if(error.code==='ENOENT'||error instanceof SyntaxError)return false;throw error;}
 },{label,timeout:20000});
}
function power(data,frequency,rate=48000){const n=12000,start=data.length/2-n;assert.ok(start>=0);let re=0,im=0;for(let i=0;i<n;i++){const sample=data.readInt16LE((start+i)*2)/32768;re+=sample*Math.cos(2*Math.PI*frequency*i/rate);im+=sample*Math.sin(2*Math.PI*frequency*i/rate);}return(re*re+im*im)/(n*n);}
const report={sink,pulse:'private',cases:[]};
const meetings=[];
try {
  const hosts=path.join(profile,'NativeMessagingHosts');await mkdir(hosts);
  const names = JSON.parse(await readFile(path.join(root,'conformance/control/host-names.json'),'utf8'));
  const {capture, control: controlName} = process.argv.includes('--legacy-only') ? names.legacy : names.preferred;
  for(const [name,fixture,configured] of [
    [capture,'browser_host_fixture.py',process.env.ZIRMETO_NATIVE_HOST],
    [controlName,'control_host_fixture.py',process.env.ZIRMETO_CONTROL_NATIVE_HOST],
  ]){
    const host=path.join(temporary,name+'.py');
    const source=path.join(root,'tests',fixture);
    const environment=`import os\nos.environ['ZIRMETO_LIBRARY_DIR']=${JSON.stringify(audioRoot)}\n`;
    const program=environment+(configured
      ? `import os\nos.environ['ZIRMETO_CONTROL_SOCKET']=${JSON.stringify(socketPath)}\nos.execv(${JSON.stringify(path.resolve(configured))},[${JSON.stringify(path.resolve(configured))}])\n`
      : `import os,sys\nos.environ['ZIRMETO_CONTROL_SOCKET']=${JSON.stringify(socketPath)}\nsys.argv=[${JSON.stringify(source)},${JSON.stringify(audioRoot)}]\nexec(compile(open(sys.argv[0]).read(),sys.argv[0],'exec'))\n`);
    await writeFile(host,'#!/usr/bin/env python3\n'+program);await chmod(host,0o700);
    await writeFile(path.join(hosts,name+'.json'),JSON.stringify({name,description:'Zirmeto private concurrency fixture',path:host,type:'stdio',allowed_origins:[`chrome-extension://${id}/`]}));
  }
  context=await chromium.launchPersistentContext(profile,{channel:'chromium',headless:true,ignoreDefaultArgs:['--mute-audio'],args:[`--disable-extensions-except=${extension}`,`--load-extension=${extension}`,`--allowlisted-extension-id=${id}`,'--autoplay-policy=no-user-gesture-required','--allow-loopback-in-peer-connection','--disable-features=WebRtcHideLocalIpsWithMdns']});
  const worker=context.serviceWorkers()[0]||await context.waitForEvent('serviceworker');
  assert.equal(new URL(worker.url()).host,id);
  await enableFixtureSite(context,id,address);
  remoteBrowser=await chromium.launch({headless:true,args:['--autoplay-policy=no-user-gesture-required','--allow-loopback-in-peer-connection','--disable-features=WebRtcHideLocalIpsWithMdns']});
  const remoteContext=await remoteBrowser.newContext();
  for(const [index,frequency] of [440,880].entries()){
    const page=await context.newPage(),remote=await remoteContext.newPage();await page.goto(address);await remote.goto(address);await page.click('button');
    await page.evaluate(index=>document.title='Independent meeting '+(index+1),index);
    await connectReceiveSlots(page,remote,[[frequency]]);
    // Two rendered aliases of one receiver exercise clone dedup. Muting tab
    // and sink below must not stop this source's recording graph.
    await page.evaluate(async()=>{const track=topologyPeer.getReceivers()[0].track;for(const value of [track,track.clone()]){const audio=document.createElement('audio');audio.srcObject=new MediaStream([value]);audio.autoplay=true;document.body.append(audio);await audio.play();}});
    meetings.push({page,remote,frequency});
  }
  const hello=await observePacket(()=>events.find(e=>e.type==='hello'&&e.capabilities?.includes('independent-sessions-v1')),'capability handshake');
  assert.ok(hello.capabilities.includes('calls-v2'));
  const inventory=await observePacket(()=>{
    const latest=events.findLast(e=>e.type==='meetings');
    const active=latest?.meetings.filter(m=>m.title.startsWith('Independent meeting')&&m.sourceCount>0&&m.heard===true);
    return active?.length===2?latest:null;
  },'two active calls');
  for(const [index,meeting] of meetings.entries())meeting.tabId=inventory.meetings.find(m=>m.title==='Independent meeting '+(index+1)).tabId;
  pactl('set-sink-mute',sink,'1');assert.match(pactl('get-sink-mute',sink),/yes/);
  for(const meeting of meetings)await worker.evaluate(tabId=>chrome.tabs.update(tabId,{muted:true}),meeting.tabId);
  assert.ok(await worker.evaluate(async tabs=>(await Promise.all(tabs.map(id=>chrome.tabs.get(id)))).every(tab=>tab.mutedInfo.muted),meetings.map(m=>m.tabId)));
  // Block the actual management start for one tab, not merely the exported
  // background start() helper used by the old VM reservation test. Another
  // tab's command must complete without releasing this lookup.
  await worker.evaluate(heldTab => {
    const get = chrome.tabs.get.bind(chrome.tabs);
    let release, entered;
    const gate = new Promise(resolve => release = resolve);
    globalThis.zirmetoLookupEntry = new Promise(resolve => entered = resolve);
    globalThis.zirmetoHeldLookupEntered = false;
    globalThis.zirmetoReleaseLookup = () => { chrome.tabs.get = get; release(); };
    chrome.tabs.get = async id => {
      if (id === heldTab) {
        globalThis.zirmetoHeldLookupEntered = true;
        entered(true);
        await gate;
      }
      return get(id);
    };
  }, meetings[0].tabId);
  const heldStart = command('start',meetings[0].tabId);
  heldStart.catch(() => {}); // Preserve the original failure if a later assertion fails.
  try {
    // The worker promise is the entry event. The helper supplies the hang guard.
    await eventValue(()=>()=>{},()=>worker.evaluate(()=>globalThis.zirmetoLookupEntry),{label:'held management lookup',timeout:20000});
    const second = await command('start',meetings[1].tabId,{},5000);
    meetings[1].directory = second.path;
    assert.equal(await worker.evaluate(() => globalThis.zirmetoHeldLookupEntered),true);
    report.pendingLookupIsolation = true;
  } finally { await worker.evaluate(() => globalThis.zirmetoReleaseLookup()); }
  meetings[0].directory = (await heldStart).path;
  for(const meeting of meetings)assert.ok(path.resolve(meeting.directory).startsWith(audioRoot+path.sep),'test capture must stay inside its private Library');
  assert.notEqual(meetings[0].directory,meetings[1].directory,'independent native host creates distinct folders');
  await Promise.all(meetings.map(m=>waitForFrames(m.directory,96000,'complete samples while muted')));
  for(const meeting of meetings){const value=await manifest(meeting.directory);assert.equal(value.tracks.length,1,'receiver and its media clone share one source');const track=value.tracks[0];assert.equal(track.kind,'remote');const raw=(await readFile(path.join(meeting.directory,track.file))).subarray(44);const target=power(raw,meeting.frequency),other=power(raw,meeting.frequency===440?880:440);assert.ok(target>0.001,'muted source tone is present');assert.ok(other<target*0.01,'no bleed between independent meetings');report.cases.push({frequency:meeting.frequency,frames:track.frames,tonePower:target,otherPower:other,sinkMuted:true,tabMuted:true});}
  // A new control connection must recover both sessions without restarting audio.
  const previous = control, offset = events.length;
  previous.end();
  await observePacket(() => control !== previous && events.slice(offset).find(event =>
    event.type === 'status' && event.sessions?.length === 2), 'control reconnect');
  assert.deepEqual((await readdir(audioRoot)).sort(), meetings.map(m=>path.basename(m.directory)).sort(),
    'one recording per start across reconnect');
  const stopped=await command('stop',meetings[0].tabId);assert.equal(stopped.sessions.length,1);assert.equal(stopped.sessions[0].tabId,meetings[1].tabId);
  const firstFrames=await count(meetings[0].directory),secondFrames=await count(meetings[1].directory);
  await waitForFrames(meetings[1].directory,secondFrames+48000,'second meeting continues after first Stop');
  assert.equal(await count(meetings[0].directory),firstFrames);
  await command('stop',meetings[1].tabId);
  assert.equal((await manifest(meetings[0].directory)).state,'completed');assert.equal((await manifest(meetings[1].directory)).state,'completed');
  report.independentStop=true;
  // D33 opt-in: the loaded extension retains its native port/token/origin over
  // a real document reload. The fixture broker observes wire state; desktop
  // policy timing and system fallback are separately checked by shared vectors.
  assert.ok(hello.capabilities.includes('page-state-v1'));
  const retained=[];
  for(const meeting of meetings) {
    const state=await command('start',meeting.tabId,{keepOnNavigation:true});
    meeting.directory=state.path;
    retained.push({tabId:meeting.tabId,path:state.path,captureId:state.sessions.find(s=>s.tabId===meeting.tabId).captureId});
  }
  await Promise.all(meetings.map(m=>waitForFrames(m.directory,96000,'retained sessions have complete PCM')));
  const folderNames=(await readdir(audioRoot)).sort();
  const beforeReload=await manifest(meetings[0].directory);
  await meetings[0].page.reload();
  const currentStatus=()=>events.findLast(e=>e.type==='status');
  await observePacket(()=>currentStatus()?.sessions.some(s=>s.tabId===meetings[0].tabId&&s.pageState==='present'),'new document status');
  const secondBeforeReload=await count(meetings[1].directory);
  await waitForFrames(meetings[1].directory,secondBeforeReload+48000,'unrelated call continues through reload');
  assert.equal((await manifest(meetings[0].directory)).state,'recording','page reload must not finalize the host');
  const same=currentStatus().sessions.find(s=>s.tabId===meetings[0].tabId);
  assert.equal(same.captureId,retained[0].captureId);assert.equal(same.path,retained[0].path);
  await meetings[0].remote.close();
  meetings[0].remote=await remoteContext.newPage();await meetings[0].remote.goto(address);
  await meetings[0].page.click('button');
  await connectReceiveSlots(meetings[0].page,meetings[0].remote,[[meetings[0].frequency]]);
  await waitForFrames(meetings[0].directory,beforeReload.tracks.reduce((n,t)=>n+t.frames,0)+96000,'new document PCM in original folder');
  const afterReload=await manifest(meetings[0].directory);
  assert.ok(afterReload.tracks.length>beforeReload.tracks.length,'returned document has a fresh source span');
  assert.deepEqual((await readdir(audioRoot)).sort(),folderNames,'reload never creates a second folder');
  assert.equal(currentStatus().sessions.find(s=>s.tabId===meetings[0].tabId).captureId,retained[0].captureId);
  await meetings[1].page.close();
  await observePacket(()=>currentStatus()?.sessions.some(s=>s.tabId===meetings[1].tabId&&s.pageState==='closed'),'real tabs.onRemoved reports closed');
  assert.equal((await manifest(meetings[1].directory)).state,'recording','app owns the closed-tab Stop deadline');
  await command('stop',meetings[1].tabId,{reason:'tabClosed'});
  const continued=await count(meetings[0].directory);
  await waitForFrames(meetings[0].directory,continued+48000,'returned call survives the other tab close');
  await command('stop',meetings[0].tabId,{reason:'appQuit'});
  for(const [index,reason] of [[0,'appQuit'],[1,'tabClosed']]) {
    const value=await manifest(meetings[index].directory),ends=(value.events||[]).filter(e=>e.type==='end');
    assert.equal(value.state,'completed');assert.equal(ends.length,1);assert.equal(ends[0].reason,reason);
  }
  report.callLifecycle={reloadSameFolder:true,sameCaptureId:true,continuedOtherCall:true,realClosedPageState:true,endReasons:['appQuit','tabClosed']};
  await mkdir(path.join(root,'artifacts'),{recursive:true});await writeFile(path.join(root,'artifacts/independent-sessions.json'),JSON.stringify(report,null,2)+'\n');
  console.log('PASS two independent native sessions: private sink and both tabs muted, isolated tones, clone dedup, individual Stop preserves other capture');
} catch(error) {
  report.error=String(error.stack||error);report.events=events.slice(-100);
  report.manifests=[];
  for(const meeting of meetings)if(meeting.directory){try{report.manifests.push(await manifest(meeting.directory));}catch(failure){report.manifests.push({error:String(failure)});}}
  await mkdir(path.join(root,'artifacts'),{recursive:true});await writeFile(path.join(root,'artifacts/independent-failure.json'),JSON.stringify(report,null,2)+'\n');
  throw error;
} finally {
  pactl('set-sink-mute',sink,'0');await context?.close();await remoteBrowser?.close();control?.destroy();server.close();web.close();await rm(temporary,{recursive:true,force:true});
}
