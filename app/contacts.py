"""Read visible conversation cards. No calls to Douyin APIs or browser storage."""
import re
import time
from collections import Counter
from urllib.parse import urlsplit


AVATAR_DOMAINS = ("douyinpic.com", "douyincdn.com", "byteimg.com", "pstatp.com", "douyinstatic.com")


def safe_avatar(url):
    """Allow signed HTTPS image links from known CDNs only."""
    if not isinstance(url, str) or not url or len(url) > 2048:
        return ""
    if re.search(r"[\s\\\x00-\x1f\x7f]", url):
        return ""
    try:
        parts = urlsplit(url)
        host = parts.hostname or ""
        if parts.scheme != "https" or not parts.path.strip("/") or parts.netloc.lower() != host:
            return ""
        if not re.fullmatch(r"[a-z0-9-]+(?:\.[a-z0-9-]+)*", host):
            return ""
        if any(host == d or host.endswith("." + d) for d in AVATAR_DOMAINS):
            return parts._replace(fragment="").geturl()
    except ValueError:
        pass
    return ""


# Synchronization and opening a conversation must agree about which part of
# a card is the name. Never match a time, badge, or message preview.
CARD_HELPERS = r"""
    const visible = el => el && el.clientHeight > 0 && el.clientWidth > 0;
    const text = el => el?.innerText?.trim() || '';
    const rows = Array.from(document.querySelectorAll(
        '[class*="conversationConversationItemwrapper" i], [class*="conversationItemWrapper" i], [data-e2e="conversation-item"]'
    )).filter(visible);
    const list = Array.from(document.querySelectorAll(
        '[class*="conversationList" i], [class*="chatList" i], [data-e2e="conversation-list"]'
    )).find(visible);
    let pane = rows[0]?.parentElement || list;
    while (pane && pane !== document.body && pane !== document.documentElement) {
        if (pane.scrollHeight > pane.clientHeight + 2 &&
            /auto|scroll|overlay/.test(getComputedStyle(pane).overflowY)) break;
        pane = pane.parentElement;
    }
    if (pane === document.body || pane === document.documentElement) pane = null;
    const streak = '[class*="streak" i], [class*="spark" i], [class*="flame" i]';
    const badges = streak + ', [class*="TagNextToTitle" i], [class*="badge" i], [class*="timeStr" i], time';
    const cardName = row => {
        const title = row.querySelector('.conversationConversationItemtitle') ||
            row.querySelector('[class*="itemTitle" i], [class*="nickname" i], [data-e2e="conversation-title"]');
        if (!title) return '';
        const clone = title.cloneNode(true);
        clone.querySelectorAll(badges).forEach(node => node.remove());
        return clone.textContent.trim();
    };
"""


# Do not open conversations or read chat history. Capture each batch before the
# virtual list recycles rows, and scroll its own container rather than the page.
_BATCH = "() => {" + CARD_HELPERS + r"""
    const items = [];
    const clock = /^(?:(?:今天|昨天|前天|星期[一二三四五六日]|周[一二三四五六日])(?:\s*\d{1,2}:\d{2})?|\d{1,2}:\d{2}|(?:\d{4}[/-])?\d{1,2}[/-]\d{1,2}(?:\s+\d{1,2}:\d{2})?|\d{1,2}月\d{1,2}日|\d+(天|分钟|小时)前|刚刚)$/;
    for (const row of rows) {
        const name = cardName(row);
        if (!name || name.length > 80) continue;
        const badge = row.querySelector('[class*="streakNormalText" i]') || row.querySelector(streak);
        const label = (text(badge) || badge?.getAttribute('aria-label') || badge?.title || '').slice(0, 40);
        const stamp = text(row.querySelector('[class*="timeStr" i], [class*="itemTime" i], time'));
        const avatarBox = row.querySelector('[class*="avatar" i]');
        const image = [...row.querySelectorAll("img")].find(img =>
            !img.closest(badges) && !/flame_icon|streak/i.test(img.src) &&
            (avatarBox?.contains(img) || (img.width >= 24 && img.height >= 24))
        );
        let avatar = image?.currentSrc || image?.src || '';
        if (!avatar.startsWith('https:')) avatar = image?.getAttribute('data-src') || '';
        if (!avatar && avatarBox) {
            avatar = getComputedStyle(avatarBox).backgroundImage.match(/^url\(["']?([^"')]+)["']?\)$/)?.[1] || '';
        }
        items.push({
            name, avatar: avatar.slice(0, 2049), label,
            last_time: clock.test(stamp) ? stamp : '',
            position: Math.round(row.getBoundingClientRect().top + (pane?.scrollTop || 0))
        });
    }
    if (!rows.length && list) {
        // Older layouts only show a sequence of labels. Keep matching inside
        // the list and never take arbitrary neighbouring lines as streak data.
        const lines = text(list).split('\n').map(s => s.trim()).filter(Boolean);
        for (let i = 1; i < lines.length; i++) {
            if (!clock.test(lines[i])) continue;
            let name = lines[i - 1], label = '';
            if (i >= 2 && /^(?:火花|连续聊天)\s*\d{1,5}\s*天?$/.test(name)) {
                label = name; name = lines[i - 2];
            }
            if (name.length <= 40 && !clock.test(name)) items.push({name, label, last_time:lines[i]});
        }
    }
    // During initial rendering, a row can briefly show a long numeric ID
    // before its avatar and display name have loaded. Do not keep both.
    const ready = items.filter(i => i.avatar || !/^\d{9,}$/.test(i.name));
    const before = pane?.scrollTop || 0;
    const loading = ready.length !== items.length;
    if (pane && ready.length && !loading) pane.scrollTop += Math.max(32, Math.floor(pane.clientHeight * 0.8));
    return {items: ready, loading, moved: (pane?.scrollTop || 0) > before + 1};
}
"""


def _contact(raw):
    name = str(raw.get("name") or "").strip()
    if (not name or len(name) > 80 or name in {"搜索", "通知", "朋友私信", "消息", "私信"}
            or re.search(r"[\x00-\x1f\x7f]", name)):
        return None
    label = raw.get("label") or ""
    match = re.fullmatch(r"(?:火花|连续聊天|🔥)?\s*([1-9]\d{0,4})\s*天?", label)
    days = int(match[1]) if match else None
    info = f"火花 {days} 天" if days else label if label in {"重燃", "即将消失", "火花"} else ""
    return {"name": name, "avatar": safe_avatar(raw.get("avatar")), "last_time": raw.get("last_time", ""),
            "info": info, "spark_days": days, "ambiguous": False}


def collect_contacts(page, on_progress=None):
    """Return ordered cards and call on_progress(count) as unique names arrive."""
    contacts, positions = {}, {}
    idle = 0
    started = time.monotonic()
    for _ in range(60):
        batch = page.evaluate(_BATCH)
        before = len(contacts)
        seen = set()
        for row in batch["items"]:
            card = _contact(row)
            if card is None:
                continue
            name, pos = card["name"], row.get("position")
            previous = contacts.get(name)
            if previous is not None:
                other = positions.get(name)
                moved = pos is not None and other is not None and abs(pos - other) >= 28
                if name in seen or moved or previous["ambiguous"]:
                    previous.update(ambiguous=True, avatar="", info="", spark_days=None, last_time="")
                else:
                    previous.update({k: v for k, v in card.items() if v})
            else:
                contacts[name] = card
                positions[name] = pos
            seen.add(name)
        if on_progress and len(contacts) != before:
            on_progress(len(contacts))
        idle = idle + 1 if not batch["moved"] and len(contacts) == before else 0
        elapsed = time.monotonic() - started
        if elapsed >= 12 or (contacts and idle >= (7 if batch.get("loading") else 3)) or (not contacts and elapsed >= 5):
            break
        page.wait_for_timeout(140 if batch["moved"] else 300)
    return list(contacts.values())


def merge_contacts(previous, incoming):
    """Keep known selections, never carry a selection onto an ambiguous name."""
    if not incoming:
        return previous
    old = {f["name"]: f for f in previous}
    old_count = Counter(f["name"] for f in previous)
    counts = Counter(f["name"] for f in incoming)
    result = {}
    for item in incoming:
        name = item["name"]
        saved = old.get(name, {})
        ambiguous = bool(item.get("ambiguous") or counts[name] > 1)
        selected = bool(saved.get("selected") and old_count[name] == 1 and
                        not saved.get("ambiguous") and not ambiguous)
        avatar = safe_avatar(item.get("avatar")) or safe_avatar(saved.get("avatar"))
        result[name] = dict(item, selected=selected, ambiguous=ambiguous, stale=False,
                            avatar="" if ambiguous else avatar)
        if not ambiguous and saved.get("avatar_key") and not item.get("avatar_key"):
            result[name]["avatar_key"] = saved["avatar_key"]
    for name, saved in old.items():
        if name not in result and saved.get("selected") and old_count[name] == 1:
            result[name] = dict(saved, stale=True, avatar=safe_avatar(saved.get("avatar")))
    return list(result.values())
