"""Offline UI fixtures. These tests never open a real login page."""

import html
import os
import struct
import unittest
from pathlib import Path

from playwright.sync_api import sync_playwright

from app.login_view import capture_panel


def dimensions(png):
    assert png[:8] == b"\x89PNG\r\n\x1a\n"
    return struct.unpack(">II", png[16:24])


class LoginViewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        binary = os.getenv("CHROME_BIN", pw.chromium.executable_path)
        if not Path(binary).is_file():
            raise unittest.SkipTest("Chromium unavailable, set CHROME_BIN to a local browser")
        cls.browser = pw.chromium.launch(headless=True, executable_path=binary)
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        context = self.browser.new_context(offline=True, viewport={"width": 1400, "height": 900})
        self.addCleanup(context.close)
        self.page = context.new_page()

    def test_scan_preview_is_just_the_square(self):
        self.page.set_content("""
            <div id="douyin_login_comp_flat_panel" style="width:710px">
              扫码登录<input type="tel">
              <div id="animate_qrcode_container">
                <canvas width="180" height="180" style="background:#678"></canvas>
              </div>
            </div>""")
        preview = capture_panel(self.page)
        self.assertEqual(dimensions(preview), (180, 180))
        self.assertEqual(preview, capture_panel(self.page))
        self.page.evaluate("document.getElementById('douyin_login_comp_flat_panel').remove()")
        self.assertIsNone(capture_panel(self.page))

    def test_unrendered_or_hidden_code_never_uses_the_page(self):
        for fixture in (
            '<div id="animate_qrcode_container" style="width:180px;height:180px"><div id="douyin_login_comp_scan_code_qrcode"></div></div>',
            '<section role="log"><div class="login">扫码登录<canvas width=150 height=150></canvas></div></section>',
            '<div role="dialog" style="width:220px">扫码登录<img width=150 height=150></div>',
            '<div id="animate_qrcode_container" hidden><canvas width=135 height=135></canvas></div>',
            '<div class="login" style="width:230px;height:250px">扫码登录<input type="password"></div>',
            '<div class="conversation"><canvas width=200 height=200></canvas>私信列表</div>',
        ):
            with self.subTest(html=fixture):
                self.page.set_content(fixture)
                self.assertIsNone(capture_panel(self.page))

    def test_scan_region_wins_over_decorative_graphics(self):
        self.page.set_content("""
            <section role="dialog" style="width:710px">
              扫码登录
              <svg width=190 height=190></svg>
              <div id="animate_qrcode_container"><canvas width=140 height=140></canvas></div>
            </section>""")
        self.assertEqual(dimensions(capture_panel(self.page)), (140, 140))

    def test_verification_in_separate_frame(self):
        dialog = '<div class="verify-modal">扫码验证<canvas width=166 height=166></canvas></div>'
        self.page.set_content(
            f'<iframe width=390 height=360 srcdoc="{html.escape(dialog, quote=True)}"></iframe>'
        )
        self.assertIsNone(capture_panel(self.page))
        self.assertEqual(dimensions(capture_panel(self.page, verification=True)), (166, 166))
        self.page.evaluate("document.querySelector('iframe').style.visibility='hidden'")
        self.assertIsNone(capture_panel(self.page, verification=True))

    def test_bounded_card_for_css_rendering(self):
        self.page.set_content("""
            <div role="dialog" style="width:250px;height:290px">
              扫码登录<div style="width:170px;height:170px;background:#789"></div>
            </div>""")
        self.assertEqual(dimensions(capture_panel(self.page)), (250, 290))
