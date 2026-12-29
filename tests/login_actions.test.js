'use strict';
// Run with node tests/login_actions.test.js. No browser or external services.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const source = fs.readFileSync(path.join(__dirname, '../app/static/app.js'), 'utf8');
const script = source.slice(source.indexOf('function previewLoading('), source.indexOf("$('login').onclick=openLogin"));
const flush = () => new Promise(resolve => setImmediate(resolve));
const state = (step='retry', rev='A', extra={}) => ({
  busy:true, task:'login', state:'verify', verify_step:step, revision:rev,
  can_verify:step==='retry', msg:'server '+step, progress:'step '+step, ...extra,
});
const stopped = {busy:false,task:'',state:'cancelled'};

function harness(){
  const gets=[],posts=[],sleeps=[],dom={};
  function defer(queue, data){
    return new Promise((resolve,reject)=>queue.push({...data,resolve,reject}));
  }
  function node(tag,className='',textContent=''){
    return {tag,className,textContent,dataset:{},isConnected:true,disabled:false,hidden:false,
      classList:{toggle(){}},setAttribute(){},children:[],querySelector(){return null;},
      replaceChildren(...children){this.children=children;},
      append(...children){this.children.push(...children);}};
  }
  const noop=()=>{};
  dom.login={querySelector:()=>node('span')};
  dom.modalTitle=node('h1');
  const x={
    gets,posts,sleeps,dom,watch:0,qrId:'demo',qrVersion:'',document:{hidden:false},
    current:{id:'demo',runtime:{task:'login',busy:true}},
    $:id=>dom[id],setText:(id,v)=>{dom[id].textContent=v;},node,
    btn:(text,onclick,cls)=>Object.assign(node('button',cls,text),{onclick}),
    icon:()=>'',clearPreview:noop,actions:(...buttons)=>buttons,
    dialog(title,...children){
      for(const key of Object.keys(dom))if(key.startsWith('qr')){
        dom[key].isConnected=false;delete dom[key];
      }
      x.title=title;x.children=children;
      for(const c of children)if(c.id)dom[c.id]=c;
    },
    closeModal(){x.qrId='';if(dom.qrArea)dom.qrArea.isConnected=false;},
    updateBusy:noop,updateBar:noop,draw:noop,toast:noop,
    now:1000,Date:{now:()=>x.now},URLSearchParams,
    setTimeout:()=>1,clearTimeout:noop,sleep:ms=>defer(sleeps,{ms}),
    endpoint:(id,route)=>id+route,
    api:route=>defer(gets,{route}),
    post:(id,route,data)=>defer(posts,{id,route,data}),
  };
  vm.runInNewContext(script,x);
  x.loginDialog();
  x.show=s=>x.showPreview('demo',s,x.watch);
  return x;
}

test('confirm, notice, unavailable and explicit next use server text and correct controls',async()=>{
  const x=harness(), d=x.dom;
  await x.show(state('handoff','A',{state:'confirm'}));
  assert.equal(d.qrArea.children[0].children[1].textContent,'正在等待手机确认');
  assert.ok(d.qrCheck.hidden);
  for(const [step,title] of [['notice','请查看手机上的抖音提示'],['unavailable','验证页面暂未加载成功']]){
    for(const can_verify of [true,false]){
      await x.show(state(step,'B',{can_verify}));
      assert.equal(d.qrArea.children[0].children[1].textContent,title);
      assert.equal(d.qrNote.textContent,'server '+step);
      assert.equal(d.qrVerify.hidden,!can_verify);
      assert.equal(d.qrRestart.hidden,step==='notice');
    }
  }
  await x.show(state('missing'));
  assert.equal(d.qrRestart.hidden,false);
  await x.show(state('next'));
  assert.equal(d.qrVerify.textContent,'下一步');
  assert.equal(d.qrVerify.hidden,false);
  assert.ok(d.qrRestart.hidden);
  assert.equal(x.posts.length,0);
  d.qrVerify.onclick();
  assert.equal(x.posts[0].route,'/login/next');
});

for(const name of ['check','verify']){
  test(name+' ignores a poll from before the click and retains POST rejection on a fresh status',async()=>{
    const x=harness(),d=x.dom;
    await x.show(state());
    x.observe('demo');
    const request=x.requestLoginAction('demo',name);
    x.gets[0].resolve(state('retry',name==='check'?'A':'B'));
    await flush();
    assert.ok(d.qrCheck.disabled&&d.qrVerify.disabled&&d.qrRestart.disabled);
    if(name==='verify')assert.equal(d.qrArea.dataset.phase,'opening');
    x.posts[0].reject(Error('command rejected'));
    await request;
    assert.equal(d.qrFeedback.textContent,'command rejected');
    assert.match(x.gets[1].route,/after=&/);
    x.gets[1].resolve(state('unavailable','C'));
    await flush();
    assert.equal(d.qrFeedback.textContent,'command rejected');
    assert.equal(d.qrCheck.disabled,false);
    assert.equal(d.qrNote.textContent,'server unavailable');
  });
}

test('late poll after accepted POST cannot restore old status or advance after',async()=>{
  const x=harness();
  await x.show(state());
  x.observe('demo');
  const command=x.requestLoginAction('demo','verify');
  x.posts[0].resolve({});
  await command;
  x.gets[1].resolve(state('opening','C'));
  await flush();
  x.gets[0].resolve(state('retry','B'));
  await flush();
  assert.equal(x.dom.qrArea.dataset.phase,'opening');
  x.sleeps[0].resolve();await flush();
  assert.match(x.gets[2].route,/after=C&/);
});

test('unchanged accepted check is bounded and discarded statuses never set after',async()=>{
  const x=harness();
  await x.show(state());
  const command=x.requestLoginAction('demo','check');
  x.posts[0].resolve({});await command;
  x.gets[0].resolve(state());await flush();
  assert.equal(x.dom.qrCheck.disabled,true);
  x.now+=5100;
  x.sleeps[0].resolve();await flush();
  assert.match(x.gets[1].route,/after=&/);
  x.gets[1].resolve(state());await flush();
  assert.equal(x.dom.qrCheck.disabled,false);
});

test('three status failures allow reconnect without creating a second job',async()=>{
  const x=harness();
  x.observe('demo');
  for(let i=0;i<3;i++){
    x.gets[i].reject(Error('offline'));await flush();
    if(i<2){x.sleeps[i].resolve();await flush();}
  }
  assert.equal(x.current.runtime.busy,true);
  assert.equal(x.current.runtime.task,'login');
  const reconnect=x.children[1][1];
  assert.equal(reconnect.textContent,'重新连接');
  await reconnect.onclick();
  assert.equal(x.posts.length,0);
  assert.match(x.gets[3].route,/login\/status/);
});

test('new busy account snapshot supersedes stale idle status',async()=>{
  const x=harness();
  x.observe('demo');
  x.gets[0].resolve(stopped);await flush();
  x.gets[1].resolve({accounts:[{id:'demo',runtime:{busy:true,task:'login'}}]});await flush();
  assert.equal(x.qrId,'demo');
  x.sleeps[0].resolve();await flush();
  assert.match(x.gets[2].route,/after=&/);
});

test('explicit restart submits the displayed revision once and waits for fully cancelled job',async()=>{
  const x=harness();
  await x.show(state('missing','R'));
  const restart=x.dom.qrRestart.onclick();
  await x.dom.qrRestart.onclick();
  assert.equal(x.posts.length,1);
  assert.equal(x.posts[0].route,'/login/cancel');
  assert.equal(x.posts[0].data.revision,'R');
  x.posts[0].resolve({});await flush();
  x.gets[0].resolve(state('missing','R'));await flush();
  assert.equal(x.posts.length,1);
  x.sleeps[0].resolve();await flush();
  x.gets[1].resolve(stopped);await flush();
  assert.equal(x.posts[1].route,'/login/start');
  assert.equal(x.posts[1].id,'demo');
  x.posts[1].resolve({});await restart;
  assert.equal(x.posts.length,2);
  assert.equal(x.current.runtime.busy,true);
  assert.match(x.gets[2].route,/after=&/);
});

for(const stop of ['success','sync','next','closed','switched','revision changed','timeout']){
  test('restart stops on '+stop,async()=>{
    const x=harness();
    await x.show(state('unavailable'));
    const restart=x.dom.qrRestart.onclick();
    if(stop==='revision changed'){
      x.posts[0].reject(Error('changed'));await restart;
      x.gets[0].resolve(state('next','B'));await flush();
      assert.equal(x.dom.qrVerify.textContent,'下一步');
      assert.equal(x.dom.qrFeedback.textContent,'changed');
    }else{
      x.posts[0].resolve({});await flush();
      if(stop==='closed')x.closeModal();
      if(stop==='switched'){x.watch++;x.current={id:'other'};}
      const status=stop==='sync'?{task:'sync',busy:true}:stop==='next'?state('next','B'):
        stop==='success'?{...stopped,state:'success'}:stop==='timeout'?state():stopped;
      x.gets[0].resolve(status);await flush();
      if(stop==='timeout'){
        x.now+=12100;
        x.sleeps[0].resolve();
      }
      await restart;
    }
    assert.equal(x.posts.length,1);
  });
}
