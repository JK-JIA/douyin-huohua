"""Render the visible login panel only. Never save a full page or inspect code data."""

import re
from urllib.parse import urlsplit

from playwright.sync_api import Error


# Restrict the search to an identified login surface. Text in a conversation,
# a hidden dialog and images under a second modal must not become previews.
_FIND_PANEL = r"""verify => {
    const label = verify
        ? /身份验证|手机刷脸|扫码验证|人脸验证|扫码认证|安全验证|刷脸认证|扫码完成人脸/
        : /扫码登录|扫码登陆|扫一扫登录|扫码授权|抖音.*扫码|抖音.*扫一扫|请用抖音.*扫描/;
    const roots = Array.from(document.querySelectorAll(
        '#douyin_login_comp_flat_panel, #animate_qrcode_container, [role="dialog"], ' +
        '[aria-modal="true"], [id*="login" i], [class*="login" i], ' +
        '[class*="modal" i], [class*="dialog" i], [class*="verify" i], ' +
        '[id*="verify" i], [class*="qrcode" i], [id*="qrcode" i]'
    ));
    if (verify && window !== window.top && document.body &&
        !document.querySelector('[role=log],[class*="conversation" i],[contenteditable=true]')) {
        roots.push(document.body);
    }
    function visible(node) {
        if (node.closest('[aria-hidden=true],[hidden]') || !node.checkVisibility({checkOpacity: true, checkVisibilityCSS: true})) return false;
        const b = node.getBoundingClientRect();
        if (b.width < 96 || b.height < 96 || b.top < 0 || b.left < 0 ||
            b.right > innerWidth || b.bottom > innerHeight) return false;
        return node.contains(document.elementFromPoint(b.x + b.width/2, b.y + b.height/2));
    }
    // The current site mounts an empty, animated square before the scan image.
    // Do not publish the placeholder as a ready frame.
    const scan = document.getElementById('douyin_login_comp_scan_code_qrcode');
    if (!verify && scan && scan.getClientRects().length) {
        const ready = Array.from(scan.querySelectorAll('img,canvas')).some(el =>
            el.clientWidth >= 112 && el.clientHeight >= 112 &&
            el.checkVisibility({checkOpacity:true,checkVisibilityCSS:true}) &&
            (el.tagName !== 'IMG' || (el.complete && el.naturalWidth >= 112)));
        if (!ready) return null;
    }
    let panel = null, area = Infinity, candidate = null, rank = 0;
    for (const root of roots) {
        if (root.closest('[contenteditable=true], [role=log], [class*="conversation" i], ' +
                         '[class*="messageitem" i], [class*="messagelist" i]') ||
            !visible(root)) continue;
        const b = root.getBoundingClientRect();
        const known = !verify && (root.id === 'animate_qrcode_container' ||
                                  root.id === 'douyin_login_comp_flat_panel');
        const instruction = root.innerText || '';
        if (!known && !label.test(instruction) && !(verify &&
            /请.*抖音.*扫|打开抖音.*扫一扫/.test(instruction) &&
            !/扫码登录|验证码登录/.test(instruction))) continue;
        const images = root.querySelectorAll('img,canvas,svg');
        let loading = false;
        for (const media of images) {
            const box = media.getBoundingClientRect();
            if (verify && media.closest('#animate_qrcode_container,#douyin_login_comp_scan_code_qrcode')) continue;
            if (media.closest('[class*="avatar" i], [class*="logo" i], [role=log]') ||
                box.width > 420 || Math.abs(box.width - box.height) > box.width * .13 ||
                !visible(media)) continue;
            if (media.tagName === 'IMG' && (!media.complete || !media.naturalWidth)) {
                loading = true;
                continue;
            }
            const tagged = media.closest('[id*="qr" i], [class*="qr" i], [class*="scan" i]');
            const score = tagged ? 3 : media.tagName === 'CANVAS' ? 2
                : (box.width >= 120 && b.width <= 820) ? 1 : 0;
            if (score > rank) {
                rank = score;
                candidate = media;
            }
        }
        // Some sites draw the panel as a CSS background. Only allow a small
        // scan card, never password/SMS fields or the entire page.
        if ((verify && root.querySelector('#animate_qrcode_container,#douyin_login_comp_scan_code_qrcode')) ||
            root === document.body || loading || b.width > 560 || b.height > 550 || b.width < 130 || b.height < 130 ||
            b.width * b.height >= area || root.querySelector(
              'input, textarea, [contenteditable=true], iframe, [role=log], [class*="conversation" i]'
            )) continue;
        if (root.id === 'animate_qrcode_container' || (/扫码|二维码|扫一扫/.test(root.innerText) &&
            (!verify || root.querySelector('canvas,[class*="qrcode" i],[id*="qrcode" i]')))) {
            panel = root;
            area = b.width * b.height;
        }
    }
    return candidate || panel;
}"""

_STILL_VISIBLE = """el => {
    if (!el.isConnected || el.closest('[aria-hidden=true],[hidden]') || !el.checkVisibility({checkOpacity: true, checkVisibilityCSS: true}))
        return false;
    const b = el.getBoundingClientRect();
    return el.contains(document.elementFromPoint(b.x + b.width/2, b.y + b.height/2));
}"""


def _allowed_frame(frame):
    if frame.url in ("about:blank", "about:srcdoc"):
        return True
    url = urlsplit(frame.url)
    host = url.hostname or ""
    return url.scheme == "https" and any(
        host == domain or host.endswith("." + domain)
        for domain in ("douyin.com", "bytedance.com", "bytedance.net", "byteimg.com")
    )


# Match actual visible dialogs, including a verification dialog in a child frame.
# Never use all chat text or an invisible layout template as an auth signal.
_DETECT = r"""inFrame => {
    const shown = el => {
        if (!el.checkVisibility({checkOpacity:true,checkVisibilityCSS:true}) ||
            el.closest('[hidden],[aria-hidden=true]')) return false;
        const r = el.getBoundingClientRect();
        const x = (Math.max(0,r.left)+Math.min(innerWidth,r.right))/2;
        const y = (Math.max(0,r.top)+Math.min(innerHeight,r.bottom))/2;
        return r.width>0 && r.height>0 && x>=0 && y>=0 &&
               el.contains(document.elementFromPoint(x,y));
    };
    const excluded = '[class*="conversation" i], [role=log], [class*="messageItem" i], '+
                     '[class*="messageList" i],[contenteditable=true]';
    const find = sel=>Array.from(document.querySelectorAll(sel)).filter(shown);
    const roots = find('#douyin_login_comp_flat_panel,[role=dialog],[aria-modal=true],'+
        '[class*="login" i],[class*="modal" i],[class*="verify" i],'+
        '[id*="verify" i],[class*="dialog" i],[class*="passport" i]')
        .filter(el=>el.clientHeight>50 && !el.closest(excluded));
    if (inFrame && document.body && !document.querySelector(excluded)) roots.push(document.body);
    // A visible wrapper may still contain hidden/offscreen alternate steps.
    const texts = new Set();
    for(const root of roots) {
        const walker=document.createTreeWalker(root,NodeFilter.SHOW_TEXT);
        for(let n=walker.nextNode();n;n=walker.nextNode()){
            const el=n.parentElement;
            if(!el || el.closest(excluded+',script,style,noscript,template') || !n.textContent.trim() ||
               !shown(el)) continue;
            texts.add(n.textContent.trim().slice(0,120));
        }
    }
    const text=[...texts].join(' ').replace(/\s+/g,'');
    if (/验证失败|验证未通过|本次登录失败|登录已取消|已拒绝登录|拒绝了登录|操作过于频繁/.test(text)) return 'failed';
    if (/二维码.{0,6}(已失效|失效|已过期|过期)|点击刷新/.test(text)) return 'expired';
    if (/身份验证成功|身份验证通过|已完成身份验证|验证成功|登录成功|已确认登录/.test(text)) return 'approved';
    if (/身份验证|手机刷脸|人脸验证|扫码验证|安全验证|刷脸认证|扫码认证|扫码完成人脸/.test(text)) return 'verify';
    if (/已扫码|扫码成功|在手机上确认|请在抖音.*确认|请在客户端确认/.test(text)) return 'confirm';
    if (/扫码登录|验证码登录|扫一扫登录|密码登录/.test(text) ||
        find('#animate_qrcode_container,#douyin_login_comp_flat_panel').length) return 'login';
    if (!inFrame && find('[class*="conversationItem" i],[data-e2e="conversation-item"],' +
        '[class*="conversationList" i],[data-e2e="conversation-list"],div.messageEditorinputArea').length)
        return 'chat';
    return '';
}"""


def visible_frames(page):
    if not _allowed_frame(page.main_frame):
        return
    pending = [page.main_frame]
    while pending:
        frame = pending.pop()
        if not _allowed_frame(frame):
            continue
        if frame != page.main_frame:
            owner = None
            try:
                owner = frame.frame_element()
                if not owner.evaluate(_STILL_VISIBLE):
                    continue
            except Error:
                continue
            finally:
                if owner is not None:
                    try:
                        owner.dispose()
                    except Error:
                        pass
        pending.extend(frame.child_frames)
        yield frame


def screen(page):
    states = set()
    for frame in visible_frames(page):
        try:
            states.add(frame.evaluate(_DETECT, frame != page.main_frame))
        except Error:
            continue
    return next((s for s in ("failed", "expired", "verify", "approved", "confirm", "login", "chat")
                 if s in states), "")


def verification_option(page, *, choose=False):
    """Only select the visible official option on the owner's explicit request."""
    for frame in visible_frames(page):
        try:
            if frame.evaluate(_DETECT, frame != page.main_frame) != "verify":
                continue
            scope = frame.locator(
                '#douyin_login_comp_flat_panel,[role=dialog],[aria-modal=true],'
                '[class*="login" i],[class*="modal" i],[class*="verify" i],'
                '[id*="verify" i],[class*="dialog" i],[class*="passport" i]'
            ) if frame == page.main_frame else frame.locator('body')
            candidates = scope.get_by_text(re.compile(
                r"^(?:使用|通过)?(?:手机)?(?:刷脸|人脸)验证(?:\s*[（(]推荐[)）])?$"
            ))
            for i in range(min(candidates.count(), 12)):
                choice = candidates.nth(i)
                if not choice.is_visible() or not choice.is_enabled():
                    continue
                if not choice.evaluate(_STILL_VISIBLE) or choice.evaluate(
                    """el => !!el.closest('[role=log],[class*="conversation" i],'
                        +'[class*="messageItem" i],[class*="messageList" i],[contenteditable=true]')"""
                ):
                    continue
                if choose:
                    choice.click(timeout=1400)
                return True
        except Error:
            continue
    return False


def capture_panel(page, verification=False) -> bytes | None:
    """Return a viewport-local PNG, or None during navigation or rendering.

    Call again on a UI state change. No sleeps, full-page fallback, disk IO,
    requests for image URLs, or reads of cookies, canvas pixels or form values.
    """
    frames = list(visible_frames(page))
    if verification:
        frames.reverse()
    if not _allowed_frame(page.main_frame):
        return None
    for frame in frames:
        if not _allowed_frame(frame):
            continue
        handles = []
        try:
            if frame != page.main_frame:
                owner = frame.frame_element()
                handles.append(owner)
                if not owner.evaluate(_STILL_VISIBLE):
                    continue
            handle = frame.evaluate_handle(_FIND_PANEL, bool(verification))
            handles.append(handle)
            target = handle.as_element()
            if target is None:
                continue
            png = target.screenshot(type="png", timeout=1400)
            # A transition can remove the dialog midway through a screenshot.
            if all(item.evaluate(_STILL_VISIBLE) for item in handles):
                return png
        except Error:
            # A briefly detached iframe or animated panel is retried by the caller.
            continue
        finally:
            for handle in handles:
                try:
                    handle.dispose()
                except Error:
                    pass
    return None
