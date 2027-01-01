import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';
const code=fs.readFileSync(new URL('../extension/popup.js',import.meta.url),'utf8');
const settle=()=>new Promise(resolve=>setImmediate(resolve));
function setup({response,oldWorker=false,hung=false,result,storageError,jobResponse,reply}={}){
 const sent=[];const timers=new Map();const nodes=Object.fromEntries(['status','check','context','context-result','last-result','job','pages','orders','estimate'].map(id=>[id,{textContent:'',value:'',addEventListener(type,fn){this[type]=fn;}}]));let next=0;
 vm.runInNewContext(code,{document:{getElementById:id=>nodes[id]},chrome:{storage:{local:{get:async()=>{if(storageError)throw new Error(storageError);return {lastResult:result};}}},runtime:{sendMessage:async message=>{sent.push(message.type);if(reply)return reply(message.type);return message.type==='TCGPRINT_CHECK_JOB'?jobResponse:({ok:true,printer:'Example_Queue',buildVersion:oldWorker?'old':'1.1.0'});}},tabs:{query:async()=>[{id:7}],sendMessage:async()=>hung?new Promise(()=>{}):response}},Promise,JSON,setTimeout:(fn,ms)=>{timers.set(++next,{fn,ms});return next;},clearTimeout:id=>timers.delete(id)});
 return{nodes,timers,sent};
}
{
 const e=setup();await settle();assert.equal(e.nodes.status.textContent,'Ready · Example_Queue');await e.nodes.context.click();assert.match(e.nodes['context-result'].textContent,/Page did not respond.*Reload/);
}
{
 const e=setup({hung:true});const pending=e.nodes.context.click();await settle();assert.equal(e.nodes['context-result'].textContent,'Checking page…');[...e.timers.values()].find(t=>t.ms===3500).fn();await pending;assert.match(e.nodes['context-result'].textContent,/Page did not respond.*Reload/);
}
{
 const e=setup({oldWorker:true});await settle();assert.equal(e.nodes.status.textContent,'Reload extension');
}
{
 const expected={ok:true,accepted:true,evidence:{frameId:0,workerBuild:'1.1.0'}};const e=setup({response:expected});await e.nodes.context.click();assert.deepEqual(JSON.parse(e.nodes['context-result'].textContent),expected);
}
{
 const result={ok:true,state:'completed',orderId:'TEST0001-ABCDEF-12345',job:'RW403B-51',requestId:'d70e56e0-example',pages:2,time:123};const e=setup({result});await settle();assert.deepEqual(JSON.parse(e.nodes['last-result'].textContent),result);assert.equal(e.nodes.status.textContent,'Ready · Example_Queue');
}
{
 const e=setup();await settle();assert.equal(e.nodes['last-result'].textContent,'No print result yet.');
}
{
 const e=setup({result:{ok:false,error:'<b>QUEUE_CHECK</b>',state:'uncertain',buyerAddress:'private'}});await settle();const actual=JSON.parse(e.nodes['last-result'].textContent);assert.equal(actual.error,'<b>QUEUE_CHECK</b>');assert.equal(actual.state,'uncertain');assert.equal(actual.buyerAddress,undefined);
}
{
 const e=setup({storageError:'Storage unavailable'});await settle();assert.equal(e.nodes['last-result'].textContent,'Storage unavailable');assert.equal(e.nodes.status.textContent,'Ready · Example_Queue');
}
for (const [response, expected] of [[{ok:true,state:'completed'},'Printed ✓'],[{ok:true,state:'submitted'},'Queued'],[{ok:true,state:'uncertain'},'Printer needs attention'],[{ok:true,state:'resolved'},'Ready to reprint'],[{ok:false,error:'No print job to check.'},'No print job to check.']]) {
 const e=setup({jobResponse:response});await settle();await e.nodes.job.click();assert.equal(e.nodes.status.textContent,expected);
}
{
  const e=setup();
  await settle();
  for (const [pages,orders,pattern] of [
    ['64','2', /66 sheets · 0 input pages/],
    ['64','64', /128 sheets/],
    ['65','2', /Over 64/],
    ['1','1', /2 sheets · 63 input pages/],
    ['1','2', /at least one/],
    ['2','',/Enter both/],
    ['1e2','1', /positive whole/],
    ['03','1', /positive whole/],
    ['3','0', /positive whole/],
  ]) {
    e.nodes.pages.value=pages;
    e.nodes.orders.value=orders;
    e.nodes.pages.input();
    assert.match(e.nodes.estimate.textContent,pattern);
  }
  assert.deepEqual(e.sent,['TCGPRINT_PING']);
}
{
  let finish;
  const e=setup({reply:type=>type==='TCGPRINT_PING'
    ? new Promise(resolve=>{finish=resolve;}) : {ok:true,state:'completed'}});
  const checks=Array.from({length:100},()=>e.nodes.check.click());
  assert.equal(e.nodes.check.disabled,true);
  await e.nodes.job.click();
  finish({ok:true,printer:'Stale',buildVersion:'1.1.0'});
  await Promise.all(checks);
  assert.deepEqual(e.sent,['TCGPRINT_PING','TCGPRINT_CHECK_JOB']);
  assert.equal(e.nodes.status.textContent,'Printed ✓');
  assert.equal(e.nodes.check.disabled,false);
  assert.equal(e.timers.size,0);
}
{
  const e=setup({reply:()=>new Promise(()=>{})});
  const pending=e.nodes.check.click();
  [...e.timers.values()].find(t=>t.ms===10000).fn();
  await pending;
  assert.match(e.nodes.status.textContent,/No status update/);
  assert.equal(e.nodes.check.disabled,false);
  assert.equal(e.timers.size,0);
}
console.log('PASS: popup diagnostics, stale responses, timeouts and local sheet counts.');
