#!/usr/bin/env python3
"""Self-built Douyin spark-keeping system. Multi-account, web console.

All code written from scratch. Browser automation via Playwright persistent
contexts; one profile directory per account. No data leaves this machine.
"""
import os, re, json, time, glob, random, secrets, threading, datetime, traceback
from flask import Flask, request, jsonify, send_file, abort
from playwright.sync_api import sync_playwright

DATA = os.environ.get("DATA_DIR", "/app/data")
ADMIN_TOKEN = os.environ.get("ADMIN_TOKEN", "")
PORT = int(os.environ.get("PORT", "8800"))
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
os.makedirs(DATA, exist_ok=True)
CFG_PATH = os.path.join(DATA, "accounts.json")
cfg_lock = threading.Lock()
browser_sem = threading.Semaphore(2)
account_locks = {}
runtime = {}  # id -> {login_state, login_msg, busy, last_run, last_result}

app = Flask(__name__)

# ---------- config ----------
def load_cfg():
    if os.path.exists(CFG_PATH):
        try:
            with open(CFG_PATH, encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {"accounts": []}

def save_cfg(cfg):
    tmp = CFG_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
    os.replace(tmp, CFG_PATH)

def get_account(cfg, aid):
    for a in cfg["accounts"]:
        if a["id"] == aid:
            return a
    return None

def acct_dir(aid):
    d = os.path.join(DATA, "accounts", aid)
    os.makedirs(os.path.join(d, "profile"), exist_ok=True)
    return d

def alog(aid, msg):
    line = f"{datetime.datetime.now():%F %T} {msg}"
    print(f"[{aid}] {line}", flush=True)
    try:
        with open(os.path.join(acct_dir(aid), "log.txt"), "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass

def rt(aid):
    return runtime.setdefault(aid, {"login_state": "idle", "login_msg": "",
                                     "busy": False, "last_run": "", "last_result": ""})

def lock_for(aid):
    return account_locks.setdefault(aid, threading.Lock())

# ---------- auth ----------
@app.before_request
def check_token():
    if request.path == "/":
        return None
    token = request.headers.get("X-Token") or request.args.get("token", "")
    if not ADMIN_TOKEN or not secrets.compare_digest(token, ADMIN_TOKEN):
        return jsonify({"error": "unauthorized"}), 401
    return None

# ---------- browser helpers ----------
def open_ctx(p, aid):
    exe = sorted(glob.glob("/root/.cache/ms-playwright/chromium-*/chrome-linux/chrome"))
    return p.chromium.launch_persistent_context(
        os.path.join(acct_dir(aid), "profile"), headless=True,
        executable_path=exe[-1] if exe else None, user_agent=UA,
        viewport={"width": 1400, "height": 900},
        args=["--no-sandbox", "--disable-dev-shm-usage",
              "--disable-blink-features=AutomationControlled"],
        env={**os.environ})

def page_text(page):
    try:
        return page.inner_text("body")
    except Exception:
        return ""

def check_logged_in(page):
    """Go to chat page; return True if logged in."""
    page.goto("https://www.douyin.com/chat", wait_until="domcontentloaded", timeout=60000)
    page.wait_for_timeout(6000)
    text = page_text(page)
    if "扫码登录" in text or "验证码登录" in text:
        return False
    return len(text) > 100

def fetch_nickname(page):
    try:
        page.goto("https://www.douyin.com/user/self", wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(5000)
        title = page.title() or ""
        # title often like "昵称的抖音 - 抖音"
        m = re.match(r"(.+?)的抖音", title)
        if m:
            return m.group(1).strip()
    except Exception:
        pass
    return ""

def mark_login_state(aid, logged_in, nickname=None):
    with cfg_lock:
        cfg = load_cfg()
        a = get_account(cfg, aid)
        if a:
            a["logged_in"] = logged_in
            if nickname:
                a["nickname"] = nickname
            save_cfg(cfg)

# ---------- login flow ----------
def login_worker(aid):
    r = rt(aid)
    if not lock_for(aid).acquire(blocking=False):
        r["login_state"] = "error"; r["login_msg"] = "该账号有任务正在运行"
        return
    r["busy"] = True; r["login_state"] = "starting"; r["login_msg"] = "正在打开登录页…"
    qr_path = os.path.join(acct_dir(aid), "qr.png")
    try:
        with browser_sem, sync_playwright() as p:
            ctx = open_ctx(p, aid)
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            try:
                if check_logged_in(page):
                    nick = fetch_nickname(page)
                    mark_login_state(aid, True, nick)
                    r["login_state"] = "success"; r["login_msg"] = f"已登录 {nick}"
                    alog(aid, f"login check: already logged in {nick}")
                    return
                page.goto("https://www.douyin.com/", wait_until="domcontentloaded", timeout=60000)
                page.wait_for_timeout(5000)
                for sel in ["text=登录", "button:has-text('登录')"]:
                    try:
                        page.click(sel, timeout=3000); break
                    except Exception:
                        pass
                page.wait_for_timeout(3000)
                page.screenshot(path=qr_path)
                r["login_state"] = "waiting"; r["login_msg"] = "请用抖音 App 扫码"
                alog(aid, "login QR ready, waiting for scan")
                deadline = time.time() + 900
                face_clicked = False
                while time.time() < deadline:
                    page.wait_for_timeout(4000)
                    text = page_text(page)
                    if "身份验证" in text and "手机刷脸验证" in text:
                        r["login_state"] = "verify"
                        r["login_msg"] = "触发身份验证，正在打开刷脸验证，请扫新二维码"
                        if not face_clicked:
                            alog(aid, "identity verification, clicking face verification")
                            try:
                                page.mouse.click(700, 460)
                            except Exception:
                                pass
                            face_clicked = True
                            page.wait_for_timeout(3000)
                    elif "二维码失效" in text or "点击刷新" in text:
                        alog(aid, "QR expired, refreshing")
                        try:
                            page.click("text=点击刷新", timeout=3000)
                        except Exception:
                            try: page.mouse.click(490, 470)
                            except Exception: pass
                        page.wait_for_timeout(2500)
                        face_clicked = False
                    elif "扫码登录" not in text and "验证码登录" not in text and "身份验证" not in text:
                        # modal gone -> verify
                        if check_logged_in(page):
                            nick = fetch_nickname(page)
                            mark_login_state(aid, True, nick)
                            page.screenshot(path=os.path.join(acct_dir(aid), "after-login.png"))
                            r["login_state"] = "success"; r["login_msg"] = f"登录成功 {nick}"
                            alog(aid, f"login success {nick}")
                            return
                        else:
                            # back to login page, reopen modal
                            page.goto("https://www.douyin.com/", wait_until="domcontentloaded", timeout=60000)
                            page.wait_for_timeout(4000)
                            try: page.click("text=登录", timeout=3000)
                            except Exception: pass
                            page.wait_for_timeout(2000)
                    page.screenshot(path=qr_path)
                r["login_state"] = "timeout"; r["login_msg"] = "扫码超时，请重试"
                alog(aid, "login timeout")
            finally:
                ctx.close()
    except Exception as e:
        r["login_state"] = "error"; r["login_msg"] = f"登录出错: {e}"
        alog(aid, f"login error: {e}\n{traceback.format_exc()}")
    finally:
        r["busy"] = False
        lock_for(aid).release()

# ---------- friends sync ----------
TIME_RE = re.compile(r"^(\d{1,2}:\d{2}|昨天.*|前天.*|\d{1,2}/\d{1,2}.*|\d+天前.*|刚刚)$")
SKIP = {"开启读屏标签", "读屏标签已关闭", "搜索", "消息", "通知", "投稿", "精选",
        "推荐", "关注", "朋友", "我的", "直播", "放映厅", "短剧", "小游戏", "AI抖音"}

def parse_conversations(text):
    lines = [l.strip() for l in text.split("\n") if l.strip()]
    friends, seen = [], set()
    for i, line in enumerate(lines):
        # pattern: name, [spark info], time, last message
        if i + 1 < len(lines) and TIME_RE.match(lines[i + 1]):
            name = line
            if name in SKIP or name in seen or len(name) > 30:
                continue
            seen.add(name)
            info = ""
            # spark hint may be in name line vicinity
            friends.append({"name": name, "info": info})
        # spark days like "火花 123 天" / "连续聊天 123 天"
    # attach spark info if present anywhere near name
    for f in friends:
        idx = text.find(f["name"])
        window = text[idx:idx + 200] if idx >= 0 else ""
        m = re.search(r"(火花|连续聊天|重燃|即将消失)[^\n]{0,20}", window)
        if m:
            f["info"] = m.group(0)
    return friends

def sync_worker(aid):
    r = rt(aid)
    if not lock_for(aid).acquire(blocking=False):
        alog(aid, "sync skipped: busy"); return
    r["busy"] = True
    try:
        with browser_sem, sync_playwright() as p:
            ctx = open_ctx(p, aid)
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            try:
                if not check_logged_in(page):
                    mark_login_state(aid, False)
                    alog(aid, "sync failed: not logged in")
                    r["last_result"] = "同步失败：未登录，请重新扫码"
                    return
                mark_login_state(aid, True)
                # scroll conversation list a few times to load more
                for _ in range(5):
                    page.mouse.wheel(0, 1200)
                    page.wait_for_timeout(1200)
                text = page_text(page)
                friends = parse_conversations(text)
                with cfg_lock:
                    cfg = load_cfg(); a = get_account(cfg, aid)
                    if a:
                        old = {f["name"]: f.get("selected", False) for f in a.get("friends", [])}
                        for f in friends:
                            f["selected"] = old.get(f["name"], False)
                        a["friends"] = friends
                        save_cfg(cfg)
                alog(aid, f"sync done: {len(friends)} conversations")
                r["last_result"] = f"同步完成，共 {len(friends)} 个会话"
            finally:
                ctx.close()
    except Exception as e:
        alog(aid, f"sync error: {e}")
        r["last_result"] = f"同步出错: {e}"
    finally:
        r["busy"] = False
        lock_for(aid).release()

# ---------- sending ----------
def send_worker(aid, dry_run=False):
    r = rt(aid)
    if not lock_for(aid).acquire(blocking=False):
        alog(aid, "send skipped: busy"); return
    r["busy"] = True
    try:
        with cfg_lock:
            cfg = load_cfg(); a = get_account(cfg, aid)
            if not a:
                return
            targets = [f["name"] for f in a.get("friends", []) if f.get("selected")]
            messages = [m for m in a.get("messages", ["续火花🔥"]) if m.strip()] or ["续火花🔥"]
        if not targets:
            alog(aid, "send: no friends selected")
            r["last_result"] = "没有勾选好友"
            return
        ok_count = 0
        with browser_sem, sync_playwright() as p:
            ctx = open_ctx(p, aid)
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            try:
                if not check_logged_in(page):
                    mark_login_state(aid, False)
                    alog(aid, "send failed: not logged in")
                    r["last_result"] = "发送失败：登录态失效，请重新扫码"
                    return
                mark_login_state(aid, True)
                for name in targets:
                    msg = random.choice(messages)
                    try:
                        page.goto("https://www.douyin.com/chat",
                                  wait_until="domcontentloaded", timeout=60000)
                        page.wait_for_timeout(5000)
                        page.get_by_text(name, exact=True).first.click(timeout=15000)
                        page.wait_for_timeout(3000)
                        if dry_run:
                            alog(aid, f"[dry-run] would send to {name}: {msg}")
                            ok_count += 1
                        else:
                            editor = page.locator("div.messageEditorinputArea").first
                            editor.click(timeout=10000)
                            page.keyboard.insert_text(msg)
                            page.wait_for_timeout(800)
                            page.keyboard.press("Enter")
                            page.wait_for_timeout(3000)
                            body = page_text(page)
                            verified = msg.replace("🔥", "").strip() in body
                            alog(aid, f"sent to {name}: {msg} verified={verified}")
                            if verified:
                                ok_count += 1
                    except Exception as e:
                        alog(aid, f"send to {name} failed: {e}")
                    time.sleep(random.uniform(4, 10))
                page.screenshot(path=os.path.join(acct_dir(aid), "last-send.png"))
            finally:
                ctx.close()
        r["last_run"] = f"{datetime.datetime.now():%F %T}"
        r["last_result"] = f"{'演练' if dry_run else '发送'}完成 {ok_count}/{len(targets)}"
        alog(aid, r["last_result"])
    except Exception as e:
        alog(aid, f"send error: {e}\n{traceback.format_exc()}")
        r["last_result"] = f"发送出错: {e}"
    finally:
        r["busy"] = False
        lock_for(aid).release()

# ---------- scheduler ----------
def scheduler():
    while True:
        try:
            now = datetime.datetime.now()
            with cfg_lock:
                cfg = load_cfg()
                changed = False
                due = []
                for a in cfg["accounts"]:
                    if not a.get("enabled", True):
                        continue
                    hh, mm = (a.get("send_time", "21:00").split(":") + ["0"])[:2]
                    base = now.replace(hour=int(hh), minute=int(mm), second=0, microsecond=0)
                    # daily random offset, regenerated each day
                    if a.get("offset_date") != str(now.date()):
                        span = int(a.get("random_minutes", 30))
                        a["offset"] = random.randint(-span, span) if span else 0
                        a["offset_date"] = str(now.date())
                        changed = True
                    target = base + datetime.timedelta(minutes=a.get("offset", 0))
                    if now >= target and a.get("last_scheduled") != str(now.date()):
                        a["last_scheduled"] = str(now.date())
                        changed = True
                        due.append(a["id"])
                if changed:
                    save_cfg(cfg)
            for aid in due:
                alog(aid, "scheduled send triggered")
                threading.Thread(target=send_worker, args=(aid,), daemon=True).start()
        except Exception as e:
            print("scheduler error:", e, flush=True)
        time.sleep(30)

# ---------- API ----------
@app.route("/api/accounts", methods=["GET"])
def api_list():
    with cfg_lock:
        cfg = load_cfg()
    out = []
    for a in cfg["accounts"]:
        item = {k: a.get(k) for k in
                ("id", "label", "nickname", "logged_in", "enabled",
                 "send_time", "random_minutes", "messages")}
        item["friends"] = a.get("friends", [])
        item["runtime"] = rt(a["id"])
        out.append(item)
    return jsonify({"accounts": out})

@app.route("/api/accounts", methods=["POST"])
def api_create():
    label = (request.json or {}).get("label", "").strip() or "未命名账号"
    aid = secrets.token_hex(4)
    with cfg_lock:
        cfg = load_cfg()
        cfg["accounts"].append({
            "id": aid, "label": label, "nickname": "", "logged_in": False,
            "enabled": True, "send_time": "21:00", "random_minutes": 30,
            "messages": ["续火花🔥", "🔥", "早安，今天也要开心哦"],
            "friends": []})
        save_cfg(cfg)
    acct_dir(aid)
    alog(aid, f"account created: {label}")
    return jsonify({"id": aid})

@app.route("/api/accounts/<aid>", methods=["DELETE"])
def api_delete(aid):
    with cfg_lock:
        cfg = load_cfg()
        cfg["accounts"] = [a for a in cfg["accounts"] if a["id"] != aid]
        save_cfg(cfg)
    return jsonify({"ok": True})

@app.route("/api/accounts/<aid>/settings", methods=["POST"])
def api_settings(aid):
    data = request.json or {}
    with cfg_lock:
        cfg = load_cfg(); a = get_account(cfg, aid)
        if not a:
            abort(404)
        for k in ("label", "enabled", "send_time", "random_minutes", "messages"):
            if k in data:
                a[k] = data[k]
        save_cfg(cfg)
    return jsonify({"ok": True})

@app.route("/api/accounts/<aid>/login/start", methods=["POST"])
def api_login_start(aid):
    threading.Thread(target=login_worker, args=(aid,), daemon=True).start()
    return jsonify({"ok": True})

@app.route("/api/accounts/<aid>/login/status")
def api_login_status(aid):
    r = rt(aid)
    return jsonify({"state": r["login_state"], "msg": r["login_msg"], "busy": r["busy"]})

@app.route("/api/accounts/<aid>/qr.png")
def api_qr(aid):
    path = os.path.join(acct_dir(aid), "qr.png")
    if not os.path.exists(path):
        abort(404)
    resp = send_file(path, mimetype="image/png")
    resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate"
    return resp

@app.route("/api/accounts/<aid>/sync", methods=["POST"])
def api_sync(aid):
    threading.Thread(target=sync_worker, args=(aid,), daemon=True).start()
    return jsonify({"ok": True})

@app.route("/api/accounts/<aid>/friends", methods=["POST"])
def api_friends(aid):
    selected = set((request.json or {}).get("selected", []))
    with cfg_lock:
        cfg = load_cfg(); a = get_account(cfg, aid)
        if not a:
            abort(404)
        for f in a.get("friends", []):
            f["selected"] = f["name"] in selected
        save_cfg(cfg)
    return jsonify({"ok": True})

@app.route("/api/accounts/<aid>/run", methods=["POST"])
def api_run(aid):
    dry = bool((request.json or {}).get("dry_run"))
    threading.Thread(target=send_worker, args=(aid, dry), daemon=True).start()
    return jsonify({"ok": True})

@app.route("/api/accounts/<aid>/logs")
def api_logs(aid):
    path = os.path.join(acct_dir(aid), "log.txt")
    lines = []
    if os.path.exists(path):
        with open(path, encoding="utf-8", errors="replace") as f:
            lines = f.readlines()[-200:]
    return jsonify({"logs": "".join(lines)})

@app.route("/")
def index():
    return INDEX_HTML

INDEX_HTML = r"""<!DOCTYPE html>
<html lang="zh"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>抖音续火花控制台</title>
<style>
body{font-family:system-ui,sans-serif;background:#111;color:#eee;margin:0;padding:16px}
.card{background:#1e1e1e;border-radius:12px;padding:16px;margin:12px 0}
button{background:#fe2c55;color:#fff;border:0;border-radius:8px;padding:8px 14px;cursor:pointer;margin:2px}
button.ghost{background:#333} input,textarea{background:#222;color:#eee;border:1px solid #444;border-radius:6px;padding:6px}
.warn{color:#ffb020}.ok{color:#2ecc71}pre{background:#000;padding:10px;border-radius:8px;overflow:auto;max-height:240px;font-size:12px}
label{margin-right:10px} img.qr{max-width:100%;border-radius:8px}
</style></head><body>
<h2>🔥 抖音续火花控制台</h2>
<div id="tokenBox" class="card">
 <input id="token" placeholder="管理员令牌" size="36">
 <button onclick="saveToken()">登录</button>
</div>
<div id="main" style="display:none">
 <div class="card">
  <input id="newLabel" placeholder="账号备注名，如：我的号">
  <button onclick="createAccount()">+ 新建账号</button>
  <button class="ghost" onclick="load()">刷新</button>
 </div>
 <div id="accounts"></div>
</div>
<script>
let TOKEN = localStorage.getItem('token') || '';
document.getElementById('token').value = TOKEN;
function saveToken(){ TOKEN=document.getElementById('token').value.trim();
 localStorage.setItem('token',TOKEN); load(); }
async function api(path, method='GET', body){
 const r = await fetch(path,{method,headers:{'X-Token':TOKEN,'Content-Type':'application/json'},
  body: body?JSON.stringify(body):undefined});
 if(r.status===401){ alert('令牌错误'); throw new Error('401'); }
 return r.json();
}
async function load(){
 const d = await api('/api/accounts');
 document.getElementById('tokenBox').style.display='none';
 document.getElementById('main').style.display='block';
 document.getElementById('accounts').innerHTML = d.accounts.map(a=>`
 <div class="card">
  <h3>${a.label} ${a.nickname?('· '+a.nickname):''}
   ${a.logged_in?'<span class="ok">已登录</span>':'<span class="warn">未登录/已失效，请扫码</span>'}
   ${a.runtime.busy?'<span class="warn">任务运行中…</span>':''}</h3>
  <div>上次运行：${a.runtime.last_run||'-'} ${a.runtime.last_result||''}</div>
  <p>
   <button onclick="startLogin('${a.id}')">扫码登录</button>
   <button class="ghost" onclick="syncFriends('${a.id}')">同步好友</button>
   <button class="ghost" onclick="runNow('${a.id}',true)">演练一次</button>
   <button onclick="runNow('${a.id}',false)">立即发送</button>
   <button class="ghost" onclick="delAccount('${a.id}')">删除账号</button>
  </p>
  <div id="login-${a.id}"></div>
  <p><label>启用 <input type="checkbox" id="en-${a.id}" ${a.enabled?'checked':''}></label>
   <label>每天 <input type="time" id="time-${a.id}" value="${a.send_time}"></label>
   <label>随机±<input type="number" id="rand-${a.id}" value="${a.random_minutes}" style="width:60px">分钟</label>
   <button class="ghost" onclick="saveSettings('${a.id}')">保存设置</button></p>
  <p>文案池（每行一条，随机抽）：<br>
   <textarea id="msg-${a.id}" rows="3" cols="50">${(a.messages||[]).join('\n')}</textarea></p>
  <p><b>好友（勾选要续火花的）</b>
   <button class="ghost" onclick="saveFriends('${a.id}')">保存勾选</button></p>
  <div>${(a.friends||[]).map(f=>`<label><input type="checkbox" class="fr-${a.id}"
    value="${f.name}" ${f.selected?'checked':''}> ${f.name} ${f.info||''}</label>`).join(' ')||'暂无，先同步好友'}</div>
  <p><button class="ghost" onclick="showLogs('${a.id}')">查看日志</button></p>
  <pre id="logs-${a.id}" style="display:none"></pre>
 </div>`).join('') || '<div class="card">暂无账号，先新建一个</div>';
}
async function createAccount(){
 await api('/api/accounts','POST',{label:document.getElementById('newLabel').value}); load(); }
async function delAccount(id){ if(confirm('删除该账号配置？')){ await api('/api/accounts/'+id,'DELETE'); load(); } }
async function saveSettings(id){
 await api(`/api/accounts/${id}/settings`,'POST',{
  enabled:document.getElementById('en-'+id).checked,
  send_time:document.getElementById('time-'+id).value,
  random_minutes:parseInt(document.getElementById('rand-'+id).value||'0'),
  messages:document.getElementById('msg-'+id).value.split('\n').filter(x=>x.trim())});
 alert('已保存'); }
async function saveFriends(id){
 const sel=[...document.querySelectorAll('.fr-'+id+':checked')].map(x=>x.value);
 await api(`/api/accounts/${id}/friends`,'POST',{selected:sel}); alert('已保存 '+sel.length+' 位好友'); }
async function syncFriends(id){ await api(`/api/accounts/${id}/sync`,'POST',{});
 alert('同步中，约30秒后刷新页面查看'); }
async function runNow(id,dry){ if(!dry && !confirm('立即给勾选好友发送？'))return;
 await api(`/api/accounts/${id}/run`,'POST',{dry_run:dry}); alert('已开始，稍后看日志'); }
async function showLogs(id){ const d=await api(`/api/accounts/${id}/logs`);
 const el=document.getElementById('logs-'+id); el.style.display='block'; el.textContent=d.logs; }
async function startLogin(id){
 await api(`/api/accounts/${id}/login/start`,'POST',{});
 const box=document.getElementById('login-'+id);
 box.innerHTML='<p>正在生成二维码…</p>';
 const timer=setInterval(async()=>{
  const s=await api(`/api/accounts/${id}/login/status`);
  box.innerHTML=`<p>${s.msg}</p>`+((s.state==='waiting'||s.state==='verify')?
   `<img class="qr" src="/api/accounts/${id}/qr.png?token=${TOKEN}&t=${Date.now()}">`:'');
  if(['success','timeout','error'].includes(s.state)){ clearInterval(timer); setTimeout(load,1500); }
 },3000);
}
if(TOKEN) load();
</script></body></html>"""

if __name__ == "__main__":
    if not ADMIN_TOKEN:
        print("WARNING: ADMIN_TOKEN not set", flush=True)
    threading.Thread(target=scheduler, daemon=True).start()
    app.run(host="0.0.0.0", port=PORT)
