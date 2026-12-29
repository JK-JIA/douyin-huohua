"""Render visible scan graphics only. Never save a full page or decode a code."""

from io import BytesIO
import re
from urllib.parse import urlsplit

from PIL import Image, ImageChops
from playwright.sync_api import Error


# Restrict the search to an identified login surface. Text in a conversation,
# a hidden dialog and images under a second modal must not become previews.
# A small brand mark may cover the exact center of an otherwise visible QR.
# Require four surrounding points to hit the square when its center is covered.
_HIT = r"""(el, square) => {
    if (!el.isConnected || el.closest('[aria-hidden=true],[hidden]') ||
        !el.checkVisibility({checkOpacity:true,checkVisibilityCSS:true})) return false;
    const b = el.getBoundingClientRect();
    const hit = (x,y) => {
        const top = document.elementFromPoint(b.left+b.width*x, b.top+b.height*y);
        return el.contains(top) || (square && top === el.parentElement &&
               getComputedStyle(el).pointerEvents === 'none');
    };
    return hit(.5,.5) || (square && hit(.2,.2) && hit(.2,.8) && hit(.8,.2) && hit(.8,.8));
}"""

_VERIFY_LABEL = r"/身份验证|手机刷脸|扫码验证|人脸验证|扫码认证|安全验证|刷脸认证|扫.{0,20}(?:完成验证|人脸|刷脸)|验证二维码|扫一扫进行验证/"

_PORTRAIT = r"""el => {
    if (el.closest('[class*="avatar" i],[id*="avatar" i],[alt*="头像"],[aria-label*="头像"],'+
                   '[class*="portrait" i],[class*="headimg" i]')) return true;
    for (const node of [el,el.parentElement]) {
        if (!node) continue;
        const style = getComputedStyle(node);
        const radius = style.borderTopLeftRadius;
        if (style.clipPath.startsWith('circle(') || (node.clientWidth &&
            parseFloat(radius) >= (radius.endsWith('%') ? 40 : node.clientWidth * .4))) return true;
    }
    return false;
}"""

_FIND_PANEL = r"""({verify,nested}) => {
    const hit = """ + _HIT + r""";
    const portrait = """ + _PORTRAIT + r""";
    const label = verify
        ? """ + _VERIFY_LABEL + r"""
        : /扫码登录|扫码登陆|扫一扫登录|扫码授权|抖音.*扫码|抖音.*扫一扫|请用抖音.*扫描/;
    const roots = Array.from(document.querySelectorAll(
        '#douyin_login_comp_flat_panel, #animate_qrcode_container, [role="dialog"], ' +
        '[aria-modal="true"], [id*="login" i], [class*="login" i], ' +
        '[class*="modal" i], [class*="dialog" i], [class*="verify" i], ' +
        '[id*="verify" i], [class*="qrcode" i], [id*="qrcode" i], [class*="passport" i]'
    ));
    if (verify && window !== window.top && document.body &&
        !document.querySelector('[role=log],[class*="conversation" i],[contenteditable=true]')) {
        roots.push(document.body);
    }
    function visible(node, square=false) {
        const b = node.getBoundingClientRect();
        const min = verify ? 80 : 96;
        if (node === document.body && verify) return true; // positioned children may not give the body a height
        if (b.width < min || b.height < min) return false;
        if ((square || !verify) && (b.top < 0 || b.left < 0 ||
            b.right > innerWidth || b.bottom > innerHeight)) return false;
        return hit(node, square);
    }
    // The current site mounts an empty, animated square before the scan image.
    // Do not publish the placeholder as a ready frame.
    const scan = document.getElementById('douyin_login_comp_scan_code_qrcode');
    if (!verify && scan && scan.getClientRects().length) {
        const ready = Array.from(scan.querySelectorAll('img,canvas')).some(el =>
            el.clientWidth >= 112 && el.clientHeight >= 112 &&
            el.checkVisibility({checkOpacity:true,checkVisibilityCSS:true}) &&
            (el.tagName !== 'IMG' || (el.complete && el.naturalWidth >= 112)));
        if (!ready) return [];
    }
    const candidates = new Map();
    for (const root of roots) {
        if (root.closest('[contenteditable=true], [role=log], [class*="conversation" i], ' +
                         '[class*="messageitem" i], [class*="messagelist" i]') ||
            !visible(root)) continue;
        const b = root.getBoundingClientRect();
        const known = !verify && (root.id === 'animate_qrcode_container' ||
                                  root.id === 'douyin_login_comp_flat_panel');
        const instruction = (root.innerText || '').replace(/\s+/g,'');
        const inherited = nested && root === document.body;
        const mixed = verify && /扫码登录|验证码登录|密码登录/.test(instruction);
        if (mixed && !label.test(instruction)) continue;
        if (!known && !inherited && !label.test(instruction) && !(verify &&
            /请.*抖音.*扫|打开抖音.*扫一扫/.test(instruction) &&
            !/扫码登录|验证码登录/.test(instruction))) continue;
        const scanWords = /扫码|二维码|扫一扫|扫描/.test(instruction);
        const completion = verify && /(?:刷脸|人脸)验证/.test(instruction) && /已完成|完成后/.test(instruction);
        const images = root.querySelectorAll(
            'img,canvas,svg,[style*="background" i],[class*="qr" i],[id*="qr" i],[class*="scan" i]');
        for (const media of images) {
            const box = media.getBoundingClientRect();
            if (verify && media.closest('#animate_qrcode_container,#douyin_login_comp_scan_code_qrcode')) continue;
            if (mixed && !media.closest('[id*="verify" i],[class*="verify" i],[class*="face" i]')) continue;
            if (media.closest('[class*="logo" i],[role=log],[class*="conversation" i],' +
                              '[class*="messageItem" i],[class*="messageList" i],[contenteditable=true]') ||
                box.width > 420 || Math.abs(box.width - box.height) > box.width * .13 ||
                !visible(media, true) || portrait(media)) continue;
            if (!media.matches('img,canvas,svg') &&
                (media.childElementCount || media.textContent.trim() ||
                 !getComputedStyle(media).backgroundImage.includes('url('))) continue;
            if (media.tagName === 'IMG' && (!media.complete || !media.naturalWidth)) continue;
            const tagged = media.closest('[id*="qr" i],[class*="qr" i],[class*="scan" i],'+
                                         '[alt*="二维码"],[aria-label*="二维码"]');
            if (verify && !tagged && !inherited && !scanWords && !completion && media.tagName !== 'CANVAS') continue;
            const score = tagged ? 3 : media.tagName === 'CANVAS' ? 2
                : (verify ? (b.width <= 820 || inherited || completion) :
                    (box.width >= 120 && b.width <= 820)) ? 1 : 0;
            if (score) candidates.set(media, score);
        }
    }
    // A picker can contain artwork before the real square. Never fall back
    // to a screenshot of the whole dialog when the square disappears.
    return [...candidates].sort((a,b)=>b[1]-a[1]).slice(0,3).map(([el])=>el);
}"""

_STILL_VISIBLE = "el => (" + _HIT + ")(el, false)"
_VISIBLE_SQUARE = "el => (" + _HIT + ")(el, true)"

_VERIFY_OWNER = r"""el => {
    if (el.closest('[role=log],[contenteditable=true],[class*="conversation" i],'+
        '[class*="messageItem" i],[class*="messageList" i]')) return false;
    const selector = '[role=dialog],[aria-modal=true],[class*="modal" i],'+
        '[class*="dialog" i],[class*="verify" i],[id*="verify" i],[class*="passport" i]';
    for (let root = el.parentElement?.closest(selector); root; root=root.parentElement?.closest(selector)) {
        const text = (root.innerText || '').replace(/\s+/g,'');
        if (/扫码登录|验证码登录/.test(text) &&
            !el.closest('[id*="verify" i],[class*="verify" i],[class*="face" i]')) return false;
        if ((""" + _VERIFY_LABEL + r""").test(text)) return true;
    }
    return false;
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
_DETECT = r"""arg => {
    const inFrame = arg === true || arg.inFrame === true;
    const portrait = """ + _PORTRAIT + r""";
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
    if (arg.detail) {
        // Return only fixed categories. Do not return text, form data, URLs or images.
        const visible = selector=>roots.some(root=>Array.from(root.querySelectorAll(selector))
            .some(el=>!el.closest(excluded) && shown(el)));
        if (/网络异常|网络错误|网络连接失败|页面加载失败|加载失败|重试次数过多|服务异常|系统繁忙|请求超时|获取失败|暂时无法验证/.test(text))
            return 'load_error';
        if (/已向.{0,18}发送.{0,10}(提醒|通知)|请在.{0,12}(手机|客户端|抖音App).{0,10}(完成验证|通过验证|查看通知)|打开抖音.{0,8}查看.{0,6}(通知|提醒)/i.test(text))
            return 'phone_notice';
        if (visible('[aria-busy=true],[role=progressbar],[class*="spinner" i],[class*="loading" i]') ||
            /加载中|获取中|请稍候/.test(text)) return 'busy';
        if (/下一步|开始验证|显示验证二维码|获取验证二维码/.test(text)) {
            if (visible('input[type=radio]:checked,[role=radio][aria-checked=true],[aria-selected=true]'))
                return 'step_selected';
            return 'step_visible';
        }
        if (/扫描.{0,12}二维码|扫码验证|验证二维码|扫一扫/.test(text)) return 'scan_hint';
        if (visible('iframe')) return 'frame_visible';
        if (visible('input[type=radio],[role=radio]')) return 'radio_visible';
        if (/(刷脸|人脸)验证/.test(text)) return 'method_label';
        return '';
    }
    if (/验证失败|验证未通过|本次登录失败|登录已取消|已拒绝登录|拒绝了登录|操作过于频繁/.test(text)) return 'failed';
    if (/二维码.{0,6}(已失效|失效|已过期|过期)|点击刷新/.test(text)) return 'expired';
    if (/身份验证成功|身份验证通过|已完成身份验证|验证成功|登录成功|已确认登录/.test(text)) return 'approved';
    if ((""" + _VERIFY_LABEL + r""").test(text)) return 'verify';
    if (/已扫码|扫码成功|扫描成功|已扫描|扫码完成|在手机上确认|请在抖音.*确认|请在客户端确认|请在手机端确认/.test(text)) return 'confirm';
    const media = find(':is(#animate_qrcode_container,#douyin_login_comp_scan_code_qrcode) :is(img,canvas)');
    if (media.some(el=>el.clientWidth>=88 && !el.closest(excluded) && portrait(el))) return 'confirm';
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


def verification_status(page):
    """Classify a stalled, visible page for the current owner's progress display."""
    statuses = set()
    for frame in visible_frames(page):
        try:
            statuses.add(frame.evaluate(_DETECT, {"inFrame": frame != page.main_frame, "detail": True}))
        except Error:
            continue
    return next((key for key in ("load_error", "phone_notice", "busy", "step_selected", "step_visible",
                                 "scan_hint", "frame_visible", "radio_visible", "method_label")
                 if key in statuses), "pending")


def verification_view(page):
    """Follow a visible verification popup opened directly by the login tab."""
    for tab in reversed(page.context.pages):
        try:
            if tab != page and tab.opener() == page and screen(tab) == "verify":
                return tab
        except Error:
            continue
    return page


_FACE = re.compile(r"^(?:使用|通过)?(?:手机)?(?:刷脸|人脸)验证(?:\s*[（(]推荐[)）])?$")
_NEXT = re.compile(r"^(?:下一步|开始验证|显示验证二维码|获取验证二维码)$")
_ACTIONABLE = r"""(el, next) => {
    if (el.closest('[role=log],[class*="conversation" i],[class*="messageItem" i],'+
        '[class*="messageList" i],[contenteditable=true],[disabled],[aria-disabled=true]')) return false;
    const control = el.closest('button,a[href],label,[role=button],[role=radio],[role=option],[onclick],[tabindex]');
    const pointer = getComputedStyle(el).cursor === 'pointer';
    if (!control && !pointer) {
        // An existing method heading often stays mounted after selection.
        if (next || el.closest('h1,h2,h3,h4,h5,h6,p,[role=heading],[class*="title" i]') ||
            !el.closest('li,[class*="method" i],[class*="item" i],[class*="option" i]')) return false;
    }
    if (!next) {
        // Keep listening if the picker is still mounted behind a loading mask.
        const dialog = el.closest('[role=dialog],[aria-modal=true],[class*="modal" i],[class*="dialog" i]') || el.parentElement;
        const busy = '[aria-busy=true],[role=progressbar],[class*="spinner" i],[class*="loading" i]';
        if (el.closest('[aria-busy=true]') || Array.from(dialog?.querySelectorAll(busy) || []).some(node =>
            node.getClientRects().length && !node.closest('[hidden],[aria-hidden=true]') &&
            node.checkVisibility({checkOpacity:true,checkVisibilityCSS:true}))) return false;
        return true;
    }
    // A class like verify-next-button belongs to the button itself. It
    // does not delimit the dialog containing the chosen method.
    const modal = el.closest('[role=dialog],[aria-modal=true]') ||
        el.parentElement?.closest('[class*="modal" i],[class*="dialog" i]') ||
        el.parentElement?.closest('[class*="verify" i],[id*="verify" i],[class*="passport" i]');
    if (!modal || modal.querySelector('form,input:not([type=radio]),textarea,[contenteditable=true]')) return false;
    const text = (modal.innerText || '').replace(/\s+/g,'');
    if (!/(刷脸|人脸)验证/.test(text) || /授权|同意|协议|支付|转账|确认登录/.test(text)) return false;
    const radio = modal.querySelector('input[type=radio],[role=radio]');
    if (!radio) return !/短信|密码|其他方式/.test(text);
    const choices = modal.querySelectorAll('input[type=radio]:checked,[role=radio][aria-checked=true]');
    if (choices.length !== 1) return false;
    const selected = choices[0];
    const label = selected.labels?.[0] || selected.closest('label') ||
        selected.closest('[role=radio]') || selected.closest('[class*="method" i],[class*="option" i],li');
    if (!label || !modal.contains(label) || !label.checkVisibility({checkOpacity:true,checkVisibilityCSS:true}))
        return false;
    const name = (label.innerText || selected.getAttribute('aria-label') || '').trim();
    return /^(使用|通过)?(手机)?(刷脸|人脸)验证(\s*[（(]推荐[)）])?$/.test(name);
}"""


_RADIO_FOR_METHOD = r"""el => {
    // Some method lists use an adjacent radio and a plain text span.
    // Only use an unambiguous, visible radio in a single face-verification row.
    if (el.closest('button,label,a,[role=button],[role=radio]')) return null;
    const row = el.closest('li,[class*="method" i],[class*="item" i],[class*="option" i]');
    if (!row || !/^(使用|通过)?(手机)?(刷脸|人脸)验证(\s*[（(]推荐[)）])?$/.test(row.innerText.trim())) return null;
    const radios = row.querySelectorAll('input[type=radio],[role=radio]');
    if (radios.length!==1 || row.querySelector('button,a,input:not([type=radio]),textarea,[contenteditable=true]')) return null;
    const radio=radios[0];
    if (radio.checked || radio.matches('[aria-checked=true],[disabled],[aria-disabled=true]') ||
        radio.closest('[aria-disabled=true], [disabled]') || !( """ + _HIT + r""" )(radio,false)) return null;
    return radio;
}"""


def verification_option(page, *, choose=False, next_step=False):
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
            candidates = scope.get_by_text(_NEXT if next_step else _FACE)
            for i in range(min(candidates.count(), 12)):
                choice = candidates.nth(i)
                if not choice.is_visible() or not choice.is_enabled():
                    continue
                if not choice.evaluate(_STILL_VISIBLE) or not choice.evaluate(_ACTIONABLE, next_step):
                    continue
                if choose:
                    control = None if next_step else choice.evaluate_handle(_RADIO_FOR_METHOD)
                    try:
                        radio = control.as_element() if control else None
                        (radio or choice).click(timeout=1400)
                    finally:
                        if control:
                            control.dispose()
                return True
        except Error:
            continue
    return False


def _scan_graphic(png):
    """Reject photographs, solid placeholders and spinners, without reading QR data.

    The same image element can be repainted between locating it and taking a
    screenshot. Check only aggregate contrast and edges in this in-memory crop.
    """
    with Image.open(BytesIO(png), formats=["PNG"]) as image:
        if not 72 <= min(image.size) <= max(image.size) <= 430:
            return False
        gray = image.convert("L").resize((96, 96), Image.Resampling.NEAREST)
    hist = gray.histogram()
    if sum(hist[:110]) < 1100 or sum(hist[205:]) < 2000:
        return False
    # Count sharp transitions in both axes. A 21-module square with padding
    # has fewer transitions than a larger square, even at the same pixel size.
    for dx, dy in ((1, 0), (0, 1)):
        edges = ImageChops.difference(gray, ImageChops.offset(gray, dx, dy))
        if sum(edges.histogram()[95:]) < 360:
            return False
    return True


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
            nested = False
            if frame != page.main_frame:
                owner = frame.frame_element()
                handles.append(owner)
                if not owner.evaluate(_STILL_VISIBLE):
                    continue
                nested = verification and owner.evaluate(_VERIFY_OWNER)
            handle = frame.evaluate_handle(_FIND_PANEL, {"verify": bool(verification), "nested": nested})
            handles.append(handle)
            candidates = list(handle.get_properties().values())
            handles.extend(candidates)
            for item in candidates:
                target = item.as_element()
                if target is None:
                    continue
                png = target.screenshot(type="png", timeout=650)
                if not _scan_graphic(png):
                    continue
                # A transition can remove the dialog midway through a screenshot.
                if (target.evaluate(_VISIBLE_SQUARE) and
                        (frame == page.main_frame or owner.evaluate(_STILL_VISIBLE))):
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
