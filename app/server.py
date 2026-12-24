#!/usr/bin/env python3
"""Douyin Huohua: single-process console with isolated browser tasks."""
import datetime
import glob
import os
import json
import random
import re
import secrets
import threading
import time
from collections import deque
from contextlib import contextmanager

from flask import Flask, request, jsonify, abort, Response, g
from playwright.sync_api import sync_playwright, Error as BrowserError
if __package__:
    from . import identity
    from .avatars import AvatarCache, cached_file, image_type
    from .contacts import collect_contacts, merge_contacts, AVATAR_DOMAINS
    from .login_view import capture_panel
else:
    import identity
    from avatars import AvatarCache, cached_file, image_type
    from contacts import collect_contacts, merge_contacts, AVATAR_DOMAINS
    from login_view import capture_panel

DATA = os.environ.get("DATA_DIR", "/app/data")
PORT = int(os.environ.get("PORT", "8800"))
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
CFG_PATH = os.path.join(DATA, "accounts.json")
cfg_lock = threading.RLock()
browser_sem = threading.Semaphore(2)
account_locks, runtime, panels, stop_events = {}, {}, {}, {}
app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 512 * 1024
app.config["COOKIE_SECURE"] = os.getenv("COOKIE_SECURE", "0") == "1"
app.json.ensure_ascii = False
app.register_blueprint(identity.auth)


def initialize(initial_password=None):
    with cfg_lock:
        identity.initialize(app, DATA, load_cfg(), save_cfg, initial_password)


def load_cfg():
    try:
        with open(CFG_PATH, encoding="utf-8") as f:
            cfg = json.load(f)
        if not isinstance(cfg["accounts"], list):
            raise ValueError("Invalid accounts file")
        return cfg
    except FileNotFoundError:
        return {"accounts": []}


def save_cfg(cfg):
    tmp = CFG_PATH + ".tmp"
    with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600),
                   "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, CFG_PATH)


def get_account(cfg, aid):
    return next((a for a in cfg["accounts"] if a["id"] == aid), None)


def owned_account(cfg, aid):
    a = get_account(cfg, aid)
    if not a or a.get("owner_id") != g.user_id:
        abort(404)
    return a


def acct_dir(aid):
    d = os.path.join(DATA, "accounts", aid)
    os.makedirs(os.path.join(d, "profile"), exist_ok=True)
    return d


def alog(aid, msg):
    line = f"{datetime.datetime.now():%F %T} {msg}"
    try:
        with open(os.path.join(acct_dir(aid), "log.txt"), "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        print("Unable to write task log", flush=True)


def rt(aid):
    return runtime.setdefault(aid, dict(login_state="idle", login_msg="", busy=False,
                    task="", progress="", last_run="", last_result="", version=""))


def lock_for(aid):
    return account_locks.setdefault(aid, threading.Lock())


@app.before_request
def require_owner():
    if request.endpoint in {"index", "static"}:
        return None
    denied = identity.authenticate()
    if denied is not None:
        return denied
    if request.view_args and "aid" in request.view_args:
        with cfg_lock:
            owned_account(load_cfg(), request.view_args["aid"])


@app.errorhandler(404)
def not_found(_err):
    return jsonify(error="未找到该资源"), 404


@app.after_request
def protect(response):
    domains = " ".join(f"https://{d} https://*.{d}" for d in AVATAR_DOMAINS)
    response.headers.update({
        "Content-Security-Policy": "default-src 'self'; base-uri 'none'; object-src 'none'; "
            f"frame-ancestors 'none'; img-src 'self' blob: {domains}; form-action 'self'",
        "Referrer-Policy": "no-referrer",
        "X-Content-Type-Options": "nosniff",
        "Cache-Control": "no-cache" if request.endpoint == "static" else "no-store",
    })
    return response


def open_ctx(p, aid):
    exe = sorted(glob.glob("/root/.cache/ms-playwright/chromium-*/chrome-linux/chrome"))
    return p.chromium.launch_persistent_context(
        os.path.join(acct_dir(aid), "profile"), headless=True,
        executable_path=exe[-1] if exe else None, user_agent=UA,
        locale="zh-CN", viewport={"width": 1400, "height": 900},
        args=["--no-sandbox", "--disable-dev-shm-usage"])


@contextmanager
def chat_page(aid):
    with browser_sem, sync_playwright() as p:
        ctx = open_ctx(p, aid)
        try:
            yield ctx.pages[0] if ctx.pages else ctx.new_page()
        finally:
            ctx.close()


def page_text(page):
    try:
        return page.inner_text("body", timeout=900)
    except BrowserError:
        return ""


# Identify the rendered screen, not a timed guess based on page text length.
CHAT = "https://www.douyin.com/chat"
SCREEN = r"""() => {
  const shown = el => el.getClientRects().length && el.checkVisibility({checkOpacity:true,checkVisibilityCSS:true});
  const any = sel => Array.from(document.querySelectorAll(sel)).some(shown);
  const dialogs = Array.from(document.querySelectorAll(
    '#douyin_login_comp_flat_panel,[role=dialog],[class*="login" i],[class*="modal" i],[class*="verify" i]'
  )).filter(shown).filter(e=>e.clientHeight>70 && !e.closest('[class*="conversation" i]'));
  const text = dialogs.map(e => e.innerText || '').join(' ');
  if (/身份验证|手机刷脸|人脸验证|扫码验证|安全验证/.test(text)) return 'verify';
  if (/已扫码|扫码成功|在手机上确认|请在抖音.*确认/.test(text)) return 'confirm';
  if (/二维码.*(失效|过期)|点击刷新/.test(text)) return 'expired';
  if (/扫码登录|验证码登录|扫一扫登录|密码登录/.test(text) ||
      any('#animate_qrcode_container,#douyin_login_comp_flat_panel')) return 'login';
  if (any('[class*="conversationItem" i],[data-e2e="conversation-item"],div.messageEditorinputArea,' +
          '[class*="conversationList" i],[data-e2e="conversation-list"]')) return 'chat';
  return '';
}"""


def screen(page):
    try:
        return page.evaluate(SCREEN)
    except BrowserError:
        return ""


def visit_chat(page):
    page.goto(CHAT, wait_until="domcontentloaded", timeout=25000)


def check_logged_in(page):
    visit_chat(page)
    until = time.monotonic() + 14
    while time.monotonic() < until:
        state = screen(page)
        if state:
            return state == "chat"
        page.wait_for_timeout(260)
    raise RuntimeError("聊天列表未加载，请稍后再试")


def mark_login_state(aid, logged_in, nickname=None):
    with cfg_lock:
        cfg = load_cfg()
        a = get_account(cfg, aid)
        if a:
            a["logged_in"] = logged_in
            if nickname:
                a["nickname"] = nickname
            save_cfg(cfg)


def preview(aid, png=None):
    with cfg_lock:
        if png is None:
            panels.pop(aid, None)
            rt(aid)["version"] = ""
        elif (aid in stop_events and not stop_events[aid].is_set() and
              panels.get(aid) != png):
            panels[aid] = png
            rt(aid)["version"] = secrets.token_hex(8)


def click_label(page, label):
    try:
        loc = page.get_by_text(label, exact=True).first
        if loc.is_visible():
            loc.click(timeout=950)
            return True
    except BrowserError:
        pass
    return False


def login_worker(aid):
    """Only keep a changed, currently visible preview in memory."""
    r, stop = rt(aid), stop_events[aid]
    with chat_page(aid) as page:
        if stop.is_set():
            return
        visit_chat(page)
        started = last_action = time.monotonic()
        last_capture, missing_since = 0, started
        opened = switched = verified = False
        while not stop.is_set():
            now = time.monotonic()
            if now - started > 300:
                r.update(login_state="timeout", login_msg="本次登录超时，请重新扫码")
                return
            state = screen(page)
            if state == "chat":
                preview(aid)
                mark_login_state(aid, True)
                r.update(login_state="success", login_msg="抖音已登录")
                return
            if state:
                missing_since = now
            if state == "confirm":
                preview(aid)
                r.update(login_state="confirm", login_msg="请在手机上确认登录")
            elif state == "expired":
                preview(aid)
                r.update(login_state="starting", login_msg="二维码已过期，正在刷新")
                if now - last_action > 1.8:
                    click_label(page, "点击刷新") or click_label(page, "刷新")
                    last_action, verified = now, False
            elif state == "verify" or (verified and not state):
                if r["login_state"] != "verify":
                    preview(aid)
                r.update(login_state="verify", login_msg="请使用抖音 App 完成身份验证")
                if not verified:
                    verified = click_label(page, "手机刷脸验证")
            elif not state and now - missing_since > 1.6:
                if not opened and now - last_action > 1.6:
                    opened = click_label(page, "登录")
                    last_action = now
                if now - missing_since > 6 and not switched:
                    page.goto("https://www.douyin.com/", wait_until="domcontentloaded", timeout=18000)
                    opened, switched, missing_since = False, True, now
            if state not in ("expired", "confirm") and now - last_capture > (2.4 if r["version"] else .32):
                checking = state == "verify" or (verified and not state)
                png = capture_panel(page, checking)
                last_capture = now
                if png:
                    preview(aid, png)
                    if not checking:
                        r.update(login_state="waiting", login_msg="打开抖音 App 扫描二维码")
                elif state == "login" and now - last_action > 1.8:
                    click_label(page, "扫码登录")
                    last_action = now
            if not r["version"] and state not in ("confirm", "verify") and now - started > 42:
                r.update(login_state="error", login_msg="未显示可用二维码，请重试或检查服务器网络")
                return
            stop.wait(.65 if r["version"] else .22)


def sync_worker(aid):
    r = rt(aid)
    with chat_page(aid) as page:
        cache = AvatarCache(page, acct_dir(aid))
        if not check_logged_in(page):
            mark_login_state(aid, False)
            r["last_result"] = "请先扫码登录，再同步好友"
            return
        friends = collect_contacts(page, lambda n: r.update(progress=f"已读取 {n} 个会话"))
        if not friends:
            r["last_result"] = "未读取到会话，已保留原名单"
            return
        cache.save(friends)
        with cfg_lock:
            cfg = load_cfg()
            a = get_account(cfg, aid)
            a["friends"] = merge_contacts(a.get("friends", []), friends)
            a["last_sync"] = f"{datetime.datetime.now():%F %T}"
            a["logged_in"] = True
            save_cfg(cfg)
        cache.prune(a["friends"])
        r["last_result"] = f"已同步 {len(friends)} 个会话"


def eligible(f):
    return f.get("selected") and not f.get("ambiguous") and not f.get("stale")


def send_worker(aid, dry_run=False):
    r = rt(aid)
    with cfg_lock:
        cfg = load_cfg(); a = get_account(cfg, aid)
        if not a:
            return
        targets = [f["name"] for f in a.get("friends", []) if eligible(f)]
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
                    page.get_by_text(name, exact=True).click(timeout=15000)
                    page.wait_for_timeout(3000)
                    if dry_run:
                        alog(aid, f"演练 · 已打开 {name}")
                        ok_count += 1
                    else:
                        editor = page.locator("div.messageEditorinputArea").first
                        editor.click(timeout=10000)
                        page.keyboard.insert_text(msg)
                        page.wait_for_timeout(800)
                        page.keyboard.press("Enter")
                        page.wait_for_timeout(3000)
                        body = page_text(page)
                        verified = bool(msg.strip()) and msg.strip() in body
                        alog(aid, f"发送 · {name} · " + ("页面已显示文案" if verified else "未确认"))
                        if verified:
                            ok_count += 1
                except Exception as e:
                    alog(aid, f"操作失败 · {name} · {type(e).__name__}")
                time.sleep(random.uniform(4, 10))
        finally:
            ctx.close()
    r["last_run"] = f"{datetime.datetime.now():%F %T}"
    r["last_result"] = f"{'演练' if dry_run else '发送'}完成 {ok_count}/{len(targets)}"

def scheduler():
    while True:
        try:
            now = datetime.datetime.now()
            with cfg_lock:
                cfg = load_cfg()
                changed = False
                due = []
                for a in cfg["accounts"]:
                    if (not a.get("enabled") or not a.get("logged_in") or
                            not any(eligible(f) for f in a.get("friends", []))):
                        continue
                    hh, mm = (a.get("send_time", "21:00").split(":") + ["0"])[:2]
                    base = now.replace(hour=int(hh), minute=int(mm), second=0, microsecond=0)
                    # daily random offset, regenerated each day
                    if a.get("offset_date") != str(now.date()):
                        span = int(a.get("random_minutes", 30))
                        minutes = base.hour * 60 + base.minute
                        a["offset"] = random.randint(max(-minutes, -span), min(1439 - minutes, span))
                        a["offset_date"] = str(now.date())
                        changed = True
                    target = base + datetime.timedelta(minutes=a.get("offset", 0))
                    if (target <= now < target + datetime.timedelta(minutes=2) and
                            a.get("last_scheduled") != str(now.date()) and not rt(a["id"])["busy"]):
                        a["last_scheduled"] = str(now.date())
                        changed = True
                        due.append((a["id"], a["owner_id"]))
                if changed:
                    save_cfg(cfg)
            for aid, owner_id in due:
                alog(aid, "scheduled send triggered")
                start_job(aid, "send", owner_id)
        except Exception as e:
            print("scheduler error:", e, flush=True)
        time.sleep(30)


def do_job(aid, task):
    r = rt(aid)
    try:
        if task == "login":
            login_worker(aid)
        elif task == "sync":
            sync_worker(aid)
        else:
            send_worker(aid, task == "dry")
    except Exception as err:
        alog(aid, "任务异常 · " + type(err).__name__)
        if task == "login":
            r.update(login_state="error", login_msg="登录页加载失败，请检查网络后重试")
        else:
            r["last_result"] = "任务中断，请检查抖音登录状态和网络"
    finally:
        with cfg_lock:
            if task == "login":
                preview(aid)
                if stop_events.pop(aid).is_set() and r["login_state"] != "success":
                    r.update(login_state="cancelled", login_msg="登录已取消")
                alog(aid, r["login_msg"])
            else:
                alog(aid, r["last_result"])
            r.update(busy=False, task="", progress="")
            lock_for(aid).release()


def start_job(aid, task, owner_id):
    with cfg_lock:
        a = get_account(load_cfg(), aid)
        if not a or a.get("owner_id") != owner_id or not lock_for(aid).acquire(False):
            return False
        r = rt(aid)
        r.update(busy=True, task=task,
                 progress={"login": "正在打开登录页", "sync": "正在读取会话",
                           "dry": "正在演练", "send": "正在发送"}[task])
        if task == "login":
            preview(aid)
            stop_events[aid] = threading.Event()
            r.update(login_state="starting", login_msg="正在打开抖音登录页")
        else:
            r.update(last_result="")
        threading.Thread(target=do_job, args=(aid, task), daemon=True).start()
        return True


def begin(aid, task):
    if not start_job(aid, task, g.user_id):
        return jsonify(error="这个账号已有任务在运行"), 409
    return jsonify(ok=True), 202


def body():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        abort(400)
    return data


@app.route("/api/accounts")
def api_list():
    with cfg_lock:
        out = []
        for a in load_cfg()["accounts"]:
            if a.get("owner_id") != g.user_id:
                continue
            item = {k: a.get(k) for k in ("id", "label", "nickname", "logged_in", "enabled",
                  "send_time", "random_minutes", "messages", "last_sync")}
            item.update(friends=a.get("friends", []), runtime=rt(a["id"]).copy())
            out.append(item)
        return jsonify(accounts=out)


def valid_label(label):
    return isinstance(label, str) and 0 < len(label.strip()) <= 36 and label.isprintable()


@app.post("/api/accounts")
def api_create():
    label = body().get("label")
    if not valid_label(label):
        return jsonify(error="请输入 1–36 个字符的账号备注"), 400
    with cfg_lock:
        cfg = load_cfg()
        aid = secrets.token_hex(16)
        while get_account(cfg, aid) or os.path.lexists(os.path.join(DATA, "accounts", aid)):
            aid = secrets.token_hex(16)
        cfg["accounts"].append({
            "id": aid, "owner_id": g.user_id, "label": label.strip(), "nickname": "", "logged_in": False,
            "enabled": False, "send_time": "21:00", "random_minutes": 30,
            "messages": ["续火花🔥", "🔥", "早安，今天也要开心哦"], "friends": []})
        save_cfg(cfg)
    alog(aid, "已添加账号")
    return jsonify(id=aid)


@app.delete("/api/accounts/<aid>")
def api_delete(aid):
    with cfg_lock:
        if rt(aid)["busy"]:
            return jsonify(error="请等当前任务结束后再移除账号"), 409
        cfg = load_cfg()
        cfg["accounts"].remove(owned_account(cfg, aid))
        save_cfg(cfg)
        runtime.pop(aid, None)
    return jsonify(ok=True)


@app.post("/api/accounts/<aid>/settings")
def api_settings(aid):
    data = body()
    if "label" in data and not valid_label(data["label"]):
        return jsonify(error="请检查账号备注"), 400
    if "enabled" in data and type(data["enabled"]) is not bool:
        return jsonify(error="请检查定时开关"), 400
    value = data.get("send_time", "00:00")
    if not isinstance(value, str) or not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", value):
        return jsonify(error="请检查发送时间"), 400
    span = data.get("random_minutes", 0)
    if type(span) is not int or not 0 <= span <= 180:
        return jsonify(error="浮动范围为 0–180 分钟"), 400
    messages = data.get("messages", ["-"])
    if (not isinstance(messages, list) or not 1 <= len(messages) <= 80 or
            not all(isinstance(m, str) and 1 <= len(m.strip()) <= 500 for m in messages)):
        return jsonify(error="请设置 1–80 条文案，每条最多 500 个字符"), 400
    with cfg_lock:
        cfg = load_cfg()
        a = owned_account(cfg, aid)
        if rt(aid)["task"] in ("dry", "send"):
            return jsonify(error="任务正在运行，请稍后再保存"), 409
        for k in ("label", "enabled", "send_time", "random_minutes", "messages"):
            if k in data:
                if k in ("random_minutes", "send_time") and data[k] != a.get(k):
                    a.pop("offset_date", None)
                a[k] = data[k]
        save_cfg(cfg)
    alog(aid, "已更新账号设置")
    return jsonify(ok=True)


@app.post("/api/accounts/<aid>/login/start")
def api_login_start(aid):
    return begin(aid, "login")


@app.post("/api/accounts/<aid>/login/cancel")
def api_cancel(aid):
    with cfg_lock:
        if aid in stop_events:
            stop_events[aid].set()
            preview(aid)
    return jsonify(ok=True)


@app.get("/api/accounts/<aid>/login/status")
def api_login_status(aid):
    with cfg_lock:
        r = rt(aid)
        return jsonify(state=r["login_state"], msg=r["login_msg"], version=r["version"],
                       busy=r["busy"], task=r["task"], progress=r["progress"], result=r["last_result"])


@app.get("/api/accounts/<aid>/qr.png")
def api_qr(aid):
    with cfg_lock:
        if aid not in panels or request.args.get("v") != rt(aid)["version"]:
            abort(404)
        return Response(panels[aid], mimetype="image/png")


@app.post("/api/accounts/<aid>/sync")
def api_sync(aid):
    return begin(aid, "sync")


@app.get("/api/accounts/<aid>/avatars/<name>")
def avatar(aid, name):
    path = cached_file(acct_dir(aid), name)
    if path is None or not path.is_file():
        abort(404)
    data = path.read_bytes()
    kind = image_type(data)
    if not kind:
        abort(404)
    return Response(data, mimetype=kind)


@app.post("/api/accounts/<aid>/friends")
def api_friends(aid):
    names = body().get("selected")
    if not isinstance(names, list) or not all(isinstance(x, str) for x in names):
        abort(400)
    selected = set(names)
    with cfg_lock:
        cfg = load_cfg()
        a = owned_account(cfg, aid)
        if rt(aid)["task"] in ("dry", "send"):
            return jsonify(error="任务正在运行，请稍后再保存"), 409
        if not selected.issubset({f["name"] for f in a["friends"] if not f.get("ambiguous")
                                  and (not f.get("stale") or f.get("selected"))}):
            return jsonify(error="好友名单已变化，请刷新后确认"), 409
        for f in a["friends"]:
            f["selected"] = f["name"] in selected
        save_cfg(cfg)
    alog(aid, f"已更新好友名单 · 已选 {len(selected)} 位")
    return jsonify(ok=True)


@app.post("/api/accounts/<aid>/run")
def api_run(aid):
    data = body()
    if type(data.get("dry_run")) is not bool:
        return jsonify(error="请确认操作类型"), 400
    with cfg_lock:
        a = owned_account(load_cfg(), aid)
        chosen = sorted(f["name"] for f in a["friends"] if eligible(f))
        if not chosen or not a.get("logged_in"):
            return jsonify(error="请先登录并保存好友名单"), 400
        if not data["dry_run"] and data.get("confirmed") != chosen:
            return jsonify(error="名单有变化，请重新确认"), 409
        return begin(aid, "dry" if data["dry_run"] else "send")


@app.get("/api/accounts/<aid>/logs")
def api_logs(aid):
    path = os.path.join(acct_dir(aid), "log.txt")
    lines = []
    if os.path.exists(path):
        with open(path, encoding="utf-8", errors="replace") as f:
            lines = deque(f, 200)
    return jsonify(logs="".join(lines))


@app.get("/")
def index():
    return app.send_static_file("index.html")


if __name__ == "__main__":
    import argparse
    import getpass
    parser = argparse.ArgumentParser()
    parser.add_argument("--migrate", action="store_true", help="Claim legacy accounts for jack, then exit")
    args = parser.parse_args()
    os.umask(0o077)
    if args.migrate:
        password = getpass.getpass("Initial password for jack: ")
        if not identity.valid_password(password) or password != getpass.getpass("Confirm: "):
            raise SystemExit("Passwords must match and contain 8–128 characters")
        initialize(password)
        raise SystemExit(0)
    initialize()
    threading.Thread(target=scheduler, daemon=True).start()
    app.run(host="0.0.0.0", port=PORT, threaded=True)
