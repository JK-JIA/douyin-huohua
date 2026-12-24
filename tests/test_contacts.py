"""Offline checks. Set TEST_CHROME to a Chromium executable to include DOM fixtures."""
import os
import unittest

from app.contacts import collect_contacts, merge_contacts, safe_avatar


class FakePage:
    def __init__(self, *pages):
        self.pages = list(pages)

    def evaluate(self, _):
        moving = len(self.pages) > 1
        return {"items": self.pages.pop(0) if moving else self.pages[0], "moved": moving}

    def wait_for_timeout(self, _):
        pass


class ContactTests(unittest.TestCase):
    def test_signed_avatar(self):
        url = "https://p3.douyinpic.com/a/b.jpg?signature=123"
        self.assertEqual(safe_avatar(url + "#hidden"), url)
        for bad in (
            "https://fakedouyinpic.com/a", "https://byteimg.com.evil.invalid/a",
            "https://wrong@p3.douyinpic.com/a", "https://p3.douyinpic.com@wrong/a",
            "https://p3.douyinpic.com:1234/a", "http://p3.douyinpic.com/a",
            "data:image/png;base64,example", "https://127.0.0.1/avatar",
            "https://[::1", "https://bad.invalid\\@byteimg.com/a", None,
        ):
            self.assertFalse(safe_avatar(bad))

    def test_progress_and_overlap(self):
        counts = []
        page = FakePage(
            [{"name": "甲", "position": 10}, {"name": "乙", "position": 80}],
            [{"name": "乙", "position": 81, "label": "42"},
             {"name": "丙", "position": 150, "label": "消息里提到火花"}],
        )
        rows = collect_contacts(page, counts.append)
        self.assertEqual(counts, [2, 3])
        self.assertEqual(rows[1]["spark_days"], 42)
        self.assertFalse(rows[1]["ambiguous"])
        self.assertEqual(rows[2]["info"], "")

    def test_ambiguous_names(self):
        # Equal names seen at two distinct list positions must not inherit selection.
        for page in (
            FakePage([{"name": "甲"}, {"name": "甲"}]),
            FakePage([{"name": "甲", "position": 50}], [{"name": "甲", "position": 500}]),
        ):
            cards = collect_contacts(page)
            result = merge_contacts([{"name": "甲", "selected": True}], cards)
            self.assertEqual(len(result), 1)
            self.assertTrue(result[0]["ambiguous"])
            self.assertFalse(result[0]["selected"])

    def test_preserve_old_and_partial_sync(self):
        old = [{"name": "甲", "selected": True}, {"name": "乙", "selected": True}]
        self.assertEqual(merge_contacts(old, []), old)
        merged = merge_contacts(old, [{"name": "甲"}, {"name": "丙"}])
        self.assertTrue(merged[0]["selected"])
        self.assertFalse(merged[1]["selected"])
        self.assertTrue(merged[2]["stale"])
        self.assertTrue(merged[2]["selected"])
        restored = merge_contacts(merged, [{"name": "乙"}])
        self.assertTrue(restored[0]["selected"])
        self.assertFalse(restored[0]["stale"])


@unittest.skipUnless(os.getenv("TEST_CHROME"), "Set TEST_CHROME for local Chromium")
class BrowserFixtures(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from playwright.sync_api import sync_playwright
        cls.p = sync_playwright().start()
        cls.browser = cls.p.chromium.launch(headless=True, executable_path=os.environ["TEST_CHROME"])
        cls.page = cls.browser.new_page(offline=True)
        cls.page.route("**/*", lambda route: route.abort())

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.p.stop()

    def test_row_boundaries(self):
        self.page.set_content("""
            <div class="conversationList">
                <div class="conversationConversationItemwrapper">
                    <img width="50" height="50" src="https://p3.douyinpic.com/one.jpg">
                    <span class="conversationConversationItemtitle">星星<span class="commonStreaknormalText">25</span></span>
                    <span class="timeStr">昨天 19:54</span>
                    <span>第一条会话的消息预览</span>
                </div>
                <div class="conversationConversationItemwrapper">
                    <div class="avatar" style="background-image:url(https://p3.pstatp.com/two.jpg)"></div>
                    <span class="conversationConversationItemtitle">小 月</span>
                    <span class="timeStr">昨天</span>
                    <span>连续聊天 999 天</span>
                </div>
            </div>""")
        cards = collect_contacts(self.page)
        self.assertEqual([c["name"] for c in cards], ["星星", "小 月"])
        self.assertEqual(cards[0]["avatar"], "https://p3.douyinpic.com/one.jpg")
        self.assertEqual(cards[1]["avatar"], "https://p3.pstatp.com/two.jpg")
        self.assertEqual(cards[0]["last_time"], "昨天 19:54")
        self.assertEqual(cards[0]["spark_days"], 25)
        self.assertIsNone(cards[1]["spark_days"])
        self.assertNotIn("消息预览", str(cards))

    def test_scoped_fallback(self):
        self.page.set_content("""
            <div class="chatList">老朋友<br>火花 7 天<br>今天 07:00<br>下午好</div>
            <div>不在列表<br>昨天</div>""")
        cards = collect_contacts(self.page)
        self.assertEqual(len(cards), 1)
        self.assertEqual(cards[0]["name"], "老朋友")
        self.assertEqual(cards[0]["spark_days"], 7)

    def test_virtual_scroll(self):
        self.page.set_content("""
            <div class="conversationList" style="height:100px;overflow:auto">
                <div style="height:400px;position:relative" id="rows"></div>
            </div>
            <script>
            const list = document.querySelector('.conversationList');
            function render() {
                let first = Math.floor(list.scrollTop / 50);
                rows.innerHTML = '';
                for (let i=first; i<Math.min(first+3,8); i++) {
                    rows.innerHTML += '<div class="conversationItemWrapper" style="position:absolute;top:' +
                        i*50 + 'px"><b class="itemTitle">会话' + i + '</b></div>';
                }
            }
            render(); list.onscroll = render;
            </script>""")
        cards = collect_contacts(self.page)
        self.assertEqual([c["name"] for c in cards], [f"会话{i}" for i in range(8)])
        self.assertFalse(any(c["ambiguous"] for c in cards))
