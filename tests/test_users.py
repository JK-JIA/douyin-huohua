"""End-to-end console requests against a temporary directory and synthetic users."""
import datetime
import os
import secrets
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch


class UserTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.apply(patch.dict(os.environ, DATA_DIR=tmp.name, PORT="8800",
                              ADMIN_TOKEN="obsolete-test-value"))
        from app import server
        self.server = server
        self.apply(patch.multiple(server, DATA=tmp.name, CFG_PATH=str(self.root / "accounts.json"),
                                  runtime={}, panels={}, stop_events={}, account_locks={}, preparations={}))
        self.apply(patch.dict(server.app.config, TESTING=True))
        self.apply(patch.object(server, "sync_playwright", side_effect=AssertionError("No browser")))
        self.thread = self.apply(patch.object(server.threading, "Thread"))
        self.password = secrets.token_urlsafe(18)

    def apply(self, change):
        value = change.start()
        self.addCleanup(change.stop)
        return value

    def invite(self):
        if not hasattr(self, "admin"):
            self.admin, self.admin_headers = self.sign_in("jack")
        result = self.admin.post("/api/auth/invites", headers=self.admin_headers, json={})
        self.assertEqual(result.status_code, 201)
        return result.json["code"]

    def sign_in(self, username, password=None, *, register=False):
        client = self.server.app.test_client()
        path = "/api/auth/" + ("register" if register else "login")
        fields = {"username": username, "password": password or self.password}
        if register:
            fields["invite_code"] = self.invite()
        result = client.post(path, json=fields)
        self.assertIn(result.status_code, (200, 201), result.json)
        self.assertEqual(result.json["user"]["username"].casefold(), username.casefold())
        self.assertIs(result.json["user"]["is_admin"], username.casefold() == "jack")
        self.assertTrue(result.json["csrf"])
        self.assertIn("HttpOnly", result.headers["Set-Cookie"])
        self.assertIn("SameSite=", result.headers["Set-Cookie"])
        self.assertEqual(result.headers["Cache-Control"], "no-store")
        self.assertNotIn("password", result.json["user"])
        self.assertNotIn("password_hash", result.json["user"])
        self.assertEqual(client.get("/api/auth/me").json["user"], result.json["user"])
        return client, {"X-CSRF-Token": result.json["csrf"]}

    def assert_no_plaintext(self, *values):
        for path in self.root.rglob("*"):
            if path.is_file():
                data = path.read_bytes()
                for value in values:
                    self.assertNotIn(value.encode(), data, path.name)

    def test_registration_validation_and_unique_names(self):
        self.server.initialize(initial_password=self.password)
        guest = self.server.app.test_client()
        self.assertEqual(guest.get("/api/auth/me").status_code, 401)
        self.assertEqual(guest.get("/api/accounts", headers={"X-Token": "obsolete-test-value"}).status_code, 401)
        code = self.invite()
        for username, password in [("aa", self.password), ("bad name", self.password),
                                   ("n" * 33, self.password), ("tester", "short"),
                                   ("tester", "x" * 129)]:
            invalid = guest.post("/api/auth/register", json={"username": username, "password": password,
                                                              "invite_code": code})
            self.assertEqual(invalid.status_code, 400)
        client, _ = self.sign_in("测试.Ab-c_7", register=True)
        self.assertEqual(client.get("/api/accounts").json["accounts"], [])
        duplicate = guest.post("/api/auth/register", json={"username": "测试.AB-c_7", "password": self.password,
                                                           "invite_code": code})
        self.assertEqual(duplicate.status_code, 409)
        self.assertEqual(guest.get("/api/auth/me").status_code, 401)
        self.assert_no_plaintext(self.password)

    def test_identical_passwords_have_independent_salts(self):
        self.server.initialize(initial_password=self.password)
        self.sign_in("first", register=True)
        self.sign_in("second", register=True)
        with self.server.identity.connect(self.server.app.config["IDENTITY_DB"]) as db:
            hashes = [r[0] for r in db.execute("SELECT password_hash FROM users")]
        self.assertEqual(len(hashes), 3)
        self.assertEqual(len(set(hashes)), 3)
        for encoded in hashes:
            self.assertTrue(encoded.startswith("scrypt:"))
            self.assertTrue(self.server.identity.check_password_hash(encoded, self.password))

    def test_csrf_logout_and_expiry(self):
        self.server.initialize(initial_password=self.password)
        client, headers = self.sign_in("Tester", register=True)
        self.assertEqual(client.post("/api/accounts", json={"label": "sample"}).status_code, 403)
        self.assertEqual(client.post("/api/auth/logout", json={}).status_code, 403)
        self.assertEqual(client.get("/api/accounts").json["accounts"], [])
        self.assertEqual(client.post("/api/auth/logout", json={}, headers=headers).status_code, 200)
        self.assertEqual(client.get("/api/auth/me").status_code, 401)
        self.assertEqual(client.get("/api/accounts").status_code, 401)
        second, _ = self.sign_in("tester")
        with patch("time.time", return_value=time.time() + 365 * 86400):
            self.assertEqual(second.get("/api/auth/me").status_code, 401)
            self.assertEqual(second.get("/api/accounts").status_code, 401)

    def test_password_change_keeps_data_and_expires_other_sessions(self):
        self.server.initialize(initial_password=self.password)
        client, headers = self.sign_in("rain", register=True)
        other, _ = self.sign_in("rain")
        own = client.post("/api/accounts", headers=headers, json={"label": "my account"}).json["id"]
        new = secrets.token_urlsafe(21)
        data = {"current_password": "not-current", "new_password": new}
        self.assertEqual(client.post("/api/auth/password", json=data, headers=headers).status_code, 400)
        self.assertEqual(other.get("/api/auth/me").status_code, 200)
        data["current_password"] = self.password
        result = client.post("/api/auth/password", json=data, headers=headers)
        self.assertEqual(result.status_code, 200)
        self.assertNotEqual(result.json["csrf"], headers["X-CSRF-Token"])
        self.assertEqual(client.get("/api/accounts").json["accounts"][0]["id"], own)
        self.assertEqual(other.get("/api/auth/me").status_code, 401)
        guest = self.server.app.test_client()
        old = guest.post("/api/auth/login", json={"username": "rain", "password": self.password})
        self.assertEqual(old.status_code, 401)
        fresh, _ = self.sign_in("rain", new)
        self.assertEqual(fresh.get("/api/accounts").json["accounts"][0]["id"], own)
        self.assert_no_plaintext(self.password, new)

    def test_login_in_another_tab_requires_a_new_form_token(self):
        self.server.initialize(initial_password=self.password)
        client, previous = self.sign_in("first", register=True)
        self.sign_in("second", register=True)
        login = client.post("/api/auth/login", json={"username": "second", "password": self.password})
        self.assertEqual(login.status_code, 200)
        self.assertEqual(client.get("/api/accounts", headers=previous).status_code, 403)
        stale = client.post("/api/accounts", headers=previous, json={"label": "unsaved draft"})
        self.assertEqual(stale.status_code, 403)
        self.assertEqual(client.get("/api/accounts").json["accounts"], [])

    def test_interrupted_migration_can_resume_without_reassigning_the_owner(self):
        original = {"accounts": [{"id": "aabbccdd", "label": "legacy", "friends": []}]}
        self.server.save_cfg(original)
        with patch.object(self.server, "save_cfg", side_effect=OSError("interrupted")):
            with self.assertRaises(OSError):
                self.server.initialize(initial_password=self.password)
        self.assertEqual(self.server.load_cfg(), original)
        self.server.initialize()
        jack, _ = self.sign_in("jack")
        self.assertEqual(jack.get("/api/accounts").json["accounts"][0]["id"], "aabbccdd")
        self.thread.assert_not_called()

    def test_legacy_migration_preserves_profiles_and_new_users_stay_separate(self):
        legacy = [
            dict(id="a0123456", label="first", nickname="old-a", logged_in=True, enabled=True,
                 send_time="18:45", random_minutes=12, messages=["first-message"],
                 friends=[dict(name="first-friend", selected=True, spark_days=5)]),
            dict(id="b0123456", label="second", nickname="old-b", logged_in=False, enabled=False,
                 send_time="21:15", random_minutes=2, messages=["second-message"], friends=[]),
        ]
        self.server.save_cfg({"accounts": legacy})
        directory = self.root / "accounts" / legacy[0]["id"]
        (directory / "profile").mkdir(parents=True)
        (directory / "profile" / "sample.txt").write_text("synthetic profile")
        (directory / "log.txt").write_text("a legacy log\n", encoding="utf-8")
        self.server.initialize(initial_password=self.password)
        jack, _ = self.sign_in("jack")
        items = jack.get("/api/accounts").json["accounts"]
        self.assertEqual(len(items), 2)
        for old, item in zip(legacy, items):
            self.assertEqual({k: item[k] for k in old}, old)
        self.assertEqual((directory / "profile" / "sample.txt").read_text(), "synthetic profile")
        self.assertIn("a legacy log", jack.get("/api/accounts/a0123456/logs").json["logs"])
        second, headers = self.sign_in("new-user", register=True)
        self.assertEqual(second.get("/api/accounts").json["accounts"], [])
        created = second.post("/api/accounts", headers=headers, json={"label": "mine"}).json["id"]
        before = self.server.load_cfg()
        owners = [a["owner_id"] for a in before["accounts"]]
        self.assertEqual(owners[0], owners[1])
        self.assertNotEqual(owners[0], owners[2])
        self.server.initialize()
        self.assertEqual(self.server.load_cfg(), before)
        jack, _ = self.sign_in("jack")
        second, _ = self.sign_in("new-user")
        self.assertEqual([a["id"] for a in jack.get("/api/accounts").json["accounts"]],
                         [a["id"] for a in legacy])
        self.assertEqual([a["id"] for a in second.get("/api/accounts").json["accounts"]], [created])
        self.assert_no_plaintext(self.password)
        self.thread.assert_not_called()

    def test_only_owner_can_manage_their_account_and_its_resources(self):
        self.server.initialize(initial_password=self.password)
        owner, headers = self.sign_in("alpha", register=True)
        other, other_headers = self.sign_in("beta", register=True)
        aid = owner.post("/api/accounts", headers=headers, json={"label": "private-label"}).json["id"]
        path = "/api/accounts/" + aid
        self.assertEqual(other.get("/api/accounts").json["accounts"], [])
        key = "b" * 32
        avatar = b"\xff\xd8\xff" + b"synthetic-avatar"
        folder = Path(self.server.acct_dir(aid)) / "avatars"
        folder.mkdir(exist_ok=True)
        (folder / key).write_bytes(avatar)
        self.server.alog(aid, "owner-log")
        self.assertIn("owner-log", owner.get(path + "/logs").json["logs"])
        self.assertEqual(owner.get(path + "/avatars/" + key).data, avatar)
        self.assertEqual(owner.post(path + "/login/start", headers=headers, json={}).status_code, 202)
        self.server.preview(aid, b"synthetic-preview")
        version = owner.get(path + "/login/status").json["version"]
        qr = "/qr.png?v=" + version
        self.assertEqual(owner.get(path + qr).data, b"synthetic-preview")
        original = self.server.load_cfg()
        for suffix in ("/logs", "/login/status", "/login/status?preview=1", qr, "/avatars/" + key):
            with self.subTest(resource=suffix):
                self.assertEqual(other.get(path + suffix).status_code, 404)
        for suffix, payload in (("/settings", {"messages": ["sample"], "send_time": "21:55"}),
                                ("/friends", {"selected": []}), ("/login/start", {}),
                                ("/login/check", {}), ("/login/verify", {}), ("/login/next", {}),
                                ("/login/cancel", {}), ("/sync", {}), ("/run", {"dry_run": True})):
            with self.subTest(action=suffix):
                res = other.post(path + suffix, headers=other_headers, json=payload)
                self.assertEqual(res.status_code, 404)
        self.assertEqual(other.delete(path, headers=other_headers).status_code, 404)
        self.assertEqual(other.get("/api/accounts").json["accounts"], [])
        self.assertEqual(self.server.load_cfg(), original)
        self.assertFalse(self.server.stop_events[aid].is_set())
        self.assertEqual(owner.get(path + qr).data, b"synthetic-preview")
        self.thread.assert_called_once()

    def test_binding_requires_same_console_user_and_session(self):
        self.server.initialize(initial_password=self.password)
        owner, headers = self.sign_in("jack")
        guest = self.server.app.test_client()
        self.assertEqual(guest.post("/api/bind/prepare", json={}).status_code, 401)
        self.assertEqual(owner.post("/api/bind/prepare", json={}).status_code, 403)
        draft = owner.post("/api/bind/prepare", headers=headers, json={}).json["preparation"]
        self.server.preview(draft, b"isolated")
        data = dict(label="fresh", preparation=draft, start_login=True)
        for client, h in (self.sign_in("second", register=True), self.sign_in("jack")):
            client.post("/api/bind/cancel", headers=h, json=data)
            self.assertFalse(self.server.stop_events[draft].is_set())
            new = client.post("/api/accounts", headers=h, json=data).json
            self.assertNotEqual(new["id"], draft)
            self.assertEqual(new["account"]["runtime"]["version"], "")
            self.assertEqual(client.get("/api/accounts/" + draft + "/login/status?preview=1").status_code, 404)
        original = owner.post("/api/accounts", headers=headers, json=data).json
        self.assertEqual(original["id"], draft)
        self.assertTrue(original["account"]["runtime"]["version"])

    def test_scheduler_respects_individual_preferences_without_starting_workers(self):
        self.server.initialize(initial_password=self.password)
        ids = []
        for name, enabled in (("alpha", True), ("beta", False)):
            client, headers = self.sign_in(name, register=True)
            account = client.post("/api/accounts", headers=headers, json={"label": "same-label"})
            aid = account.json["id"]
            ids.append(aid)
            settings = {"enabled": enabled, "send_time": "19:40", "random_minutes": 0,
                        "messages": [name + "-example"]}
            updated = client.post("/api/accounts/" + aid + "/settings", headers=headers, json=settings)
            self.assertEqual(updated.status_code, 200)
            visible = client.get("/api/accounts").json["accounts"]
            self.assertEqual([a["id"] for a in visible], [aid])
            self.assertEqual(visible[0]["messages"], settings["messages"])
        cfg = self.server.load_cfg()
        for a in cfg["accounts"]:
            a.update(logged_in=True, friends=[dict(name="fixture", selected=True)])
        self.server.save_cfg(cfg)
        fixed = datetime.datetime(2031, 2, 3, 19, 40, 1)
        clock = self.apply(patch.object(self.server.datetime, "datetime"))
        clock.now.return_value = fixed
        enqueue = self.apply(patch.object(self.server, "start_job", return_value=True))
        # Pause the loop after each tick. No worker or browser can run.
        self.apply(patch.object(self.server.time, "sleep", side_effect=StopIteration))
        for _ in range(2):
            with self.assertRaises(StopIteration):
                self.server.scheduler()
        owner_id = self.server.get_account(cfg, ids[0])["owner_id"]
        enqueue.assert_called_once_with(ids[0], "send", owner_id, ["legacy"], scheduled=True)
        self.thread.assert_not_called()

    def test_other_user_cannot_view_or_modify_task_or_run_it_under_another_account(self):
        self.server.initialize(initial_password=self.password)
        owner, headers = self.sign_in("jack")
        guest, other = self.sign_in("another",register=True)
        aid = owner.post("/api/accounts", headers=headers,json={"label":"test"}).json["id"]
        bid = guest.post("/api/accounts", headers=other,json={"label":"other"}).json["id"]
        cfg=self.server.load_cfg()
        cfg["accounts"][0]["friends"]=[dict(name="甲")]
        self.server.save_cfg(cfg)
        path = "/api/accounts/"+aid+"/tasks"
        t = owner.post(path, headers=headers,json={"name":"任务","send_time":"12:00",
            "selected":["甲"],"messages":["private"]}).json["tasks"][0]
        self.assertEqual(guest.get("/api/accounts").json["accounts"][0]["tasks"],[])
        self.assertEqual(guest.post(path, headers=other,json=t).status_code,404)
        for account in (aid,bid):
            route="/api/accounts/"+account+"/tasks/"+t["id"]
            self.assertEqual(guest.put(route, headers=other,json=t).status_code,404)
            self.assertEqual(guest.delete(route, headers=other,json=t).status_code,404)
            self.assertEqual(guest.post(route+"/run",headers=other,json={"dry_run":True}).status_code,404)
        self.assertEqual(owner.get("/api/accounts").json["accounts"][0]["tasks"],[t])
        self.thread.assert_not_called()
