import io
import json
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

import model_options as mo


class ModelOptionTests(unittest.TestCase):
    def setUp(self):
        mo._cache.clear()

    def api(self, agent, rows, key="unused-test-key", default=""):
        with patch.object(mo, "_load", return_value=rows):
            return mo.discover(agent, (key, default))

    def test_api_catalog_scope_expiry_and_copy(self):
        def rows(agent, token):
            return [{"type": "model", "id": "claude-" + token, "display_name": "Claude"}]
        with patch.object(mo, "_load", side_effect=rows) as load:
            first = mo.discover("claude", ("first", "claude-first"))
            first["models"][0]["id"] = "changed"
            same = mo.discover("claude", ("first", "claude-first"))
            self.assertEqual(same["models"][0]["id"], "claude-first")
            other = mo.discover("claude", ("second", "claude-first"))
            self.assertEqual(load.call_count, 2)
            self.assertIsNone(other["default_model"])
            with self.assertRaises(mo.ModelOptionError):
                mo.authorize(other, "claude-first")
            with patch.object(mo, "monotonic", return_value=10**14):
                mo.discover("claude", ("first", "claude-first"))
            self.assertEqual(load.call_count, 3)

    def test_claude_fast_is_model_specific_including_beta_and_ordinary_haiku(self):
        models = ("claude-opus-5", "claude-opus-5-5", "claude-fable-5-2",
                  "claude-mythos-5-2", "claude-haiku-5-5", "claude-opus-4-6")
        cat = self.api("claude", [{"id": s, "type": "model"} for s in models], default=models[-2])
        for model in models[:4]:
            self.assertEqual(mo.authorize(cat, model, "fast"), (model, "fast"))
            body, headers = mo.transport("claude", model, "fast")
            self.assertEqual(body, {"speed": "fast"})
            self.assertEqual("anthropic-beta" in headers, model == "claude-opus-5")
        for model in models[-2:]:
            self.assertEqual(mo.transport("claude", model), ({"service_tier":"standard_only"}, {}))
            with self.assertRaises(mo.ModelOptionError):
                mo.authorize(cat, model, "fast")
            with self.assertRaises(mo.ModelOptionError):
                mo.transport("claude", model, "fast")

    def test_perplexity_effort_is_automatic_model_selection_not_paid_priority(self):
        ids = ("openai/gpt-6.2-sol", "google/gemini-4-neon", "openai/gpt-future")
        cat = self.api("perplexity", [{"object": "model", "id": s} for s in ids], default="fast")
        self.assertEqual(cat["default_model"], "fast")
        self.assertEqual(mo.authorize(cat, "fast"), ("fast", "standard"))
        self.assertIn("автовыбор", cat["models"][-1]["label"])
        body, headers = mo.transport("perplexity", ids[0], "fast")
        self.assertEqual((body, headers), ({"service_tier": "priority"}, {}))
        for model in ("fast", *ids[1:]):
            with self.subTest(model=model), self.assertRaises(mo.ModelOptionError):
                mo.authorize(cat, model, "fast")
        with self.assertRaises(mo.ModelOptionError):
            mo.authorize(cat, "openai/gpt-6.1-sol", "fast")  # missing from this connection

    def test_openai_live_catalog_visibility_entitlements_and_wrong_profile(self):
        current = [{"slug":"modern","visibility":"list","service_tiers":[{"id":"priority"}]},
                   {"slug":"legacy","visibility":"list","additional_speed_tiers":["fast"]},
                   {"slug":"basic","visibility":"list","supported_reasoning_levels":["fast"]},
                   {"slug":"hidden","visibility":"hide"},{"slug":"missing-visibility"}]
        with patch.object(mo, "_load", return_value=current):
            cat = mo.discover("gpt", "account-one")
        self.assertEqual([x["id"] for x in cat["models"]], ["modern", "legacy", "basic"])
        self.assertEqual(cat["default_model"], "modern")
        for model in ("modern", "legacy"):
            self.assertEqual(mo.authorize(cat, model, "fast"), (model, "fast"))
            self.assertEqual(mo.transport("gpt", model, "fast", personal_models=current),
                             ({"service_tier":"priority"}, {}))
            with self.assertRaises(mo.ModelOptionError):
                mo.transport("gpt", model, "fast", personal_models=[{"slug":model}])
        with self.assertRaises(mo.ModelOptionError):
            mo.authorize(cat, "basic", "fast")
        self.assertEqual(mo.transport("gpt", "modern", "standard"), ({"service_tier":"default"}, {}))

    def test_google_only_attested_models_and_only_standard(self):
        name = "gemini-4-hydrogen-medium"
        cat = mo.discover("gemini", personal_models={name:"Gemini Hydrogen", "gemini-x":"Gemini X"})
        self.assertEqual(cat["default_model"], name)
        self.assertEqual(mo.authorize(cat, "gemini-x"), ("gemini-x", "standard"))
        self.assertEqual(mo.transport("gemini", "gemini-x"), ({}, {}))
        with self.assertRaises(mo.ModelOptionError):
            mo.authorize(cat, "gemini-x", "fast")
        with self.assertRaises(mo.ModelOptionError):
            mo.authorize(cat, "unknown")

    def test_unavailable_models_are_not_advertised_even_if_configured(self):
        with self.assertRaises(mo.ModelOptionError):
            self.api("claude", [{"type":"model","id":"claude-\nsecret"}], default="claude-missing")
        for credentials in (None, ("","x"), ("key\nnext", "x")):
            with self.subTest(credentials=credentials), self.assertRaises(mo.ModelOptionError):
                mo.discover("perplexity", credentials)
        with self.assertRaises(mo.ModelOptionError):
            mo.discover("gemini", personal_models={}, personal_computer_connected=True)

    def test_network_is_bounded_no_redirect_and_errors_do_not_echo_secret(self):
        class FakeOpener:
            def __init__(self, value):
                self.value = value
            def open(self, request, timeout):
                self.request = request
                self.timeout = timeout
                return io.BytesIO(self.value)
        for agent, field, key in (("claude","X-api-key","data"),("perplexity","Authorization","data"),
                                  ("gpt","Authorization","models")):
            opener = FakeOpener(json.dumps({key: []}).encode())
            with patch.object(mo, "build_opener", return_value=opener) as factory:
                self.assertEqual(mo._load(agent, "test-secret"), [])
            self.assertIsInstance(factory.call_args.args[0], mo.NoRedirect)
            self.assertEqual(opener.request.full_url, mo.API_MODELS[agent])
            self.assertIn("test-secret", opener.request.headers[field])
            self.assertEqual(opener.request.get_method(), "GET")
            self.assertLessEqual(opener.timeout, 5)
        for body in (b"a" * (mo.MAX_BYTES + 1), b"[]", b'{"has_more":true,"data":[]}', b"{"):
            with patch.object(mo,"build_opener",return_value=FakeOpener(body)), self.assertRaises(mo.ModelOptionError):
                mo._load("claude", "secret")
        with patch.object(mo, "build_opener") as factory:
            factory.return_value.open.side_effect = HTTPError(mo.API_MODELS["perplexity"], 401, "test-secret", {}, None)
            with self.assertRaises(mo.ModelOptionError) as err:
                mo._load("perplexity", "test-secret")
            self.assertEqual(err.exception.status, 403)
            self.assertNotIn("test-secret", str(err.exception))

    def test_paid_speed_requires_observed_acknowledgement(self):
        self.assertIn("подтвердил ускоренный", mo.speed_note("claude", {"usage":{"speed":"fast"}}))
        for provider in ("gpt","perplexity"):
            self.assertIn("подтвердил ускоренный", mo.speed_note(provider, {"service_tier":"priority"}))
            self.assertIn("другом режиме", mo.speed_note(provider, {"service_tier":"default"}))
        for reply in ({}, {"speed":"fast"}, {"usage":{"speed":["fast"]}}):
            self.assertIn("не подтвердил", mo.speed_note("claude", reply))


if __name__ == "__main__":
    unittest.main()
