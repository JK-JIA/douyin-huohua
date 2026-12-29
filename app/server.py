#!/usr/bin/env python3
"""Douyin Huohua: single-process console with isolated browser tasks."""
import base64
import datetime
import glob
import os
import json
import random
import re
import secrets
import shutil
import threading
import time
from collections import deque
from contextlib import contextmanager

from flask import Flask, request, jsonify, abort, Response, g
from playwright.sync_api import sync_playwright, Error as BrowserError
if __package__:
    from . import chat_actions, identity, plans
    from .avatars import AvatarCache, cached_file, image_type
    from .contacts import collect_contacts, merge_contacts, AVATAR_DOMAINS
    from .login_view import capture_panel, screen, verification_option, verification_status, verification_view
else:
    import chat_actions, identity, plans
    from avatars import AvatarCache, cached_file, image_type
    from contacts import collect_contacts, merge_contacts, AVATAR_DOMAINS
    from login_view import capture_panel, screen, verification_option, verification_status, verification_view

DATA = os.environ.get("DATA_DIR", "/app/data")
PORT = int(os.environ.get("PORT", "8800"))
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
CFG_PATH = os.path.join(DATA, "accounts.json")
cfg_lock = threading.RLock()
login_changed = threading.Condition(cfg_lock)
login_waiters = threading.BoundedSemaphore(8)
browser_sem = threading.Semaphore(2)
account_locks, runtime, panels, stop_events = {}, {}, {}, {}
scheduled_batches = {}
# One short-lived, unlisted, new binding at most. Leave the other browser
# slot available for normal work. Never reuse a warm profile for another user.
preparations = {}
PREPARE_SECONDS = 20
app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 512 * 1024
app.config["COOKIE_SECURE"] = os.getenv("COOKIE_SECURE", "0") == "1"
app.json.ensure_ascii = False
app.register_blueprint(identity.auth)


def initialize(initial_password=None):
    with cfg_lock:
        cfg = load_cfg()
        identity.initialize(app, DATA, cfg, save_cfg, initial_password)
        if sum(plans.migrate(a) for a in cfg["accounts"]):
            save_cfg(cfg)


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


# Identify the rendered screen, not a timed guess based on page text length.
CHAT = "https://www.douyin.com/chat"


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


def _notify_login(r):
    r["revision"] = secrets.token_hex(8)
    login_changed.notify_all()


def preview(aid, png=None):
    with cfg_lock:
        r = rt(aid)
        old = r["version"]
        if png is None:
            panels.pop(aid, None)
            r["version"] = ""
        elif (aid in stop_events and not stop_events[aid].is_set() and
              panels.get(aid) != png):
            panels[aid] = png
            r["version"] = secrets.token_hex(8)
        if r["version"] != old:
            _notify_login(r)


def click_label(page, label):
    try:
        loc = page.get_by_text(label, exact=True).first
        if loc.is_visible():
            loc.click(timeout=950)
            return True
    except BrowserError:
        pass
    return False


def _publish(aid, state, message, *, image=None, step=""):
    """Publish status and its matching preview as one update, never a previous step's code."""
    with cfg_lock:
        r = rt(aid)
        # A poll of the old picker may still be in flight while a newer
        # explicit choice is queued. It cannot undo that choice.
        if (state == "verify" and step != "opening" and
                r.get("login_command") in {"verify", "next"}):
            return
        change = r["login_state"] != state or r.get("verify_step", "") != step
        if change:
            # Only state names go in the account log, never page data or links.
            alog(aid, "扫码进度 · " + state + (" · " + step if step else ""))
        previous = r["version"]
        preview(aid, image)
        if previous == r["version"] and (change or r["login_msg"] != message):
            _notify_login(r)
        r.update(login_state=state, login_msg=message, progress=message,
                 verify_step=step, can_verify=step in {"choose", "retry"})


def _chat_ready(page):
    """The empty conversation list can mount before the sign-in dialog."""
    return bool(page.locator('[class*="conversationItem" i]:visible,'
                             '[data-e2e="conversation-item"]:visible,'
                             'div.messageEditorinputArea:visible').count())


def _confirm_chat(page, stop):
    """Check the official chat UI without navigating away from the live dialog."""
    tab = None
    try:
        tab = page.context.new_page()
        tab.goto(CHAT, wait_until="domcontentloaded", timeout=8000)
        end = time.monotonic() + 7
        while not stop.is_set() and time.monotonic() < end:
            state = screen(tab)
            if state == "chat":
                if _chat_ready(tab):
                    return not stop.wait(.45) and screen(tab) == "chat" and _chat_ready(tab)
            elif state in {"failed", "login", "verify", "confirm", "expired"}:
                return False
            stop.wait(.35)
    except BrowserError:
        pass
    finally:
        if tab:
            try:
                tab.close()
            except BrowserError:
                pass
    return False


VERIFY_RETRY = 4
VERIFY_WAIT = 10
VERIFY_TIMEOUT = 45
RESULT_TIMEOUT = 40
RESULT_CHECK_AT = (2, 10, 28)


def _waiting_for_verification(aid, view, elapsed, advanced, clicked):
    """Keep polling after a UI change. Never resubmit a method automatically."""
    if elapsed >= VERIFY_TIMEOUT:
        _publish(aid, "error", "抖音未显示验证二维码。请先查看手机上的安全提醒，再重新登录。")
        return False
    if elapsed < (VERIFY_RETRY if clicked else 1.5):
        _publish(aid, "verify", "正在等待抖音显示验证二维码，请保持窗口打开。", step="opening")
        return True
    detail = verification_status(view)
    with cfg_lock:
        r = rt(aid)
        if r.get("login_command"):
            return True
        if r.get("verification_detail") != detail:
            alog(aid, "验证页状态 · " + detail)
            r["verification_detail"] = detail
    if detail == "phone_notice":
        _publish(aid, "verify", "抖音提示到手机处理。请在抖音 App 查看安全通知，完成后再检查登录状态。", step="notice")
    elif detail == "load_error":
        _publish(aid, "verify", "抖音验证页提示加载或网络异常。请稍后重新开始登录。", step="unavailable")
    elif detail in {"step_visible", "step_selected"}:
        _publish(aid, "verify", "抖音还需要确认验证方式，但暂时没有可用的「下一步」。请稍候或重新开始登录。", step="missing")
    elif detail == "scan_hint":
        _publish(aid, "verify", "抖音已显示扫码提示，验证图还没有就绪。正在等待图片加载。", step="missing")
    elif detail not in {"busy", "frame_visible"} and not advanced and verification_option(view):
        _publish(aid, "verify", "选择后仍未看到验证二维码。可以再试一次，若反复出现此提示，请重新开始登录。", step="retry")
    elif elapsed < VERIFY_WAIT:
        _publish(aid, "verify", "正在等待抖音显示验证二维码，请保持窗口打开。", step="opening")
    else:
        _publish(aid, "verify", "验证页面仍在加载。若手机已完成验证，可检查登录状态。", step="missing")
    return True


def login_worker(aid):
    """Drive login using the visible state of the current page, not sticky flags."""
    r, stop = rt(aid), stop_events[aid]
    if stop.is_set():
        return
    with chat_page(aid) as page:
        if stop.is_set():
            return
        _publish(aid, "starting", "正在连接抖音网页版")
        visit_chat(page)
        _publish(aid, "starting", "正在等待抖音加载登录页")
        started = last_action = time.monotonic()
        last_capture = last_check = float("-inf")
        missing_since, phase_started = started, started
        phase = ""
        opened = switched = checked = False
        no_panel_since = started
        requested = None
        advanced = saw_code = False
        clicked = True
        verification_started = False
        result_checks = 0
        while not stop.is_set():
            now = time.monotonic()
            with cfg_lock:
                preparation = preparations.get(aid)
                if preparation and now >= preparation["until"]:
                    stop.set()
                    return
            if now - started > 300:
                _publish(aid, "timeout", "本次登录超时，请重新扫码")
                return
            view = verification_view(page) if requested is not None else page
            state = screen(view)
            with cfg_lock:
                command = r.pop("login_command", None)
            if state:
                missing_since = now
            if state == "verify":
                verification_started = True
            # The method picker can disappear before its replacement has text.
            # Keep looking for the second square during this hand-off.
            if (requested is not None and not saw_code and
                    state in {"", "login", "confirm"} and now - requested < VERIFY_TIMEOUT):
                state = "verify"
            # Closing the verification overlay can expose the original login
            # code, even after a successful phone scan. It is never a new code.
            elif verification_started and (
                state in {"", "login", "expired", "approved", "confirm"} or
                (state == "chat" and not _chat_ready(page))
            ):
                state = "result"
            elif state in {"", "login"} and phase == "confirm":
                # The scan box can be repainted several times between phone
                # confirmation and the verification dialog. Do not revive it.
                state = "confirm"
            elif not state and phase in {"approved", "redirect"}:
                state = "redirect"
            if state != phase:
                requested = None
                advanced = saw_code = False
                phase, phase_started, last_capture = state, now, float("-inf")
                no_panel_since = now
                checked = False
                result_checks = 0
            elapsed = now - phase_started
            if state == "failed":
                _publish(aid, "error", "抖音未通过本次登录或验证，请按官方提示处理后重试")
                return
            if state == "chat":
                if preparation:
                    # A fresh anonymous browser should never already be signed in.
                    stop.set()
                    return
                if not stop.is_set():
                    mark_login_state(aid, True)
                    _publish(aid, "success", "抖音已登录")
                return

            # A verification prompt may have expired, or be waiting for a
            # choice on the web page. Never complete or dismiss it for a user.
            if command in {"verify", "next"} and state == "verify":
                advanced = command == "next"
                clicked = verification_option(view, choose=True, next_step=advanced)
                with cfg_lock:
                    r.pop("verification_detail", None)
                # Even if the locator detached during the click, the new dialog
                # may be loading. Never revive the old picker on that basis.
                requested = time.monotonic()
                last_capture = float("-inf")
                if not clicked:
                    alog(aid, "扫码进度 · verify · control_changed")
                _publish(aid, "verify", "正在等待抖音显示验证二维码", step="opening")
                stop.wait(.06)
                continue
            if state == "result":
                if elapsed >= RESULT_TIMEOUT:
                    _publish(aid, "error", "未能确认抖音已登录。请点「重试」重新检查，若出现新二维码再扫码。")
                    return
                _publish(aid, "checking", "无需再次扫码，请保持窗口打开。抖音确认登录后，此窗口会自动关闭。", step="result")
            manual = command == "check" and state in {"confirm", "verify", "approved", "redirect", "result"}
            # Opening a separate chat tab is a blocking operation. Never do
            # it automatically while the verification page is still mounting.
            auto = (state in {"approved", "redirect"} and elapsed > 2 or
                    state == "confirm" and elapsed > 18)
            result_due = (state == "result" and result_checks < len(RESULT_CHECK_AT)
                          and elapsed >= RESULT_CHECK_AT[result_checks] and now - last_check >= 7)
            if manual or result_due or (auto and not checked and now - last_check > 8):
                checked = True
                if state == "result":
                    result_checks += 1
                else:
                    _publish(aid, "checking", "正在核对抖音网页版的登录结果")
                success = _confirm_chat(page, stop)
                last_check = time.monotonic()
                if stop.is_set():
                    return
                if success:
                    original = screen(page)
                    if original == "failed":
                        _publish(aid, "error", "抖音未通过本次登录或验证，请按官方提示处理后重试")
                        return
                    # Expiry of the underlying scan code cannot invalidate a
                    # separate, freshly rendered signed-in chat after verification.
                    if original != "expired" or verification_started:
                        mark_login_state(aid, True)
                        _publish(aid, "success", "抖音已登录")
                        return
                last_capture = float("-inf")
                # Re-read the original page. A failed check cannot imply success.
                continue
            if state == "result":
                stop.wait(.5)
                continue
            if state in ("approved", "redirect"):
                if elapsed > 22:
                    _publish(aid, "error", "未能确认网页版已登录。请重试，或在抖音 App 查看登录提醒。")
                    return
                _publish(aid, "checking", "手机确认后，正在等待抖音网页更新")
            elif state == "confirm":
                if elapsed > 75:
                    _publish(aid, "timeout", "未收到登录确认，请重新扫码")
                    return
                _publish(aid, "confirm", "请先在手机上确认登录。需要刷脸时，抖音会提示你继续验证。",
                         step="handoff" if elapsed < 5 else "")
            elif state == "expired":
                _publish(aid, "starting", "二维码已过期，正在刷新")
                if elapsed > 10:
                    _publish(aid, "timeout", "二维码已过期，请重试")
                    return
                if now - last_action > 1.8:
                    click_label(page, "点击刷新") or click_label(page, "刷新")
                    last_action = now
            elif state == "verify":
                if now - last_capture >= (1.5 if r["version"] else .12):
                    last_capture = now
                    img = capture_panel(view, True)
                    since_request = now - requested if requested is not None else 0
                    if img:
                        saw_code = True
                        _publish(aid, "verify", "请用抖音 App 扫描上方验证二维码，按手机提示完成验证。", image=img, step="scan")
                    elif saw_code:
                        _publish(aid, "verify", "验证二维码已收起。完成手机验证后，请检查登录状态。", step="phone")
                    elif requested is not None:
                        if (not advanced or (not clicked and since_request >= 1.5)) and verification_option(view, next_step=True):
                            _publish(aid, "verify", "已选择手机刷脸验证，抖音网页还需要你点击下一步。", step="next")
                        elif not _waiting_for_verification(aid, view, since_request, advanced, clicked):
                            return
                    elif verification_option(view):
                        _publish(aid, "verify", "请用本人手机扫描下一步显示的二维码。", step="choose")
                    elif elapsed > 35:
                        _publish(aid, "error", "抖音未显示可用的验证画面，暂时无法完成登录。请在 App 查看安全提醒后重试。")
                        return
                    else:
                        _publish(aid, "verify", "抖音正在准备身份验证，请保持窗口打开。",
                                 step="opening" if elapsed < VERIFY_WAIT else "missing")
            else:
                if not state and r["login_state"] == "starting" and now - missing_since > 1.6:
                    if not opened and now - last_action > 1.6:
                        opened = click_label(page, "登录")
                        last_action = now
                    if now - missing_since > 6 and not switched:
                        page.goto("https://www.douyin.com/", wait_until="domcontentloaded", timeout=18000)
                        opened, switched, missing_since = False, True, now
                if state == "login" and not r["version"] and r["login_state"] == "starting":
                    _publish(aid, "starting", "正在加载扫码图片")
                if now - last_capture > (.85 if r["version"] else .14):
                    last_capture = now
                    png = capture_panel(page, False)
                    if png:
                        no_panel_since = now
                        _publish(aid, "waiting", "打开抖音 App 扫描二维码", image=png)
                    elif r["login_state"] in {"waiting", "confirm"}:
                        # The panel was replaced even if the new image carries
                        # no accessible name. Immediately invalidate its URL.
                        _publish(aid, "confirm", "请留意手机上的登录提示，正在等待抖音更新。", step="handoff")
                    elif state == "login" and now - last_action > 1.8:
                        click_label(page, "扫码登录")
                        last_action = now
                    if not png and now - no_panel_since > 42:
                        _publish(aid, "error", "未显示可用二维码，请重试或检查服务器网络")
                        return
            if r["version"] or state == "confirm":
                stop.wait(.23)
            elif state == "verify":
                stop.wait(.14 if requested is not None and now - requested < 5 else .25)
            else:
                stop.wait(.09 if elapsed < 7 else .25)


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
            previous = a.get("friends", [])
            if "tasks" in a:
                kept = {name for t in a["tasks"] for name in t["selected"]}
                previous = [dict(f, selected=f["name"] in kept) for f in previous]
            a["friends"] = merge_contacts(previous, friends)
            # Never silently resume a recipient who became ambiguous.
            ambiguous = {f["name"] for f in a["friends"] if f.get("ambiguous")}
            for task in a.get("tasks", []):
                if ambiguous.intersection(task["selected"]):
                    task["selected"] = [n for n in task["selected"] if n not in ambiguous]
                    if not task["selected"]:
                        task["enabled"] = False
                    task["revision"] = plans.new_id()
                    alog(aid, f"任务 · {task['name']} · 已移除重名会话，请重新确认")
            a["last_sync"] = f"{datetime.datetime.now():%F %T}"
            a["logged_in"] = True
            save_cfg(cfg)
        cache.prune(a["friends"])
        r["last_result"] = f"已同步 {len(friends)} 个会话"


def eligible(f):
    return f.get("selected") and not f.get("ambiguous") and not f.get("stale")


def _elapsed_ms(r):
    started = r.get("execution_started")
    return max(0, int((time.monotonic() - started) * 1000)) if started is not None else 0


def send_worker(aid, dry_run=False, task_id=None):
    r = rt(aid)
    label = "演练" if dry_run else "执行"
    with cfg_lock:
        cfg = load_cfg(); a = get_account(cfg, aid)
        if not a:
            return
        if task_id is not None:
            task = plans.find(a, task_id)
            if not task or not a.get("logged_in"):
                r["last_result"] = "任务已失效或需要重新登录"
                return
            targets = plans.recipients(a, task)
            messages = task["messages"]
            label += f" · {task['name']}"
            alog(aid, label)
        else:
            targets = [f["name"] for f in a.get("friends", []) if eligible(f)]
            messages = [m for m in a.get("messages", ["续火花🔥"]) if m.strip()] or ["续火花🔥"]
    if not targets:
        alog(aid, "send: no friends selected")
        r["last_result"] = "没有勾选好友"
        return
    total = len(targets)
    ok_count = uncertain = 0
    durations = {}
    started = changed = time.monotonic()
    stage = ""

    def progress(step, index=None):
        nonlocal changed, stage
        now = time.monotonic()
        if stage:
            durations[stage] = durations.get(stage, 0) + now - changed
        changed, stage = now, step
        count = f" {index}/{total}" if index else ""
        r["progress"] = f"{label} · {step}{count}"

    progress("启动浏览器")
    with chat_page(aid) as page:
        progress("加载会话列表")
        if not check_logged_in(page):
            mark_login_state(aid, False)
            alog(aid, "send failed: not logged in")
            r["last_result"] = "登录态失效，请重新扫码"
            return
        if not a.get("logged_in"):
            mark_login_state(aid, True)
        # check_logged_in already opened the list. Reuse this page only for
        # this account and this run. Keep pacing between real recipients.
        for index, name in enumerate(targets, 1):
            if index > 1 and not dry_run:
                progress("等待下一位", index)
                time.sleep(random.uniform(4, 10))
            progress("核对会话", index)
            try:
                editor, previous = chat_actions.open_conversation(page, name)
                if dry_run:
                    alog(aid, f"演练 · 已打开 {name}")
                    ok_count += 1
                else:
                    progress("准备发送", index)
                    verified = chat_actions.submit_once(
                        page, name, editor, previous, random.choice(messages),
                        lambda: progress("等待页面确认", index))
                    alog(aid, f"发送 · {name} · " + ("页面已显示文案" if verified else "未确认，请先核对，勿重复发送"))
                    if verified:
                        ok_count += 1
                    else:
                        uncertain += 1
            except chat_actions.ConversationUnavailable as e:
                alog(aid, f"已跳过 · {name} · {e}")
            except Exception as e:
                alog(aid, f"操作失败 · {name} · {type(e).__name__}")
        progress("关闭浏览器")
    progress("保存结果")
    duration = changed - started
    alog(aid, "耗时 · " + " · ".join(f"{step} {seconds:.1f} 秒" for step, seconds in durations.items()))
    r["last_run"] = f"{datetime.datetime.now():%F %T}"
    result = f"{'演练完成' if dry_run else '页面已显示'} {ok_count}/{total}"
    if uncertain:
        result += f"，{uncertain} 位结果未确认，请先核对，勿重复发送"
    if total > uncertain + ok_count:
        result += "，详情见运行记录"
    r["last_result"] = f"{result} · {duration:.1f} 秒"


def schedule_once(now):
    with cfg_lock:
        cfg = load_cfg()
        changed, due = False, []
        today = str(now.date())
        for a in cfg["accounts"]:
            if rt(a["id"])["busy"] and a["id"] not in scheduled_batches:
                continue
            if plans.migrate(a):
                changed = True
            ids, adjusted = plans.due_tasks(a, now)
            changed |= adjusted
            if not ids:
                continue
            for task_id in ids:
                plans.find(a, task_id)["last_scheduled"] = today
            due.append((a["id"], a["owner_id"], ids))
            changed = True
        if changed:
            save_cfg(cfg)
        # Keep the account lock across reservation and dispatch. Tasks due
        # together share one queue, never two browsers on the same profile.
        for aid, owner_id, ids in due:
            if aid in scheduled_batches:
                scheduled_batches[aid].extend(ids)
            else:
                start_job(aid, "send", owner_id, ids, scheduled=True)


def scheduler():
    while True:
        try:
            schedule_once(datetime.datetime.now())
        except Exception as e:
            print("scheduler error:", e, flush=True)
        time.sleep(30)


def do_job(aid, task, task_ids=None):
    r = rt(aid)
    try:
        if task == "login":
            login_worker(aid)
            with cfg_lock:
                if r["login_state"] != "success" or stop_events[aid].is_set() or aid in preparations:
                    return
                preview(aid)
                r.update(task="sync", progress="登录成功，正在同步好友", last_result="")
                _notify_login(r)
            try:
                sync_worker(aid)
            except Exception as exc:
                alog(aid, "自动同步异常 · " + type(exc).__name__)
                r["last_result"] = "自动同步未完成，请手动同步好友"
            alog(aid, "自动同步 · " + r["last_result"])
        elif task == "sync":
            sync_worker(aid)
        elif task_ids is not None:
            while True:
                with cfg_lock:
                    if not task_ids:
                        scheduled_batches.pop(aid, None)
                        break
                    task_id = task_ids.popleft()
                r["last_result"] = ""
                try:
                    send_worker(aid, task == "dry", task_id)
                except Exception as exc:
                    r["last_result"] = "任务中断，请检查登录状态"
                    alog(aid, "任务异常 · " + type(exc).__name__)
                with cfg_lock:
                    cfg = load_cfg()
                    plan = plans.find(get_account(cfg, aid), task_id)
                    if plan:
                        plan.update(last_result=r["last_result"], last_run=f"{datetime.datetime.now():%F %T}")
                        save_cfg(cfg)
                        alog(aid, f"任务 · {plan['name']} · {r['last_result']}")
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
            scheduled_batches.pop(aid, None)
            if task == "login":
                preview(aid)
                r.pop("login_command", None)
                r.pop("verification_detail", None)
                r.update(can_verify=False, verify_step="")
                if stop_events.pop(aid).is_set() and r["login_state"] != "success":
                    r.update(login_state="cancelled", login_msg="登录已取消")
                alog(aid, r["login_msg"])
            elif task_ids is None:
                alog(aid, r["last_result"])
            r.pop("execution_started", None)
            r.update(busy=False, task="", progress="")
            if task == "login":
                _notify_login(r)
            lock_for(aid).release()
            abandoned = preparations.pop(aid, None)
            if abandoned:
                runtime.pop(aid, None)
                account_locks.pop(aid, None)
        if abandoned:
            # Only this request's exclusively created, never-claimed directory.
            shutil.rmtree(abandoned["directory"], ignore_errors=True)


def start_job(aid, task, owner_id, task_ids=None, *, scheduled=False):
    with cfg_lock:
        a = get_account(load_cfg(), aid)
        if not a or a.get("owner_id") != owner_id or not lock_for(aid).acquire(False):
            return False
        batch = deque(task_ids) if task_ids else None
        if scheduled:
            scheduled_batches[aid] = batch
        _launch_job(aid, task, batch)
        return True


def _launch_job(aid, task, task_ids=None):
    """Caller holds cfg_lock and the exclusive lock for this account."""
    r = rt(aid)
    if task in {"dry", "send"}:
        r["execution_started"] = time.monotonic()
    r.update(busy=True, task=task,
             progress={"login": "正在启动登录窗口", "sync": "正在读取会话",
                       "dry": "正在演练", "send": "正在发送"}[task])
    if task == "login":
        preview(aid)
        stop_events[aid] = threading.Event()
        r.update(login_state="starting", login_msg=r["progress"],
                 can_verify=False, verify_step="", next_check=0)
        _notify_login(r)
    else:
        r.update(last_result="")
    threading.Thread(target=do_job, args=(aid, task, task_ids), daemon=True).start()


def begin(aid, task):
    if not start_job(aid, task, g.user_id):
        return jsonify(error="这个账号已有任务在运行"), 409
    return jsonify(ok=True), 202


def body():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        abort(400)
    return data


def _account_summary(a):
    item = {k: a.get(k) for k in ("id", "label", "nickname", "logged_in", "enabled",
                                  "send_time", "random_minutes", "messages", "last_sync")}
    status = {k: v for k, v in rt(a["id"]).items()
              if k not in ("login_command", "next_check", "verification_detail", "execution_started")}
    if "execution_started" in rt(a["id"]):
        status["elapsed_ms"] = _elapsed_ms(rt(a["id"]))
    item.update(friends=a.get("friends", []), runtime=status, tasks=plans.tasks_for(a))
    return item


@app.route("/api/accounts")
def api_list():
    with cfg_lock:
        return jsonify(accounts=[_account_summary(a) for a in load_cfg()["accounts"]
                                 if a.get("owner_id") == g.user_id])


def valid_label(label):
    return isinstance(label, str) and 0 < len(label.strip()) <= 36 and label.isprintable()


def _new_id(cfg):
    aid = secrets.token_hex(16)
    while get_account(cfg, aid) or os.path.lexists(os.path.join(DATA, "accounts", aid)):
        aid = secrets.token_hex(16)
    return aid


@app.post("/api/bind/prepare")
def prepare_binding():
    """Overlap a blank login page load with the owner's account label entry."""
    with cfg_lock:
        if preparations or any(r["busy"] for r in runtime.values()):
            return jsonify(preparation=None)
        aid = _new_id(load_cfg())
        folder = os.path.join(DATA, "accounts", aid)
        os.makedirs(folder, mode=0o700, exist_ok=False)
        preparations[aid] = dict(owner=g.user_id, session=g.identity["csrf"], directory=folder,
                                 until=time.monotonic() + PREPARE_SECONDS)
        lock_for(aid).acquire()
        _launch_job(aid, "login")
        return jsonify(preparation=aid)


def _my_preparation(aid):
    draft = preparations.get(aid) if isinstance(aid, str) else None
    return (draft and draft["owner"] == g.user_id and
            secrets.compare_digest(draft["session"], g.identity["csrf"]))


@app.post("/api/bind/cancel")
def cancel_binding():
    aid = body().get("preparation")
    with cfg_lock:
        if _my_preparation(aid):
            stop_events[aid].set()
            preview(aid)
    return jsonify(ok=True)


@app.post("/api/accounts")
def api_create():
    data = body()
    label = data.get("label")
    start = data.get("start_login") is True
    if not valid_label(label):
        return jsonify(error="请输入 1–36 个字符的账号备注"), 400
    with cfg_lock:
        cfg = load_cfg()
        aid = data.get("preparation")
        ready = (start and _my_preparation(aid) and not stop_events[aid].is_set()
                 and time.monotonic() < preparations[aid]["until"]
                 and rt(aid)["login_state"] in {"starting", "waiting"} and not get_account(cfg, aid))
        if not ready:
            if _my_preparation(aid):
                stop_events[aid].set()
                preview(aid)
            aid = _new_id(cfg)
        account = {
            "id": aid, "owner_id": g.user_id, "label": label.strip(), "nickname": "", "logged_in": False,
            "enabled": False, "send_time": "21:00", "random_minutes": 30,
            "messages": plans.DEFAULT_MESSAGES.copy(), "friends": []}
        cfg["accounts"].append(account)
        save_cfg(cfg)
        if ready:
            preparations.pop(aid)
        alog(aid, "已添加账号")
        if start:
            if not ready:
                start_job(aid, "login", g.user_id)
            return jsonify(id=aid, account=_account_summary(account))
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
        if "tasks" in a and set(data) - {"label"}:
            return jsonify(error="此账号已使用独立任务，请刷新控制台"), 409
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


def request_login_action(aid, command):
    # Only the existing owner-scoped Playwright thread may use its own page.
    with cfg_lock:
        owned_account(load_cfg(), aid)
        r = rt(aid)
        if (r["task"] != "login" or aid not in stop_events or stop_events[aid].is_set()
                or r["login_state"] not in ("verify", "confirm") or r.get("login_command")):
            return jsonify(error="登录状态已变化，请稍候"), 409
        if command == "verify" and (not r.get("can_verify") or r["version"]):
            return jsonify(error="当前没有可选择的验证方式"), 409
        if command == "next" and r.get("verify_step") != "next":
            return jsonify(error="当前不需要继续验证"), 409
        if command == "check" and r.get("verify_step") == "opening":
            return jsonify(error="正在加载验证二维码，请稍候"), 409
        now = time.monotonic()
        if command == "check":
            if r.get("next_check", 0) > now:
                return jsonify(error="刚刚检查过登录状态，请稍后再试"), 409
            r["next_check"] = now + 5
        r["login_command"] = command
        if command in {"verify", "next"}:
            _publish(aid, "verify", "正在打开抖音验证页面", step="opening")
    return jsonify(ok=True)


@app.post("/api/accounts/<aid>/login/check")
def api_check_login(aid):
    return request_login_action(aid, "check")


@app.post("/api/accounts/<aid>/login/verify")
def api_verify_login(aid):
    return request_login_action(aid, "verify")


@app.post("/api/accounts/<aid>/login/next")
def api_next_verification(aid):
    return request_login_action(aid, "next")


@app.post("/api/accounts/<aid>/login/cancel")
def api_cancel(aid):
    data = request.get_json(silent=True)
    with cfg_lock:
        if isinstance(data, dict) and "revision" in data:
            r = rt(aid)
            if (aid not in stop_events or r["task"] != "login" or not r.get("revision") or
                    data["revision"] != r["revision"] or stop_events[aid].is_set() or
                    r["login_state"] != "verify" or r.get("login_command") or r["version"] or
                    r.get("verify_step") not in {"retry", "unavailable", "missing"}):
                return jsonify(error="登录状态已经变化，请按当前提示操作"), 409
        if aid in stop_events:
            stop_events[aid].set()
            preview(aid)
    return jsonify(ok=True)


@app.get("/api/accounts/<aid>/login/status")
def api_login_status(aid):
    with login_changed:
        r = rt(aid)
        after = request.args.get("after")
        unchanged = after and r["task"] == "login" and after == r.get("revision")
        waiting = unchanged and login_waiters.acquire(blocking=False)
        if waiting:
            try:
                login_changed.wait_for(lambda: r.get("revision") != after, timeout=2.5)
            finally:
                login_waiters.release()
            # The owner may have logged out or changed passwords during the wait.
            denied = require_owner()
            if denied is not None:
                return denied
        data = dict(state=r["login_state"], msg=r["login_msg"], version=r["version"],
                    revision=r.get("revision", ""), can_verify=r.get("can_verify", False),
                    verify_step=r.get("verify_step", ""), busy=r["busy"], task=r["task"],
                    progress=r["progress"], result=r["last_result"])
        if "execution_started" in r:
            data["elapsed_ms"] = _elapsed_ms(r)
        if unchanged and not waiting:
            data["poll_later"] = True
        if (request.args.get("preview") == "1" and r["version"] and aid in panels
                and request.args.get("v") != r["version"] and len(panels[aid]) <= 128 * 1024):
            data["png"] = base64.b64encode(panels[aid]).decode("ascii")
        return jsonify(data)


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
        if "tasks" in a:
            return jsonify(error="请在任务中编辑好友"), 409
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
        if "tasks" in a:
            return jsonify(error="请选择要执行的任务"), 409
        chosen = sorted(f["name"] for f in a["friends"] if eligible(f))
        if not chosen or not a.get("logged_in"):
            return jsonify(error="请先登录并保存好友名单"), 400
        if not data["dry_run"] and data.get("confirmed") != chosen:
            return jsonify(error="名单有变化，请重新确认"), 409
        return begin(aid, "dry" if data["dry_run"] else "send")


@app.post("/api/accounts/<aid>/tasks")
@app.route("/api/accounts/<aid>/tasks/<tid>", methods=["PUT", "DELETE"])
def save_task(aid, tid=None):
    data = body()
    with cfg_lock:
        cfg = load_cfg()
        a = owned_account(cfg, aid)
        if rt(aid)["busy"]:
            return jsonify(error="账号正在执行任务，请稍后再试"), 409
        tasks = a.setdefault("tasks", plans.tasks_for(a))
        old = plans.find(a, tid) if tid else None
        if tid and not old:
            abort(404)
        if old and data.get("revision") != old["revision"]:
            return jsonify(error="任务已在其他窗口更新，请刷新后再编辑"), 409
        if request.method == "DELETE":
            tasks.remove(old)
            summary = f"删除任务 · {old['name']}"
        else:
            try:
                task = plans.validated(a, data, old)
            except ValueError as exc:
                return jsonify(error=str(exc)), 400
            if old:
                tasks[tasks.index(old)] = task
            else:
                tasks.append(task)
            summary = f"{'更新' if old else '新建'}任务 · {task['name']} · {'已开启' if task['enabled'] else '已暂停'}"
        save_cfg(cfg)
        alog(aid, summary)
        return jsonify(tasks=tasks), 200 if tid else 201


@app.post("/api/accounts/<aid>/tasks/<tid>/run")
def run_task(aid, tid):
    data = body()
    with cfg_lock:
        account = owned_account(load_cfg(), aid)
        task = plans.find(account, tid)
        if not task:
            abort(404)
        if type(data.get("dry_run")) is not bool:
            return jsonify(error="请确认操作类型"), 400
        names = plans.recipients(account, task)
        if not names or not account.get("logged_in"):
            return jsonify(error="请登录并选择可用好友"), 400
        if (data.get("revision") != task["revision"] or
                (not data["dry_run"] and data.get("confirmed") != names)):
            return jsonify(error="任务或好友已变化，请刷新后重新确认"), 409
        if not start_job(aid, "dry" if data["dry_run"] else "send", g.user_id, [tid]):
            return jsonify(error="这个账号已有任务在运行"), 409
        return jsonify(ok=True), 202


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
