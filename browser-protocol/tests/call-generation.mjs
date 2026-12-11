// calls-v2 keeps a call through same-document routes, remote mute and overlapping peers.
import assert from 'node:assert/strict';
import {EventEmitter} from 'node:events';
import {createServer} from 'node:http';
import {readFile} from 'node:fs/promises';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {connectReceiveSlots,switchReceiveSlot,muteSlot} from '../scenarios/product-topologies.mjs';
import {eventValue} from './support/event-value.mjs';
const root=path.resolve(path.dirname(fileURLToPath(import.meta.url)),'..');
const {chromium}=await import(process.env.PLAYWRIGHT_MODULE||'playwright');
const server=createServer(async(request,response)=>{
 if(['/capture.js','/pcm-worklet.js'].includes(request.url)){
  response.setHeader('Content-Type','text/javascript');
  response.end(await readFile(path.join(root,'extension',request.url.slice(1))));
 }else response.end('<!doctype html><title>Call generations</title>');
});
await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));
const address=`http://127.0.0.1:${server.address().port}/`;
const packets=[],notices=[];let browser;
const updates=new EventEmitter();
function observe(kind,read,label){
 return eventValue(changed=>{
  updates.on(kind,changed);
  return ()=>updates.off(kind,changed);
 },read,{label});
}
function pcm(id){return Buffer.concat(packets.filter(p=>p.type==='audio'&&p.id===id).map(p=>Buffer.from(p.pcm,'base64')));}
function power(data,frequency){
 const count=12000,start=data.length/2-count;if(start<0)return 0;
 let real=0,imaginary=0;
 for(let i=0;i<count;i++){const v=data.readInt16LE((start+i)*2)/32768;real+=v*Math.cos(2*Math.PI*frequency*i/48000);imaginary+=v*Math.sin(2*Math.PI*frequency*i/48000);}
 return(real**2+imaginary**2)/count**2;
}
try{
 browser=await chromium.launch({headless:true,args:['--autoplay-policy=no-user-gesture-required','--allow-loopback-in-peer-connection','--disable-features=WebRtcHideLocalIpsWithMdns']});
 const context=await browser.newContext(),page=await context.newPage(),remoteA=await context.newPage(),remoteB=await context.newPage();
 await page.addInitScript({path:path.join(root,'extension/page-hook.js')});
 await page.exposeFunction('acceptPacket',packet=>{packets.push(packet);updates.emit('packet');});
 await page.exposeFunction('acceptNotice',notice=>{notices.push(notice);updates.emit('notice');});
 await page.goto(address);await remoteA.goto(address);await remoteB.goto(address);
 await page.evaluate(()=>{
  const {port1,port2}=new MessageChannel();
  window.fixturePort=port1;
  port1.onmessage=async ({data:message})=>{
   if(message.type==='packet'){
    const packet=message.packet;
    if(packet.type==='audio') packet.pcm=Array.from(new Uint8Array(packet.pcm));
    await acceptPacket({...packet,token:message.token});
    port1.postMessage({type:'ack',token:message.token,request:message.request});
   }else await acceptNotice(message);
  };
  window.dispatchEvent(new MessageEvent('cassini-port',{ports:[port2]}));
 });
 async function command(type,token){
  await page.evaluate(({type,token})=>fixturePort.postMessage({type,token,captureLocal:false,sourceOutcomes:true,origin:Date.now(),moduleURL:location.origin+'/capture.js',workletURL:location.origin+'/pcm-worklet.js'}),{type,token});
  await observe('notice',()=>notices.some(n=>n.type===(type==='start'?'ready':'stopped')&&n.token===token),`${type} ${token}`);
 }
 async function track(token,frequency,oldFrequency){
  return observe('packet',()=>{
   const item=packets.find(p=>p.type==='track'&&p.token===token);
   if(!item)return null;
   const data=pcm(item.id);
   if(data.length<96000)return null;
   const wanted=power(data,frequency);
   return wanted>0.001&&(!oldFrequency||power(data,oldFrequency)<wanted*0.01)?item:null;
  },`actual ${frequency} Hz under token ${token}`);
 }
 const discoveries=()=>notices.filter(n=>n.type==='discovery');
 await connectReceiveSlots(page,remoteA,[[440]]);
 const first=await observe('notice',()=>discoveries().find(n=>n.sourceCount===1&&n.callId),'first connected remote');
 await command('start','A');
 await track('A',440);
 await muteSlot(remoteA,0);
 await page.evaluate(()=>{window.oldPeer=topologyPeer;history.pushState({},'','/next');});
 await connectReceiveSlots(page,remoteB,[[880]]);
 const overlap=await observe('notice',()=>discoveries().find(n=>n.sourceCount===2),'overlapping replacement peer');
 assert.equal(overlap.callId,first.callId);
 await page.evaluate(()=>oldPeer.close());
 await command('stop','A');
 await command('start','B');
 const b=await track('B',880,440);
 await switchReceiveSlot(remoteB,0,[990]);
 const reused=await track('B',990,880);
 assert.equal(reused.id,b.id);
 await command('stop','B');
 assert.ok(discoveries().filter(n=>n.sourceCount>0).every(n=>n.callId===first.callId));
 await page.evaluate(()=>topologyPeer.close());
 await observe('notice',()=>discoveries().at(-1)?.callId===null,'all connections closed');
 await connectReceiveSlots(page,remoteA,[[440]]);
 const next=await observe('notice',()=>discoveries().at(-1)?.callId,'subsequent call');
 assert.notEqual(next,first.callId);
 console.log('PASS call identity survives mute, same-document navigation and receiver replacement; closing every peer permits a new call');
}finally{await browser?.close();server.close();}
