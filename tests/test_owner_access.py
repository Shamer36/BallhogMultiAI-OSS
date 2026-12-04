"""Owner-only deployments reject non-owner credentials, including pre-existing sessions."""
import contextlib
import hashlib
import http.client
import io
import json
import secrets
import sqlite3
import sys
import tempfile
import threading
import unittest
from collections import OrderedDict
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

import accounts
import server

OWNER = "owner@example.test"
GUEST = "guest@example.test"
PENDING = "pending@example.test"
PASSWORD = "a temporary fixture password"
ORIGIN = "https://messenger.example.test"


def registration(store, email):
    fields = {"email": email, "password": PASSWORD, "invite": store.issue(email)}
    return store.authenticate(fields, registering=True)


class OwnerAccessTests(unittest.TestCase):
    def test_owner_configuration_and_preview_compatibility(self):
        for opts in ({}, {"PERSONAL_OWNER_ONLY": "0", "PERSONAL_OWNER_EMAIL": OWNER}):
            self.assertIsNone(accounts.single_owner_email(opts))
        flag = {"PERSONAL_OWNER_ONLY": "1"}
        self.assertEqual(accounts.single_owner_email({**flag, "PERSONAL_OWNER_EMAIL": OWNER.upper()}), OWNER)
        for opts in (flag, {**flag, "PERSONAL_OWNER_EMAIL": "invalid"}, {"PERSONAL_OWNER_ONLY": "typo"}):
            with self.assertRaises(ValueError):
                accounts.single_owner_email(opts)
        with patch.object(server, "read_options", return_value={**flag,"PERSONAL_OWNER_EMAIL":OWNER}), \
             patch.object(sys, "argv", ["server.py", "--auth-mode", "preview"]), \
             contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            server.main()

    def test_both_invitation_modes_and_operator_cli_enforce_owner(self):
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            store = accounts.Accounts(root, only_email=OWNER)
            for op in (lambda: store.issue(GUEST), lambda: store.issue_hash(GUEST, secrets.token_bytes(32))):
                with self.assertRaises(accounts.AuthError) as failure:
                    op()
                self.assertEqual(failure.exception.status, 403)
            invite = store.issue(OWNER.upper())
            token = store.authenticate({"email": OWNER, "invite": invite, "password": PASSWORD}, registering=True)
            self.assertEqual(store.session(token)["user"]["email"], OWNER)
            env = root / ".env"
            env.write_text("PERSONAL_OWNER_ONLY=1\nPERSONAL_OWNER_EMAIL=" + OWNER + "\n")
            command = ["accounts.py","issue-hash",GUEST,"--verifier",hashlib.sha256(b"fixture").hexdigest(),
                       "--env",str(env),"--state-dir",str(root)]
            with patch.object(sys, "argv", command), contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                accounts.main()
            with sqlite3.connect(store.path) as db:
                self.assertIsNone(db.execute("SELECT 1 FROM invites WHERE email=?", (GUEST,)).fetchone())

    def test_http_owner_only_upgrade_with_live_guest_cookie_and_unused_invitation(self):
        with tempfile.TemporaryDirectory() as root:
            before = accounts.Accounts(root)
            owner_cookie = registration(before, OWNER)
            guest_cookie = registration(before, GUEST)
            guest_csrf = before.session(guest_cookie)["csrf_token"]
            owner_session = before.session(owner_cookie)
            old_invitation = before.issue(PENDING)
            store = accounts.Accounts(root, only_email=OWNER)
            with ThreadingHTTPServer(("127.0.0.1", 0), server.Gateway) as httpd:
                httpd.accounts = store
                httpd.providers = {"claude": ("fake","test")}
                httpd.owner_email = OWNER
                httpd.origin = ORIGIN
                httpd.turn_lock, httpd.receipts = threading.Lock(), OrderedDict()
                threading.Thread(target=httpd.serve_forever, daemon=True).start()
                try:
                    def call(path, *, session_cookie=guest_cookie, csrf=guest_csrf, body=None):
                        c = http.client.HTTPConnection(*httpd.server_address, timeout=4)
                        request = {"Cookie": accounts.COOKIE+"="+session_cookie, "Origin": ORIGIN,
                                   "X-CSRF-Token": csrf, "Content-Type":"application/json"}
                        c.request("POST" if body is not None else "GET", path,
                                  json.dumps(body) if body is not None else None, request)
                        r = c.getresponse()
                        result = r.status, json.loads(r.read())
                        c.close()
                        return result

                    self.assertEqual(call("/api/session"), (200, {"mode":"accounts","authenticated":False}))
                    self.assertEqual(call("/api/status")[0], 401)
                    self.assertEqual(call("/api/login", body={"email":GUEST,"password":PASSWORD})[0], 403)
                    self.assertEqual(call("/api/register", body={"email":PENDING,"password":PASSWORD,
                                                               "invite":old_invitation})[0], 403)
                    message = {"chat_id":"same", "message_id":"old", "recipients":["claude"],
                               "members":["claude"], "text":"private", "owner_email":OWNER,
                               "user_id":owner_session["user"]["id"]}
                    with patch.object(server, "route", return_value={"messages":[]}) as model:
                        for path in ("/api/messages", "/api/personal/perplexity/start", "/api/personal/perplexity/finish"):
                            self.assertEqual(call(path, body=message)[0], 401)
                        model.assert_not_called()
                        self.assertEqual(call("/api/session", session_cookie=owner_cookie), (200, owner_session))
                        self.assertEqual(call("/api/messages", session_cookie=owner_cookie,
                                              csrf=owner_session["csrf_token"], body=message)[0], 200)
                        model.assert_called_once()
                    self.assertEqual(call("/api/login", body={"email":OWNER,"password":PASSWORD})[0], 200)
                finally:
                    httpd.shutdown()

            # Records remain intact: disabling the optional restriction restores
            # the previous multi-user mode without a reset or key regeneration.
            self.assertEqual(before.session(guest_cookie)["user"]["email"], GUEST)
            self.assertTrue(before.authenticate({"email":PENDING, "password": PASSWORD, "invite":old_invitation},
                                                registering=True))


if __name__ == "__main__":
    unittest.main()
