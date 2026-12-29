'use strict';
const $ = id => document.getElementById(id);
const all = sel => [...document.querySelectorAll(sel)];
const paths = {
  ticket:'M2 5h20v4a3 3 0 0 0 0 6v4H2v-4a3 3 0 0 0 0-6ZM15 5v2m0 4v2m0 4v2',
  user:'M16 8a4 4 0 1 1-8 0 4 4 0 0 1 8 0M4 21c0-4 3-6 8-6s8 2 8 6',
  hidden:'M3 3l18 18M9 5q6-3 13 7l-3 4M6 7l-4 5q6 9 14 6M10 10a3 3 0 0 0 4 4',
  users:'M15 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2 M12.5 7.5a4 4 0 1 1-8 0 4 4 0 0 1 8 0M16 4a4 4 0 0 1 0 7.4 M18 15a4 4 0 0 1 4 4v2',
  calendar:'M5 5h14a2 2 0 0 1 2 2v12a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V7a2 2 0 0 1 2-2M3 10h18M8 3v4m8-4v4M7 15l3 3 6-5',
  list:'M6 3h12a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2M8 8h8m-8 4h8m-8 4h5',
  arrow:'M4 12h16m-6-6 6 6-6 6',down:'M6 9l6 6 6-6',right:'M9 6l6 6-6 6',
  key:'M12 7a5 5 0 1 0 10 0 5 5 0 0 0-10 0m1 4L3 21M4 20l-2-2m6-2-2-2',
  eye:'M2 12Q12 -3 22 12 12 27 2 12ZM15 12a3 3 0 1 1-6 0 3 3 0 0 1 6 0',
  lock:'M6 10h12a2 2 0 0 1 2 2v7a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2v-7a2 2 0 0 1 2-2M8 10V7a4 4 0 1 1 8 0v3m-4 5v2',
  logout:'M10 4H5a2 2 0 0 0-2 2v12a2 2 0 0 0 2 2h5m0-8h11m-5-5 5 5-5 5',
  gear:'M15 12a3 3 0 1 1-6 0 3 3 0 0 1 6 0 M10 2h4l1 3 2 .8 2.7-.8 2 3-2 2.5v3l2 2.5-2 3-2.7-.8-2 .8-1 3h-4l-1-3-2-.8-2.7.8-2-3 2-2.5v-3L2.3 8l2-3 2.7.8L9 5Z',
  plus:'M12 4v16M4 12h16',x:'M6 6l12 12M6 18 18 6',check:'M4 12l5 5L20 6',
  qr:'M3 3h7v7H3zM14 3h7v7h-7zM3 14h7v7H3zM14 14v3h3v4m4 0h-1m1-5v-2h-3M14 21v-1',
  heart:'M12 21C-9 8 8-2 12 7 17-2 33 8 12 21Z',
  clock:'M21.5 12a9.5 9.5 0 1 1-19 0 9.5 9.5 0 0 1 19 0 M12 6v6l4 2',
  refresh:'M20 10A8 8 0 0 0 6 6L3 9M3 4v5h5M4 14a8 8 0 0 0 14 4l3-3m0 5v-5h-5',
  search:'M17 10a7 7 0 1 1-14 0 7 7 0 0 1 14 0m-2 5 6 6',
  play:'M6 4q0-1 1-.5L20 12 7 20.5q-1 .5-1-.5Z',send:'M21 3 2 10l8 4 4 8 7-19m0 0L10 14'
};
const icon = key => '<svg aria-hidden="true" viewBox="0 0 24 24"><path d="'+paths[key]+'"/></svg>';
all('i[data-i]').forEach(el=>el.innerHTML=icon(el.dataset.i));
const node = (tag,cls='',content='') => {
  const e=document.createElement(tag); e.className=cls; e.textContent=content; return e;
};
const btn = (label,fn,cls='') => {
  const b=node('button',cls,label); b.type='button';b.onclick=fn;return b;
};
const sleep = t => new Promise(res=>setTimeout(res,t));
// Remove all state left by versions using a shared administrator token.
try{
  localStorage.removeItem('token');
  sessionStorage.removeItem('huohua');sessionStorage.removeItem('activeId');
}catch{/* Browser storage may be disabled. */}
let user=null,csrf='',epoch=0,expiryTimer,registering=false,checking=false;
const pending=new Set();
const authChannel=typeof BroadcastChannel==='function'?new BroadcastChannel('huohua-auth'):null;
let accounts=[], current, picked=new Set(), filter='all', view='tasks', formDirty=false, editing=null;
let watch=0, qrId='', qrUrl='', qrVersion='', notice, loading=false, runningAction=false;
let submittingId='';
let cancelPreparation=null;
const active = () => current?.runtime?.busy;
const endpoint = (id,path='')=>'/api/accounts/'+encodeURIComponent(id)+path;
const blocked = f=>f.ambiguous || f.stale;
const selected = () => current.friends.filter(f=>picked.has(f.name)&&!blocked(f));
const changed = () => view==='plan'&&formDirty;
const hot = f => !!(f.spark_days || f.info);
const setText=(id,s)=>{if($(id).textContent!==s) $(id).textContent=s;};
function toast(msg) {
  if(!user||!msg)return;
  clearTimeout(notice);
  if ($('modal').open) {
    let e=$('modalBody').querySelector('.error');
    if (!e){e=node('p','error');$('modalBody').append(e);}
    e.textContent=msg;return;
  }
  setText('toast',msg); $('toast').hidden=false;
  notice=setTimeout(()=>$('toast').hidden=true,3500);
}
function leave(reason='') {
  epoch++;watch++;user=null;csrf='';current=null;accounts=[];picked.clear();
  formDirty=false;runningAction=false;submittingId='';loading=false;editing=null;
  clearTimeout(expiryTimer);clearTimeout(notice);
  for(const req of pending)req.abort();
  pending.clear();
  $('console').hidden=true;$('invites').hidden=true;
  closeModal();toggleMenu(false);
  resetPictures();
  for(const id of ['friends','taskGrid','logList','accountList','stack','modalTitle','toast','label','menuUser',
      'me','heading','progress','picked','total','burning','selected','daily','syncTime','scheduleBrief','msgCount']){
    $(id).replaceChildren();
  }
  $('plan').reset();$('query').value='';$('toast').hidden=true;
  $('authForm').reset();setMode(false);setBusy(false);
  $('boot').hidden=true;$('auth').hidden=false;setText('authError',reason);
  document.documentElement.classList.remove('rechecking');
}
async function api(path,method='GET',payload,asImage=false) {
  const version=epoch,req=new AbortController(),sentWith=csrf;
  const headers={'Content-Type':'application/json'};
  if(csrf)headers['X-CSRF-Token']=csrf;
  pending.add(req);
  const timeout=setTimeout(()=>req.abort(),15000);
  let r,data;
  try {
    r=await fetch(path,{method,headers,credentials:'same-origin',redirect:'error',
      body:payload?JSON.stringify(payload):undefined,cache:'no-store',signal:req.signal});
    data=asImage&&r.ok?await r.blob():await r.json().catch(()=>({}));
  } catch {
    if (version!==epoch)throw Error('');
    throw Error('服务器暂时没有响应，请检查连接后重试');
  } finally {pending.delete(req);clearTimeout(timeout);}
  if(version!==epoch)throw Error('');
  if(sentWith!==csrf)throw Error('');
  if((r.status===401||r.status===403)&&user){
    leave('登录已过期或已切换用户，请重新登录');throw Error('');
  }
  if(asImage && r.status===404) return null;
  if(!r.ok)throw Object.assign(Error(data.error||'操作失败，请刷新后重试'),
    {status:r.status,retryAfter:Number(data.retry_after||r.headers.get('Retry-After'))});
  return data;
}
const post=(id,path,data={})=>api(endpoint(id,path),'POST',data);
function clearPreview(){
  if(qrUrl) URL.revokeObjectURL(qrUrl);
  qrUrl='';qrVersion='';
}
function closeModal(){
  const old=qrId;
  cancelPreparation?.();cancelPreparation=null;
  if($('issuedCode'))$('issuedCode').value='';
  qrId='';clearPreview();$('modal').close();$('modalBody').replaceChildren();
  if(old && user) post(old,'/login/cancel').catch(()=>{});
}
function dialog(title,...children){
  setText('modalTitle',title);$('modalBody').replaceChildren(...children);
  if(!$('modal').open)$('modal').showModal();
}
function actions(...buttons){const box=node('div','actions');box.append(...buttons);return box;}
function confirmBox(title,content,label,run,danger=false) {
  const b=btn(label,async()=>{
    b.disabled=true;
    try {await run();}catch(e){toast(e.message);}finally{b.disabled=false;}
  },danger?'danger':'primary');
  dialog(title,node('p','',content),actions(btn('取消',closeModal),b));
}
function safeSwitch(run){
  if(changed()||formDirty){
    confirmBox('放弃未保存的更改？','名单或定时设置尚未保存。切换后会丢失更改。','放弃更改',()=>{closeModal();return run();});
  }else run();
}
$('close').onclick=closeModal;
$('modal').oncancel=e=>{e.preventDefault();closeModal();};
$('transport').hidden=location.protocol!=='http:' || ['localhost','127.0.0.1','[::1]'].includes(location.hostname);
function setReveal(button,visible){
  const f=$(button.dataset.reveal);
  f.type=visible?'text':'password';
  button.innerHTML=icon(visible?'hidden':'eye');
  button.setAttribute('aria-label',(visible?'隐藏':'显示')+f.labels[0].textContent);
}
document.addEventListener('click',e=>{
  const trigger=e.target.closest('[data-reveal]');
  if(trigger)setReveal(trigger,$(trigger.dataset.reveal).type==='password');
});
function setMode(register){
  registering=register;
  $('modeLogin').setAttribute('aria-pressed',!register);
  $('modeRegister').setAttribute('aria-pressed',register);
  setText('authTitle',register?'创建火花助手账号':'登录火花助手');
  setText('authDescription',register?'仅接受邀请。请向管理员索取邀请码。':'使用你的控制台账号管理抖音火花。');
  setText('authAction',register?'注册并登录':'进入控制台');
  clearRetry();
  $('inviteRow').hidden=$('inviteCode').disabled=!register;
  $('inviteCode').value='';
  $('confirmRow').hidden=$('confirmPassword').disabled=!register;
  $('password').value=$('confirmPassword').value='';
  $('password').autocomplete=register?'new-password':'current-password';
  $('username').placeholder=register?'3–32 位中英文、数字或 _ . -':'输入用户名';
  $('password').placeholder=register?'8–128 个字符':'输入控制台密码';
  all('#authForm [data-reveal]').forEach(b=>setReveal(b,false));
}
let retryTimer;
function clearRetry(){
  clearInterval(retryTimer);retryTimer=undefined;setText('authError','');
}
function showAuthError(err){
  setText('authError',err.message);
  if(err.status!==429||!Number.isFinite(err.retryAfter)||err.retryAfter<=0)return;
  const until=Date.now()+err.retryAfter*1000;
  const tick=()=>{
    const left=Math.ceil((until-Date.now())/1000);
    if(left<=0){clearRetry();return;}
    const min=Math.floor(left/60),sec=String(left%60).padStart(2,'0');
    setText('authError',err.message+'（'+min+':'+sec+'）');
  };
  retryTimer=setInterval(tick,1000);tick();
}
$('username').oninput=clearRetry;
function setBusy(busy){
  loading=busy;
  $('authForm').setAttribute('aria-busy',busy);
  $('modeLogin').disabled=$('modeRegister').disabled=$('enter').disabled=busy;
}
function problem(pass,confirm){
  const len=Array.from(pass).length;
  if(len<8||len>128)return '密码需为 8–128 个字符';
  if(pass!==confirm)return '两次输入的密码不一致';
  return '';
}
function startSession(data){
  user=data.user;csrf=data.csrf;
  $('invites').hidden=user.is_admin!==true;
  clearTimeout(expiryTimer);
  const due=Number(data.expires_at)*1000-Date.now();
  if(Number.isFinite(due)&&due>0&&due<2147483647)
    expiryTimer=setTimeout(()=>leave('登录已过期，请重新登录'),due);
}
async function enter(credentials){
  if(loading)return;
  setBusy(true);clearRetry();
  const version=epoch;
  try{
    const data=credentials
      ?await api('/api/auth/'+(registering?'register':'login'),'POST',credentials)
      :await api('/api/auth/me');
    if(version!==epoch)return;
    startSession(data);
    if(credentials)authChannel?.postMessage('changed');
    $('authForm').reset();setMode(false);
    accounts=(await api('/api/accounts')).accounts;
    if(version!==epoch)return;
    choose();$('auth').hidden=true;$('console').hidden=false;
  }catch(e){
    if(version!==epoch)return;
    if(user)leave('登录成功，但无法加载账号，请刷新重试');
    else if(credentials||e.status!==401)showAuthError(e);
  }finally{
    if(version===epoch){
      $('boot').hidden=true;$('auth').hidden=!!user;
      setBusy(false);
    }
  }
}
$('modeLogin').onclick=()=>{if(registering)setMode(false);};
$('modeRegister').onclick=()=>{if(!registering)setMode(true);};
$('authForm').onsubmit=e=>{
  e.preventDefault();
  clearRetry();
  const username=$('username').value.trim(),password=$('password').value;
  if(registering){
    const invite_code=$('inviteCode').value.trim();
    if(!/^[A-Za-z0-9]{20}$/.test(invite_code.replace(/[\s-]/g,'')))
      return setText('authError','请输入完整的 20 位邀请码');
    if(!/^[A-Za-z0-9_.\u4e00-\u9fff-]{3,32}$/u.test(username))
      return setText('authError','用户名需为 3–32 位中英文、数字或 _ . -');
    const error=problem(password,$('confirmPassword').value);
    if(error)return setText('authError',error);
    return enter({username,password,invite_code});
  }
  enter({username,password});
};
$('exit').onclick=()=>safeSwitch(async()=>{
  $('exit').disabled=true;
  try{
    await api('/api/auth/logout','POST',{});
    leave();authChannel?.postMessage('changed');
  }catch(e){toast(e.message);}
  finally{$('exit').disabled=false;}
});

$('invites').onclick=()=>{
  if(user?.is_admin!==true)return;
  const panel=$('inviteTemplate').content.firstElementChild.cloneNode(true);
  dialog('管理邀请码',panel);
  const generate=$('generateInvite'),refresh=$('refreshInvites'),list=$('inviteList');
  const output=$('issuedCode'),block=$('newInvite'),feedback=$('inviteFeedback');
  const path='/api/auth/invites';
  const format=new Intl.DateTimeFormat('zh-CN',{month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hour12:false});
  let rows=[],issued=null,busy=false;
  function clearCode(){
    output.value='';issued=null;block.hidden=true;generate.hidden=false;
  }
  function report(message,bad=false){
    feedback.textContent=message;feedback.classList.toggle('error',bad);
  }
  function render(){
    if(!panel.isConnected)return;
    setText('inviteCount','有效邀请码 · '+rows.length);
    list.replaceChildren(...rows.map(item=>{
      const row=node('div','row invitation'),detail=node('div');
      const title=(item.id===issued?'刚刚生成':'邀请')+' · '+String(item.id).slice(-6);
      detail.append(node('b','',title),node('small','',format.format(item.expires_at*1000)+' 到期'));
      const revoke=btn('撤销',()=>{
        const confirm=btn('确认撤销',()=>change(async()=>{
          await api(path+'/'+encodeURIComponent(item.id)+'/revoke','POST',{});
          rows=rows.filter(entry=>entry.id!==item.id);
          if(item.id===issued)clearCode();
          report('邀请码已撤销');
        }),'text red');
        row.replaceChildren(node('b','',title),btn('取消',render,'text push'),confirm);
      },'text red push');
      revoke.setAttribute('aria-label','撤销'+title);
      row.append(detail,revoke);return row;
    }));
    if(!rows.length)list.append(node('p','muted','暂无有效邀请码'));
  }
  async function change(action){
    if(busy||!panel.isConnected)return;
    busy=true;generate.disabled=refresh.disabled=true;list.inert=true;report('');
    try{await action();}
    catch(e){report(e.message,true);}
    finally{
      busy=false;generate.disabled=refresh.disabled=false;list.inert=false;render();
    }
  }
  refresh.onclick=()=>change(async()=>{
    rows=(await api(path)).invites;
    if(issued!==null&&!rows.some(item=>item.id===issued)){
      clearCode();report('刚生成的邀请码已失效');
    }
  });
  generate.onclick=()=>change(async()=>{
    const {id,code,created_at,expires_at}=await api(path,'POST',{});
    if(!panel.isConnected)return;
    rows.unshift({id,created_at,expires_at});issued=id;
    output.value=code;generate.hidden=true;block.hidden=false;
    output.focus();output.select();
  });
  $('hideInvite').onclick=()=>{clearCode();report('已隐藏。未使用的邀请码仍然有效。');render();};
  $('copyInvite').onclick=async()=>{
    const id=issued;
    try{
      await navigator.clipboard.writeText(output.value);
      if(issued===id)report('已复制，请只发给受邀者');
    }catch{
      if(issued!==id||!panel.isConnected)return;
      output.focus();output.select();report('已选中邀请码，请手动复制');
    }
  };
  refresh.click();
};

$('changePassword').onclick=()=>{
  const form=$('passwordTemplate').content.firstElementChild.cloneNode(true);
  form.elements.username.value=user.username;
  dialog('修改密码',form);
  all('#passwordForm [data-reveal]').forEach(b=>setReveal(b,false));
  $('currentPassword').focus();
  form.onsubmit=async e=>{
    e.preventDefault();
    const current_password=$('currentPassword').value,new_password=$('newPassword').value;
    const error=problem(new_password,$('repeatPassword').value);
    if(error)return setText('passwordError',error);
    if(new_password===current_password)return setText('passwordError','新密码不能与当前密码相同');
    const commit=form.querySelector('[type=submit]');
    commit.disabled=true;setText('passwordError','');
    try{
      const data=await api('/api/auth/password','POST',{current_password,new_password});
      startSession(data);authChannel?.postMessage('changed');
      if(form.isConnected)closeModal();
      toast('密码已更新');
    }catch(err){if(form.isConnected)setText('passwordError',err.message);}
    finally{commit.disabled=false;}
  };
};

// Never reuse a previous user's dashboard after a cookie change in a sibling tab.
if(authChannel)authChannel.onmessage=()=>leave('其他标签页已更改登录状态，请重新登录');
async function checkSession(){
  if(!user||checking||loading||document.hidden)return;
  const version=epoch;
  checking=true;
  try{
    const data=await api('/api/auth/me');
    if(version===epoch&&(data.csrf!==csrf||data.user.username!==user.username))
      leave('登录状态已变化，请重新登录');
  }catch{
    if(version===epoch&&document.documentElement.classList.contains('rechecking'))
      leave('暂时无法确认登录状态，请重新登录');
  }finally{
    checking=false;
    if(!document.hidden)document.documentElement.classList.remove('rechecking');
  }
}
document.addEventListener('visibilitychange',()=>{
  if(document.hidden&&user)document.documentElement.classList.add('rechecking');
  else checkSession();
});
window.addEventListener('pageshow',e=>{if(e.persisted)checkSession();});
window.addEventListener('pagehide',()=>{if(user)document.documentElement.classList.add('rechecking');});
setInterval(checkSession,60000);
function toggleMenu(open){
  $('accountMenu').hidden=!open;$('picker').setAttribute('aria-expanded',open);
}
$('picker').onclick=()=>toggleMenu($('accountMenu').hidden);
document.addEventListener('click',e=>{if(!e.target.closest('#picker'))toggleMenu(false);});
document.addEventListener('keydown',e=>{if(e.key==='Escape')toggleMenu(false);});
window.addEventListener('beforeunload',e=>{if(formDirty||changed()){e.preventDefault();e.returnValue='';}});
function accountDialog(edit=false) {
  const aid=current?.id;
  const ready=edit?null:api('/api/bind/prepare','POST',{}).then(d=>d.preparation).catch(()=>null);
  const discard=()=>ready.then(preparation=>{
    if(preparation&&user)api('/api/bind/cancel','POST',{preparation}).catch(()=>{});
  });
  if(ready)cancelPreparation=discard;
  const field=node('input');field.placeholder='例如：我的抖音';field.value=edit?current.label:'我的抖音';
  field.maxLength=36;field.setAttribute('aria-label','账号备注');
  const commit=btn(edit?'保存备注':'扫码登录',async()=>{
    if(commit.disabled)return;
    const label=field.value.trim();if(!label)return toast('请输入备注名');
    commit.disabled=true;
    try {
      if(edit){
        await post(aid,'/settings',{label});current.label=label;closeModal();draw();toast('备注已修改');
      }else{
        const area=loginDialog();
        try{
          // A delayed optional warm-up must never block normal binding.
          const preparation=await Promise.race([ready,sleep(450).then(()=>null)]);
          if(!area.isConnected)return;
          if(!preparation)discard();
          const result=await api('/api/accounts','POST',{label,preparation,start_login:true});
          accounts.push(result.account);
          if(!area.isConnected){
            post(result.id,'/login/cancel').catch(()=>{});
            draw();return;
          }
          cancelPreparation=null;
          qrId=result.id;
          choose(result.id);
        }catch(e){
          if(area.isConnected){
            closeModal();toast(e.message);
          }
        }
      }
    }catch(e){toast(e.message);}finally{commit.disabled=false;}
  },'primary');
  const first=edit?btn('移除账号',()=>{
    confirmBox('移除这个账号？','将移除控制台配置并停止该账号的定时任务。服务器上的浏览器资料和日志会保留。','确认移除',async()=>{
      await api(endpoint(aid),'DELETE');accounts=accounts.filter(a=>a.id!==aid);closeModal();choose();toast('已移除账号');
    },true);
  },'text red'):btn('取消',closeModal);
  field.onkeydown=e=>{if(e.key==='Enter'&&!e.isComposing)commit.click();};
  dialog(edit?'抖音账号设置':'绑定抖音',node('p','muted','账号备注'),field,actions(first,commit));field.select();
}
$('first').onclick=$('add').onclick=()=>safeSwitch(()=>accountDialog(false));
$('edit').onclick=()=>accountDialog(true);
function choose(id){
  resetPictures();
  watch++;current=accounts.find(a=>a.id===id)||accounts[0];
  filter='all';view='tasks';formDirty=false;editing=null;$('query').value='';
  picked.clear();
  draw();if(active())observe(current.id);
}
function draw(){
  $('welcome').hidden=!!current;$('workspace').hidden=!current;$('edit').hidden=!current;
  $('accountList').replaceChildren(...accounts.map(a=>{
    const b=btn('',()=>{if(a!==current)safeSwitch(()=>choose(a.id));});
    b.append(node('span','',a.label));b.setAttribute('aria-current',a===current);
    if(a===current)b.insertAdjacentHTML('beforeend',icon('check'));return b;
  }));
  $('me').textContent=Array.from(user.username)[0].toUpperCase();
  setText('label',user.username);setText('menuUser',user.username);
  all('[data-tab]').forEach(b=>{b.disabled=!current;b.setAttribute('aria-current',b.dataset.tab===(view==='plan'?'tasks':view));});
  if(!current)return;
  setText('heading',current.label);
  setText('badge',current.logged_in?'已登录':'未登录');$('badge').classList.toggle('off',!current.logged_in);
  $('login').querySelector('span').textContent=current.runtime.task==='login'?'查看登录':current.logged_in?'检查登录':'扫码登录';
  setText('total',current.friends.length);
  setText('burning',current.friends.filter(hot).length);
  setText('selected',current.tasks.length);
  setText('daily',current.tasks.filter(t=>t.enabled).length);
  setText('syncTime',current.last_sync?'同步于 '+current.last_sync.slice(5,16):'');
  const editor=view==='plan';
  ['tasks','plan','logs'].forEach(k=>$(k).hidden=view!==k);
  $('people').hidden=!editor&&view!=='people';
  $('taskBar').hidden=$('chosenFilter').hidden=$('select').hidden=!editor;
  setText('friendsTitle',editor?'选择好友':'好友列表');
  if(view==='tasks')renderTasks();
  updateBusy();
  if(editor||view==='people')renderList();
  if(view==='logs')loadLogs();
}
function updateBusy(){
  const r=current.runtime,submitting=submittingId===current.id;
  $('sync').disabled=r.busy||submitting||!current.logged_in;
  $('newTask').disabled=r.busy||runningAction;
  $('startTask').disabled=r.busy||runningAction;
  all('#taskGrid button').forEach(b=>b.disabled=r.busy||runningAction||b.dataset.blocked==='true');
  $('login').disabled=submitting||(r.busy&&r.task!=='login');
  $('progress').hidden=!r.busy&&!submitting;
  $('progress').className=submitting||isRun(r.task)?'spin runningTask':r.busy?'spin':'';
  setText('progress',submitting?'正在提交任务…':r.busy?progressText(r):'');
}
function go(tab){
  view=tab;editing=null;formDirty=false;filter='all';picked.clear();$('query').value='';
  draw();window.scrollTo({top:0});
}
all('[data-tab]').forEach(b=>b.onclick=()=>safeSwitch(()=>go(b.dataset.tab)));
const pictures=new Map();
function resetPictures(){
  for(const promise of pictures.values())promise.then(url=>{if(url)URL.revokeObjectURL(url);});
  pictures.clear();
}
function avatar(f){
  const letter=Array.from(f.name.trim())[0]||'友';
  const box=node('span','face c'+(letter.codePointAt(0)%6),letter);
  if(f.avatar_key||f.avatar){
    const img=new Image();img.loading='lazy';img.decoding='async';img.alt='';
    img.referrerPolicy='no-referrer';img.onerror=()=>img.remove();
    if(f.avatar_key){
      const url=endpoint(current.id,'/avatars/'+f.avatar_key);
      if(!pictures.has(url))pictures.set(url,api(url,'GET',null,true)
        .then(blob=>blob?URL.createObjectURL(blob):'').catch(()=>''));
      pictures.get(url).then(src=>{if(src||f.avatar){img.src=src||f.avatar;box.append(img);}});
    }else {img.src=f.avatar;box.append(img);}
  }
  return box;
}
function visibleFriends(){
  const q=$('query').value.trim().toLocaleLowerCase();
  return current.friends.filter(f=>(!q||f.name.toLocaleLowerCase().includes(q))&&
    (filter==='all'||(filter==='chosen'?picked.has(f.name):hot(f))));
}
function renderList(){
  const rows=visibleFriends(),list=$('friends');
  all('[data-f]').forEach(b=>b.setAttribute('aria-pressed',b.dataset.f===filter));
  list.replaceChildren(...rows.map(f=>{
    const b=view==='plan'?btn('',()=>{
      if(picked.has(f.name))picked.delete(f.name);else picked.add(f.name);
      formDirty=true;
      if(filter==='chosen')renderList();
      else{
        b.setAttribute('aria-pressed',picked.has(f.name));
        b.disabled=!!blocked(f)&&!picked.has(f.name);
        updateBar();
      }
    },'friend'):node('div','friend directory');
    b.title=f.name;
    if(view==='plan'){
      b.setAttribute('aria-pressed',picked.has(f.name));
      b.disabled=!!blocked(f)&&!picked.has(f.name);
    }
    const info=node('span','friend-info'),sub=node('small');
    if(f.ambiguous)sub.textContent='昵称重复，已跳过';
    else if(f.stale)sub.textContent='本次未找到，已暂停';
    else {
      if(hot(f)){
        const chip=node('span','heat',f.spark_days?f.spark_days+' 天':f.info);
        const flame=new Image();flame.src='/static/mark.svg';flame.alt='火花';chip.prepend(flame);sub.append(chip);
      }
      if(f.last_time)sub.append(node('span','',f.last_time));
      if(!sub.childNodes.length)sub.textContent=current.last_sync?'暂无火花记录':'同步后查看详情';
    }
    info.append(node('b','',f.name),sub);
    const check=node('span','box');check.innerHTML=icon('check');
    b.append(avatar(f),info);if(view==='plan')b.append(check);return b;
  }));
  $('blank').hidden=!!rows.length;
  if(!rows.length){
    const login=!current.logged_in&&!current.friends.length;
    const none=!current.friends.length;
    $('blank').querySelector('h3').textContent=login?'先登录抖音':none?'还没有好友':'没有匹配的好友';
    $('blank').querySelector('p').textContent=login?'用抖音 App 扫码后，就可以同步好友了。':none?'同步会话列表后，在这里选择想续火花的好友。':'试试其他昵称，或切换筛选条件。';
    const b=$('blank').querySelector('button');
    b.textContent=login?'扫码登录':none?'同步好友':'查看全部';
    b.disabled=none&&active();b.onclick=login?openLogin:none?sync:()=>{filter='all';$('query').value='';renderList();};
  }
  updateBar();
}
function updateBar(){
  if(view!=='plan')return;
  const sel=selected(),rows=visibleFriends().filter(f=>!blocked(f));
  const full=rows.length&&rows.every(f=>picked.has(f.name));
  setText('select',full?'取消全选':filter==='all'&&!$('query').value?'全选':'全选当前');
  $('select').disabled=!rows.length;
  setText('picked','已选 '+picked.size+' 位好友');
  setText('dirty',sel.length<picked.size?(picked.size-sel.length)+' 位暂不可用':'');
  $('stack').replaceChildren(...sel.slice(0,4).map(avatar));
  $('savePlan').disabled=active()||runningAction;
}
$('query').oninput=renderList;
all('[data-f]').forEach(b=>b.onclick=()=>{filter=b.dataset.f;renderList();});
$('select').onclick=()=>{
  const rows=visibleFriends().filter(f=>!blocked(f));
  const full=rows.every(f=>picked.has(f.name));
  for(const f of rows)if(full)picked.delete(f.name);else picked.add(f.name);
  formDirty=true;renderList();
};
$('undo').onclick=$('backTasks').onclick=()=>safeSwitch(()=>go('tasks'));

function previewLoading(title='加载中…'){
  const box=$('qrArea');
  if(!box)return;
  const text=box.querySelector('.qr-loading b');
  if(text){
    if(text.textContent!==title)text.textContent=title;
    return;
  }
  const loading=node('div','qr-loading');
  const ember=node('div','ember-loader');
  ember.setAttribute('aria-hidden','true');
  loading.append(ember,node('b','',title));
  box.replaceChildren(loading);
}
function pendingPanel(area,state){
  clearPreview();
  if(state==='starting'||state==='waiting'){previewLoading();return;}
  if(state==='confirm'){previewLoading('正在等待手机确认');return;}
  if(state==='opening'){previewLoading('正在加载验证二维码');return;}
  if(state==='result'){previewLoading('正在确认登录结果');return;}
  const [symbol,title]={
    verify:['lock','需要手机刷脸验证'],
    next:['lock','继续手机验证'],
    retry:['refresh','仍在等待验证二维码'],
    notice:['user','请查看手机上的抖音提示'],
    unavailable:['refresh','验证页面暂未加载成功'],
    missing:['clock','抖音暂未显示验证二维码'],
    phone:['user','等待手机验证结果'],
    success:['check','登录成功'],
    error:['lock','登录未完成'],
    timeout:['clock','登录超时'],
    checking:['clock','正在检查登录状态']
  }[state]||['qr','等待二维码更新'];
  if(area.querySelector('.login-stage')?.textContent===title)return;
  const stage=node('div','login-stage'),emblem=node('span');
  emblem.innerHTML=icon(symbol);
  stage.append(emblem,node('h3','',title));area.replaceChildren(stage);
}
function actionFeedback(message=''){
  const feedback=$('qrFeedback');
  clearTimeout(feedback.dismiss);
  feedback.textContent=message;
  // A fresh status must not immediately erase a rejected command.
  if(message)feedback.dismiss=setTimeout(()=>{feedback.textContent='';},5000);
}
async function requestLoginAction(id,action){
  const check=$('qrCheck'),verify=$('qrVerify'),restart=$('qrRestart');
  const button=action==='check'?check:verify;
  if(qrId!==id||!button||button.disabled||button.hidden)return;
  // Discard any older poll, even if its response carries a different revision.
  const seq=++watch;
  const area=$('qrArea'),prior=area.dataset.phase,previousNote=$('qrNote').textContent;
  const previousCheck=check.hidden,previousRestart=restart.hidden;
  check.disabled=verify.disabled=restart.disabled=true;
  if(action==='check')check.textContent='正在检查…';
  else {
    check.hidden=verify.hidden=restart.hidden=true;
    area.dataset.phase='opening';
    pendingPanel(area,'opening');
    setText('qrNote','正在打开抖音验证页面。');
  }
  actionFeedback();
  try{
    await post(id,'/login/'+action);
    // A check can be accepted before the worker publishes its next state.
    if(seq===watch&&button.isConnected)area.dataset.waitUntil=String(Date.now()+5000);
  }catch(e){
    if(seq===watch&&button.isConnected){
      if(action!=='check'){
        area.dataset.phase=prior;
        pendingPanel(area,prior);
        setText('qrNote',previousNote);
        verify.hidden=false;check.hidden=previousCheck;restart.hidden=previousRestart;
      }
      actionFeedback(e.message);
      check.disabled=verify.disabled=restart.disabled=false;
      check.textContent='检查登录状态';verify.textContent=verify.dataset.label;
    }
  }finally{
    // Start with an empty "after" so the first status is never a long poll.
    if(seq===watch&&id===current?.id)observe(id);
  }
}
async function restartLogin(id){
  const area=$('qrArea'),restart=$('qrRestart');
  if(!id||qrId!==id||current?.id!==id||!area?.dataset.revision||!restart||restart.hidden||restart.disabled)return;
  const seq=++watch;
  const valid=()=>seq===watch&&qrId===id&&current?.id===id&&area.isConnected;
  restart.hidden=$('qrCheck').hidden=$('qrVerify').hidden=true;
  actionFeedback();
  previewLoading('正在结束本次登录');
  setText('qrNote','请稍候，结束后将重新打开登录页。');
  try{
    // The server rejects cancellation if the displayed step has changed.
    await post(id,'/login/cancel',{revision:area.dataset.revision});
    const until=Date.now()+12000;
    while(valid()&&Date.now()<until){
      const s=await api(endpoint(id,'/login/status'));
      if(!valid()||s.state==='success'||s.verify_step==='next'||(s.task&&s.task!=='login'))return;
      if(!s.busy){
        if(s.task||s.state!=='cancelled')return;
        // Reuse the normal start path, including its close-during-start handling.
        watch++;qrId='';
        Object.assign(current.runtime,{busy:false,task:'',progress:''});
        draw();
        return openLogin();
      }
      await sleep(300);
    }
    if(valid())actionFeedback('上次登录仍在结束中，请稍后重试。');
  }catch(e){
    if(valid())actionFeedback(e.message);
  }finally{
    if(seq===watch&&id===current?.id)observe(id);
  }
}
async function showPreview(id,s,seq){
  const area=$('qrArea');
  const valid=()=>seq===watch&&qrId===id&&area===$('qrArea');
  if(!area||!valid())return;
  const state=s.state,step=s.verify_step||'';
  const phase=state==='checking'&&step==='result'?'result':
    state==='verify'&&step&&!['choose','scan'].includes(step)?step:state;
  const canCheck=(state==='confirm'&&step!=='handoff')||
    (state==='verify'&&!['choose','opening','next'].includes(step));
  const hasFrame=!!s.version&&(state==='waiting'||state==='verify');
  const canVerify=state==='verify'&&(s.can_verify===true||step==='next')&&!hasFrame;
  const check=$('qrCheck'),verify=$('qrVerify'),restart=$('qrRestart');
  if(area.dataset.waitUntil){
    if(s.revision===area.dataset.revision&&Date.now()<Number(area.dataset.waitUntil))return false;
    delete area.dataset.waitUntil;
    check.disabled=verify.disabled=restart.disabled=false;
  }
  area.dataset.revision=s.revision||'';
  setText('modalTitle',state==='verify'||state==='confirm'||phase==='result'?'抖音身份验证':'抖音扫码登录');
  area.dataset.phase=phase;
  verify.dataset.label=step==='next'?'下一步':['notice','unavailable'].includes(step)?'重试':
    step==='retry'?'重新获取验证二维码':'显示验证二维码';
  verify.dataset.action=step==='next'?'next':'verify';
  if(!verify.disabled)setText('qrVerify',verify.dataset.label);
  if(!check.disabled)setText('qrCheck','检查登录状态');
  verify.hidden=!canVerify;
  check.hidden=!canCheck;
  restart.hidden=state!=='verify'||hasFrame||!s.revision||!['retry','missing','unavailable'].includes(step);
  check.classList.toggle('primary',!canVerify);
  $('qrHint').hidden=!hasFrame||state!=='verify';
  setText('qrHint','请勿把二维码发给他人。手机验证完成后，可检查登录状态。');
  if(!hasFrame){
    setText('qrNote',s.msg||'正在准备登录');
    pendingPanel(area,phase);return;
  }
  if(s.version===qrVersion)return;
  if(state==='verify'&&area.dataset.imageKind!=='verify'){
    pendingPanel(area,'opening');
    setText('qrNote','正在准备验证二维码，请稍候。');
  }
  const blob=s.png?new Blob([Uint8Array.from(atob(s.png),c=>c.charCodeAt(0))],{type:'image/png'}):
    await api(endpoint(id,'/qr.png?v='+encodeURIComponent(s.version)),'GET',null,true);
  if(!valid())return;
  if(!blob){pendingPanel(area,state==='verify'?'opening':'waiting');return;}
  const img=new Image(),url=URL.createObjectURL(blob);
  img.alt=state==='verify'?'抖音身份验证':'抖音扫码登录';img.src=url;
  try{await img.decode();}catch{
    URL.revokeObjectURL(url);
    if(valid())pendingPanel(area,state==='verify'?'opening':'waiting');
    return;
  }
  if(!valid()){URL.revokeObjectURL(url);return;}
  clearPreview();qrUrl=url;qrVersion=s.version;
  area.dataset.imageKind=state;
  setText('qrNote',s.msg||'请用抖音 App 扫码');
  area.replaceChildren(img);
}
function loginIssue(message,reconnect=false){
  qrId='';clearPreview();
  dialog(reconnect?'暂时无法更新登录状态':'登录未完成',node('p','',message),
    actions(btn('关闭',closeModal),btn(reconnect?'重新连接':'重试',openLogin,'primary')));
}
function isRun(task){return task==='send'||task==='dry';}
function progressText(r){
  if(!isRun(r.task))return r.progress;
  const label=r.progress||(r.task==='dry'?'正在演练':'正在发送');
  return Number.isFinite(r.elapsed_ms)&&r.elapsed_ms>=0
    ?label+' · 已用 '+Math.floor(r.elapsed_ms/1000)+' 秒':label;
}
async function observe(id){
  const seq=++watch;
  let errors=0,revision='';
  while(seq===watch&&id===current?.id){
    const watchingLogin=qrId===id;
    try{
      const query=watchingLogin?'?'+new URLSearchParams({preview:'1',after:revision,v:qrVersion}):'';
      const s=await api(endpoint(id,'/login/status'+query)).catch(e=>{
        // A removed account needs a fresh account list, not endless reconnects.
        if(e.status===404&&isRun(current?.runtime.task))return {};
        throw e;
      });
      if(seq!==watch)return;
      if(s.busy){
        const r=current.runtime,changed=!r.busy||r.task!==s.task;
        const newProgress=r.progress!==s.progress;
        Object.assign(r,{busy:true,progress:s.progress,task:s.task,elapsed_ms:s.elapsed_ms,unconfirmed:false});
        if(changed)updateBusy();
        else if(isRun(r.task))setText('progress',progressText(r));
        else if(newProgress)updateBusy();
        if(qrId===id&&s.task==='sync'&&s.state==='success'){
          qrId='';closeModal();current.logged_in=true;draw();
        }else if(qrId===id&&await showPreview(id,s,seq)===false){
          revision='';errors=0;
          await sleep(300);continue;
        }
        revision=s.poll_later?'':s.revision||'';
      }else {
        const data=await api('/api/accounts');
        if(seq!==watch)return;
        const next=data.accounts.find(a=>a.id===id);
        accounts=data.accounts;
        if(!next){closeModal();choose();return;}
        const unconfirmed=current.runtime.unconfirmed;
        current=next;
        if(next.runtime.busy){
          // Another job may have started while the account list was being refreshed.
          draw();revision='';errors=0;
          await sleep(300);continue;
        }
        if(qrId===id){
          if(s.state==='success'){qrId='';closeModal();toast(s.result||'抖音已登录');}
          else loginIssue(s.msg||'请重新登录');
        }else if(unconfirmed)toast('未能确认本次提交，请先查看运行记录，避免重复操作。');
        else if(s.result)toast(s.result);
        draw();return;
      }
      errors=0;
    }catch(e){
      if(seq!==watch)return;
      // A failed status lookup is not evidence that a send has stopped.
      if(isRun(current.runtime.task)){
        current.runtime.progress='正在重新连接以确认任务状态，请勿重复提交';
        current.runtime.elapsed_ms=undefined;
        setText('progress',current.runtime.progress);
        await sleep(++errors>=3?5000:1600);continue;
      }
      if(++errors>=3){
        if(current.runtime.task==='login'){
          if(qrId===id)loginIssue(e.message,true);else toast(e.message);
          return;
        }
        if(qrId===id)loginIssue(e.message);else toast(e.message);
        current.runtime.busy=false;current.runtime.task='';draw();return;
      }
    }
    if(seq!==watch)return;
    const interval=watchingLogin&&revision?60:qrId===id?550:isRun(current.runtime.task)?400:1150;
    await sleep(errors?1600:document.hidden?2400:interval);
  }
}
function loginDialog(){
  const area=node('div'),note=node('p','','正在打开抖音登录页');
  area.id='qrArea';note.id='qrNote';note.setAttribute('role','status');
  const hint=node('p');
  const check=btn('检查登录状态',()=>requestLoginAction(qrId,'check'),'primary wide');
  const verify=btn('显示验证二维码',()=>requestLoginAction(qrId,verify.dataset.action),'primary wide');
  const restart=btn('重新开始登录',()=>restartLogin(qrId),'text wide');
  const feedback=node('div','error');
  hint.id='qrHint';check.id='qrCheck';verify.id='qrVerify';restart.id='qrRestart';
  feedback.id='qrFeedback';feedback.setAttribute('role','alert');
  hint.hidden=check.hidden=verify.hidden=restart.hidden=true;
  dialog('抖音扫码登录',area,note,hint,verify,check,restart,feedback);previewLoading();
  return area;
}
async function openLogin(){
  if(!current||qrId)return;
  const a=current;
  qrId=a.id;
  const area=loginDialog();
  try{
    if(a.runtime.task!=='login')await post(a.id,'/login/start');
    if(current!==a)return;
    if(qrId!==a.id||!area.isConnected){
      if(!qrId)post(a.id,'/login/cancel').catch(()=>{});
      return;
    }
    a.runtime.busy=true;a.runtime.task='login';a.runtime.progress='正在检查登录';
    $('login').querySelector('span').textContent='查看登录';
    updateBusy();updateBar();observe(a.id);
  }catch(e){if(qrId===a.id&&area.isConnected)loginIssue(e.message);}
}
$('login').onclick=openLogin;
async function run(task,data={},plan=null){
  if(!current||active()||runningAction)return;
  const id=current.id,version=epoch;
  if(isRun(task))submittingId=id;
  runningAction=true;updateBusy();updateBar();
  let progress='',unconfirmed=false;
  try{
    await post(id,task==='sync'?'/sync':'/tasks/'+plan.id+'/run',data);
    progress=task==='sync'?'正在读取会话':task==='dry'?'正在演练':'正在发送';
  }catch(e){
    // The server may have accepted a request whose response was lost. Only retry reads.
    if(isRun(task)&&(!e.status||e.status>=500)){
      unconfirmed=true;progress='正在确认提交结果，请勿重复提交';
    }else if(version===epoch&&current?.id===id)toast(e.message);
  }
  if(version!==epoch)return;
  runningAction=false;submittingId='';
  const a=accounts.find(account=>account.id===id);
  if(progress&&a){
    Object.assign(a.runtime,{busy:true,task,progress,elapsed_ms:undefined,unconfirmed});
    if(current===a){
      if(task==='sync')draw();
      observe(id);
    }
  }
  if(current){updateBusy();updateBar();}
}
function sync(){
  run('sync');
}
$('sync').onclick=sync;

function renderTasks(){
  const tasks=current.tasks,grid=$('taskGrid');
  const friends=new Map(current.friends.map(f=>[f.name,f]));
  $('noTasks').hidden=!!tasks.length;
  const ready=current.logged_in&&current.friends.length;
  setText('taskIntro',!current.logged_in?'登录抖音后将自动同步好友。':active()?'好友列表更新后就可以新建任务了。':
    !ready?'还没有可用的好友，请重新同步。':'为不同好友设置发送时间和专属文案。');
  setText('startTask',!current.logged_in?'扫码登录':ready?'新建续火花任务':'同步好友');
  grid.replaceChildren(...tasks.map(task=>{
    const card=node('article','panel taskCard');
    const head=node('div','row taskHead'),title=node('h3','',task.name);
    const status=node('span','taskState'+(task.enabled?' on':''),task.enabled?'已开启':'已暂停');
    title.title=task.name;
    const toggle=btn(task.enabled?'暂停':'开启',()=>toggleTask(task),'text taskSwitch');
    toggle.setAttribute('aria-label',(task.enabled?'暂停':'开启')+task.name);
    head.append(title,status,toggle);
    const time=node('div','row taskTime');
    time.innerHTML=icon('clock');
    time.append(node('b','',task.send_time),node('small','','每天'+(task.random_minutes?' · 前后浮动 '+task.random_minutes+' 分钟':'')));
    const names=task.selected.filter(n=>friends.has(n)&&!blocked(friends.get(n)));
    const row=node('div','taskPeople row'),faces=node('div','faceGroup');
    for(const n of names.slice(0,4))faces.append(avatar(friends.get(n)));
    row.append(faces,node('span','',names.length<=2?names.join('、')||'暂无可用好友':names.slice(0,2).join('、')+' 等 '+names.length+' 人'));
    row.title=task.selected.join('、');
    const msg=node('div','taskMsg'),sample=node('span','',task.messages[0]);
    msg.append(sample,node('small','',task.messages.length+' 条文案'));
    const actions=node('div','taskActions row');
    const edit=btn('编辑',()=>openTask(task));
    const del=btn('删除',()=>confirmBox('删除任务？','删除「'+task.name+'」后，该任务将停止运行。','删除',()=>{
      closeModal();writeTask(task,{revision:task.revision},true);
    },true),'text red');
    const dry=btn('演练',()=>confirmBox('演练「'+task.name+'」','将打开 '+names.length+' 位好友的会话，不发送消息。','开始演练',()=>{
      closeModal();run('dry',{revision:task.revision,dry_run:true},task);
    }));
    const send=btn('立即发送',()=>confirmBox('确认立即发送？','「'+task.name+'」会向 '+names.join('、')+' 共 '+names.length+' 位好友各发送一条任务文案。此操作会实际发送消息。','确认发送',()=>{
      closeModal();run('send',{revision:task.revision,dry_run:false,confirmed:names},task);
    }),'sendNow');
    for(const button of [dry,send])button.dataset.blocked=String(!current.logged_in||!names.length);
    actions.append(del,edit,dry,send);
    card.append(head,time,row,msg);
    if(task.selected.length>names.length||!names.length){
      card.append(node('small','taskWarn',!names.length?'请编辑任务，重新选择好友。':(task.selected.length-names.length)+' 位暂不可用，执行时会跳过。'));
    }else if(task.last_result){
      card.append(node('small','taskLast',task.last_run.slice(5,16)+' · '+task.last_result));
    }
    card.append(actions);
    return card;
  }));
}

function openTask(task=null){
  if(active()||runningAction)return;
  if(!current.logged_in&&!task)return openLogin();
  editing=task;
  view='plan';filter='all';formDirty=false;$('query').value='';
  picked=new Set(task?.selected||[]);
  setText('planTitle',task?'编辑任务':'新建续火花任务');
  $('taskName').value=task?.name||'';
  $('sendTime').value=task?.send_time||'21:00';
  $('enabled').checked=!!task?.enabled;
  $('random').value=task?.random_minutes??0;
  $('messages').value=task?task.messages.join('\n'):'';
  planBrief();draw();window.scrollTo({top:0});
}
$('newTask').onclick=()=>openTask();
$('startTask').onclick=()=>current.logged_in&&!current.friends.length?sync():openTask();

async function writeTask(task,data,remove=false){
  if(runningAction||active())return;
  const a=current;
  runningAction=true;updateBusy();updateBar();
  const path='/tasks'+(task?'/'+task.id:'');
  try{
    const result=await api(endpoint(a.id,path),remove?'DELETE':task?'PUT':'POST',data);
    a.tasks=result.tasks;
    if(a===current){
      go('tasks');
      toast(remove?'任务已删除':data.enabled?'任务已开启':'任务已保存，定时已暂停');
    }
  }catch(e){toast(e.message);}
  finally{
    runningAction=false;
    if(current){updateBusy();updateBar();}
  }
}
function toggleTask(task){
  const data={...task,enabled:!task.enabled};
  if(task.enabled)return writeTask(task,data);
  const span=task.random_minutes?'，前后浮动 '+task.random_minutes+' 分钟':'';
  confirmBox('开启每日定时？','「'+task.name+'」每天北京时间 '+task.send_time+span+'，将实际发送消息。','开启任务',()=>{
    closeModal();writeTask(task,data);
  });
}
function messages(){return $('messages').value.split('\n').map(v=>v.trim()).filter(Boolean);}
function planBrief(){
  const t=$('sendTime').value,span=Number($('random').value);
  const minutes=t?Number(t.slice(0,2))*60+Number(t.slice(-2)):0;
  const clock=m=>String(Math.floor(m/60)).padStart(2,'0')+':'+String(m%60).padStart(2,'0');
  const windowText=span?'运行时段 '+clock(Math.max(0,minutes-span))+' – '+clock(Math.min(1439,minutes+span)):'每天 '+t+' 运行';
  setText('scheduleBrief',$('enabled').checked?windowText:'定时已暂停，保存后仍可手动运行。');
  setText('msgCount',messages().length+' 条');
}
$('plan').oninput=()=>{formDirty=true;planBrief();};
$('plan').onsubmit=e=>{
  e.preventDefault();
  if(active()||runningAction)return;
  const task=editing;
  const data={name:$('taskName').value.trim(),selected:[...picked],enabled:$('enabled').checked,
    send_time:$('sendTime').value,random_minutes:Number($('random').value),messages:messages(),revision:task?.revision};
  if(!data.name)return toast('请填写任务名称');
  if(!data.messages.length)return toast('请填写消息文案');
  if(!picked.size)return toast('请选择至少一位好友');
  if(!data.enabled)return writeTask(task,data);
  confirmBox('保存并开启任务？','每天 '+data.send_time+' 按北京时间执行，将向 '+selected().length+' 位可用好友发送消息。'+
    (data.random_minutes?'时间前后浮动 '+data.random_minutes+' 分钟。':''),'保存并开启',()=>{
      closeModal();writeTask(task,data);
    });
};
async function loadLogs(){
  const id=current.id;
  const box=$('logList');box.textContent='正在加载…';
  try{
    const data=await api(endpoint(id,'/logs'));
    if(current?.id!==id)return;
    const lines=data.logs.split('\n').filter(Boolean).reverse();
    box.replaceChildren(...lines.map(line=>{
      const row=node('div','entry'), stamped=/^\d{4}-\d\d-\d\d /.test(line);
      if(stamped)row.append(node('time','',line.slice(0,19)));
      row.append(node('span','',stamped?line.slice(20):line));return row;
    }));
    if(!lines.length)box.textContent='暂无运行记录';
  }catch(e){if(current?.id===id)box.textContent=e.message;}
}
$('reload').onclick=loadLogs;
enter();
