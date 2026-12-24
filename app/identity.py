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
        """)
        db.execute("BEGIN IMMEDIATE")
        users = {row[0] for row in db.execute("SELECT id FROM users")}
        if any(a["owner_id"] not in users for a in cfg["accounts"] if "owner_id" in a):
            raise RuntimeError("Unknown owner. Restore users.sqlite3 and accounts.json together.")
        state = db.execute("SELECT owner_id,complete FROM migration WHERE version=1").fetchone()
        if unowned and (state and state["complete"] or not state and users):
            raise RuntimeError("Unowned accounts after migration. Restore a consistent backup.")
        if not state:
            owner_id = None
            if unowned or initial_password is not None:
                if not valid_password(initial_password):
                    raise RuntimeError("Run python server.py --migrate before starting this installation.")
                owner_id = secrets.token_hex(16)
                db.execute("INSERT INTO users VALUES(?,?,?,?,?)",
                           (owner_id, "jack", "jack", password_hash(initial_password), int(time.time())))
            db.execute("INSERT INTO migration VALUES(1,?,?)", (owner_id, int(not unowned)))
        else:
            owner_id = state["owner_id"]
        db.execute("DELETE FROM sessions WHERE expires_at<=?", (int(time.time()),))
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
    return jsonify(user={"username": user["username"]}, csrf=csrf, expires_at=expiry)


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
            return error("操作太频繁，请稍后再试", 429)
        queue.append(now)
    return None


@auth.post("/register")
def register():
    fields = _fields()
    name, password = fields.get("username"), fields.get("password")
    if not isinstance(name, str) or not NAME.fullmatch(name.strip()):
        return error("用户名为 3–32 个中文、英文、数字、点、下划线或短横线")
    if not valid_password(password):
        return error("密码需为 8–128 个字符，不能全为空格")
    name = name.strip()
    uid = secrets.token_hex(16)
    with hash_slots:
        encoded = password_hash(password)
    with connect() as db:
        try:
            db.execute("INSERT INTO users VALUES(?,?,?,?,?)",
                       (uid, name, name.casefold(), encoded, int(time.time())))
        except sqlite3.IntegrityError:
            return error("此用户名已被使用", 409)
        return _issue(db, {"id": uid, "username": name}), 201


@auth.post("/login")
def login():
    fields = _fields()
    name, password = fields.get("username"), fields.get("password")
    denied = "用户名或密码不正确"
    if not isinstance(name, str) or not NAME.fullmatch(name.strip()) or not valid_password(password):
        return error(denied, 401)
    with connect() as db:
        user = db.execute("SELECT * FROM users WHERE canonical=?", (name.strip().casefold(),)).fetchone()
        with hash_slots:
            valid = check_password_hash(user["password_hash"] if user else DUMMY, password)
        if not valid or not user:
            return error(denied, 401)
        db.execute("BEGIN IMMEDIATE")
        if not db.execute("SELECT 1 FROM users WHERE id=? AND password_hash=?",
                          (user["id"], user["password_hash"])).fetchone():
            return error(denied, 401)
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
