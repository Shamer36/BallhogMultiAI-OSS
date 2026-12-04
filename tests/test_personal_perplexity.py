import base64
import hashlib
import io
import os
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from email.message import Message
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import personal_perplexity as p


CALLBACK = "http://127.0.0.1:53211/perplexity/callback"
USER = "tester"
KEY = (USER, "a chat", "a message")
META = {"ai.perplexity/threadId": "thread1"}
NEW_TASK = {"resultType": "task", "taskId": "opaque.task", "status": "working",
            "pollIntervalMs": 1000, "_meta": META}
DONE = {"status": "completed", "result": {"structuredContent": {
    "event": "complete", "task_status": "completed", "text": "answer [1]",
    "sources": [{"url": "https://example.org/ref"}]}}}


class PersonalComputer(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)

    def fake_oauth(self, url, data=None, headers=None, **kw):
        if url.endswith("/.well-known/oauth-protected-resource/rest/computer/mcp"):
            return {"resource": p.RESOURCE, "authorization_servers": [p.ISSUER]}
        if url.endswith("/.well-known/oauth-authorization-server/rest/computer/mcp"):
            return {"issuer": p.ISSUER, "authorization_endpoint": p.ISSUER + "/authorize",
                    "registration_endpoint": p.ISSUER + "/register", "token_endpoint": p.ISSUER + "/token",
                    "code_challenge_methods_supported": ["S256"]}
        if url == p.ISSUER + "/register":
            self.assertEqual(data["redirect_uris"], [CALLBACK])
            return {"client_id": "client-fixture"}
        if url == p.ISSUER + "/token":
            self.verifier = data["code_verifier"]
            self.assertEqual(data["redirect_uri"], CALLBACK)
            return {"token_type": "Bearer", "refresh_token": "refresh-fixture", "access_token": "fixture",
                    "scope": "asi:query", "expires_in": 3600}
        if url == p.ISSUER:
            self.assertEqual(data["params"]["name"], "usage_get")
            self.assertEqual(headers["Authorization"], "Bearer fixture")
            return {"jsonrpc": "2.0", "id": data["id"], "result": {"content": [{
                "type": "text", "text": '{"credits":null,"seat":null,"included":null}'}]}}
        self.fail("unexpected destination")

    def connect(self, expires=None):
        with p.database(self.directory) as db:
            db.execute("INSERT INTO connections VALUES(?,?,?,?,?)",
                       (USER, "client", "fixture", "refresh", int(time.time()) + 3600 if expires is None else expires))

    def test_oauth_pkce_owner_binding_replay_private_storage_read_only_probe(self):
        with patch.object(p, "request", side_effect=self.fake_oauth):
            start = p.start(self.directory, USER, CALLBACK)
            params = parse_qs(urlsplit(start["authorization_url"]).query)
            self.assertEqual(params["state"], [start["state"]])
            self.assertEqual(params["redirect_uri"], [CALLBACK])
            with self.assertRaises(p.PersonalError):
                p.finish(self.directory, "another", "code", start["state"])
            p.finish(self.directory, USER, "code", start["state"])
            challenge = base64.urlsafe_b64encode(hashlib.sha256(self.verifier.encode()).digest()).decode().rstrip("=")
            self.assertEqual(params["code_challenge"], [challenge])
            self.assertEqual(params["code_challenge_method"], ["S256"])
            self.assertTrue(p.connected(self.directory, USER))
            self.assertFalse(p.connected(self.directory, "another"))
            with self.assertRaises(p.PersonalError):
                p.finish(self.directory, USER, "code", start["state"])
            self.assertEqual(os.stat(self.directory / "personal-perplexity.sqlite3").st_mode & 0o777, 0o600)

    def test_wrong_redirect_and_expired_state(self):
        for uri in ("https://example.org/perplexity/callback", CALLBACK + "#abc", CALLBACK + "?q",
                    CALLBACK.replace("127.0.0.1", "localhost"), CALLBACK.replace("53211", "99999")):
            with self.assertRaises(p.PersonalError):
                p.validate_redirect(uri)
        with patch.object(p, "request", side_effect=self.fake_oauth):
            state = p.start(self.directory, USER, CALLBACK)["state"]
            with p.database(self.directory) as db:
                db.execute("UPDATE oauth_pending SET expires=0")
            with self.assertRaises(p.PersonalError):
                p.finish(self.directory, USER, "code", state)

    def test_single_refresh_across_connections(self):
        self.connect(expires=100)
        def rotate(url, body, **kw):
            self.assertEqual(body["refresh_token"], "refresh")
            time.sleep(0.03)
            return {"access_token": "renewed", "refresh_token": "rotated", "token_type": "bearer"}
        with patch.object(p, "request", side_effect=rotate) as fetch, ThreadPoolExecutor(2) as pool:
            result = list(pool.map(lambda _: p.access_token(self.directory, USER), range(2)))
        self.assertEqual(result, ["renewed", "renewed"])
        self.assertEqual(fetch.call_count, 1)

    def test_durable_submit_once_and_safe_read_after_restart(self):
        self.connect()
        with patch.object(p, "rpc", side_effect=[NEW_TASK, DONE, DONE]) as rpc, patch.object(p.time, "sleep"):
            self.assertEqual(p.complete(self.directory, *KEY, "fixture"), "answer [1]\n\n[1] https://example.org/ref")
            self.assertTrue(p.has_turn(self.directory, *KEY))
            self.assertFalse(p.has_turn(self.directory, "other", *KEY[1:]))
            p.complete(self.directory, *KEY, "fixture")
            self.assertEqual([x.args[1] for x in rpc.call_args_list], ["tools/call", "tasks/get", "tasks/get"])
            first = rpc.call_args_list[0].args[2]
            self.assertEqual(first["arguments"], {"message": "fixture", "incognito": True, "mode": "light"})
            with self.assertRaises(p.PersonalError):
                p.complete(self.directory, *KEY, "changed")
            self.assertEqual(rpc.call_count, 3)

    def test_ambiguous_network_never_submits_again(self):
        self.connect()
        with patch.object(p, "rpc", side_effect=p.PersonalError(502, "lost")) as rpc:
            for _ in range(2):
                with self.assertRaises(p.PersonalError):
                    p.complete(self.directory, *KEY, "fixture")
        self.assertEqual(rpc.call_count, 1)

    def test_waiting_for_approval_never_accepts_and_no_duplicate_task(self):
        self.connect()
        blocked = {**NEW_TASK, "status": "input_required", "inputRequests": {"anything": {"mode": "form"}}}
        with patch.object(p, "rpc", side_effect=[blocked, DONE]) as rpc:
            with self.assertRaises(p.PersonalError):
                p.complete(self.directory, *KEY, "fixture")
            p.complete(self.directory, *KEY, "fixture")
        self.assertEqual([x.args[1] for x in rpc.call_args_list], ["tools/call", "tasks/get"])

    def test_confirmed_zero_personal_credits_handled_without_spending(self):
        self.connect()
        blocked = {"isError": True, "content": [{"type": "text", "text": '{"event":"insufficient_credits"}'}]}
        with patch.object(p, "rpc", return_value=blocked):
            with self.assertRaises(p.PersonalError) as raised:
                p.complete(self.directory, *KEY, "fixture")
        self.assertEqual(raised.exception.status, 402)
        self.assertFalse(p.has_turn(self.directory, *KEY))

    def test_server_sent_events_filter_notifications_and_other_ids(self):
        stream = io.BytesIO(b'data: {"method":"notifications/progress"}\n\n'
                            b'data: {"id":"another","result":{}}\n\n'
                            b'data: {"id":"a","result":{"ok":true}}\n\n')
        stream.headers = Message()
        stream.headers["Content-Type"] = "text/event-stream; charset=utf-8"
        self.assertEqual(p.read_response(stream, "a")["result"], {"ok": True})


if __name__ == "__main__":
    unittest.main()
