"""Private, invitation-only accounts for a single Ballhog installation."""
import argparse
import base64
import hashlib
import hmac
import os
import re
import secrets
import sqlite3
import sys
import threading
import time
from collections import deque
from contextlib import closing
from pathlib import Path
from urllib.parse import urlencode

DAY = 86400
EMAIL = re.compile(r"[a-z0-9!#$%&'*+/=?^_`{|}~.-]{1,64}@[a-z0-9-]+(?:\.[a-z0-9-]+)+", re.ASCII)
TOKEN = re.compile(r"[A-Za-z0-9_-]{43}", re.ASCII)
COOKIE = "__Host-ballhog"
LIFETIME = 7 * DAY


class AuthError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def email_address(value):
    email = value.strip().lower() if isinstance(value, str) else ""
    if not EMAIL.fullmatch(email) or len(email) > 254:
        raise AuthError(400, "проверь адрес почты")
    return email


def single_owner_email(options):
    flag = options.get("PERSONAL_OWNER_ONLY", "0")
    if flag == "0":
        return None
    if flag != "1":
        raise ValueError("PERSONAL_OWNER_ONLY must be 0 or 1")
    try:
        return email_address(options.get("PERSONAL_OWNER_EMAIL"))
    except AuthError:
        raise ValueError("PERSONAL_OWNER_ONLY=1 requires a valid PERSONAL_OWNER_EMAIL") from None


def password_input(value):
    if not isinstance(value, str) or not 16 <= len(value) <= 256:
        raise AuthError(400, "используй пароль длиной от 16 до 256 символов")
    return value.encode()


def digest(token):
    return hashlib.sha256(token.encode("ascii")).digest()


def make_key(password, salt):
    return hashlib.scrypt(password, salt=salt, n=32768, r=8, p=1, dklen=32, maxmem=64 * 1024 ** 2)


class Accounts:
    def __init__(self, directory, only_email=None):
        self.only_email = email_address(only_email) if only_email is not None else None
        directory = Path(directory)
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        if directory.stat().st_mode & 0o077:
            raise RuntimeError("каталог аккаунтов должен иметь права 0700")
        self.path = directory / "accounts.sqlite3"
        os.close(os.open(self.path, os.O_CREAT | os.O_WRONLY, 0o600))
        with closing(self.connect()) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS users (
                  id TEXT PRIMARY KEY, email TEXT NOT NULL UNIQUE,
                  salt BLOB NOT NULL, password_hash BLOB NOT NULL, storage_key BLOB NOT NULL
                );
                CREATE TABLE IF NOT EXISTS invites (
                  email TEXT PRIMARY KEY, token_hash BLOB NOT NULL, expires INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS sessions (
                  token_hash BLOB PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id),
                  expires INTEGER NOT NULL
                );
            """)
        self.hash_lock = threading.Lock()
        self.requests = deque()

    def connect(self):
        db = sqlite3.connect(self.path, timeout=5)
        db.row_factory = sqlite3.Row
        return db

    def allowed_address(self, address):
        email = email_address(address)
        if self.only_email is not None and email != self.only_email:
            raise AuthError(403, "доступ к этому серверу закрыт")
        return email

    def issue(self, address):
        token = secrets.token_urlsafe(32)
        self.issue_hash(address, digest(token))
        return token

    def issue_hash(self, address, token_hash):
        email = self.allowed_address(address)
        if not isinstance(token_hash, bytes) or len(token_hash) != 32:
            raise AuthError(400, "проверь хеш приглашения")
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM users WHERE email = ?", (email,)).fetchone():
                raise AuthError(409, "этот аккаунт уже зарегистрирован")
            db.execute("DELETE FROM invites WHERE expires <= ?", (int(time.time()),))
            db.execute("INSERT OR REPLACE INTO invites VALUES (?, ?, ?)",
                       (email, token_hash, int(time.time()) + DAY))

    def consume_budget(self):
        now = time.monotonic()
        while self.requests and self.requests[0] <= now - 60:
            self.requests.popleft()
        if len(self.requests) >= 20:
            raise AuthError(429, "слишком много попыток. попробуй через минуту")
        self.requests.append(now)

    def authenticate(self, data, registering):
        email = self.allowed_address(data.get("email"))
        # Limit CPU and peak memory on small VPS. The same KDF serves unknown users.
        if not self.hash_lock.acquire(blocking=False):
            raise AuthError(429, "идёт другой вход. попробуй ещё раз")
        try:
            self.consume_budget()
            password = password_input(data.get("password"))
            with closing(self.connect()) as db, db:
                if registering:
                    token = data.get("invite")
                    failure = AuthError(403, "приглашение недействительно или истекло")
                    if not isinstance(token, str) or not TOKEN.fullmatch(token):
                        raise failure
                    row = db.execute("SELECT token_hash, expires FROM invites WHERE email=?", (email,)).fetchone()
                    if not row or row["expires"] <= time.time() or not hmac.compare_digest(row["token_hash"], digest(token)):
                        raise failure
                    salt = secrets.token_bytes(16)
                    hashed = make_key(password, salt)
                    if db.execute("DELETE FROM invites WHERE email=? AND token_hash=? AND expires>?",
                                  (email, digest(token), int(time.time()))).rowcount != 1:
                        raise failure
                    user_id = secrets.token_hex(16)
                    db.execute("INSERT INTO users VALUES (?,?,?,?,?)",
                               (user_id, email, salt, hashed, secrets.token_bytes(32)))
                else:
                    user = db.execute("SELECT id,salt,password_hash FROM users WHERE email=?", (email,)).fetchone()
                    hashed = make_key(password, user["salt"] if user else bytes(16))
                    if not hmac.compare_digest(hashed, user["password_hash"] if user else bytes(32)) or not user:
                        raise AuthError(401, "проверь почту и пароль")
                    user_id = user["id"]
                session = secrets.token_urlsafe(32)
                now = int(time.time())
                db.execute("DELETE FROM sessions WHERE expires <= ?", (now,))
                db.execute("INSERT INTO sessions VALUES (?,?,?)", (digest(session), user_id, now + LIFETIME))
            return session
        finally:
            self.hash_lock.release()

    def session(self, token):
        if not token or not TOKEN.fullmatch(token):
            return None
        row = self.active_session(digest(token))
        if row:
            return {"mode": "accounts", "authenticated": True, "user": {"id": row["id"], "email": row["email"]},
                    "storage_key": base64.b64encode(row["storage_key"]).decode(),
                    "csrf_token": hmac.new(token.encode(), b"ballhog-csrf-v1", hashlib.sha256).hexdigest()}
        return None

    def active_session(self, token_hash):
        with closing(self.connect()) as db:
            return db.execute("""SELECT id,email,storage_key FROM users JOIN sessions ON users.id=sessions.user_id
                                WHERE sessions.token_hash=? AND expires>? AND (? IS NULL OR users.email=?)""",
                             (token_hash, int(time.time()), self.only_email, self.only_email)).fetchone()

    def logout(self, token):
        with closing(self.connect()) as db, db:
            db.execute("DELETE FROM sessions WHERE token_hash=?", (digest(token),))


def main():
    parser = argparse.ArgumentParser(description="выдать приглашение в личный мессенджер")
    parser.add_argument("command", choices=["issue", "issue-hash"])
    parser.add_argument("email")
    parser.add_argument("--verifier")
    parser.add_argument("--state-dir", required=True, type=Path)
    parser.add_argument("--env", required=True, type=Path)
    args = parser.parse_args()
    if args.command == "issue" and not sys.stdout.isatty():
        parser.exit(1, "открой интерактивную консоль сервера\n")
    from server import read_options, checked_origin
    try:
        address = email_address(args.email)
        options = read_options(args.env)
        accounts = Accounts(args.state_dir, only_email=single_owner_email(options))
        if args.command == "issue-hash":
            if not isinstance(args.verifier, str) or not re.fullmatch(r"[a-f0-9]{64}", args.verifier):
                raise ValueError("проверь хеш приглашения")
            accounts.issue_hash(address, bytes.fromhex(args.verifier))
            print("приглашение зарегистрировано")
            return
        origin = checked_origin(options)
        if not origin:
            raise ValueError("задай публичный https-адрес в APP_ORIGIN")
        token = accounts.issue(address)
    except (AuthError, ValueError, RuntimeError) as exc:
        parser.exit(1, str(exc) + "\n")
    print(origin + "/#" + urlencode({"invite": token, "email": address}))


if __name__ == "__main__":
    main()
