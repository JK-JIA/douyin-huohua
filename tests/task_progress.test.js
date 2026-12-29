'use strict';
// Run with node tests/task_progress.test.js. All responses and timers are local.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const source = fs.readFileSync(path.join(__dirname,'../app/static/app.js'),'utf8');
const flush = () => new Promise(resolve=>setImmediate(resolve));
const account = (id,runtime={busy:false,task:''})=>({id,logged_in:true,runtime});
const active = (task,elapsed_ms,progress='正在打开会话')=>({busy:true,task,elapsed_ms,progress});

function harness(){
  const requests=[],timers=[],notices=[],dom={};
  const noop=()=>{};
  const element=id=>dom[id]??={dataset:{},textContent:'',classList:{remove:noop},
    setAttribute:noop,close:noop,reset:noop,replaceChildren(){this.textContent='';}};
  const x={
    location:{protocol:'https:'},window:{addEventListener:noop},document:{
      hidden:false,addEventListener:noop,documentElement:element('root'),
      getElementById:element,querySelectorAll:s=>s==='#taskGrid button'?[element('button')]:[],
    },
    setTimeout:(resolve,ms)=>timers.push({resolve,ms}),setInterval:noop,
    clearInterval:noop,clearTimeout:noop,draws:0,notices,
    request:(path,method='GET',data)=>new Promise((resolve,reject)=>{
      requests.push({path,method,data,resolve,reject});
    }),
  };
  vm.runInNewContext(source.replace(/\nenter\(\);\s*$/,`
    api=request;
    draw=()=>{draws++;updateBusy();};
    toast=msg=>notices.push(msg);
    function init(list){user={username:'demo'};accounts=list;choose();}
  `),x);
  x.init([account('A'),account('B')]);
  x.submit=(task='send')=>x.run(task,{dry_run:task==='dry'},{id:'demo'});
  x.tick=async ms=>{
    const timer=timers.shift();
    assert.equal(timer.ms,ms);timer.resolve();await flush();
  };
  return Object.assign(x,{requests,dom});
}

for(const task of ['dry','send']){
  test(task+' shows submission immediately, polls without rebuilding cards and ends on fresh summary',async()=>{
    const x=harness(),d=x.dom,q=x.requests;
    const submission=x.submit(task);
    assert.match(d.progress.textContent,/正在提交/);
    assert.ok(!d.progress.hidden&&d.button.disabled&&d.login.disabled&&d.sync.disabled);
    await x.submit(task);
    assert.equal(q.length,1);
    assert.equal(q[0].path,'/api/accounts/A/tasks/demo/run');
    assert.equal(q[0].data.dry_run,task==='dry');
    q[0].resolve({ok:true});await submission;
    assert.equal(q[1].path,'/api/accounts/A/login/status');
    q[1].resolve(active(task,0));await flush();
    assert.equal(d.progress.textContent,'正在打开会话 · 已用 0 秒');
    await x.tick(400);
    q[2].resolve(active(task,3999));await flush();
    assert.equal(d.progress.textContent,'正在打开会话 · 已用 3 秒');
    await x.tick(400);
    q[3].resolve(active(task,4000,'正在检查结果'));await flush();
    assert.equal(d.progress.textContent,'正在检查结果 · 已用 4 秒');
    assert.equal(x.draws,1);
    await x.tick(400);
    q[4].resolve({busy:false,result:'完成'});await flush();
    assert.equal(q[5].path,'/api/accounts');
    assert.ok(d.button.disabled);
    q[5].resolve({accounts:[account('A')]});await flush();
    assert.ok(d.progress.hidden&&!d.button.disabled);
    assert.deepEqual(x.notices,['完成']);
  });
}

test('lost acknowledgement and repeated status failures retry only reads and block resubmission',async()=>{
  const x=harness(),q=x.requests;
  const submission=x.submit();
  q[0].reject(Error('offline'));await submission;
  assert.match(x.dom.progress.textContent,/确认提交结果/);
  for(let n=1;n<=4;n++){
    q[n].reject(Error('offline'));await flush();
    assert.match(x.dom.progress.textContent,/请勿重复提交/);
    assert.ok(x.dom.button.disabled);
    await x.submit();
    await x.tick(n<3?1600:5000);
  }
  assert.equal(q.filter(r=>r.method==='POST').length,1);
  q[5].resolve(active('send',12500));await flush();
  assert.equal(x.dom.progress.textContent,'正在打开会话 · 已用 12 秒');
  assert.deepEqual(x.notices,[]);
});

test('lost submission followed by idle does not present the previous result as a new success',async()=>{
  const x=harness(),q=x.requests;
  const submission=x.submit();
  q[0].reject(Error('offline'));await submission;
  q[1].resolve({busy:false,result:'上次成功'});await flush();
  q[2].resolve({accounts:[account('A')]});await flush();
  assert.match(x.notices[0],/请先查看运行记录/);
});

test('an explicit rejection clears submitting and does not start a poll',async()=>{
  const x=harness(),submission=x.submit();
  x.requests[0].reject(Object.assign(Error('名单已变更'),{status:409}));await submission;
  assert.deepEqual(x.notices,['名单已变更']);
  assert.ok(x.dom.progress.hidden&&!x.dom.button.disabled);
  assert.equal(x.requests.length,1);
});

test('pending and late responses stay with their account, including after logout',async()=>{
  const x=harness(),q=x.requests;
  const submission=x.submit();
  x.choose('B');
  assert.ok(x.dom.progress.hidden);
  q[0].resolve({ok:true});await submission;
  assert.ok(x.dom.progress.hidden&&!x.dom.button.disabled);
  x.choose('A');
  assert.ok(x.dom.button.disabled);
  x.choose('B');
  q[1].resolve(active('send',10000));await flush();
  assert.ok(x.dom.progress.hidden);
  const old=x.submit();
  x.leave();x.init([account('B')]);
  const fresh=x.submit('dry');
  q[2].resolve({ok:true});await old;
  assert.match(x.dom.progress.textContent,/正在提交/);
  await x.submit();
  assert.equal(q.length,4);
  q[3].resolve({ok:true});await fresh;
  assert.equal(q[4].path,'/api/accounts/B/login/status');
});

test('account summary resumes a running task, hidden tabs and sync keep their slower cadence',async()=>{
  const x=harness(),q=x.requests;
  x.document.hidden=true;
  x.init([account('A',active('dry',8100))]);
  assert.equal(x.dom.progress.textContent,'正在打开会话 · 已用 8 秒');
  q[0].resolve(active('dry',undefined));await flush();
  assert.equal(x.dom.progress.textContent,'正在打开会话');
  await x.tick(2400);
  x.document.hidden=false;
  q[1].resolve(active('sync',9100,'自动同步'));await flush();
  assert.equal(x.dom.progress.textContent,'自动同步');
  await x.tick(1150);
});

test('newer busy summary wins over an idle poll and a removed account stops polling',async()=>{
  const x=harness(),q=x.requests;
  x.init([account('A',active('send',1200))]);
  q[0].resolve({busy:false,result:'上次成功'});await flush();
  q[1].resolve({accounts:[account('A',active('dry',2510,'正在演练'))]});await flush();
  assert.equal(x.dom.progress.textContent,'正在演练 · 已用 2 秒');
  assert.ok(x.dom.button.disabled);
  assert.deepEqual(x.notices,[]);
  await x.tick(300);
  q[2].reject(Object.assign(Error('removed'),{status:404}));await flush();
  assert.equal(q[3].path,'/api/accounts');
  q[3].resolve({accounts:[account('B')]});await flush();
  assert.ok(x.dom.progress.hidden&&!x.dom.button.disabled);
  assert.equal(q.length,4);
});
