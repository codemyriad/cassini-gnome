// The popup's call verdict comes from the page alone: it must not depend on the Cassini app being connected,
// open or running, nor on the worker having already read the page before the popup opened.
const {test}=require('node:test');const assert=require('node:assert/strict');
const {setup,until}=require('./support/app-control-harness.cjs');
const rpc=(app,message)=>new Promise(resolve=>app.chrome.runtime.onMessage.emit({target:'background',type:'status',...message},
  {id:'extension',url:app.chrome.runtime.getURL('popup.html')},resolve));
const raw=()=>({version:2,cohortQualified:true,documentGeneration:'hook-A',hookGeneration:'0',revision:2,ageMs:0,
  receivedPeers:1,capturedSendingPeers:1,samePeerCount:1,receivedVersion:3,sentVersion:3,ended:false,sourceCount:3,heard:true});

async function coldTab({appPresent,gateFirstRead}){
  const app=await setup(0);let release,firstStarted,secondStarted;
  const gate=new Promise(resolve=>release=resolve);
  const firstRead=new Promise(resolve=>firstStarted=resolve);
  const secondRead=new Promise(resolve=>secondStarted=resolve);
  let reads=0;
  app.pages[0].onDisconnect.emit();
  if(!appPresent)app.ports[0].onDisconnect.emit();      // the Cassini app is not running: no control port
  app.chrome.scripting={async executeScript(request){
    if(request.world==='MAIN'){
      const index=++reads;
      if(index===1){firstStarted();if(gateFirstRead)await gate;}
      else if(index===2)secondStarted();
      return [{frameId:0,documentId:'chrome-A',result:raw()}];
    }
    return [{frameId:0,documentId:'chrome-A'}];
  }};
  const port=app.frame(2,1,0,'chrome-A');const hello=port.sent.find(m=>m.type==='relayHello');
  // Only the handshake: the worker has not yet learned the page's document/call generations.
  port.onMessage.emit({...hello,type:'relayReady',observerDocumentStart:true});
  return {app,release,port,firstRead,secondRead};
}

for(const appPresent of [true,false])test(`a call in progress is reported with the app ${appPresent?'connected':'absent'}`,async()=>{
  const {app,release}=await coldTab({appPresent,gateFirstRead:false});
  try{
    const result=await rpc(app,{tabId:2,fresh:true});
    assert.equal(result.tabEvidence.callEvidence.state,'active');
    assert.equal(result.tabEvidence.captureCapability.kind,'separated');
    assert.equal(result.browserHealth.nativeControl,appPresent?'connected':'disconnected');
  }finally{release();app.close()}
});
