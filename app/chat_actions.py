"""Bounded waits for the visible conversation UI. One attempt per recipient."""

import time

from playwright.sync_api import Error as BrowserError, TimeoutError as BrowserTimeout

if __package__:
    from .contacts import CARD_HELPERS
else:
    from contacts import CARD_HELPERS


class ConversationUnavailable(Exception):
    """A fixed, safe-to-log reason for skipping the current recipient."""


READY_TIMEOUT = 7500
FEEDBACK_TIMEOUT = 4500


_FIND = "([name, reset]) => {" + CARD_HELPERS + r"""
    const matches = rows.filter(row => cardName(row) === name);
    if (matches.length > 1) return 'duplicate';
    if (matches.length) return matches[0];
    if (pane && rows.length) {
        if (reset) pane.scrollTop = 0;
        else pane.scrollTop += Math.max(32, Math.floor(pane.clientHeight * .8));
    }
    return false;
}"""

_RECHECK = "([row, name]) => {" + CARD_HELPERS + r"""
    const matches = rows.filter(item => cardName(item) === name);
    return matches.length === 1 && matches[0] === row;
}"""

# A previous conversation may keep its input mounted during the switch.
# Require a matching chat heading, or a selected card with a fresh editor.
_STATE = "([name, previous, editor, message, mode, baseline]) => {" + CARD_HELPERS + r"""
    const shown = el => el && el.getClientRects().length && !el.closest('[hidden],[aria-hidden=true]') &&
        el.checkVisibility({checkOpacity:true,checkVisibilityCSS:true});
    const boxes = [...document.querySelectorAll('div.messageEditorinputArea')].filter(shown);
    if (boxes.length !== 1) return false;
    const box = boxes[0];
    const field = box.isContentEditable ? box :
        box.querySelector('[contenteditable=true],[contenteditable=""],[contenteditable=plaintext-only],textarea');
    if (!shown(field) || field.matches(':disabled,[readonly],[aria-disabled=true]') ||
        (field.tagName !== 'TEXTAREA' && !field.isContentEditable)) return false;
    if (editor && editor !== field) return false;
    const heads = [...document.querySelectorAll(
        '[data-e2e="chat-title"],[data-e2e="conversation-header"],[class*="chatHeader" i],'+
        '[class*="conversationHeader" i],[class*="messageHeader" i],[class*="chatTitle" i],'+
        '[class*="chatName" i],[class*="sessionHeader" i],[class*="chatTop" i],'+
        '[class*="messagePanelTitle" i],header,[role=heading]'
    )].filter(el => shown(el) && !el.closest('[role=log],[class*="messageList" i],[class*="messageItem" i]') &&
        !list?.contains(el) && !rows.some(row=>row.contains(el)));
    const specific = heads.filter(el=>!el.matches('header,[role=heading]') ||
        el.hasAttribute('data-e2e') || el.closest('[class*="chat" i], [class*="message" i]'));
    const heading = specific.some(el => [el,...el.querySelectorAll('span,b,div,h1,h2,h3,a')].some(child =>
        shown(child) && (text(child) === name || [...child.childNodes].some(n =>
            n.nodeType === Node.TEXT_NODE && n.textContent.trim() === name))));
    const selected = rows.filter(row => row.matches(
        '[aria-selected=true],[aria-current=true],[data-active=true],.active,.selected,'+
        '[class*="wrapperActive" i],[class*="itemSelected" i]'));
    if (selected.length && (selected.length !== 1 || cardName(selected[0]) !== name)) return false;
    if (!heading && (specific.length || !selected.length || previous === field)) return false;
    if (mode === 'ready') return field;
    const value = (field.value ?? field.innerText).replace(/\u200b/g,'').trim();
    if (mode === 'empty') return !value && !field.querySelector('img,video,[contenteditable=false]') &&
        (field === document.activeElement || field.contains(document.activeElement));
    if (mode === 'typed' && (value !== message || field !== document.activeElement)) return false;
    if (mode === 'feedback' && value) return false;
    // Compare only rendered message rows, never the editor, sidebar or the whole page.
    const bubbles = document.querySelectorAll(
        '[data-e2e="message-item"],[class*="messageItem" i],[class*="messageBubble" i],'+
        '[role=log] > *,[class*="messageList" i] [data-message-id]');
    let count = 0;
    for (const item of bubbles) {
        if (!shown(item) || list?.contains(item) || item.contains(field) ||
            item.closest('[data-direction=incoming],[data-self=false],[class*="received" i]')) continue;
        const pending = '[aria-busy=true],[data-status=sending],[data-status=failed],[class*="sendFail" i],'+
            '[class*="sending" i],[role=progressbar]';
        if (item.closest(pending) || item.querySelector(pending)) continue;
        if (text(item).split('\n').some(line => line.trim() === message)) count++;
    }
    return mode === 'typed' ? {count} : count > baseline;
}"""


def _wait_element(page, script, args, interval, timeout):
    """Wait for a rendered element without evaluating strings inside the site."""
    deadline = time.monotonic() + timeout / 1000
    while True:
        hit = page.evaluate_handle(script, args)
        element = hit.as_element()
        if element is not None:
            return element
        try:
            if hit.json_value() == "duplicate":
                raise ConversationUnavailable("好友重名，请重新同步")
        finally:
            hit.dispose()
        if time.monotonic() >= deadline:
            raise BrowserTimeout("Conversation not ready")
        page.wait_for_timeout(interval)


def open_conversation(page, name):
    """Click a unique card, even when the conversation list is virtualized."""
    previous = page.query_selector('div.messageEditorinputArea:visible:is([contenteditable]),'
                                   'div.messageEditorinputArea:visible :is([contenteditable],textarea)')
    # Try the current viewport first. On a miss, scan from the top once.
    hit = page.evaluate_handle(_FIND, [name, True])
    try:
        if hit.as_element() is None and not hit.json_value():
            hit.dispose()
            hit = _wait_element(page, _FIND, [name, False], 130, 10000)
        row = hit.as_element()
        if row is None or not page.evaluate(_RECHECK, [row, name]):
            raise ConversationUnavailable("好友重名或列表已变化")
        row.click(timeout=3500)
    except BrowserTimeout as exc:
        raise ConversationUnavailable("未找到可用的好友会话") from exc
    finally:
        hit.dispose()
    try:
        return _wait_element(page, _STATE, [name, previous, None, "", "ready"], 80, READY_TIMEOUT), previous
    except BrowserTimeout as exc:
        raise ConversationUnavailable("无法核对会话或输入框") from exc


def submit_once(page, name, editor, previous, message, on_submit):
    """No retry after Enter, even if the browser never shows the outcome."""
    args = [name, previous, editor, message]
    editor.click(timeout=2500)
    if not page.evaluate(_STATE, args + ["empty"]):
        raise ConversationUnavailable("会话已切换或存在草稿")
    page.keyboard.insert_text(message)
    before = page.evaluate(_STATE, args + ["typed"])
    if not before:
        raise ConversationUnavailable("会话或输入内容已变化")
    try:
        page.keyboard.press("Enter")
        on_submit()
        deadline = time.monotonic() + FEEDBACK_TIMEOUT / 1000
        while time.monotonic() < deadline:
            if page.evaluate(_STATE, args + ["feedback", before["count"]]):
                return True
            page.wait_for_timeout(100)
        return False
    except BrowserError:
        return False
