"""Console identities, server-side sessions, and one-time account ownership migration."""
from collections import deque
from contextlib import contextmanager
import hashlib
import os
from pathlib import Path
import re
import secrets
import sqlite3
import threading
import time

from flask import Blueprint, current_app, g, jsonify, request
from werkzeug.security import check_password_hash, generate_password_hash

auth = Blueprint("auth", __name__, url_prefix="/api/auth")
COOKIE = "huohua_session"
SESSION_SECONDS = 24 * 60 * 60
INVITE_SECONDS = 24 * 60 * 60
INVITE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
FAILURE_WINDOW = 10 * 60
FAILURE_LIMIT = 5
LOCK_SECONDS = 15 * 60
# The earliest of five attempts can precede the start of the lock by almost
# a full window. Keep that evidence until the final lock second has passed.
FAILURE_RETENTION = LOCK_SECONDS + FAILURE_WINDOW
NAME = re.compile(r"[\u4e00-\u9fffA-Za-z0-9._-]{3,32}")
HASH_METHOD = "scrypt:32768:8:1"
hash_slots = threading.BoundedSemaphore(2)
# Use an unrelated random credential for non-existent accounts.
DUMMY = generate_password_hash(secrets.token_urlsafe(32), method=HASH_METHOD)


def valid_password(value):
    return (isinstance(value, str) and 8 <= len(value) <= 128 and bool(value.strip())
            and not re.search(r"[\ud800-\udfff]", value))


def password_hash(password):
    return generate_password_hash(password, method=HASH_METHOD, salt_length=24)


@contextmanager
def connect(path=None):
    db = sqlite3.connect(path or current_app.config["IDENTITY_DB"], timeout=8)
    db.row_factory = sqlite3.Row
    try:
        db.execute("PRAGMA foreign_keys = ON")
        with db:
            yield db
    finally:
        db.close()


def initialize(app, data, cfg, save, initial_password=None):
    """Claim unmigrated data once, offline, before any registration can be accepted.

    Commit the identity before replacing accounts.json. A crash after the DB
    commit can only resume with the same private migration record and never
    reassigns accounts to a user who happens to have registered the name jack.
    """
    root = Path(data)
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = root / "users.sqlite3"
    ids = [a["id"] for a in cfg["accounts"]]
    if len(ids) != len(set(ids)) or any(not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", i) for i in ids):
        raise ValueError("Invalid or duplicate account ID")
    unowned = [a for a in cfg["accounts"] if "owner_id" not in a]
    with connect(path) as db:
        if os.name != "nt":
            path.chmod(0o600)
        db.executescript("""
            CREATE TABLE IF NOT EXISTS users (
                id TEXT PRIMARY KEY, username TEXT NOT NULL,
                canonical TEXT NOT NULL UNIQUE, password_hash TEXT NOT NULL,
                created_at INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS sessions (
                digest BLOB PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                csrf TEXT NOT NULL, expires_at INTEGER NOT NULL
            );
            CREATE INDEX IF NOT EXISTS sessions_user ON sessions(user_id);
            CREATE INDEX IF NOT EXISTS sessions_expiration ON sessions(expires_at);
            CREATE TABLE IF NOT EXISTS migration (
                version INTEGER PRIMARY KEY CHECK(version=1),
                owner_id TEXT REFERENCES users(id), complete INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS invites (
                id TEXT PRIMARY KEY, digest BLOB UNIQUE NOT NULL,
                created_at INTEGER NOT NULL, expires_at INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS login_failures (
                subject BLOB NOT NULL, failed_at INTEGER NOT NULL
            );
            CREATE INDEX IF NOT EXISTS failures_by_user ON login_failures(subject, failed_at);
            CREATE INDEX IF NOT EXISTS failures_by_time ON login_failures(failed_at);
        """)
        db.execute("BEGIN IMMEDIATE")
        users = {row[0] for row in db.execute("SELECT id FROM users")}
        if any(a["owner_id"] not in users for a in cfg["accounts"] if "owner_id" in a):
            raise RuntimeError("Unknown owner. Restore users.sqlite3 and accounts.json together.")
        state = db.execute("SELECT owner_id,complete FROM migration WHERE version=1").fetchone()
        if unowned and (state and state["complete"] or not state and users):
            raise RuntimeError("Unowned accounts after migration. Restore a consistent backup.")
        if not state or state["owner_id"] is None:
            # An old, empty installation may already have a NULL migration owner.
            # Never promote an account merely because it registered the name jack.
            if db.execute("SELECT 1 FROM users WHERE canonical='jack'").fetchone():
                raise RuntimeError("No verified administrator. Check the original migration backup.")
            if not valid_password(initial_password):
                raise RuntimeError("Run python server.py --migrate before starting this installation.")
            owner_id = secrets.token_hex(16)
            db.execute("INSERT INTO users VALUES(?,?,?,?,?)",
                       (owner_id, "jack", "jack", password_hash(initial_password), int(time.time())))
            db.execute("INSERT OR REPLACE INTO migration VALUES(1,?,?)", (owner_id, int(not unowned)))
        else:
            owner_id = state["owner_id"]
            if not db.execute("SELECT 1 FROM users WHERE id=? AND canonical='jack'", (owner_id,)).fetchone():
                raise RuntimeError("Original administrator does not match the migration record.")
        now = int(time.time())
        db.execute("DELETE FROM sessions WHERE expires_at<=?", (now,))
        db.execute("DELETE FROM invites WHERE expires_at<=?", (now,))
        db.execute("DELETE FROM login_failures WHERE failed_at<=?", (now - FAILURE_RETENTION,))
    if unowned:
        if not owner_id:
            raise RuntimeError("Missing original migration owner")
        for account in unowned:
            account["owner_id"] = owner_id
        save(cfg)
    if unowned or state and not state["complete"]:
        with connect(path) as db:
            db.execute("UPDATE migration SET complete=1 WHERE version=1")
    app.config["IDENTITY_DB"] = str(path)
    app.config["ADMIN_ID"] = owner_id
    app.extensions["huohua_attempts"] = {}


def _digest():
    return hashlib.sha256(request.cookies.get(COOKIE, "").encode()).digest()


def error(text, status=400):
    return jsonify(error=text), status


def authenticate():
    """Authenticate both API JSON and private images. A stale tab must not switch owners."""
    if request.method not in ("GET", "HEAD", "OPTIONS"):
        origin = request.headers.get("Origin")
        if origin and origin not in {"http://" + request.host, "https://" + request.host}:
            return error("请在控制台页面内操作", 403)
        if request.headers.get("Sec-Fetch-Site") == "cross-site":
            return error("请在控制台页面内操作", 403)
    if request.endpoint in {"auth.login", "auth.register"}:
        if not request.is_json:
            return error("请求格式不正确")
        return None
    if not request.cookies.get(COOKIE):
        return error("请先登录", 401)
    with connect() as db:
        row = db.execute("""SELECT u.id,u.username,s.csrf,s.expires_at
                FROM sessions s JOIN users u ON u.id=s.user_id
                WHERE s.digest=? AND s.expires_at>?""", (_digest(), int(time.time()))).fetchone()
    if not row:
        return error("登录已过期，请重新登录", 401)
    header = request.headers.get("X-CSRF-Token")
    if request.method not in ("GET", "HEAD") or header is not None:
        if not secrets.compare_digest((header or "").encode(), row["csrf"].encode()):
            return error("登录状态已变化，请刷新后重试", 403)
    g.user_id = row["id"]
    g.identity = row
    return None


def _payload(user, csrf, expiry):
    return jsonify(user={"username": user["username"], "is_admin": user["id"] == current_app.config["ADMIN_ID"]},
                   csrf=csrf, expires_at=expiry)


def _issue(db, user):
    now = int(time.time())
    expires = now + SESSION_SECONDS
    sid, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    db.execute("DELETE FROM sessions WHERE digest=? OR expires_at<=?", (_digest(), now))
    db.execute("INSERT INTO sessions VALUES (?,?,?,?)",
               (hashlib.sha256(sid.encode()).digest(), user["id"], csrf, expires))
    resp = _payload(user, csrf, expires)
    resp.set_cookie(COOKIE, sid, max_age=SESSION_SECONDS, httponly=True, samesite="Strict",
                    secure=request.is_secure or current_app.config["COOKIE_SECURE"], path="/")
    return resp


def _fields():
    obj = request.get_json(silent=True)
    return obj if isinstance(obj, dict) else {}


rate_lock = threading.Lock()


def _limited(seconds, message):
    delay = max(1, int(seconds))
    response = jsonify(error=message, retry_after=delay)
    response.headers["Retry-After"] = str(delay)
    return response, 429


@auth.before_request
def limit_attempts():
    if request.endpoint not in {"auth.register", "auth.login", "auth.password"}:
        return None
    now = time.monotonic()
    with rate_lock:
        by_ip = current_app.extensions["huohua_attempts"]
        if len(by_ip) > 2048:
            for ip in list(by_ip):
                if not by_ip[ip] or by_ip[ip][-1] < now - 60:
                    del by_ip[ip]
        queue = by_ip.setdefault(request.remote_addr, deque())
        while queue and queue[0] < now - 60:
            queue.popleft()
        if len(queue) >= 20:
            return _limited(61 - (now - queue[0]), "操作太频繁，请稍后再试")
        queue.append(now)
    return None


def _invite_digest(code):
    if not isinstance(code, str) or len(code) > 100 or not code.isascii():
        return None
    normalized = re.sub(r"[\s-]", "", code).upper()
    if len(normalized) != 20 or not all(c in INVITE_ALPHABET for c in normalized):
        return None
    return hashlib.sha256(normalized.encode("ascii")).digest()


@auth.route("/invites", methods=["GET", "POST"])
def invites():
    if g.user_id != current_app.config["ADMIN_ID"]:
        return error("只有管理员能管理邀请码", 403)
    with connect() as db:
        if request.method != "POST":
            pending = db.execute("""SELECT id,created_at,expires_at FROM invites
                                  WHERE expires_at>? ORDER BY created_at DESC,rowid DESC""",
                                 (int(time.time()),))
            return jsonify(invites=[dict(row) for row in pending])
        db.execute("BEGIN IMMEDIATE")
        now = int(time.time())
        db.execute("DELETE FROM invites WHERE expires_at<=?", (now,))
        raw = "".join(secrets.choice(INVITE_ALPHABET) for _ in range(20))
        code = "-".join(raw[i:i+5] for i in range(0, len(raw), 5))
        iid = secrets.token_hex(12)
        db.execute("INSERT INTO invites(id,digest,created_at,expires_at) VALUES(?,?,?,?)",
                   (iid, _invite_digest(code), now, now + INVITE_SECONDS))
        return jsonify(id=iid, code=code, created_at=now, expires_at=now + INVITE_SECONDS), 201


@auth.post("/invites/<iid>/revoke")
def revoke(iid):
    if g.user_id != current_app.config["ADMIN_ID"]:
        return error("只有管理员能管理邀请码", 403)
    with connect() as db:
        if not db.execute("DELETE FROM invites WHERE id=? AND expires_at>?",
                          (iid, int(time.time()))).rowcount:
            return error("邀请码已失效", 404)
    return jsonify(ok=True)


@auth.post("/register")
def register():
    fields = _fields()
    digest = _invite_digest(fields.get("invite_code"))
    invalid = "请填写有效的邀请码，已使用、撤销或过期的邀请码无法注册"
    if not digest:
        return error(invalid)
    name, password = fields.get("username"), fields.get("password")
    if not isinstance(name, str) or not NAME.fullmatch(name.strip()):
        return error("用户名为 3–32 个中文、英文、数字、点、下划线或短横线")
    if not valid_password(password):
        return error("密码需为 8–128 个字符，不能全为空格")
    name = name.strip()
    uid = secrets.token_hex(16)
    with connect() as db:
        if not db.execute("SELECT 1 FROM invites WHERE digest=? AND expires_at>?",
                          (digest, int(time.time()))).fetchone():
            return error(invalid)
        with hash_slots:
            encoded = password_hash(password)
        # Final redemption and user creation commit together. Concurrent form
        # submissions can both reach this point but only one can consume the code.
        db.execute("BEGIN IMMEDIATE")
        now = int(time.time())
        if not db.execute("DELETE FROM invites WHERE digest=? AND expires_at>?", (digest, now)).rowcount:
            return error(invalid)
        try:
            db.execute("INSERT INTO users VALUES(?,?,?,?,?)",
                       (uid, name, name.casefold(), encoded, now))
        except sqlite3.IntegrityError:
            db.rollback()
            return error("此用户名已被使用", 409)
        return _issue(db, {"id": uid, "username": name}), 201


def _subject(canonical):
    return hashlib.sha256(canonical.encode("utf-8")).digest()


def _remaining_lock(db, subject, now):
    # The fifth failure starts a fixed lock. Rejected requests do not extend it.
    attempts = db.execute("""SELECT failed_at FROM login_failures WHERE subject=?
                           ORDER BY failed_at DESC LIMIT ?""", (subject, FAILURE_LIMIT)).fetchall()
    if len(attempts) == FAILURE_LIMIT and attempts[0][0] - attempts[-1][0] < FAILURE_WINDOW:
        return max(0, attempts[0][0] + LOCK_SECONDS - now)
    return 0


@auth.post("/login")
def login():
    fields = _fields()
    name, password = fields.get("username"), fields.get("password")
    denied = "用户名或密码不正确"
    if not isinstance(name, str) or not NAME.fullmatch(name.strip()):
        return error(denied, 401)
    canonical = name.strip().casefold()
    subject = _subject(canonical)
    locked = "登录失败次数过多，账号已暂时锁定"
    with connect() as db:
        remaining = _remaining_lock(db, subject, int(time.time()))
        if remaining:
            return _limited(remaining, locked)
        user = db.execute("SELECT * FROM users WHERE canonical=?", (canonical,)).fetchone()
        with hash_slots:
            valid = valid_password(password) and check_password_hash(user["password_hash"] if user else DUMMY, password)
        db.execute("BEGIN IMMEDIATE")
        now = int(time.time())
        db.execute("DELETE FROM login_failures WHERE failed_at<=?", (now - FAILURE_RETENTION,))
        remaining = _remaining_lock(db, subject, now)
        if remaining:
            return _limited(remaining, locked)
        if not valid or not user:
            db.execute("INSERT INTO login_failures VALUES(?,?)", (subject, now))
            remaining = _remaining_lock(db, subject, now)
            if remaining:
                return _limited(remaining, locked)
            return error(denied, 401)
        if not db.execute("SELECT 1 FROM users WHERE id=? AND password_hash=?",
                          (user["id"], user["password_hash"])).fetchone():
            return error(denied, 401)
        db.execute("DELETE FROM login_failures WHERE subject=?", (subject,))
        return _issue(db, user)


@auth.get("/me")
def me():
    return _payload(g.identity, g.identity["csrf"], g.identity["expires_at"])


@auth.post("/password")
def change_password():
    fields = _fields()
    old, new = fields.get("current_password"), fields.get("new_password")
    if not valid_password(new):
        return error("新密码需为 8–128 个字符，不能全为空格")
    with connect() as db:
        stored = db.execute("SELECT password_hash FROM users WHERE id=?", (g.user_id,)).fetchone()
        with hash_slots:
            if not valid_password(old) or not check_password_hash(stored[0], old):
                return error("当前密码不正确")
            if old == new:
                return error("新密码不能与当前密码相同")
            replacement = password_hash(new)
        db.execute("BEGIN IMMEDIATE")
        if not db.execute("SELECT 1 FROM sessions WHERE digest=? AND user_id=? AND expires_at>?",
                          (_digest(), g.user_id, int(time.time()))).fetchone():
            return error("登录状态已变化，请重新登录", 401)
        db.execute("UPDATE users SET password_hash=? WHERE id=?", (replacement, g.user_id))
        db.execute("DELETE FROM login_failures WHERE subject=?", (_subject(g.identity["username"].casefold()),))
        db.execute("DELETE FROM sessions WHERE user_id=?", (g.user_id,))
        return _issue(db, g.identity)


@auth.post("/logout")
def logout():
    with connect() as db:
        db.execute("DELETE FROM sessions WHERE digest=?", (_digest(),))
    resp = jsonify(ok=True)
    resp.delete_cookie(COOKIE, path="/", httponly=True, samesite="Strict",
                       secure=request.is_secure or current_app.config["COOKIE_SECURE"])
    return resp
