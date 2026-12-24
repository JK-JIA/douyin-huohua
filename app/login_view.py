"""Render the visible login panel only. Never save a full page or inspect code data."""

from urllib.parse import urlsplit

from playwright.sync_api import Error


# Restrict the search to an identified login surface. Text in a conversation,
# a hidden dialog and images under a second modal must not become previews.
_FIND_PANEL = r"""verify => {
    const label = verify
        ? /身份验证|手机刷脸|扫码验证|人脸验证|扫码认证|安全验证|刷脸认证|扫码完成人脸/
        : /扫码登录|扫码登陆|扫一扫登录|扫码授权|抖音.*扫码|抖音.*扫一扫|请用抖音.*扫描/;
    const roots = document.querySelectorAll(
        '#douyin_login_comp_flat_panel, #animate_qrcode_container, [role="dialog"], ' +
        '[aria-modal="true"], [id*="login" i], [class*="login" i], ' +
        '[class*="modal" i], [class*="dialog" i], [class*="verify" i], ' +
        '[id*="verify" i], [class*="qrcode" i], [id*="qrcode" i]'
    );
    function visible(node) {
        if (!node.checkVisibility({checkOpacity: true, checkVisibilityCSS: true})) return false;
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
        if (!known && !label.test(root.innerText || '')) continue;
        const images = root.querySelectorAll('img,canvas,svg');
        let loading = false;
        for (const media of images) {
            const box = media.getBoundingClientRect();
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
        if (loading || b.width > 560 || b.height > 550 || b.width < 130 || b.height < 130 ||
            b.width * b.height >= area || root.querySelector(
              'input, textarea, [contenteditable=true], iframe, [role=log], [class*="conversation" i]'
            )) continue;
        if (root.id === 'animate_qrcode_container' || /扫码|二维码|扫一扫/.test(root.innerText)) {
            panel = root;
            area = b.width * b.height;
        }
    }
    return candidate || panel;
}"""

_STILL_VISIBLE = """el => {
    if (!el.isConnected || !el.checkVisibility({checkOpacity: true, checkVisibilityCSS: true}))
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


def capture_panel(page, verification=False) -> bytes | None:
    """Return a viewport-local PNG, or None during navigation or rendering.

    Call again on a UI state change. No sleeps, full-page fallback, disk IO,
    requests for image URLs, or reads of cookies, canvas pixels or form values.
    """
    frames = list(page.frames)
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
