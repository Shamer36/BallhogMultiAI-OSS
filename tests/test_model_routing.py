"""Model and paid-speed selection through the real gateway entry points, offline."""
import http.client
import io
import json
import threading
import unittest
from collections import OrderedDict
from email.message import Message
from functools import partial
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import accounts
import model_options
import personal_chatgpt
import server


def message(agent, **extra):
    return {"chat_id": "chat", "message_id": "m", "text": "проверь",
            "members": [agent], "recipients": [agent], **extra}


def person(owner=True):
    return {"authenticated": True, "csrf_token": "fixture",
            "user": {"id": "owner" if owner else "guest", "email": "me@example.test" if owner else "guest@example.test"}}


def run_turn(ctx, data):
    server.validate(data, ctx.providers)
    ctx.preflight(data, {})
    return server.route(data, ctx.providers, {}, complete=partial(ctx.complete, data))["messages"]


class ModelRoutingTest(unittest.TestCase):
    def setUp(self):
        self.accounts = SimpleNamespace(path=Path("/fixture/accounts.sqlite3"),
                                        session=lambda token: person() if token == "owner" else None)
        self.runtime = SimpleNamespace(accounts=self.accounts, owner_email="me@example.test", self_hosted_chatgpt=True,
                                      providers={"gpt": ("legacy", "never-use"), "claude": ("key", "claude-opus-5"),
                                                 "perplexity": ("key", "sonar")})
        self.google = self.start_patch("server.personal_google")
        self.google.model_choices.return_value = {"gemini-test": "Gemini"}
        self.google.available.return_value = True
        self.chat = self.start_patch("server.personal_chatgpt.connected", return_value=True)
        self.start_patch("server.personal_chatgpt.profiles", return_value=[])
        self.personal = self.start_patch("server.personal_chatgpt.model_choices", return_value=[
            {"slug": "one", "display_name": "One"}, {"slug": "two", "display_name": "Two",
                                                    "service_tiers": [{"id": "priority"}]}])
        self.rows = self.start_patch("model_options._rows", side_effect=lambda agent, _: [
            {"type": "model", "id": "claude-opus-5"}] if agent == "claude" else [
            {"object": "model", "id": "openai/gpt-6.2-sol"}])
        self.turn = self.start_patch("personal_perplexity.has_turn", return_value=False)
        self.linked = self.start_patch("personal_perplexity.connected", return_value=True)
        self.ctx = server.ProviderContext(self.runtime, person())

    def start_patch(self, name, **kwargs):
        patcher = patch(name, **kwargs)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def test_api_receives_supported_selected_model_and_paid_speed(self):
        examples = [
            ("claude", "claude-opus-5", {"content":[{"type":"text", "text":"ответ"}], "usage":{"speed":"fast"}}),
            ("perplexity", "openai/gpt-6.2-sol", {"output":[{"type":"message", "content":[
                {"type":"output_text","text":"ответ"}]}], "service_tier":"default"}),
        ]
        for agent, model, reply in examples:
            with self.subTest(agent=agent), patch("server.build_opener") as upstream:
                upstream.return_value.open.return_value = io.BytesIO(json.dumps(reply).encode())
                data = message(agent, model_options={agent: {"model": model, "speed": "fast"}})
                answer = run_turn(self.ctx, data)[0]["text"]
                body = json.loads(upstream.return_value.open.call_args.args[0].data)
                self.assertEqual(body["model"], model)
                if agent == "claude":
                    self.assertEqual(body["speed"], "fast")
                    self.assertIn("подтвердил", answer)
                else:
                    self.assertEqual(body["service_tier"], "priority")
                    self.assertIn("другом режиме", answer)

    def test_unsupported_choice_blocks_initial_recipients_before_any_provider(self):
        data = message("claude", members=["claude", "gemini"], recipients=["claude", "gemini"],
                       model_options={"gemini":{"model":"gemini-test","speed":"fast"}})
        with patch("server.completion") as api, self.assertRaises(model_options.ModelOptionError) as fail:
            run_turn(self.ctx, data)
        self.assertEqual(fail.exception.status, 409)
        api.assert_not_called()
        self.google.complete.assert_not_called()

    def test_selected_model_is_verified_on_current_personal_account_without_api_fallback(self):
        with patch("server.personal_chatgpt.complete", return_value="ответ") as chat, patch("server.completion") as api:
            run_turn(self.ctx, message("gpt", model_options={"gpt":{"model":"two","speed":"fast"}}))
            self.personal.assert_called_once_with(Path("/fixture"), "owner")
            self.assertEqual(chat.call_args.args[3], "two")
            self.assertEqual(chat.call_args.kwargs, {"speed":"fast"})
            with self.assertRaises(model_options.ModelOptionError):
                run_turn(self.ctx, message("gpt", model_options={"gpt":{"model":"one","speed":"fast"}}))
            chat.assert_called_once()
            self.chat.return_value = False
            for actor in (person(), person(False)):
                with self.assertRaises(server.Problem):
                    run_turn(server.ProviderContext(self.runtime, actor), message("gpt"))
            api.assert_not_called()

    def test_pick_gemini_model_but_no_speed(self):
        self.google.complete.return_value = "результат"
        run_turn(self.ctx, message("gemini", model_options={"gemini": {"model":"gemini-test"}}))
        self.assertEqual(self.google.complete.call_args.kwargs, {"model":"gemini-test"})

    def test_quote_skips_other_members_and_defaults_do_not_discover_or_buy_speed(self):
        data = message("claude", members=["claude","gpt"], model_options={"gpt":{"model":"stale", "speed":"fast"}},
                       reply_to="q", history=[{"id":"q", "author":"claude", "text":"ответ"}], allow_delegation=True)
        with patch("server.completion", return_value="ответ\ndelegate: @chatgpt") as call:
            replies = run_turn(self.ctx, data)
            self.assertEqual([msg["author"] for msg in replies], ["claude"])
            self.assertEqual(call.call_args.kwargs, {})
            self.personal.assert_not_called()
            self.rows.assert_not_called()

    def test_paid_speed_delegation_applies_only_explicit_setting_for_called_agent(self):
        base = message("claude", members=["claude","gpt"], allow_delegation=True)
        with patch("server.completion", return_value="ответ\ndelegate: @chatgpt") as api, \
             patch("server.personal_chatgpt.complete", return_value="итог") as chat:
            run_turn(self.ctx, base)
            self.assertEqual(chat.call_args.kwargs, {})
            self.personal.assert_not_called()
            replies = run_turn(self.ctx, {**base, "model_options":{"gpt":{"model":"two", "speed":"fast"}}})
            self.assertEqual([msg["author"] for msg in replies], ["claude","gpt"])
            self.assertEqual(chat.call_args.kwargs, {"speed":"fast"})
            self.assertEqual(api.call_args.kwargs, {})
            self.rows.assert_not_called()

    def test_computer_receipt_does_not_spend_on_api_and_reports_its_separate_mode(self):
        data = message("perplexity", model_options={"perplexity":{"model":"openai/gpt-6.2-sol","speed":"fast"}})
        with patch("personal_perplexity.complete", return_value="ответ"), \
             patch("server.completion", side_effect=server.PerplexityCreditsExhausted()) as primary:
            first = run_turn(self.ctx, data)[0]["text"]
            self.assertIn("light", first)
            self.assertIn("выбранные модель и скорость api", first)
            self.assertEqual(primary.call_count, 1)
            self.turn.return_value = True
            self.rows.reset_mock()
            again = run_turn(server.ProviderContext(self.runtime, person()), data)[0]["text"]
            self.assertEqual(again, first)
            self.rows.assert_not_called()
            self.assertEqual(primary.call_count, 1)

    def test_http_catalog_requires_session_loads_only_requested_agent(self):
        with ThreadingHTTPServer(("127.0.0.1", 0), server.Gateway) as httpd:
            vars(httpd).update(vars(self.runtime))
            httpd.origin = "https://example.test"
            httpd.turn_lock, httpd.receipts = threading.Lock(), OrderedDict()
            threading.Thread(target=httpd.serve_forever, daemon=True).start()
            def call(path, *, login=True, data=None):
                connection = http.client.HTTPConnection(*httpd.server_address, timeout=5)
                try:
                    headers = {"Cookie": accounts.COOKIE + ("=owner" if login else "=guest"),
                               "Origin": httpd.origin, "X-CSRF-Token": "fixture", "Content-Type":"application/json"}
                    connection.request("POST" if data else "GET", path, json.dumps(data) if data else None, headers)
                    response = connection.getresponse()
                    return response.status, json.loads(response.read())
                finally:
                    connection.close()
            try:
                self.assertEqual(call("/api/model-options?agent=gpt", login=False)[0], 401)
                self.assertEqual(call("/api/status")[0], 200)
                self.assertEqual(call("/api/model-options?agent=gpt&agent=gemini")[0], 400)
                self.personal.assert_not_called()
                self.rows.assert_not_called()
                status, result = call("/api/model-options?agent=gpt")
                self.assertEqual(status, 200)
                self.assertEqual(result["models"][1]["speeds"], ["standard","fast"])
                self.assertNotIn("legacy", str(result))
                self.assertEqual(call("/api/messages", data=message("gpt", model_options={"gpt":{"model":"one",
                                                                                              "speed":"fast"}}))[0], 409)
                self.assertEqual(call("/api/messages", data=message("gpt", model_options={"claude":{
                    "model":"claude-opus-5"}}))[0], 400)
                self.assertEqual(call("/api/model-options?agent=perplexity")[1]["default_model"], "fast")
            finally:
                httpd.shutdown()

    def test_chatgpt_final_stream_reports_paid_speed_and_request_uses_selected_model(self):
        models = [{"slug": "paid", "additional_speed_tiers": ["fast"]}]
        events = [{"type":"response.output_text.delta","delta":"ответ"},
                  {"type":"response.completed", "response":{"status":"completed","service_tier":"priority"}}]
        stream = io.BytesIO(b"".join(b"data: " + json.dumps(event).encode() + b"\n\n" for event in events))
        stream.headers = Message()
        stream.headers["Content-Type"] = "text/event-stream"
        with patch("personal_chatgpt.access", return_value=("private-fixture", models)), \
             patch("personal_chatgpt.exchange", return_value=stream) as exchange:
            text = personal_chatgpt.complete(Path("/fixture"), "owner", "привет", "paid", speed="fast")
            self.assertIn("подтвердил", text)
            self.assertTrue(text.endswith("ответ"))
            self.assertEqual(exchange.call_args.kwargs["data"]["model"], "paid")
            self.assertEqual(exchange.call_args.kwargs["data"]["service_tier"], "priority")
            self.assertNotIn("tools", exchange.call_args.kwargs["data"])
