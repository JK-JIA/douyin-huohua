"""Offline UI fixtures. These tests never open a real login page."""

import html
import os
import struct
import unittest
from pathlib import Path

from playwright.sync_api import sync_playwright

from app.login_view import capture_panel, screen, verification_option, verification_status, verification_view


# Synthetic high-contrast geometry. These fixtures contain no usable scan data.
GRID = "background:repeating-conic-gradient(black 0 25%,white 0 50%) 0 0/10px 10px"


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

    def test_screen_follows_visible_login_steps(self):
        self.page.set_content("""
            <div class="conversationList">会话列表</div>
            <section role="dialog" style="height:240px"></section>
        """)
        dialog = self.page.locator("section")
        for text, state in (
            ("扫码登录", "login"),
            ("扫码成功，请在手机上确认", "confirm"),
            ("身份验证", "verify"),
            ("身份验证成功", "approved"),
            ("身份验证失败", "failed"),
            ("二维码已过期", "expired"),
        ):
            with self.subTest(text=text):
                dialog.evaluate("(el, text) => el.textContent = text", text)
                self.assertEqual(screen(self.page), state)
        dialog.evaluate("el => el.remove()")
        self.assertEqual(screen(self.page), "chat")

    def test_hidden_steps_and_chat_text_do_not_trigger_verification(self):
        self.page.set_content("""
            <section class="conversationList">
              <div role="dialog" style="height:110px">手机刷脸验证</div>
            </section>
            <div role="log"><div class="login" style="height:80px">身份验证失败</div></div>
            <div role="dialog" style="height:180px">
              <span hidden>身份验证</span>
              <span aria-hidden="true">安全验证</span>
              <span style="opacity:0">手机刷脸验证</span>
              <span style="position:absolute;left:-500px">身份验证成功</span>
              <span>请在手机上确认</span>
            </div>
        """)
        self.assertEqual(screen(self.page), "confirm")
        self.page.evaluate("document.querySelector('body > [role=dialog]').hidden=true")
        self.assertEqual(screen(self.page), "chat")
        self.assertFalse(verification_option(self.page))

    def test_only_visible_enabled_option_is_offered(self):
        self.page.set_content("""
            <div class="verify-modal" style="height:200px">
              身份验证
              <button hidden>手机刷脸验证</button>
              <button disabled>手机刷脸验证</button>
              <div role="log"><button>手机刷脸验证</button></div>
              <p>请在手机刷脸验证后返回</p>
            </div>
        """)
        self.assertEqual(screen(self.page), "verify")
        self.assertFalse(verification_option(self.page))

    def test_visible_method_label_is_not_a_retry_while_the_dialog_is_busy(self):
        self.page.set_content("""
            <div role="dialog" style="height:200px" aria-busy="true">
              身份验证<button>手机刷脸验证</button><div role="progressbar">加载中</div>
            </div>""")
        self.assertFalse(verification_option(self.page))
        self.page.locator('[role=dialog]').evaluate("e=>e.removeAttribute('aria-busy')")
        self.assertFalse(verification_option(self.page))
        self.page.locator('[role=progressbar]').evaluate("e=>e.hidden=true")
        self.assertTrue(verification_option(self.page))

    def test_nested_frame_requires_explicit_choice_and_visible_parent(self):
        # Only local HTML is used. Clicking the fixture changes a DOM attribute.
        inner = """<div class="verify-modal">身份验证
            <button onclick="this.dataset.chosen='yes'">手机刷脸验证</button>
            <div><canvas width=150 height=150></canvas></div></div>"""
        frame = f'<iframe width=320 height=240 srcdoc="{html.escape(inner, quote=True)}"></iframe>'
        self.page.set_content(
            '<div class="conversationList">会话列表</div>'
            f'<iframe width=420 height=350 srcdoc="{html.escape(frame, quote=True)}"></iframe>'
        )
        outer = self.page.frame_locator("iframe")
        button = outer.frame_locator("iframe").locator("button")
        button.wait_for(state="visible", timeout=1500)
        self.assertEqual(screen(self.page), "verify")
        self.assertTrue(verification_option(self.page))
        self.assertIsNone(button.get_attribute("data-chosen"))
        self.assertTrue(verification_option(self.page, choose=True))
        self.assertEqual(button.get_attribute("data-chosen"), "yes")
        self.page.locator("iframe").evaluate("el => el.style.opacity = '0'")
        self.assertEqual(screen(self.page), "chat")
        self.assertFalse(verification_option(self.page))
        self.assertIsNone(capture_panel(self.page, verification=True))

    def test_scan_preview_is_just_the_square(self):
        self.page.set_content(f"""
            <div id="douyin_login_comp_flat_panel" style="width:710px">
              扫码登录<input type="tel">
              <div id="animate_qrcode_container">
                <canvas width="180" height="180" style="{GRID}"></canvas>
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
        self.page.set_content(f"""
            <section role="dialog" style="width:710px">
              扫码登录
              <svg width=190 height=190></svg>
              <div id="animate_qrcode_container"><canvas style="{GRID}" width=140 height=140></canvas></div>
            </section>""")
        self.assertEqual(dimensions(capture_panel(self.page)), (140, 140))

    def test_verification_in_separate_frame(self):
        dialog = f'<div class="verify-modal">扫码验证<canvas style="{GRID}" width=166 height=166></canvas></div>'
        self.page.set_content(
            f'<iframe width=390 height=360 srcdoc="{html.escape(dialog, quote=True)}"></iframe>'
        )
        self.assertIsNone(capture_panel(self.page))
        self.assertEqual(dimensions(capture_panel(self.page, verification=True)), (166, 166))
        self.page.evaluate("document.querySelector('iframe').style.visibility='hidden'")
        self.assertIsNone(capture_panel(self.page, verification=True))

    def test_no_dialog_fallback_for_placeholder_or_avatar(self):
        self.page.set_content("""
            <div role="dialog" style="width:250px;height:290px">
              扫码登录<div style="width:170px;height:170px;background:#789"></div>
            </div>""")
        self.assertIsNone(capture_panel(self.page))
        self.page.set_content(f"""
            <div role="dialog">扫码登录<div id="animate_qrcode_container">
              <canvas width="176" height="176" style="{GRID}"></canvas>
            </div></div>""")
        self.assertEqual(dimensions(capture_panel(self.page)), (176, 176))
        square = self.page.locator('canvas')
        square.evaluate("e=>e.style.borderRadius='50%'")
        self.assertEqual(screen(self.page), "confirm")
        self.assertIsNone(capture_panel(self.page))
        square.evaluate("e=>e.style.cssText='background:radial-gradient(white,#834,black)'")
        self.assertIsNone(capture_panel(self.page))
        square.evaluate("e=>e.setAttribute('class','user-avatar')")
        self.assertEqual(screen(self.page), "confirm")

    def test_blank_square_does_not_hide_later_verification_graphic(self):
        self.page.set_content(f"""
            <div class="login-modal">扫码登录
              <div id="animate_qrcode_container"><canvas style="{GRID}" width=171 height=171></canvas></div>
              <div class="verify-box">手机刷脸验证
                <canvas class="qr" width=161 height=161></canvas>
                <canvas style="display:block;{GRID}" width=154 height=154></canvas>
              </div>
            </div>""")
        self.assertEqual(dimensions(capture_panel(self.page, True)), (154, 154))
        self.page.locator(".verify-box canvas").last.evaluate("e=>e.style.background='white'")
        self.assertIsNone(capture_panel(self.page, True))

    def test_verify_code_with_a_center_logo_and_a_heading_is_not_an_option(self):
        self.page.set_content(f"""
           <div role="dialog" style="width:390px;height:320px">
             <h3 style="margin:0">手机刷脸验证</h3>
             <div>请使用抖音扫描下方二维码</div>
             <div style="position:relative;width:158px;height:158px">
               <canvas style="{GRID}" width="158" height="158"></canvas>
               <div style="position:absolute;inset:55px;background:pink"></div>
             </div>
           </div>""")
        self.assertEqual(screen(self.page), "verify")
        self.assertFalse(verification_option(self.page))
        self.assertEqual(dimensions(capture_panel(self.page, True)), (158, 158))
        self.page.locator("canvas + div").evaluate("el => el.style.inset='0'")
        self.assertIsNone(capture_panel(self.page, True))

    def test_parent_has_instructions_child_has_only_the_verification_square(self):
        child = f'<canvas style="{GRID}" width="160" height="160"></canvas>'
        self.page.set_content(f"""
          <div class="passport-modal">手机刷脸验证
            <p>请使用抖音扫描二维码</p>
            <div class="verify-area"><iframe class="verify-frame" width=210 height=210
                srcdoc="{html.escape(child, quote=True)}"></iframe></div>
          </div>
          <iframe width=290 height=290 srcdoc="<canvas width=240 height=240></canvas>"></iframe>
        """)
        self.assertEqual(dimensions(capture_panel(self.page, True)), (160, 160))
        self.page.locator(".passport-modal").evaluate("el => el.remove()")
        self.assertIsNone(capture_panel(self.page, True))

    def test_background_verification_square_after_method_picker_disappears(self):
        self.page.set_content(f"""
          <div class="passport-panel" style="width:340px;height:300px">
            请用抖音扫描下方二维码完成验证
            <div class="qr-code" style="width:152px;height:152px;
              {GRID};background-image:url('data:image/svg+xml,%3Csvg%20xmlns=%22http://www.w3.org/2000/svg%22/%3E'),
              repeating-conic-gradient(black 0 25%,white 0 50%)"></div>
          </div>""")
        self.assertEqual(screen(self.page), "verify")
        self.assertEqual(dimensions(capture_panel(self.page, True)), (152, 152))

    def test_verification_does_not_reuse_login_code_or_a_decorative_image(self):
        self.page.set_content("""
          <div class="login-modal">扫码登录
            <div id="animate_qrcode_container"><canvas width=180 height=180></canvas></div>
            <div role="dialog" style="height:180px">身份验证
              <button>手机刷脸验证</button>
              <svg width=160 height=160></svg>
            </div>
          </div>""")
        self.assertTrue(verification_option(self.page))
        self.assertIsNone(capture_panel(self.page, True))

    def test_next_step_is_scoped_to_selected_face_option_and_explicit_request(self):
        self.page.set_content("""
          <button onclick="throw Error()">下一步</button>
          <div role="dialog" style="height:200px">身份验证
            <label><input type="radio" name="method">手机刷脸验证</label>
            <label><input type="radio" name="method" checked>短信验证</label>
            <button onclick="this.dataset.chosen='yes'"><span>下一步</span></button>
          </div>""")
        target = self.page.locator('div button')
        self.assertFalse(verification_option(self.page, next_step=True))
        self.assertTrue(verification_option(self.page, choose=True))
        self.assertTrue(verification_option(self.page, next_step=True))
        self.assertIsNone(target.get_attribute('data-chosen'))
        self.assertTrue(verification_option(self.page, next_step=True, choose=True))
        self.assertEqual(target.get_attribute('data-chosen'), 'yes')
        target.evaluate("el=>el.insertAdjacentHTML('beforebegin','<input type=password>')")
        self.assertFalse(verification_option(self.page, next_step=True))

    def test_plain_text_in_a_method_row_selects_only_the_associated_face_radio(self):
        self.page.set_content("""
          <div role="dialog" style="height:250px">身份验证
            <li class="method-item"><span>手机刷脸验证</span><input type="radio" name="method"></li>
            <li class="method-item"><span>短信验证</span><input type="radio" name="method" checked></li>
            <button class="verify-next-button" onclick="this.dataset.chosen='yes'">下一步</button>
          </div>""")
        self.assertFalse(verification_option(self.page, next_step=True))
        self.assertTrue(verification_option(self.page, choose=True))
        self.assertTrue(self.page.locator('input').first.is_checked())
        self.assertTrue(verification_option(self.page, next_step=True))
        self.assertIsNone(self.page.locator("button").get_attribute("data-chosen"))
        self.assertEqual(verification_status(self.page), "step_selected")
        self.assertTrue(verification_option(self.page, choose=True, next_step=True))
        self.assertEqual(self.page.locator("button").get_attribute("data-chosen"), "yes")

    def test_status_returns_only_visible_categories_and_ignores_conversation_text(self):
        self.page.set_content("""
            <div role="log">网络异常</div>
            <div role="dialog" style="height:160px">身份验证<button>手机刷脸验证</button>
              <p></p><i hidden>加载失败</i>
            </div>""")
        for text, expected in [("测试字符串", "method_label"), ("请在手机上完成验证", "phone_notice"),
                               ("页面加载失败", "load_error"), ("请扫描下方二维码", "scan_hint"),
                               ("请稍候", "busy"), ("下一步", "step_visible")]:
            with self.subTest(text=text):
                self.page.locator("p").evaluate("(el,t)=>el.textContent=t",text)
                self.assertEqual(verification_status(self.page), expected)

    def test_unrelated_form_or_consent_cannot_be_the_next_step(self):
        self.page.set_content("""
          <div role="dialog" style="height:120px">手机刷脸验证，授权并同意协议
            <button>下一步</button>
          </div>""")
        self.assertFalse(verification_option(self.page, next_step=True))

    def test_only_follow_a_verification_popup_from_the_login_page(self):
        dialog = f"""<div role="dialog" style="width:340px;height:275px">
          手机刷脸验证
          <img style="display:block;{GRID}" width=150 height=150 src="data:image/svg+xml,%3Csvg%20xmlns=%22http://www.w3.org/2000/svg%22/%3E">
          <button>已完成</button></div>"""
        self.page.context.new_page().set_content(dialog)
        self.assertEqual(verification_view(self.page), self.page)
        with self.page.expect_popup(timeout=2500) as opened:
            self.page.evaluate("() => { window.open('about:blank'); }")
        popup = opened.value
        self.assertEqual(verification_view(self.page), self.page)
        popup.set_content(dialog)
        self.assertEqual(verification_view(self.page), popup)
        self.assertEqual(dimensions(capture_panel(popup, True)), (150, 150))
        popup.close()
        self.assertEqual(verification_view(self.page), self.page)
