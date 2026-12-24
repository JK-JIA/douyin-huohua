"""Invitation-only account lifecycle and sign-in policy, entirely in temporary SQLite files."""

from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import secrets
import tempfile
import threading
import time
import unittest
from unittest.mock import patch


class InviteTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.legacy = "unused-local-test-value"
        self.enterContext(patch.dict(os.environ, DATA_DIR=folder.name, PORT="8800", ADMIN_TOKEN=self.legacy))
        from app import server
        self.server = server
        self.enterContext(patch.multiple(server, DATA=folder.name, CFG_PATH=str(self.root / "accounts.json"),
                                         runtime={}, panels={}, account_locks={}, stop_events={}))
        self.enterContext(patch.dict(server.app.config, TESTING=True))
        self.enterContext(patch.object(server, "start_job", side_effect=AssertionError("No automation")))
        self.enterContext(patch.object(server, "sync_playwright", side_effect=AssertionError("No browser")))
        self.password = secrets.token_urlsafe(18)
        self.other_password = secrets.token_urlsafe(18)
        self.new_client = server.app.test_client

    def start(self):
        self.server.initialize(initial_password=self.password)
        self.admin = self.new_client()
        response = self.admin.post("/api/auth/login", json={"username": "jack", "password": self.password})
        self.assertEqual(response.status_code, 200)
        self.assertIs(response.json["user"]["is_admin"], True)
        self.headers = {"X-CSRF-Token": response.json["csrf"]}

    def issue(self):
        response = self.admin.post("/api/auth/invites", json={}, headers=self.headers)
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertEqual(response.json["expires_at"] - response.json["created_at"], 86400)
        return response.json

    def pending(self):
        response = self.admin.get("/api/auth/invites", headers=self.headers)
        self.assertEqual(response.status_code, 200)
        return response.json["invites"]

    def register(self, code, username="guest", client=None):
        client = client or self.new_client()
        return client.post("/api/auth/register", json={"username": username, "password": self.other_password,
                                                       "invite_code": code})

    def test_unconfigured_database_requires_private_initialization(self):
        with self.assertRaises(RuntimeError):
            self.server.initialize()
        self.start()
        self.assertEqual(self.pending(), [])

    def test_no_open_registration_or_shared_token_access(self):
        self.start()
        visitor = self.new_client()
        fields = {"username": "new-member", "password": self.other_password}
        self.assertEqual(visitor.post("/api/auth/register", json=fields).status_code, 400)
        for supplied in (None, "", "  ", "INVALID-CODE"):
            with self.subTest(supplied=supplied):
                self.assertEqual(self.register(supplied, client=visitor).status_code, 400)
        for path in ("/api/auth/me", "/api/accounts", "/api/auth/invites"):
            with self.subTest(path=path):
                self.assertEqual(visitor.get(path, headers={"X-Token": self.legacy}).status_code, 401)
                self.assertEqual(visitor.get(path, query_string={"token": self.legacy}).status_code, 401)
        former = visitor.post("/api/auth/login", json={"token": self.legacy})
        self.assertEqual(former.status_code, 401)
        self.assertEqual(visitor.get("/api/auth/me").status_code, 401)
        with self.server.identity.connect(self.server.app.config["IDENTITY_DB"]) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM users").fetchone()[0], 1)

    def test_invite_visible_once_and_consumed_only_on_success(self):
        self.start()
        issued = self.issue()
        code = issued["code"]
        self.assertTrue(code)
        listing = self.pending()
        self.assertEqual(len(listing), 1)
        self.assertEqual(listing[0]["id"], issued["id"])
        self.assertNotIn("code", listing[0])
        self.assertNotIn(code, str(listing))
        for path in self.root.rglob("*"):
            if path.is_file():
                raw = path.read_bytes()
                self.assertNotIn(code.encode(), raw)
                self.assertNotIn(code.replace("-", "").replace(" ", "").encode(), raw)
        self.assertEqual(self.register(code, "JACK").status_code, 409)
        self.assertEqual(self.pending(), listing)
        created = self.register(code.replace("-", " ").lower())
        self.assertEqual(created.status_code, 201)
        self.assertIs(created.json["user"]["is_admin"], False)
        self.assertEqual(self.pending(), [])
        self.server.initialize()
        replay = self.new_client()
        self.assertEqual(self.register(code, "another", replay).status_code, 400)
        self.assertEqual(replay.get("/api/auth/me").status_code, 401)

    def test_only_jack_can_manage_invites_and_revoke_unused_codes(self):
        self.start()
        visitor = self.new_client()
        self.assertEqual(visitor.get("/api/auth/invites").status_code, 401)
        self.assertEqual(visitor.post("/api/auth/invites", json={}).status_code, 401)
        self.assertEqual(self.admin.post("/api/auth/invites", json={}).status_code, 403)
        ordinary = self.new_client()
        registration = self.register(self.issue()["code"], client=ordinary)
        self.assertEqual(registration.status_code, 201)
        headers = {"X-CSRF-Token": registration.json["csrf"]}
        issued = self.issue()
        revoke = f"/api/auth/invites/{issued['id']}/revoke"
        self.assertEqual(ordinary.get("/api/auth/invites", headers=headers).status_code, 403)
        self.assertEqual(ordinary.post("/api/auth/invites", headers=headers, json={}).status_code, 403)
        self.assertEqual(ordinary.post(revoke, headers=headers, json={}).status_code, 403)
        self.assertEqual(self.admin.post(revoke, json={}).status_code, 403)
        self.assertEqual(self.admin.post(revoke, headers=self.headers, json={}).status_code, 200)
        self.assertEqual(self.pending(), [])
        self.assertEqual(self.register(issued["code"], "retired").status_code, 400)

    def test_expired_invite_disappears_and_cannot_register(self):
        self.start()
        issued = self.issue()
        with patch("time.time", return_value=issued["expires_at"] + 1):
            self.assertEqual(self.register(issued["code"]).status_code, 400)
            # The administrator's original session has also expired.
            self.start()
            self.assertEqual(self.pending(), [])

    def test_concurrent_registration_commits_exactly_one_user_per_invitation(self):
        self.start()
        issued = self.issue()
        ready = threading.Barrier(2, timeout=5)

        def join(name):
            client = self.new_client()
            ready.wait()
            response = self.register(issued["code"], name, client)
            return response.status_code, client.get("/api/auth/me").status_code

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(join, ("member-one", "member-two")))
        self.assertCountEqual(outcomes, [(201, 200), (400, 401)])
        self.assertEqual(self.pending(), [])
        with self.server.identity.connect(self.server.app.config["IDENTITY_DB"]) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM users").fetchone()[0], 2)

    def test_admin_has_no_access_to_an_invited_users_douyin_data(self):
        self.start()
        owner_id = self.admin.post("/api/accounts", json={"label": "private"},
                                   headers=self.headers).json["id"]
        guest = self.new_client()
        created = self.register(self.issue()["code"], client=guest)
        headers = {"X-CSRF-Token": created.json["csrf"]}
        self.assertEqual(guest.get("/api/accounts").json, {"accounts": []})
        self.assertEqual(guest.get(f"/api/accounts/{owner_id}/logs").status_code, 404)
        own = guest.post("/api/accounts", json={"label": "guest-only"}, headers=headers).json["id"]
        self.assertEqual(self.admin.get(f"/api/accounts/{own}/logs").status_code, 404)
        self.assertEqual([i["id"] for i in self.admin.get("/api/accounts").json["accounts"]], [owner_id])

    def test_temp_lock_is_case_insensitive_and_expires(self):
        self.start()
        guest = self.new_client()
        correct = {"username": "jack", "password": self.password}
        wrong = {"username": "JACK", "password": "mistyped-local-fixture"}
        with patch("time.time", return_value=int(time.time())) as clock:
            for _ in range(4):
                self.assertEqual(guest.post("/api/auth/login", json=wrong).status_code, 401)
            # Spread these attempts within the ten-minute window. The full lock
            # starts at the last failure even if earlier records would age out.
            clock.return_value += 540
            locked = guest.post("/api/auth/login", json=wrong)
            self.assertEqual(locked.status_code, 429)
            self.assertEqual(locked.json["retry_after"], 15 * 60)
            self.assertEqual(locked.headers["Retry-After"], "900")
            clock.return_value += 899
            self.server.initialize()
            blocked = guest.post("/api/auth/login", json=correct)
            self.assertEqual(blocked.status_code, 429)
            self.assertEqual(blocked.json["retry_after"], 1)
            self.assertEqual(guest.get("/api/auth/me").status_code, 401)
            clock.return_value += 2
            self.assertEqual(guest.post("/api/auth/login", json=correct).status_code, 200)

    def test_success_and_elapsed_failure_window_clear_the_counter(self):
        self.start()
        guest = self.new_client()
        correct = {"username": "jack", "password": self.password}
        wrong = {"username": "jack", "password": "mistyped-local-fixture"}
        with patch("time.time", return_value=int(time.time())) as clock:
            for _ in range(4):
                self.assertEqual(guest.post("/api/auth/login", json=wrong).status_code, 401)
            self.assertEqual(guest.post("/api/auth/login", json=correct).status_code, 200)
            for _ in range(4):
                self.assertEqual(guest.post("/api/auth/login", json=wrong).status_code, 401)
            clock.return_value += 601
            self.assertEqual(guest.post("/api/auth/login", json=wrong).status_code, 401)
            self.assertEqual(guest.post("/api/auth/login", json=correct).status_code, 200)
