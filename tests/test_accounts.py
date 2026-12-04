"""Private gateway end-to-end checks with ephemeral SQLite and mocked provider output."""
import base64
import hashlib
import http.client
import json
import sqlite3
import secrets
import tempfile
import threading
import unittest
from collections import OrderedDict
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from accounts import Accounts, AuthError, COOKIE
from server import Gateway

ORIGIN = "https://chat.example.test"


class InviteChatTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.accounts = Accounts(Path(self.temp.name))
        self.gateway = ThreadingHTTPServer(("127.0.0.1", 0), Gateway)
        self.gateway.accounts = self.accounts
        self.gateway.providers = {}
        self.gateway.origin = ORIGIN
        self.gateway.receipts = OrderedDict()
        self.gateway.turn_lock = threading.Lock()
        threading.Thread(target=self.gateway.serve_forever, daemon=True).start()

    def tearDown(self):
        self.gateway.shutdown()
        self.gateway.server_close()
        self.temp.cleanup()

    def call(self, method, path, body=None, cookie="", csrf="", origin=ORIGIN):
        request = http.client.HTTPConnection(*self.gateway.server_address, timeout=5)
        headers = {"Content-Type": "application/json", "Cookie": cookie, "X-CSRF-Token": csrf}
        if origin is not None:
            headers["Origin"] = origin
        request.request(method, path, json.dumps(body) if body is not None else None, headers)
        response = request.getresponse()
        data = response.read()
        result = response.status, json.loads(data), response.getheader("Set-Cookie", "")
        request.close()
        return result

    def register(self, email):
        token = self.accounts.issue(email)
        body = {"email": email, "password": "a private fixture password", "invite": token}
        status, session, cookie = self.call("POST", "/api/register", body)
        self.assertEqual(status, 200)
        for flag in ["HttpOnly", "Secure", "SameSite=Strict", "Path=/"]:
            self.assertIn(flag, cookie)
        self.assertEqual(len(base64.b64decode(session["storage_key"])), 32)
        return session, cookie.split(";")[0], body

    def test_invites_password_sessions_csrf_and_logout(self):
        status, public, _ = self.call("GET", "/api/session")
        self.assertEqual((status, public), (200, {"mode": "accounts", "authenticated": False}))
        for path, method in [("/api/status", "GET"), ("/api/messages", "POST")]:
            self.assertEqual(self.call(method, path)[0], 401)
        self.assertEqual(self.call("GET", "/accounts.sqlite3")[0], 404)
        self.assertEqual(self.call("GET", "/.env")[0], 404)
        a = self.accounts.issue("pending@example.test")
        with sqlite3.connect(self.accounts.path) as db:
            stored, = db.execute("SELECT token_hash FROM invites").fetchone()
        self.assertEqual(stored, hashlib.sha256(a.encode()).digest())
        body = {"email": "other@example.test", "password": "sufficient test password", "invite": a}
        self.assertEqual(self.call("POST", "/api/register", body)[0], 403)
        body["email"] = "pending@example.test"
        self.assertEqual(self.call("POST", "/api/register", body, origin="https://other.invalid")[0], 403)
        self.assertEqual(self.call("POST", "/api/register", body, origin=None)[0], 403)
        with sqlite3.connect(self.accounts.path) as db:
            db.execute("UPDATE invites SET expires=0")
        self.assertEqual(self.call("POST", "/api/register", body)[0], 403)

        session, cookie, body = self.register("Owner@example.test")
        self.assertEqual(session["user"]["email"], "owner@example.test")
        self.assertEqual(self.call("POST", "/api/register", body)[0], 403)
        with self.assertRaises(AuthError):
            self.accounts.issue(body["email"])
        self.assertEqual(self.call("GET", "/api/status", cookie=cookie)[0], 200)
        self.assertEqual(self.call("POST", "/api/messages", {}, cookie)[0], 403)
        self.assertEqual(self.call("POST", "/api/messages", {}, cookie, session["csrf_token"])[0], 503)
        self.assertEqual(self.call("POST", "/api/logout", {}, cookie, session["csrf_token"])[0], 200)
        self.assertEqual(self.call("GET", "/api/status", cookie=cookie)[0], 401)
        self.assertEqual(self.call("POST", "/api/login", {**body,"password":"wrong password for login"})[0], 401)
        status, again, new_cookie = self.call("POST", "/api/login", body)
        self.assertEqual(status, 200)
        self.assertNotEqual(new_cookie.split(";")[0], cookie)
        self.assertEqual((again["user"], again["storage_key"]), (session["user"], session["storage_key"]))
        with sqlite3.connect(self.accounts.path) as db:
            db.execute("UPDATE sessions SET expires=0")
        self.assertEqual(self.call("GET", "/api/status", cookie=new_cookie.split(";")[0])[0], 401)

    def test_operator_hash_invite_replaces_unused_invite(self):
        old = self.accounts.issue("pending@example.test")
        new = secrets.token_urlsafe(32)
        self.accounts.issue_hash("pending@example.test", hashlib.sha256(new.encode("ascii")).digest())
        body = {"email": "pending@example.test", "password": "a private fixture password", "invite": old}
        self.assertEqual(self.call("POST", "/api/register", body)[0], 403)
        self.assertEqual(self.call("POST", "/api/register", {**body,"invite": new})[0], 200)

    def test_receipts_and_storage_keys_are_private_per_account(self):
        a, b = [self.register(email) for email in ("one@example.test", "two@example.test")]
        self.assertNotEqual(a[0]["storage_key"], b[0]["storage_key"])
        self.gateway.providers = {"gpt": ("test", "test")}
        message = {"text":"hello", "chat_id":"same", "message_id":"same", "recipients":["gpt"], "members":["gpt"]}
        with patch("server.route", return_value={"messages":[]}) as model:
            for n, (session, cookie, _) in enumerate((a,b)):
                status, _, _ = self.call("POST", "/api/messages", {**message,"text":f"private {n}"},
                                         cookie, session["csrf_token"])
                self.assertEqual(status, 200)
            self.assertEqual(model.call_count, 2)
            self.assertEqual(len(self.gateway.receipts), 2)

    def test_no_origins_blocks_login_after_tls_config_loss(self):
        self.gateway.origin = ""
        self.assertEqual(self.call("POST", "/api/login", {})[0], 403)
        self.assertEqual(self.call("GET", "/api/status")[0], 401)


if __name__ == "__main__":
    unittest.main()
