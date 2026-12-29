"""Full worker tests on a synthetic, disconnected UI. No profiles or real accounts."""
from contextlib import nullcontext
import os
from pathlib import Path
import unittest
from unittest.mock import patch

from playwright.sync_api import sync_playwright

from app import server, chat_actions


HTML = """<!doctype html><meta charset=utf-8>
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'">
<style>.messageEditorinputArea {min-height:44px} .conversationItemWrapper {padding:8px}</style>
<div class="conversationList">
  <div class="conversationItemWrapper"><span class="itemTitle">甲<i class="streak">13</i></span></div>
  <div class="conversationItemWrapper"><span class="itemTitle">乙</span><span>甲</span></div>
</div>
<div id="chat">
  <div data-e2e="chat-title">其他人</div>
  <div role="log"><div class="messageItem">甲</div><div class="messageItem">样例🔥</div></div>
  <div class="messageEditorinputArea" contenteditable="true"></div>
</div>
<script>
const title=document.querySelector('[data-e2e=chat-title]');
const edit=document.querySelector('.messageEditorinputArea');
const log=document.querySelector('[role=log]');
const list=document.querySelector('.conversationList');
window.inputs=0;window.enters=[];window.opened=[];
list.addEventListener('click',event=>{
    const row=event.target.closest('.conversationItemWrapper');
    const name=row.querySelector('.itemTitle').firstChild.nodeValue;
    document.querySelectorAll('[aria-selected]').forEach(el=>el.removeAttribute('aria-selected'));
    row.setAttribute('aria-selected','true');
    opened.push(name);
    setTimeout(()=>{
        title.textContent=window.wrong?'其他人':name;
        edit.textContent=window.draft?'未完成的草稿':'';
    },140);
});
edit.addEventListener('input',()=>{
    inputs++;
    if(window.switchOnInput)title.textContent='其他人';
});
edit.addEventListener('keydown',event=>{
    if(event.key!=='Enter')return;
    event.preventDefault();
    const text=edit.innerText;
    enters.push([title.textContent,text]);
    edit.textContent='';
    if(window.noReceipt)return;
    setTimeout(()=>{
        const item=document.createElement('div');
        item.className='messageItem self';
        if(window.pendingOnly)item.dataset.status='sending';
        item.textContent=text;
        log.appendChild(item);
        list.prepend(list.querySelector('[aria-selected]'));
    },160);
});
</script>"""


class ExecutionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        exe = os.getenv("TEST_CHROME", pw.chromium.executable_path)
        if not Path(exe).is_file():
            raise unittest.SkipTest("Set TEST_CHROME to a local Chromium")
        cls.browser = pw.chromium.launch(headless=True, executable_path=exe)
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        ctx = self.browser.new_context(offline=True, service_workers="block")
        self.addCleanup(ctx.close)
        ctx.route("**/*", lambda route: route.abort())
        self.page = ctx.new_page()
        self.page.set_content(HTML)
        self.plan = dict(id="t", name="离线", selected=["甲"], messages=["样例🔥"])
        self.account = dict(id="fake", logged_in=True, tasks=[self.plan],
                            friends=[dict(name="甲"), dict(name="乙")])
        self.logs = []
        self.enterContext(patch.multiple(server, runtime={}, load_cfg=lambda: {"accounts": [self.account]},
                                        chat_page=lambda aid: nullcontext(self.page),
                                        alog=lambda aid, line: self.logs.append(line)))
        self.navigate = self.enterContext(patch.object(server, "visit_chat"))
        self.pause = self.enterContext(patch.object(server.time, "sleep"))
        self.enterContext(patch.multiple(chat_actions, READY_TIMEOUT=1200, FEEDBACK_TIMEOUT=900))

    def execute(self, dry=False):
        server.send_worker("fake", dry, "t")
        self.navigate.assert_called_once_with(self.page)
        return server.rt("fake")["last_result"]

    def test_one_person_reuses_login_page_no_tail_delay(self):
        self.assertIn("1/1", self.execute())
        self.pause.assert_not_called()
        self.assertEqual(self.page.evaluate("enters"), [["甲", "样例🔥"]])
        self.assertTrue(any("等待页面确认" in line and "耗时" in line for line in self.logs))
        self.assertNotIn("样例🔥", str(self.logs))

    def test_serial_targets_wait_for_new_header_after_reordering(self):
        self.plan["selected"] = ["乙", "甲"]
        self.assertIn("2/2", self.execute())
        self.assertEqual(self.page.evaluate("enters"), [["乙", "样例🔥"], ["甲", "样例🔥"]])
        self.pause.assert_called_once()
        self.assertTrue(4 <= self.pause.call_args.args[0] <= 10)

    def test_dry_run_opens_only_and_never_types(self):
        self.plan["selected"] = ["甲", "乙"]
        self.assertIn("演练完成 2/2", self.execute(True))
        self.assertEqual(self.page.evaluate("opened"), ["甲", "乙"])
        self.assertEqual(self.page.evaluate("[inputs,enters]"), [0, []])
        self.pause.assert_not_called()

    def test_same_text_in_history_is_not_a_new_message_or_reason_to_resend(self):
        self.page.evaluate("window.noReceipt=true")
        self.assertIn("未确认", self.execute())
        self.assertEqual(self.page.evaluate("enters.length"), 1)
        self.pause.assert_not_called()

    def test_wrong_chat_is_never_typed_into(self):
        self.page.evaluate("document.body.insertAdjacentHTML('afterbegin','<header>甲</header>')")
        self.page.evaluate("window.wrong=true")
        self.assertIn("0/1", self.execute())
        self.assertEqual(self.page.evaluate("[inputs,enters]"), [0, []])

    def test_pending_indicator_is_not_a_confirmation(self):
        self.page.evaluate("window.pendingOnly=true")
        self.assertIn("未确认", self.execute())
        self.assertEqual(self.page.evaluate("enters.length"), 1)

    def test_duplicate_name_is_skipped(self):
        self.page.evaluate("list.append(list.firstElementChild.cloneNode(true))")
        self.assertIn("0/1", self.execute())
        self.assertEqual(self.page.evaluate("[opened,inputs,enters]"), [[], 0, []])

    def test_existing_draft_survives(self):
        self.page.evaluate("window.draft=true")
        self.assertIn("0/1", self.execute())
        self.assertEqual(self.page.evaluate("edit.textContent"), "未完成的草稿")
        self.assertEqual(self.page.evaluate("[inputs,enters]"), [0, []])

    def test_switch_during_input_never_presses_enter(self):
        self.page.evaluate("window.switchOnInput=true")
        self.assertIn("0/1", self.execute())
        self.assertEqual(self.page.evaluate("[inputs,enters]"), [1, []])
