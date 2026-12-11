const {test}=require('node:test');const assert=require('node:assert/strict');const fs=require('node:fs');const path=require('node:path');const vm=require('node:vm');
function event(){const list=[];return {addListener(fn){list.push(fn)},emit(...values){for(const fn of list)fn(...values)}}}
test('worker disconnect drains old page requests before forwarding a new session start',()=>{
 const ports=[],page=[],runtime=event();let handler;
 const window={postMessage:m=>page.push(m),addEventListener:(_type,fn)=>{handler=fn}};
 const chrome={runtime:{id:'extension',getURL:x=>'extension://'+x,onMessage:runtime,connect(){const sent=[];const port={sent,onMessage:event(),onDisconnect:event(),postMessage:m=>sent.push(m)};ports.push(port);return port}}};
 const relayEvent=e=>channel.deliver(e.data);
 const channel=require("./support/relay-channel.cjs")(window);
 vm.runInNewContext(fs.readFileSync(path.join(__dirname,'../relay.js'),'utf8'),{...channel,window,chrome,setTimeout,clearTimeout});
 ports[0].onMessage.emit({type:'start',token:'old'});
 relayEvent({data:{channel:'cassini-page',token:'old',type:'packet',request:1,packet:{type:'audio',pcm:new ArrayBuffer(2)}}});
 ports[0].onDisconnect.emit();assert.ok(page.some(m=>m.type==='ack'&&m.request===1&&m.error));
 relayEvent({data:{channel:'cassini-page',token:'old',type:'packet',request:2,packet:{type:'audio',pcm:new ArrayBuffer(2)}}});
 assert.ok(page.some(m=>m.type==='ack'&&m.request===2&&m.error),'late orphaned requests must also drain');
 runtime.emit({type:'cassini-connect'},{},()=>{});ports[1].onMessage.emit({type:'start',token:'new'});
 assert.equal(page.filter(m=>m.type==='start').length,1);
 relayEvent({data:{channel:'cassini-page',token:'old',type:'stopped'}});
 assert.equal(page.filter(m=>m.type==='start').length,2);assert.equal(page.at(-1).token,'new');
 assert.equal(ports[1].sent.length,0,'old stop cannot stop the new session');
 relayEvent({data:{channel:'cassini-page',token:'new',type:'packet',request:3,packet:{type:'audio',pcm:new ArrayBuffer(2)}}});
 relayEvent({data:{channel:'cassini-page',token:'new',type:'stopped'}});
 ports[1].onMessage.emit({type:'start',token:'third'});ports[1].onDisconnect.emit();
 assert.ok(!page.some(m=>m.type==='ack'&&m.token==='third'&&m.request===3),'normal stop clears old request ids before the next session');
});


test('idle discovery forwards only evidence and reconnect requires a fresh hook answer',()=>{
 const ports=[],page=[],runtime=event(),handlers=new Map();
 const window={postMessage:m=>page.push(m),addEventListener:(name,fn)=>handlers.set(name,fn)};
 const chrome={runtime:{id:'extension',getURL:x=>'extension://'+x,onMessage:runtime,connect(){const port={sent:[],onMessage:event(),onDisconnect:event(),postMessage(m){this.sent.push(m)}};ports.push(port);return port}}};
 const relayEvent=e=>channel.deliver(e.data);
 const channel=require("./support/relay-channel.cjs")(window);
 vm.runInNewContext(fs.readFileSync(path.join(__dirname,'../relay.js'),'utf8'),{...channel,window,chrome,setTimeout,clearTimeout});
 const send=data=>channel.deliver({...data, callId:data.heard?'call-a':null});
 send({type:'discovery',sourceCount:3,heard:true,title:'Spoof',url:'https://spoof.invalid/',action:'start',path:'/spoof'});
 assert.deepEqual(JSON.parse(JSON.stringify(ports[0].sent)),[{type:'discovery',sourceCount:3,heard:true,callId:'call-a'}]);
 for(const sourceCount of [-1,65,1.5,'2',true])send({type:'discovery',sourceCount});
 send({type:'command',requestId:'page',action:'start',tabId:2,mode:'tracks'});
 assert.equal(ports[0].sent.length,1);
 ports[0].onDisconnect.emit();runtime.emit({type:'cassini-connect'},{},()=>{});
 assert.deepEqual(JSON.parse(JSON.stringify(ports[1].sent)),[],'reconnect cannot replay a cached latch');
 send({type:'discovery',sourceCount:3,heard:false});
 assert.deepEqual(JSON.parse(JSON.stringify(ports[1].sent)),[{type:'discovery',sourceCount:3,heard:false,callId:null}]);
 assert.ok(page.some(m=>m.type==='discover'));
 handlers.get('pagehide')({isTrusted:true});assert.deepEqual(JSON.parse(JSON.stringify(ports[1].sent.at(-1))),{type:'pageState',state:'navigating'});
 const hiddenCount=ports[1].sent.length;
 send({type:'discovery',sourceCount:3,heard:true});assert.equal(ports[1].sent.length,hiddenCount,'late hidden-page proof is ignored');
 ports[1].onDisconnect.emit();handlers.get('pageshow')({isTrusted:true});
 assert.deepEqual(JSON.parse(JSON.stringify(ports[2].sent)),[{type:'pageState',state:'present'}],'pageshow publishes only trusted lifecycle until the forced hook answer');
 send({type:'discovery',sourceCount:3,heard:false});
 assert.deepEqual(JSON.parse(JSON.stringify(ports[2].sent.at(-1))),{type:'discovery',sourceCount:3,heard:false,callId:null});
 send({type:'discovery',sourceCount:3,heard:true});handlers.get('pagehide')({isTrusted:true});
 const shownCount=ports[2].sent.length;handlers.get('pageshow')({isTrusted:true});
 assert.equal(ports[2].sent.length,shownCount+1,'pageshow publishes lifecycle but no cached count');
 assert.equal(ports[2].sent.at(-1).type,'pageState');
 send({type:'discovery',sourceCount:3,heard:false});assert.equal(ports[2].sent.at(-1).heard,false);
});

test('relay forwards live source records and never truncates a full diagnostic list at 64',()=>{
 const ports=[],runtime=event();let handler;
 const window={postMessage(){},addEventListener:(name,fn)=>{if(name==='message')handler=fn}};
 const chrome={runtime:{id:'extension',getURL:x=>'extension://'+x,onMessage:runtime,connect(){const port={sent:[],onMessage:event(),onDisconnect:event(),postMessage(m){this.sent.push(m)}};ports.push(port);return port}}};
 const relayEvent=e=>channel.deliver(e.data);
 const channel=require("./support/relay-channel.cjs")(window);
 vm.runInNewContext(fs.readFileSync(path.join(__dirname,'../relay.js'),'utf8'),{...channel,window,chrome,setTimeout,clearTimeout});
 ports[0].onMessage.emit({type:'start',token:'sources'});
 const sources=Array.from({length:257},(_,i)=>({sourceTrackId:`source-${i}`,kind:'remote',failed:true}));
 relayEvent({data:{channel:'cassini-page',token:'sources',type:'packet',request:1,packet:{type:'sources',discoveredSources:sources}}});
 assert.equal(ports[0].sent[0].packet.discoveredSources.length,257);
 relayEvent({data:{channel:'cassini-page',token:'sources',type:'warning',discoveredSources:sources}});
 assert.equal(ports[0].sent[1].discoveredSources.length,257);
});
