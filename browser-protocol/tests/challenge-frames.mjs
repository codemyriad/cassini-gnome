// D-1217: security-challenge frames (Cloudflare Turnstile, hCaptcha, reCAPTCHA)
// never host a meeting, and they reject pages whose native WebRTC/WebAudio
// functions have been replaced. The loaded extension must leave them pristine
// while a meeting page and an ordinary embedded frame keep the hooks.
// Offline: every document is fulfilled by request routing; no live site is used.
import assert from 'node:assert/strict';
import {generateKeyPairSync} from 'node:crypto';
import {cp,mkdtemp,readFile,rm,writeFile} from 'node:fs/promises';
import os from 'node:os';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
const {chromium}=await import(process.env.PLAYWRIGHT_MODULE||'playwright');
const root=path.resolve(path.dirname(fileURLToPath(import.meta.url)),'..');
const manifest=JSON.parse(await readFile(path.join(root,'extension/manifest.json'),'utf8'));
// The isolated relay is excluded too, so no challenge frame reports a missing hook.
assert.equal(manifest.content_scripts,undefined);
const challenges=['https://challenges.cloudflare.com/cdn-cgi/challenge-platform/fixture',
 'https://newassets.hcaptcha.com/captcha/v1/fixture/static/hcaptcha.html',
 'https://www.google.com/recaptcha/api2/anchor?fixture=1',
 'https://recaptcha.google.com/recaptcha/api2/bframe?fixture=1',
 'https://www.recaptcha.net/recaptcha/api2/anchor?fixture=1'];
const ordinary=['https://meet.google.com/','https://embed.cassini.test/call/fixture'];
const tampered=['https://accessor.cassini.test/','https://proxy.cassini.test/'];
const temporary=await mkdtemp(path.join(os.tmpdir(),'cassini-challenge-frames-'));
let context;
try {
 const extension=path.join(temporary,'extension');
 await cp(path.join(root,'extension'),extension,{recursive:true});
 // A disposable signing key: installed native-host allowlists cannot reach this fixture.
 const key=generateKeyPairSync('rsa',{modulusLength:2048}).publicKey.export({type:'spki',format:'der'});
 // The fixture runs first in the same world and document_start injection as the shipped hooks.
 await writeFile(path.join(extension,'fixture.js'), `
   if (location.hostname === 'accessor.cassini.test') {
     globalThis.fixtureReads = 0;
     Object.defineProperty(RTCPeerConnection.prototype, 'setRemoteDescription', {
       get() { ++fixtureReads; throw new TypeError('Illegal invocation'); }
     });
   } else if (location.hostname === 'proxy.cassini.test') {
     globalThis.RTCPeerConnection = new Proxy(RTCPeerConnection, {
       get(target, key, receiver) {
         if (key === 'prototype') throw new TypeError('Unavailable prototype');
         return Reflect.get(target, key, receiver);
       }
     });
   }
 `);
 manifest.content_scripts=[{matches:['https://accessor.cassini.test/*','https://proxy.cassini.test/*'],js:['fixture.js'],world:'MAIN',run_at:'document_start'}];
 await writeFile(path.join(extension,'manifest.json'),JSON.stringify({...manifest,key:key.toString('base64')}));
 context=await chromium.launchPersistentContext(path.join(temporary,'profile'),{channel:'chromium',headless:true,
  args:['--no-proxy-server',`--disable-extensions-except=${extension}`,`--load-extension=${extension}`]});
 const worker=context.serviceWorkers()[0]||await context.waitForEvent('serviceworker');
 assert.equal(await worker.evaluate(()=>chrome.runtime.getManifest().version),manifest.version);
 // The worker starts before dynamic document-start registration finishes.
 // The first popup check awaits site registration before the fixture navigates.
 const popup=await context.newPage();
 await popup.goto('chrome-extension://'+new URL(worker.url()).host+'/popup.html');
 const tabId=await popup.evaluate(async ()=>(await chrome.tabs.getCurrent()).id);
 await popup.evaluate(tabId=>chrome.runtime.sendMessage({target:'background',type:'status',tabId,fresh:true}),tabId);
 await popup.close();
 assert.deepEqual((await worker.evaluate(()=>chrome.scripting.getRegisteredContentScripts())).map(s=>s.id).sort(),['cassini-isolated','cassini-main']);
 const frames=[ordinary[1],...challenges].map(url=>`<iframe src="${url}"></iframe>`).join('');
 await context.route('**/*',route=>{
  const url=route.request().url();
  if(url===ordinary[0])return route.fulfill({contentType:'text/html',body:`<!doctype html><title>Meeting fixture</title>${frames}`});
  if([...challenges,...tampered,ordinary[1]].includes(url))return route.fulfill({contentType:'text/html',body:'<!doctype html><title>Frame fixture</title>'});
  return route.abort();
 });
 const page=await context.newPage();
 await page.goto(ordinary[0],{waitUntil:'load'});
 const inspect=()=>{
  const native=fn=>typeof fn==='function'&&/\{\s*\[native code\]\s*\}\s*$/.test(Function.prototype.toString.call(fn));
  const pc=RTCPeerConnection.prototype,node=AudioNode.prototype,context=(globalThis.AudioContext||globalThis.webkitAudioContext).prototype;
  return {
   collector:Object.getOwnPropertyDescriptor(globalThis,'__cassiniCallEvidenceV1')!==undefined,
   hook:Object.getOwnPropertyDescriptor(globalThis,'__cassiniPageHook')!==undefined,
   streamThen:Object.getOwnPropertyDescriptor(MediaStream.prototype,'then')!==undefined,
   statsThen:Object.getOwnPropertyDescriptor(RTCStatsReport.prototype,'then')!==undefined,
   nativeFunctions:[pc.createOffer,pc.setRemoteDescription,pc.getStats,pc.close,node.connect,node.disconnect,
    context.createMediaStreamSource,MediaStreamTrack.prototype.clone,MediaStream.prototype.clone,
    RTCRtpSender.prototype.replaceTrack].every(native)
  };
 };
 const seen=new Set();
 for(const frame of page.frames()){
  const url=frame.url();seen.add(url);
  const state=await frame.evaluate(inspect);
  if(challenges.includes(url))assert.deepEqual(state,{collector:false,hook:false,streamThen:false,statsThen:false,nativeFunctions:true},
   'A challenge frame keeps native globals and prototypes: '+new URL(url).hostname);
  else {
   assert.ok(ordinary.includes(url),'Unexpected frame '+url);
   assert.equal(state.collector,false,'The meeting collector still runs at document start: '+new URL(url).hostname);
   assert.equal(state.hook,true,'The page hook still runs at document start: '+new URL(url).hostname);
   assert.equal(state.nativeFunctions,false,'The hook still observes WebRTC on ordinary pages');
  }
 }
 assert.deepEqual([...seen].sort(),[...challenges,...ordinary].sort());
 const errors=[];
 page.on('pageerror',error=>errors.push(error.message));
 page.on('console',message=>{if(message.type()==='error')errors.push(message.text())});
 for(const url of tampered){
  await page.goto(url);
  assert.deepEqual(await page.evaluate(()=>({
   marked:Object.hasOwn(globalThis,'__cassiniPageHook'),
   evidence:globalThis.__cassiniCallEvidenceV1?.read() ?? null,
   accessorReads:globalThis.fixtureReads??0
  })),{marked:false,evidence:null,accessorReads:0});
 }
 assert.deepEqual(errors,[]);
 console.log('Security-challenge frames keep native WebRTC/WebAudio; meeting and embedded frames keep the hooks.');
} finally {
 await context?.close().catch(()=>{});
 await rm(temporary,{recursive:true,force:true});
}
