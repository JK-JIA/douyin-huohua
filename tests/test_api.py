"""Exercise Flask in process against invented data, without a browser or network."""
import base64
import datetime
import os
import secrets
import tempfile
import unittest
from unittest.mock import patch


class ConsoleTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        with patch.dict(os.environ, DATA_DIR=directory.name, PORT="8800"):
            from app import server
        self.server = server
        self.patch(patch.multiple(server, DATA=directory.name,
                                  CFG_PATH=os.path.join(directory.name, "accounts.json"),
                                  runtime={}, panels={}, account_locks={}, stop_events={}, preparations={},
                                  scheduled_batches={}))
        self.patch(patch.dict(server.app.config, TESTING=True))
        self.patch(patch.object(server, "sync_playwright", side_effect=AssertionError("No browser")))
        self.thread = self.patch(patch.object(server.threading, "Thread"))
        self.login_flow = server.login_worker
        self.sync_flow = server.sync_worker
        self.workers = {task: self.patch(patch.object(server, task + "_worker"))
                        for task in ("login", "sync", "send")}
        password = secrets.token_urlsafe(18)
        server.initialize(initial_password=password)
        self.client = server.app.test_client()
        result = self.client.post("/api/auth/login", json={"username": "jack", "password": password})
        self.assertEqual(result.status_code, 200)
        self.headers = {"X-CSRF-Token": result.json["csrf"]}
        self.aid = self.create("演示账号")
        self.path = "/api/accounts/" + self.aid

    def patch(self, change):
        value = change.start()
        self.addCleanup(change.stop)
        return value

    def create(self, label):
        return self.client.post("/api/accounts", headers=self.headers, json={"label": label}).json["id"]

    def get(self, suffix):
        return self.client.get(self.path + suffix, headers=self.headers)

    def post(self, suffix, **data):
        return self.client.post(self.path + suffix, headers=self.headers, json=data)

    def account(self):
        return self.client.get("/api/accounts", headers=self.headers).json["accounts"][0]

    def seed(self, **values):
        cfg = self.server.load_cfg()
        cfg["accounts"][0].update(values)
        self.server.save_cfg(cfg)

    def finish(self):
        """Run only the queue's completion wrapper. All underlying workers are mock objects."""
        queued = self.thread.call_args.kwargs
        queued["target"](*queued["args"])

    def test_private_routes_require_an_authenticated_user(self):
        guest = self.server.app.test_client()
        for path in ("/api/accounts", self.path + "/logs", self.path + "/login/status",
                     self.path + "/qr.png"):
            with self.subTest(path=path):
                self.assertEqual(guest.get(path).status_code, 401)
                self.assertEqual(guest.get(path, query_string={"token": "offline-test-key"}).status_code, 401)
                self.assertEqual(guest.get(path, headers={"X-Token": "offline-test-key"}).status_code, 401)
        self.assertEqual(guest.post(self.path + "/login/start", json={}).status_code, 401)
        self.assertEqual(guest.delete(self.path).status_code, 401)
        self.thread.assert_not_called()
        response = self.client.get("/api/accounts", headers=self.headers)
        self.assertEqual(response.status_code, 200)
        self.assertNotIn(b"offline-test-key", response.data)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertEqual(response.headers["Referrer-Policy"], "no-referrer")

    def test_create_delete_and_stale_account(self):
        self.assertFalse(self.account()["enabled"])
        self.assertFalse(self.account()["logged_in"])
        for label in ("", "  ", "a" * 37, None):
            result = self.client.post("/api/accounts", headers=self.headers, json={"label": label})
            self.assertEqual(result.status_code, 400)
        self.assertEqual(self.client.delete(self.path, headers=self.headers).status_code, 200)
        self.assertEqual(self.get("/logs").status_code, 404)
        self.assertEqual(self.post("/sync").status_code, 404)
        self.thread.assert_not_called()

    def test_preview_versions_are_private_per_account_and_change_only_with_pixels(self):
        self.post("/login/start")
        initial = self.get("/login/status").json
        self.assertEqual((initial["state"], initial["version"]), ("starting", ""))
        self.server.preview(self.aid, b"test-frame-a")
        version = self.get("/login/status").json["version"]
        self.assertTrue(version)
        other = self.create("另一个账号")
        url = "/qr.png?v=" + version
        self.assertEqual(self.client.get("/api/accounts/" + other + url, headers=self.headers).status_code, 404)
        self.assertEqual(self.server.app.test_client().get(self.path + url).status_code, 401)
        self.assertEqual(self.get("/qr.png").status_code, 404)
        response = self.get(url)
        self.assertEqual(response.data, b"test-frame-a")
        self.assertEqual(response.mimetype, "image/png")
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.server.preview(self.aid, b"test-frame-a")
        self.assertEqual(self.get("/login/status").json["version"], version)
        self.server.preview(self.aid, b"test-frame-b")
        self.assertNotEqual(self.get("/login/status").json["version"], version)
        self.assertEqual(self.get(url).status_code, 404)
        self.finish()
        self.assertNotIn(self.aid, self.server.panels)

    def test_cancel_drops_preview_and_releases_job_after_worker_cleanup(self):
        self.assertEqual(self.post("/login/start").status_code, 202)
        self.server.preview(self.aid, b"test-frame")
        url = "/qr.png?v=" + self.get("/login/status").json["version"]
        for suffix in ("/login/start", "/sync"):
            self.assertEqual(self.post(suffix).status_code, 409)
        self.assertEqual(self.client.delete(self.path, headers=self.headers).status_code, 409)
        self.thread.assert_called_once()
        self.assertEqual(self.post("/login/cancel").status_code, 200)
        self.assertTrue(self.server.stop_events[self.aid].is_set())
        self.assertEqual(self.get(url).status_code, 404)
        self.assertEqual(self.get("/login/status").json["version"], "")
        self.finish()
        state = self.get("/login/status").json
        self.assertEqual((state["state"], state["busy"]), ("cancelled", False))
        self.assertNotIn(self.aid, self.server.stop_events)
        self.assertEqual(self.post("/sync").status_code, 202)
        self.finish()

    def warm(self):
        return self.client.post("/api/bind/prepare", headers=self.headers, json={}).json["preparation"]

    def test_warm_binding_is_private_until_saved_and_only_claimed_once(self):
        draft = self.warm()
        self.assertTrue(draft)
        self.assertIsNone(self.warm())
        self.assertEqual(len(self.client.get("/api/accounts").json["accounts"]), 1)
        path = "/api/accounts/" + draft
        self.server._publish(draft, "waiting", "test", image=b"ready")
        self.assertEqual(self.client.get(path + "/login/status?preview=1").status_code, 404)
        payload = dict(label="first", preparation=draft, start_login=True)
        result = self.client.post("/api/accounts", headers=self.headers, json=payload).json
        self.assertEqual(result["id"], draft)
        self.assertNotIn("owner_id", result["account"])
        self.assertEqual(result["account"]["runtime"]["task"], "login")
        self.assertEqual(result["account"]["friends"], [])
        self.assertNotIn("png", result["account"]["runtime"])
        self.thread.assert_called_once()
        self.assertNotIn(draft, self.server.preparations)
        self.client.post("/api/bind/cancel", headers=self.headers, json=payload)
        self.assertFalse(self.server.stop_events[draft].is_set())
        self.finish()
        self.assertTrue(os.path.isdir(os.path.join(self.server.DATA, "accounts", draft)))
        again = self.client.post("/api/accounts", headers=self.headers, json=payload).json
        self.assertNotEqual(again["id"], draft)
        self.finish()

    def test_cancel_or_timeout_discards_only_unclaimed_profile(self):
        account_path = self.server.acct_dir(self.aid)
        before = self.server.load_cfg()
        for cancel in (True, False):
            draft = self.warm()
            self.server.preview(draft, b"temporary")
            folder = self.server.preparations[draft]["directory"]
            if cancel:
                self.client.post("/api/bind/cancel", headers=self.headers, json=dict(preparation=draft))
                self.assertTrue(self.server.stop_events[draft].is_set())
                self.assertNotIn(draft, self.server.panels)
            else:
                self.server.preparations[draft]["until"] = 0
                self.workers["login"].side_effect = self.login_flow
                self.patch(patch.object(self.server, "chat_page"))
                self.patch(patch.object(self.server, "visit_chat"))
            self.finish()
            self.assertFalse(os.path.exists(folder))
            self.assertTrue(os.path.isdir(account_path))
            self.assertEqual(self.server.load_cfg(), before)
            for store in (self.server.preparations, self.server.panels, self.server.runtime,
                          self.server.account_locks, self.server.stop_events):
                self.assertNotIn(draft, store)

    def test_busy_browser_skips_preparation_and_cold_bind_still_works(self):
        self.post("/login/start")
        self.assertIsNone(self.warm())
        self.finish()
        payload = dict(label="cold", preparation=self.aid, start_login=True)
        cold = self.client.post("/api/accounts", headers=self.headers, json=payload).json
        self.assertNotEqual(cold["id"], self.aid)
        self.assertTrue(cold["account"]["runtime"]["busy"])
        self.finish()

    def test_login_wait_sends_only_new_preview_and_rechecks_identity(self):
        self.post("/login/start")
        first = self.get("/login/status").json
        self.assertTrue(first["revision"])
        self.assertNotIn("png", first)

        def publish(predicate, timeout):
            self.assertFalse(predicate())
            self.server._publish(self.aid, "waiting", "scan", image=b"test-frame")
            self.assertTrue(predicate())
            return True

        with patch.object(self.server.login_changed, "wait_for", side_effect=publish):
            response = self.get("/login/status?preview=1&after=" + first["revision"])
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        status = response.json
        self.assertEqual(base64.b64decode(status["png"]), b"test-frame")
        self.assertNotEqual(first["revision"], status["revision"])
        self.assertNotIn("png", self.get("/login/status").json)
        self.assertNotIn("png", self.get("/login/status?preview=1&v=" + status["version"]).json)

        def expire(*_, **kwargs):
            with self.server.identity.connect(self.server.app.config["IDENTITY_DB"]) as db:
                db.execute("DELETE FROM sessions")
            return True

        with patch.object(self.server.login_changed, "wait_for", side_effect=expire):
            res = self.get("/login/status?preview=1&after=" + status["revision"])
        self.assertEqual(res.status_code, 401)
        self.assertNotIn("png", res.json)
        self.finish()

    def test_worker_error_is_sanitized_and_unlocks_account(self):
        self.workers["login"].side_effect = RuntimeError("sensitive example")
        self.post("/login/start")
        self.server.preview(self.aid, b"test-frame")
        self.finish()
        state = self.get("/login/status").json
        self.assertEqual((state["state"], state["busy"], state["version"]), ("error", False, ""))
        self.assertNotIn("sensitive example", str(state))
        self.assertNotIn("sensitive example", self.get("/logs").json["logs"])
        self.assertFalse(self.server.lock_for(self.aid).locked())

    def test_simulated_confirmation_and_success_clear_preview(self):
        self.workers["login"].side_effect = self.login_flow
        self.patch(patch.object(self.server, "chat_page"))
        self.patch(patch.object(self.server, "visit_chat"))
        self.patch(patch.object(self.server, "screen", side_effect=["login", "confirm", "chat"]))
        self.patch(patch.object(self.server, "capture_panel", return_value=b"test-frame"))
        self.post("/login/start")
        observed = []

        def observe(_):
            status = self.get("/login/status").json
            observed.append((status["state"], bool(status["version"])))

        with patch.object(self.server.stop_events[self.aid], "wait", side_effect=observe):
            self.finish()
        self.assertEqual(observed, [("waiting", True), ("confirm", False)])
        self.assertEqual(self.get("/login/status").json["state"], "success")
        self.assertTrue(self.account()["logged_in"])
        self.assertNotIn(self.aid, self.server.panels)

    def test_empty_sync_keeps_selection_then_fresh_cards_merge(self):
        original = [dict(name="A", selected=True)]
        self.seed(friends=original)
        self.workers["sync"].side_effect = self.sync_flow
        self.patch(patch.object(self.server, "chat_page"))
        self.patch(patch.object(self.server, "check_logged_in", return_value=True))
        cards = [dict(name="A", spark_days=8), dict(name="B")]
        self.patch(patch.object(self.server, "collect_contacts", side_effect=[[], cards]))
        self.post("/sync")
        self.finish()
        self.assertEqual(self.account()["friends"], original)
        self.post("/sync")
        self.finish()
        result = self.account()
        self.assertEqual([f["selected"] for f in result["friends"]], [True, False])
        self.assertEqual(result["friends"][0]["spark_days"], 8)
        self.assertTrue(result["last_sync"])

    def test_login_syncs_once_under_same_lock_and_failure_keeps_login(self):
        self.prepare_login(["chat"])
        def collect(aid):
            status = self.get("/login/status").json
            self.assertEqual((status["state"], status["task"], status["busy"]), ("success", "sync", True))
            self.assertEqual(self.post("/sync").status_code, 409)
            raise RuntimeError("upstream failed")
        self.workers["sync"].side_effect = collect
        self.finish()
        self.workers["sync"].assert_called_once_with(self.aid)
        self.assertTrue(self.account()["logged_in"])
        self.assertIn("手动同步", self.account()["runtime"]["last_result"])
        self.workers["send"].assert_not_called()

    def test_cancelled_login_never_syncs(self):
        self.post("/login/start")
        self.post("/login/cancel")
        self.finish()
        self.workers["sync"].assert_not_called()

    def plan(self, name="晨间", selected="甲", when="08:00", enabled=True):
        return dict(name=name, selected=[selected], send_time=when, random_minutes=0,
                    enabled=enabled, messages=[name + "样例"])

    def test_task_crud_is_independent_with_stale_edit_protection(self):
        self.seed(friends=[dict(name="甲"), dict(name="乙")], logged_in=True)
        first = self.post("/tasks", **self.plan())
        self.assertEqual(first.status_code, 201)
        a = first.json["tasks"][0]
        b = self.post("/tasks", **self.plan("晚间", "乙", "20:00", False)).json["tasks"][1]
        path = self.path + "/tasks/" + a["id"]
        edit = self.client.put(path, headers=self.headers, json=dict(a, messages=["新文案"], enabled=False))
        self.assertEqual(edit.status_code, 200)
        self.assertEqual(edit.json["tasks"][1], b)
        self.assertEqual(self.client.put(path, headers=self.headers, json=a).status_code, 409)
        self.assertEqual(self.client.delete(path, headers=self.headers, json=a).status_code, 409)
        self.assertEqual(self.post("/friends", selected=["甲"]).status_code, 409)
        self.assertEqual(self.post("/settings", enabled=True).status_code, 409)
        self.assertEqual(self.post("/run", dry_run=True).status_code, 409)
        updated = edit.json["tasks"][0]
        self.assertEqual(self.client.delete(path, headers=self.headers, json=updated).status_code, 200)
        self.assertEqual(self.account()["tasks"], [b])
        self.thread.assert_not_called()

    def test_task_validation_and_confirmation_are_per_task(self):
        self.seed(friends=[dict(name="甲"), dict(name="乙"), dict(name="丙", stale=True),
                           dict(name="丁", ambiguous=True)], logged_in=True)
        for bad in (dict(name=""), dict(selected=[]), dict(selected=["丙"]), dict(selected=["丁"]),
                    dict(selected=["甲", "甲"]), dict(selected=["未绑定"]), dict(enabled=1),
                    dict(messages=[""]), dict(messages=["一\n二"]), dict(send_time="24:00"),
                    dict(random_minutes=-1), dict(random_minutes=False)):
            with self.subTest(bad=bad):
                self.assertEqual(self.post("/tasks", **dict(self.plan(), **bad)).status_code, 400)
        t = self.post("/tasks", **self.plan()).json["tasks"][0]
        run = "/tasks/" + t["id"] + "/run"
        for bad in (dict(dry_run=False),dict(dry_run=False, confirmed=["乙"]),
                    dict(dry_run=False, confirmed=["甲","乙"]),dict(dry_run=1)):
            self.assertIn(self.post(run, revision=t["revision"], **bad).status_code, (400,409))
        self.assertEqual(self.post(run, dry_run=False, revision="old", confirmed=["甲"]).status_code, 409)
        self.thread.assert_not_called()
        self.assertEqual(self.post(run, dry_run=True, revision=t["revision"]).status_code, 202)
        self.assertEqual(self.post("/tasks", **self.plan()).status_code, 409)
        self.finish()
        self.workers["send"].assert_called_once_with(self.aid, True, t["id"])

    def test_simultaneous_tasks_are_reserved_once_and_use_their_own_people(self):
        self.seed(friends=[dict(name="甲"),dict(name="乙")], logged_in=True)
        a = self.post("/tasks", **self.plan()).json["tasks"][0]
        b = self.post("/tasks", **self.plan("另一组", "乙")).json["tasks"][1]
        self.post("/tasks", **self.plan("暂停", enabled=False))
        self.post("/tasks", **self.plan("晚安", when="22:00"))
        now = datetime.datetime(2030,4,5,8,0,30)
        actions = []
        def record(aid, dry, tid):
            current = self.account()
            task = self.server.plans.find(current, tid)
            actions.append((tid, self.server.plans.recipients(current, task), task["messages"]))
        self.workers["send"].side_effect = record
        self.server.schedule_once(now)
        self.finish()
        self.server.schedule_once(now)
        self.thread.assert_called_once()
        self.assertEqual(actions, [(a["id"],["甲"],["晨间样例"]), (b["id"],["乙"],["另一组样例"])])
        self.assertEqual([t.get("last_scheduled") for t in self.account()["tasks"]],
                         ["2030-04-05", "2030-04-05", None, None])

    def test_migration_retains_date_and_cannot_resurrect_deleted_legacy_task(self):
        self.seed(friends=[dict(name="甲",selected=True)], enabled=True, logged_in=True,
                  messages=["old"], send_time="08:00", random_minutes=5, offset=2,
                  offset_date="2030-04-05", last_scheduled="2030-04-05")
        self.server.initialize()
        self.server.initialize()
        legacy, = self.account()["tasks"]
        self.assertEqual(legacy["selected"], ["甲"])
        self.assertEqual((legacy["offset"], legacy["messages"]), (2, ["old"]))
        self.server.schedule_once(datetime.datetime(2030,4,5,8,2,1))
        self.thread.assert_not_called()
        path = self.path + "/tasks/" + legacy["id"]
        self.assertEqual(self.client.delete(path, headers=self.headers, json=legacy).status_code, 200)
        self.server.initialize()
        self.assertEqual(self.account()["tasks"], [])
        self.server.schedule_once(datetime.datetime(2030,4,6,8,2,1))
        self.thread.assert_not_called()

    def test_next_time_slot_queues_while_a_scheduled_task_is_running(self):
        self.seed(friends=[dict(name="甲"),dict(name="乙")], logged_in=True)
        a = self.post("/tasks", **self.plan()).json["tasks"][0]
        b = self.post("/tasks", **self.plan("第二组", "乙", "08:01")).json["tasks"][1]
        now = datetime.datetime(2030,4,5,8,0,30)
        recorded = []
        def record(aid, dry, tid):
            recorded.append(tid)
            self.server.schedule_once(now + datetime.timedelta(minutes=1))
        self.workers["send"].side_effect = record
        self.server.schedule_once(now)
        self.finish()
        self.assertEqual(recorded,[a["id"],b["id"]])
        self.thread.assert_called_once()
        self.assertEqual(self.server.scheduled_batches,{})

    def test_sync_preserves_task_membership_and_pauses_ambiguous_recipients(self):
        self.seed(friends=[dict(name="甲"),dict(name="乙")],logged_in=True)
        self.post("/tasks", **self.plan())
        self.post("/tasks", **self.plan("另一组","乙"))
        self.workers["sync"].side_effect = self.sync_flow
        self.patch(patch.object(self.server,"chat_page"))
        self.patch(patch.object(self.server,"check_logged_in",return_value=True))
        self.patch(patch.object(self.server,"collect_contacts",return_value=[dict(name="乙",ambiguous=True)]))
        self.post("/sync")
        self.finish()
        a = self.account()
        t1,t2 = a["tasks"]
        self.assertEqual(t1["selected"],["甲"])
        self.assertEqual(self.server.plans.recipients(a,t1),[])
        self.assertEqual(t2["selected"],[])
        self.assertFalse(t2["enabled"])

    def prepare_login(self, states):
        self.workers["login"].side_effect = self.login_flow
        self.patch(patch.object(self.server, "chat_page"))
        self.patch(patch.object(self.server, "visit_chat"))
        self.patch(patch.object(self.server, "screen", side_effect=states))
        self.capture = self.patch(patch.object(self.server, "capture_panel", return_value=None))
        self.choice = self.patch(patch.object(self.server, "verification_option", return_value=False))
        self.detail = self.patch(patch.object(self.server, "verification_status", return_value="method_label"))
        self.check = self.patch(patch.object(self.server, "_confirm_chat", return_value=False))
        self.assertEqual(self.post("/login/start").status_code, 202)
        return self.server.stop_events[self.aid]

    def test_manual_check_requires_confirmation_and_waits_for_rendered_chat(self):
        self.assertEqual(self.post("/login/check").status_code, 409)
        event = self.prepare_login(["confirm", "confirm", "chat"])
        self.check.return_value = True
        results = []

        def clicked(_):
            results.append(self.post("/login/check").status_code)
            results.append(self.post("/login/check").status_code)

        with patch.object(event, "wait", side_effect=clicked):
            self.finish()
        self.assertEqual(results, [200, 409])
        self.assertTrue(self.account()["logged_in"])
        self.check.assert_called_once()
        self.assertEqual(self.post("/login/check").status_code, 409)

    def test_verification_choice_needs_a_click_then_a_new_preview(self):
        event = self.prepare_login(["login", "verify", "verify", "verify", "chat"])
        self.choice.return_value = True
        self.capture.side_effect = [b"first", None, b"second"]
        observed = []

        def step(_):
            state = self.get("/login/status").json
            observed.append((state["state"], state["can_verify"], bool(state["version"])))
            if state["can_verify"]:
                self.assertEqual(self.post("/login/verify").status_code, 200)
            else:
                self.assertEqual(self.post("/login/verify").status_code, 409)

        with patch.object(self.server.time, "monotonic", side_effect=range(100, 220)), \
             patch.object(event, "wait", side_effect=step):
            self.finish()
        self.assertEqual(observed, [("waiting", False, True), ("verify", True, False),
                                    ("verify", False, False), ("verify", False, True)])
        self.assertEqual(self.choice.call_count, 2)
        self.assertTrue(self.choice.call_args.kwargs["choose"])
        self.assertTrue(self.account()["logged_in"])
        self.assertNotIn(self.aid, self.server.panels)

    def test_missing_panel_never_blocks_detection_with_an_automatic_chat_check(self):
        event = self.prepare_login(["verify"] * 7)
        with patch.object(self.server.time, "monotonic", side_effect=[0, 0, 8, 9, 10, 36]), \
             patch.object(event, "wait", return_value=False):
            self.finish()
        self.check.assert_not_called()
        state = self.get("/login/status").json
        self.assertEqual(state["state"], "error")
        self.assertIn("验证画面", state["msg"])
        self.assertFalse(state["busy"])
        self.assertFalse(self.account()["logged_in"])
        self.assertNotIn(self.aid, self.server.panels)

    def test_slow_secondary_code_never_reoffers_choice_or_interrupts_loading(self):
        # A user spends eight seconds on the first prompt. The label remains
        # visible for another six seconds while a child frame is being mounted.
        event = self.prepare_login(["verify", "verify", "verify", "", "verify", "verify", "chat"])
        # The background label remains but cannot be selected during loading.
        self.choice.side_effect = [True, True] + [False] * 8
        self.capture.side_effect = [None, None, None, None, b"late-preview"]
        now = [0]
        observations = []

        def poll(_):
            status = self.get("/login/status").json
            observations.append((status.get("verify_step"), bool(status["version"])))
            if len(observations) == 1:
                self.assertEqual(self.post("/login/verify").status_code, 200)
                now[0] += 8
            else:
                self.assertEqual(self.post("/login/verify").status_code, 409)
                if not status["version"]:
                    self.assertEqual(self.post("/login/check").status_code, 409)
                now[0] += 2

        with patch.object(self.server.time, "monotonic", side_effect=lambda: now[0]), \
             patch.object(event, "wait", side_effect=poll):
            self.finish()
        self.check.assert_not_called()
        self.assertEqual(observations, [("choose", False)] + [("opening", False)] * 4 + [("scan", True)])
        self.assertTrue(self.account()["logged_in"])

    def test_redirect_after_verify_does_not_ask_for_another_scan(self):
        event = self.prepare_login(["verify", "", "chat"])
        self.choice.return_value = True
        statuses = []
        with patch.object(event, "wait", side_effect=lambda _: statuses.append(self.get("/login/status").json["state"])):
            self.finish()
        self.assertEqual(statuses, ["verify", "checking"])
        self.assertFalse(self.choice.call_args.kwargs.get("choose"))
        self.assertTrue(self.account()["logged_in"])

    def test_face_scan_returning_to_old_login_rechecks_fresh_chat(self):
        # The original login modal becomes visible after the face dialog closes.
        # Its QR is already spent, and it may show as expired while login settles.
        event = self.prepare_login(["login", "verify", "login", "expired", "expired"])
        self.capture.side_effect = [b"initial", b"face", b"stale"]
        self.check.return_value = True
        click = self.patch(patch.object(self.server, "click_label"))
        now = [0]
        seen = []
        old_codes = []

        def poll(_):
            status = self.get("/login/status").json
            seen.append((status["state"], bool(status["version"])))
            if status["version"]:
                old_codes.append("/qr.png?v=" + status["version"])
            if len(seen) == 3:
                self.assertEqual(status["verify_step"], "result")
                self.assertIn("无需再次扫码", status["msg"])
                for path in old_codes:
                    self.assertEqual(self.get(path).status_code, 404)
                self.assertEqual(self.post("/login/verify").status_code, 409)
                self.assertEqual(self.post("/login/check").status_code, 409)
            now[0] += 3

        with patch.object(self.server.time, "monotonic", side_effect=lambda: now[0]), \
             patch.object(event, "wait", side_effect=poll):
            self.finish()
        self.assertEqual(seen, [("waiting", True), ("verify", True), ("checking", False)])
        self.check.assert_called_once()
        click.assert_not_called()
        self.assertEqual(self.capture.call_count, 2)
        self.assertEqual(self.get("/login/status").json["state"], "success")
        self.assertTrue(self.account()["logged_in"])

    def test_result_survives_redirect_and_a_delayed_login(self):
        event = self.prepare_login(["verify", "approved", "", "login", "expired", "login", "login"])
        self.capture.return_value = b"face"
        self.check.side_effect = [False, True]
        now = [0]
        seen = []

        def poll(_):
            status = self.get("/login/status").json
            seen.append((status["state"], bool(status["version"])))
            now[0] += 4

        with patch.object(self.server.time, "monotonic", side_effect=lambda: now[0]), \
             patch.object(event, "wait", side_effect=poll):
            self.finish()
        self.assertEqual(seen[0], ("verify", True))
        self.assertEqual(set(seen[1:]), {("checking", False)})
        self.assertEqual(self.check.call_count, 2)
        self.capture.assert_called_once()
        self.assertTrue(self.account()["logged_in"])

    def test_expired_after_verification_cannot_succeed_without_confirmation(self):
        event = self.prepare_login(["verify"] + ["expired", "login", "confirm", ""] * 18)
        self.capture.return_value = b"face"
        click = self.patch(patch.object(self.server, "click_label"))
        now = [0]
        with patch.object(self.server.time, "monotonic", side_effect=lambda: now[0]), \
             patch.object(event, "wait", side_effect=lambda _: now.__setitem__(0, now[0] + 3)):
            self.finish()
        self.assertEqual(self.check.call_count, 3)
        self.assertLess(now[0], 60)
        self.capture.assert_called_once()
        click.assert_not_called()
        result = self.get("/login/status").json
        self.assertEqual((result["state"], result["busy"], result["version"]), ("error", False, ""))
        self.assertIn("重试", result["msg"])
        self.assertFalse(self.account()["logged_in"])

    def test_rejected_verification_is_not_overridden_by_chat_check(self):
        event = self.prepare_login(["verify", "login", "login", "failed", "failed"])
        self.capture.return_value = b"face"
        self.check.return_value = True
        now = [0]
        with patch.object(self.server.time, "monotonic", side_effect=lambda: now[0]), \
             patch.object(event, "wait", side_effect=lambda _: now.__setitem__(0, now[0] + 3)):
            self.finish()
        self.check.assert_called_once()
        self.assertFalse(self.account()["logged_in"])
        self.assertEqual(self.get("/login/status").json["state"], "error")
        self.assertNotIn(self.aid, self.server.panels)

    def test_empty_chat_shell_and_cancellation_do_not_finish_login(self):
        event = self.prepare_login(["verify", "chat", "login"])
        self.capture.return_value = b"face"
        self.patch(patch.object(self.server, "_chat_ready", return_value=False))
        now = [0]
        seen = []

        def poll(_):
            seen.append(self.get("/login/status").json["verify_step"])
            now[0] += 3

        def cancel(*_):
            self.post("/login/cancel")
            return True

        self.check.side_effect = cancel
        with patch.object(self.server.time, "monotonic", side_effect=lambda: now[0]), \
             patch.object(event, "wait", side_effect=poll):
            self.finish()
        self.assertEqual(seen, ["scan", "result"])
        self.assertEqual(self.get("/login/status").json["state"], "cancelled")
        self.assertFalse(self.account()["logged_in"])
        self.assertNotIn(self.aid, self.server.panels)

    def test_initial_code_can_still_refresh_before_any_verification(self):
        event = self.prepare_login(["login", "expired", "login", "chat"])
        self.capture.side_effect = [b"one", b"two"]
        click = self.patch(patch.object(self.server, "click_label", return_value=True))
        now = [0]
        images = []

        def poll(_):
            version = self.get("/login/status").json["version"]
            images.append(self.get("/qr.png?v=" + version).data if version else None)
            now[0] += 3

        with patch.object(self.server.time, "monotonic", side_effect=lambda: now[0]), \
             patch.object(event, "wait", side_effect=poll):
            self.finish()
        self.assertEqual(images, [b"one", None, b"two"])
        click.assert_called_once()
        self.check.assert_not_called()

    def test_loading_deadline_is_not_reset_by_persistent_method_text(self):
        event = self.prepare_login(["verify"] * 6)
        self.choice.side_effect = lambda page, **kw: not kw.get("next_step")
        now = [0]
        times = iter([9, 14, 25, 55])
        observed = []

        def poll(_):
            status = self.get("/login/status").json
            observed.append(status["verify_step"])
            if len(observed) == 1:
                self.assertEqual(self.post("/login/verify").status_code, 200)
                self.assertEqual(self.get("/login/status").json["verify_step"], "opening")
            now[0] = next(times)

        with patch.object(self.server.time, "monotonic", side_effect=lambda: now[0]), \
             patch.object(event, "wait", side_effect=poll):
            self.finish()
        self.assertEqual(observed, ["choose", "opening", "retry", "retry"])
        self.assertEqual(self.get("/login/status").json["state"], "error")
        self.assertFalse(self.account()["logged_in"])
        self.check.assert_not_called()

    def test_idle_picker_offers_early_retry_and_late_code_still_arrives(self):
        event = self.prepare_login(["verify"] * 5 + ["chat"])
        self.choice.side_effect = lambda page, **kw: not kw.get("next_step")
        self.capture.side_effect = [None, None, None, b"late"]
        now = [0]
        times = iter([1, 2, 5, 7, 9])
        seen = []

        def poll(_):
            status = self.get("/login/status").json
            seen.append(status["verify_step"])
            if len(seen) == 1:
                self.assertEqual(self.post("/login/verify").status_code, 200)
            now[0] = next(times)

        with patch.object(self.server.time, "monotonic", side_effect=lambda: now[0]), \
             patch.object(event, "wait", side_effect=poll):
            self.finish()
        self.assertEqual(seen, ["choose", "opening", "opening", "retry", "scan"])
        self.assertEqual(sum(bool(c.kwargs.get("choose")) for c in self.choice.call_args_list), 1)
        self.check.assert_not_called()

    def test_replaced_first_image_is_revoked_during_handoff(self):
        event = self.prepare_login(["login", "login", "confirm", "login", "verify", "chat"])
        self.capture.side_effect = [b"original", None, b"second"]
        now = [0]
        seen = []

        def poll(_):
            status = self.get("/login/status").json
            seen.append((status["state"], status["version"]))
            if len(seen) > 1:
                self.assertEqual(self.get("/qr.png?v=" + seen[0][1]).status_code, 404)
            now[0] += 1

        with patch.object(self.server.time, "monotonic", side_effect=lambda: now[0]), \
             patch.object(event, "wait", side_effect=poll):
            self.finish()
        self.assertEqual([s for s, _ in seen], ["waiting", "confirm", "confirm", "confirm", "verify"])
        self.assertEqual([bool(v) for _, v in seen], [True, False, False, False, True])
        self.assertTrue(self.account()["logged_in"])

    def test_restart_is_conditional_on_the_current_waiting_step(self):
        self.post("/login/start")
        self.server._publish(self.aid, "verify", "waiting", step="retry")
        old = self.get("/login/status").json["revision"]
        self.server._publish(self.aid, "verify", "next", step="next")
        for rev in [old, self.get("/login/status").json["revision"]]:
            self.assertEqual(self.post("/login/cancel", revision=rev).status_code, 409)
        self.server._publish(self.aid, "verify", "scan", step="scan", image=b"fake")
        rev = self.get("/login/status").json["revision"]
        self.assertEqual(self.post("/login/cancel", revision=rev).status_code, 409)
        self.assertFalse(self.server.stop_events[self.aid].is_set())
        self.server._publish(self.aid, "verify", "missing", step="missing")
        rev = self.get("/login/status").json["revision"]
        self.assertEqual(self.post("/login/cancel", revision=rev).status_code, 200)
        self.assertTrue(self.server.stop_events[self.aid].is_set())
        self.finish()

    def test_delayed_picker_cannot_overwrite_a_pending_action(self):
        self.post("/login/start")
        self.server._publish(self.aid, "verify", "choose", step="choose")
        self.assertEqual(self.post("/login/verify").status_code, 200)
        self.server._publish(self.aid, "verify", "stale", step="retry")
        status = self.get("/login/status").json
        self.assertEqual(status["verify_step"], "opening")
        self.assertFalse(status["can_verify"])
        self.finish()

    def test_visible_method_text_does_not_override_other_verification_states(self):
        self.post("/login/start")
        with patch.object(self.server, "verification_option", return_value=True):
            for signal, expected in [("load_error", "unavailable"), ("phone_notice", "notice"),
                                     ("busy", "opening"), ("step_visible", "missing"),
                                     ("scan_hint", "missing"), ("frame_visible", "opening")]:
                with self.subTest(signal=signal), patch.object(self.server, "verification_status", return_value=signal):
                    self.server._waiting_for_verification(self.aid, None, 6, False, True)
                    status = self.get("/login/status").json
                    self.assertFalse(status["can_verify"])
                    self.assertEqual(status["verify_step"], expected)
                    self.assertNotIn("verification_detail", self.account()["runtime"])
        self.finish()

    def test_next_requires_explicit_action_and_cannot_be_replayed(self):
        event = self.prepare_login(["verify"] * 5 + ["chat"])
        self.choice.return_value = True
        self.capture.side_effect = [None, None, b"second"]
        seen = []

        def poll(_):
            status = self.get("/login/status").json
            seen.append(status["verify_step"])
            if seen[-1] == "choose":
                self.assertEqual(self.post("/login/next").status_code, 409)
                self.assertEqual(self.post("/login/verify").status_code, 200)
            elif seen[-1] == "next":
                self.assertEqual(self.post("/login/verify").status_code, 409)
                self.assertEqual(self.post("/login/next").status_code, 200)
            self.assertEqual(self.post("/login/next").status_code, 409)

        with patch.object(self.server.time, "monotonic", side_effect=range(100, 220)), \
             patch.object(event, "wait", side_effect=poll):
            self.finish()
        self.assertEqual(seen, ["choose", "opening", "next", "opening", "scan"])
        self.assertEqual([c.kwargs["next_step"] for c in self.choice.call_args_list
                          if c.kwargs.get("choose")], [False, True])
        self.assertTrue(self.account()["logged_in"])

    def test_invalid_settings_do_not_modify_existing_values(self):
        before = self.account()
        for values in (dict(send_time="24:00"), dict(send_time="11:60"), dict(enabled=1),
                       dict(random_minutes=-1), dict(random_minutes=181), dict(random_minutes=False),
                       dict(messages=[]), dict(messages=[" "]), dict(messages=["x" * 501]),
                       dict(messages=["x"] * 81), dict(label="bad\nlabel")):
            with self.subTest(values=values):
                self.assertEqual(self.post("/settings", **values).status_code, 400)
                self.assertEqual(self.account(), before)
        self.seed(offset_date="2030-01-01")
        settings = dict(send_time="23:59", random_minutes=0, enabled=True, messages=["测试"])
        self.assertEqual(self.post("/settings", **settings).status_code, 200)
        self.assertNotIn("offset_date", self.server.load_cfg()["accounts"][0])
        saved = self.account()
        for field, value in settings.items():
            self.assertEqual(saved[field], value)

    def test_friend_selection_preserves_valid_choices_on_conflict(self):
        self.seed(friends=[dict(name="可选"), dict(name="同名", ambiguous=True),
                           dict(name="未同步", stale=True), dict(name="曾选择", stale=True, selected=True)])
        self.assertEqual(self.post("/friends", selected=["可选", "曾选择"]).status_code, 200)
        self.assertEqual(self.post("/friends", selected=["可选", 2]).status_code, 400)
        for invalid in ("同名", "不存在", "未同步"):
            self.assertEqual(self.post("/friends", selected=[invalid]).status_code, 409)
        self.assertEqual([f["selected"] for f in self.account()["friends"]], [True, False, False, True])
        self.assertEqual(self.post("/friends", selected=[]).status_code, 200)
        self.assertFalse(any(f["selected"] for f in self.account()["friends"]))

    def test_elapsed_time_is_available_only_during_execution(self):
        self.seed(friends=[dict(name="甲")], logged_in=True)
        task = self.post("/tasks", **self.plan()).json["tasks"][0]
        with patch.object(self.server.time, "monotonic", return_value=10):
            self.assertEqual(self.post("/tasks/" + task["id"] + "/run",
                                       dry_run=True, revision=task["revision"]).status_code, 202)
        with patch.object(self.server.time, "monotonic", return_value=12.75):
            self.assertEqual(self.get("/login/status").json["elapsed_ms"], 2750)
            status = self.account()["runtime"]
            self.assertEqual(status["elapsed_ms"], 2750)
            self.assertNotIn("execution_started", status)
        self.finish()
        self.assertNotIn("elapsed_ms", self.get("/login/status").json)
        self.assertNotIn("elapsed_ms", self.account()["runtime"])

    def test_manual_job_requires_login_current_selection_and_explicit_confirmation(self):
        self.assertEqual(self.post("/run", dry_run=True).status_code, 400)
        self.seed(friends=[dict(name="A", selected=True), dict(name="B", stale=True, selected=True),
                           dict(name="C", ambiguous=True, selected=True), dict(name="D", selected=True)])
        self.assertEqual(self.post("/run", dry_run=True).status_code, 400)
        self.seed(logged_in=True)
        for value in (0, None, "false"):
            self.assertEqual(self.post("/run", dry_run=value).status_code, 400)
        for confirmed in (None, [], ["A"], ["A", "B", "D"], ["A", "C", "D"]):
            self.assertEqual(self.post("/run", dry_run=False, confirmed=confirmed).status_code, 409)
        self.thread.assert_not_called()
        self.assertEqual(self.post("/run", dry_run=True).status_code, 202)
        self.assertEqual(self.get("/login/status").json["task"], "dry")
        self.assertEqual(self.post("/run", dry_run=False, confirmed=["A", "D"]).status_code, 409)
        self.finish()
        self.assertEqual(self.post("/run", dry_run=False, confirmed=["A", "D"]).status_code, 202)
        self.assertEqual(self.get("/login/status").json["task"], "send")
        self.finish()
        self.assertEqual(self.workers["send"].call_count, 2)
