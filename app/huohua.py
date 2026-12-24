#!/usr/bin/env python3
"""Douyin spark-keeping bot: Playwright persistent-context automation.

Modes:
  login  - open douyin.com, save QR screenshot to /app/shots/qr.png, wait for scan
  send   - send MESSAGE to CONTACT once
  loop   - send every INTERVAL_MIN minutes forever
"""
import os, sys, time, datetime, glob, subprocess
from playwright.sync_api import sync_playwright

PROFILE = "/app/profile"
CONTACT = os.environ.get("CONTACT", "潇潇")
MESSAGE = os.environ.get("MESSAGE", "续火花🔥")
INTERVAL_MIN = float(os.environ.get("INTERVAL_MIN", "5"))
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")

def log(*a):
    print(datetime.datetime.now().strftime("%F %T"), *a, flush=True)

def open_ctx(p, headless=True):
    exe = sorted(glob.glob("/root/.cache/ms-playwright/chromium-*/chrome-linux/chrome"))
    return p.chromium.launch_persistent_context(
        PROFILE, headless=headless, executable_path=exe[-1] if exe else None, user_agent=UA,
        viewport={"width": 1400, "height": 900},
        args=["--no-sandbox", "--disable-dev-shm-usage",
              "--disable-blink-features=AutomationControlled"],
        env={**os.environ},
    )

def is_logged_in(page):
    try:
        page.goto("https://www.douyin.com/chat", wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(5000)
        text = page.inner_text("body")
        # chat list visible and no login prompt
        return ("扫码登录" not in text) and (CONTACT in text or "消息" in text or len(text) > 200)
    except Exception as e:
        log("is_logged_in error:", e)
        return False

def do_login(p):
    ctx = open_ctx(p)
    page = ctx.pages[0] if ctx.pages else ctx.new_page()
    if is_logged_in(page):
        log("already logged in")
        page.screenshot(path="/app/shots/after-login.png")
        ctx.close()
        return True
    page.goto("https://www.douyin.com/", wait_until="domcontentloaded", timeout=60000)
    page.wait_for_timeout(5000)
    # click login button if present
    for sel in ["text=登录", "button:has-text('登录')"]:
        try:
            page.click(sel, timeout=3000)
            break
        except Exception:
            pass
    page.wait_for_timeout(3000)
    page.screenshot(path="/app/shots/qr.png")
    log("QR screenshot saved to /app/shots/qr.png, waiting for scan (max 900s)...")
    deadline = time.time() + 900
    while time.time() < deadline:
        page.wait_for_timeout(5000)
        try:
            text = page.inner_text("body")
        except Exception:
            text = ""
        if "扫码登录" not in text and "验证码登录" not in text:
            # modal gone -> likely logged in; verify via chat page
            if is_logged_in(page):
                log("login success")
                page.screenshot(path="/app/shots/after-login.png")
                ctx.close()
                return True
        if "身份验证" in text and "手机刷脸验证" in text:
            log("identity verification required, clicking face verification")
            try:
                page.mouse.click(700, 460)
                page.wait_for_timeout(3000)
            except Exception as e:
                log("face verification click failed:", e)
        if "二维码失效" in text or "点击刷新" in text:
            log("QR expired, clicking refresh")
            try:
                page.click("text=点击刷新", timeout=3000)
            except Exception:
                try:
                    page.mouse.click(490, 470)
                except Exception:
                    pass
            page.wait_for_timeout(2500)
        page.screenshot(path="/app/shots/qr.png")
    log("login timeout")
    ctx.close()
    return False

def do_vnc_login(p):
    # Virtual display + VNC + noVNC web client on :6080
    subprocess.Popen(["Xvfb", ":99", "-screen", "0", "1400x900x24"],
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(2)
    os.environ["DISPLAY"] = ":99"
    subprocess.Popen(["x11vnc", "-display", ":99", "-nopw", "-forever", "-shared",
                      "-rfbport", "5900", "-quiet"],
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(2)
    subprocess.Popen(["websockify", "--web=/usr/share/novnc", "6080", "localhost:5900"],
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    log("noVNC ready on port 6080 (/vnc.html), opening douyin for manual login")
    ctx = open_ctx(p, headless=False)
    page = ctx.pages[0] if ctx.pages else ctx.new_page()
    try:
        page.goto("https://www.douyin.com/", wait_until="domcontentloaded", timeout=60000)
    except Exception as e:
        log("goto douyin error:", e)
    deadline = time.time() + 1800
    while time.time() < deadline:
        time.sleep(10)
        try:
            # check cookies for login state without navigating away from user
            cookies = ctx.cookies("https://www.douyin.com")
            names = {c["name"] for c in cookies}
            if "sessionid" in names or "sessionid_ss" in names:
                log("login cookie detected, verifying via chat page")
                if is_logged_in(page):
                    log("vnc login success")
                    page.screenshot(path="/app/shots/after-login.png")
                    # keep browser open a bit so user sees result, then close to save profile
                    time.sleep(20)
                    ctx.close()
                    return True
        except Exception as e:
            log("vnc poll error:", e)
    log("vnc login timeout (30 min)")
    ctx.close()
    return False

def send_once(p):
    ctx = open_ctx(p)
    page = ctx.pages[0] if ctx.pages else ctx.new_page()
    try:
        page.goto("https://www.douyin.com/chat", wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(6000)
        text = page.inner_text("body")
        if "扫码登录" in text:
            log("NOT LOGGED IN - run login mode")
            page.screenshot(path="/app/shots/debug.png")
            return False
        # click contact in list
        page.click(f"text={CONTACT}", timeout=15000)
        page.wait_for_timeout(3000)
        # focus editor and type
        editor = page.locator("div.messageEditorinputArea").first
        editor.click(timeout=10000)
        page.keyboard.insert_text(MESSAGE)
        page.wait_for_timeout(800)
        page.keyboard.press("Enter")
        page.wait_for_timeout(3000)
        body = page.inner_text("body")
        ok = MESSAGE.replace("🔥", "") in body
        log("send to", CONTACT, "message:", MESSAGE, "verified:", ok)
        page.screenshot(path="/app/shots/last-send.png")
        return ok
    except Exception as e:
        log("send error:", e)
        try:
            page.screenshot(path="/app/shots/debug.png")
        except Exception:
            pass
        return False
    finally:
        ctx.close()

def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else "loop"
    with sync_playwright() as p:
        if mode == "login":
            sys.exit(0 if do_login(p) else 1)
        elif mode == "vnc-login":
            sys.exit(0 if do_vnc_login(p) else 1)
        elif mode == "send":
            sys.exit(0 if send_once(p) else 1)
        elif mode == "loop":
            log(f"loop start: every {INTERVAL_MIN} min -> {CONTACT}: {MESSAGE}")
            while True:
                try:
                    send_once(p)
                except Exception as e:
                    log("loop error:", e)
                time.sleep(INTERVAL_MIN * 60)

if __name__ == "__main__":
    main()
