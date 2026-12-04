"""Offline gateway checks. Isolate billing, OAuth, and the personal-account boundary."""
import http.client
import io
import json
import sys
import threading
import unittest
from collections import OrderedDict
from functools import partial
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError

from server import (Gateway, NoRedirect, PerplexityCreditsExhausted, Problem, ProviderContext,
                    completion, perplexity_request, route, settings, validate)


def fixture(agent):
    return {"chat_id":"room", "message_id":"message", "text":"сверь источники",
            "members":[agent], "recipients":[agent], "allow_delegation":False}


def http_failure(code, body):
    return HTTPError("https://upstream.test/secret", code, "", {}, io.BytesIO(json.dumps(body).encode()))


class PersonalFailure(Exception):
    status = 503


class ProviderTest(unittest.TestCase):
    def setUp(self):
        self.computer = MagicMock()
        self.computer.PersonalError = PersonalFailure
        self.computer.connected.return_value = True
        self.computer.has_turn.return_value = False
        self.computer.complete.return_value = "результат"
        self.addCleanup(patch.stopall)
        patch.dict(sys.modules, personal_perplexity=self.computer).start()
        self.google = patch("server.personal_google").start()
        self.google.available.return_value = True
        self.s = SimpleNamespace(providers={"perplexity":("key","sonar"), "claude":("key","claude-fixture")},
                                 accounts=SimpleNamespace(path=Path("/fixture/accounts.sqlite3")),
                                 owner_email="owner@example.test")
        self.msg = fixture("perplexity")

    def context(self, email="owner@example.test"):
        return ProviderContext(self.s, {"authenticated":True, "user":{"id":"opaque","email":email}})

    def test_agent_api_accepts_sonar_settings_and_retains_citations_for_delegation(self):
        self.msg.update(members=["perplexity","claude"], allow_delegation=True)
        for old, effort in (("sonar","fast"), ("sonar-pro","fast"), ("sonar-reasoning-pro","low"),
                            ("sonar-deep-research","high"), ("medium","medium")):
            self.assertEqual(perplexity_request(old, "", [])["effort"], effort)
        self.assertEqual(perplexity_request("openai/example", "", [])["model"], "openai/example")
        output = {"output": [
            {"type":"search_results","results":[{"id":2,"url":"https://example.test/used"},
                                                 {"id":1,"url":"https://example.test/unused"}]},
            {"type":"message","content":[{"type":"output_text","text":"факт [2]\ndelegate: @claude"}]}]}
        replies = [output, {"content":[{"type":"text","text":"проверено"}]}]
        ctx = self.context()
        with patch("server.build_opener") as opener:
            opener.return_value.open.side_effect = [io.BytesIO(json.dumps(r).encode()) for r in replies]
            answer = route(self.msg, ctx.providers, {}, complete=partial(ctx.complete, self.msg))["messages"]
            req = opener.return_value.open.call_args_list[0].args[0]
            self.assertIsInstance(opener.call_args.args[0], NoRedirect)
            self.assertEqual(req.full_url, "https://api.perplexity.ai/v1/agent")
            self.assertEqual(opener.return_value.open.call_args_list[0].kwargs["timeout"], 45)
            data = json.loads(req.data)
            self.assertEqual((data["effort"], data["tools"]), ("fast", [{"type":"web_search"}]))
            self.assertEqual(data["input"][0]["type"], "message")
        self.assertEqual([x["author"] for x in answer], ["perplexity", "claude"])
        self.assertIn("[2] https://example.test/used", answer[0]["text"])
        self.assertNotIn("unused", answer[0]["text"])
        self.assertEqual(answer[1]["reply_to"], answer[0]["id"])
        self.computer.complete.assert_not_called()

    def test_switch_only_for_confirmed_depletion(self):
        cases = [(401, {"error":"insufficient credits"}, False),
                 (429, {"error":{"code":"insufficient_credits"}}, False),
                 (403, {"error":{"message":"out of credits"}}, False),
                 (402, {"error":{"message":"a billing issue"}}, False),
                 (402, {"detail":"insufficient credits"}, True),
                 (402, {"error":{"code":"insufficient_credits"}}, True)]
        for status, body, switch in cases:
            with self.subTest(status=status, body=body), patch("server.build_opener") as opener:
                self.computer.complete.reset_mock()
                opener.return_value.open.side_effect = http_failure(status, body)
                ctx = self.context()
                if switch:
                    reply = route(self.msg, ctx.providers, {}, complete=partial(ctx.complete, self.msg))
                    self.assertIn("личный аккаунт", reply["messages"][0]["text"])
                    self.computer.complete.assert_called_once()
                    self.assertEqual(self.computer.complete.call_args.args[:4], (Path("/fixture"),"opaque","room","message"))
                else:
                    with self.assertRaises(Problem) as failure:
                        route(self.msg, ctx.providers, {}, complete=partial(ctx.complete, self.msg))
                    self.assertEqual(failure.exception.status, 502)
                    self.computer.complete.assert_not_called()

    def test_known_computer_task_resumes_without_api_or_new_connection(self):
        self.computer.has_turn.return_value = True
        self.computer.connected.return_value = False
        ctx = self.context()
        with patch("server.completion") as api:
            reply = route(self.msg, ctx.providers, {}, complete=partial(ctx.complete, self.msg))
            api.assert_not_called()
        self.assertIn("результат", reply["messages"][0]["text"])
        self.computer.complete.assert_called_once()

    def test_billing_error_without_connected_or_owned_account(self):
        self.computer.connected.return_value = False
        for email in ["owner@example.test", "guest@example.test"]:
            ctx = self.context(email)
            with patch("server.completion", side_effect=PerplexityCreditsExhausted()):
                with self.assertRaises(PerplexityCreditsExhausted) as failure:
                    route(self.msg, ctx.providers, {}, complete=partial(ctx.complete, self.msg))
                self.assertEqual(failure.exception.status, 402)
            self.computer.complete.assert_not_called()
        self.assertEqual(self.computer.connected.call_count, 1)

    def test_chatgpt_mention_accepts_legacy_handle_and_keeps_stored_id(self):
        for handle in ("chatgpt", "gpt"):
            msg = {**fixture("claude"),"members":["claude","gpt"],"allow_delegation":True}
            available = {m: ("test","model") for m in msg["members"]}
            def respond(agent, key, instruction, messages):
                if agent == "claude":
                    self.assertIn("@chatgpt", instruction)
                    return "проверь\ndelegate: @" + handle
                self.assertEqual(agent, "gpt")
                return "проверено"
            answer = route(msg, available, {}, complete=respond)["messages"]
            self.assertTrue(answer[0]["text"].endswith("@chatgpt"))
            self.assertEqual(answer[1]["author"], "gpt")
            self.assertEqual(answer[1]["reply_to"], answer[0]["id"])

    def test_owner_scopes_personal_providers_and_authorization(self):
        owner = self.context()
        guest = self.context("guest@example.test")
        self.assertIn("gemini", owner.status()["personal_connected"])
        self.assertNotIn("gemini", guest.status()["agents"])
        self.assertEqual(guest.status()["personal_connectable"], [])
        self.assertEqual(guest.status()["personal_connected"], [])
        with self.assertRaises(Problem):
            validate(fixture("gemini"), guest.providers)
        with self.assertRaises(Problem):
            guest.authorization("/api/personal/perplexity/start", {"redirect_uri":"x"})
        self.computer.start.assert_not_called()
        args = {"redirect_uri":"http://127.0.0.1:12345/perplexity/callback"}
        owner.authorization("/api/personal/perplexity/start", args)
        self.computer.start.assert_called_once_with(Path("/fixture"), "opaque", args["redirect_uri"])
        owner.authorization("/api/personal/perplexity/finish", {"code":"test","state":"state"})
        self.computer.finish.assert_called_once_with(Path("/fixture"), "opaque", "test", "state")
        with patch("server.completion") as api:
            self.google.complete.return_value = "ответ gemini"
            msg = fixture("gemini")
            reply = route(msg, owner.providers, {}, complete=partial(owner.complete,msg))
            self.assertEqual(reply["messages"][0]["text"], "ответ gemini")
            api.assert_not_called()

    def test_personal_http_endpoints_require_owner_login_origin_and_csrf(self):
        def identity(token):
            if token not in {"owner", "guest"}:
                return None
            return {"mode":"accounts","authenticated":True, "csrf_token":"test-csrf",
                    "user":{"id":"id-" + token, "email":token + "@example.test"}}

        with ThreadingHTTPServer(("127.0.0.1", 0), Gateway) as server:
            server.accounts = SimpleNamespace(session=identity, path=self.s.accounts.path)
            server.providers, server.owner_email = self.s.providers, self.s.owner_email
            server.origin = "https://example.test"
            server.receipts, server.turn_lock = OrderedDict(), threading.Lock()
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                def post(path, body, who="owner", csrf="test-csrf", origin=server.origin):
                    c = http.client.HTTPConnection(*server.server_address, timeout=5)
                    c.request("POST", path, json.dumps(body), {"Content-Type":"application/json",
                              "Cookie":"__Host-ballhog=" + who, "Origin":origin, "X-CSRF-Token":csrf})
                    r = c.getresponse()
                    result = (r.status, json.loads(r.read()))
                    c.close()
                    return result

                path = "/api/personal/perplexity/start"
                body = {"redirect_uri":"http://127.0.0.1:12345/perplexity/callback",
                        "user_id":"id-owner", "email":"owner@example.test"}
                self.assertEqual(post(path,body,who="anonymous")[0], 401)
                self.assertEqual(post(path,body,who="guest")[0], 403)
                self.assertEqual(post(path,body,csrf="invalid")[0], 403)
                self.assertEqual(post(path,body,origin="https://other.invalid")[0], 403)
                self.computer.start.assert_not_called()
                self.computer.start.return_value = {"authorization_url":"https://example.test/auth","state":"state"}
                self.assertEqual(post(path,body)[0], 200)
                self.computer.start.assert_called_once_with(Path("/fixture"), "id-owner", body["redirect_uri"])
                self.computer.connected.return_value = False
                with patch("server.completion", side_effect=PerplexityCreditsExhausted()):
                    code, billing = post("/api/messages", self.msg)
                    self.assertEqual((code,billing["error_code"]), (402,"perplexity_credits_exhausted"))
            finally:
                server.shutdown()

    def test_no_developer_gpt_or_missing_primary_fallback(self):
        providers, _ = settings({"OPENAI_API_KEY":"fixture"})
        self.assertNotIn("gpt",providers)
        self.s.providers.pop("perplexity")
        ctx = self.context()
        with self.assertRaises(Problem):
            route(self.msg, ctx.providers, {}, complete=partial(ctx.complete,self.msg))
        self.computer.complete.assert_not_called()


if __name__ == "__main__":
    unittest.main()
