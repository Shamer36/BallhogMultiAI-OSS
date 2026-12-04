import base64
import hashlib
import io
import sqlite3
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import json
import time
import unittest
from unittest.mock import patch

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa

import personal_chatgpt as p


class SIWCTokenTests(unittest.TestCase):
    issuer = "https://auth.openai.com"
    resource = "https://api.openai.com/v1"
    client = "oaiapp_fixture"
    scope = "openid chatgpt.tokens.use.direct resource.invoke"

    @staticmethod
    def b64(data):
        return base64.urlsafe_b64encode(data).rstrip(b"=").decode()

    @classmethod
    def setUpClass(cls):
        cls.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        cls.untrusted = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        nums = cls.key.public_key().public_numbers()
        cls.jwk = {"kty": "RSA", "alg": "RS256", "kid": "test-key", "use": "sig",
                   "n": cls.b64(nums.n.to_bytes((nums.n.bit_length() + 7) // 8, "big")),
                   "e": cls.b64(nums.e.to_bytes((nums.e.bit_length() + 7) // 8, "big"))}
        cls.discovery = {"issuer": cls.issuer, "jwks_uri": cls.issuer + "/.well-known/jwks.json",
                         "id_token_signing_alg_values_supported": ["RS256"]}

    def setUp(self):
        def public_json(url):
            docs = {self.issuer + "/.well-known/openid-configuration": self.discovery,
                    self.issuer + "/.well-known/jwks.json": {"keys": [self.jwk]}}
            self.assertIn(url, docs)
            return docs[url]

        mocked = patch.object(p, "get_json", side_effect=public_json)
        self.fetch = mocked.start()
        self.addCleanup(mocked.stop)
        self.now = int(time.time())
        self.base = dict(sub="provider-user", iss=self.issuer, iat=self.now - 4, exp=self.now + 1800)
        self.identity = dict(self.base, aud=[self.client], nonce="nonce", email="me@example.com", email_verified=True)
        self.access = dict(self.base, aud=self.resource, scope=self.scope, client_id=self.client, nbf=self.now - 2)

    def signed(self, claims, header=None, private=None):
        headers = {"alg": "RS256", "kid": "test-key", **(header or {})}
        parts = [self.b64(json.dumps(obj).encode()) for obj in [headers, claims]]
        signed = ".".join(parts).encode()
        sig = (private or self.key).sign(signed, padding.PKCS1v15(), hashes.SHA256())
        return signed.decode("ascii") + "." + self.b64(sig)

    def credentials(self):
        return {"client_id": self.client, "access_token": self.signed(self.access),
                "id_token": self.signed(self.identity), "scope": self.scope, "token_type": "Bearer"}

    def test_signed_binding_and_hash(self):
        reg = self.credentials()
        digest = hashlib.sha256(reg["access_token"].encode()).digest()[:16]
        reg["id_token"] = self.signed(dict(self.identity, at_hash=self.b64(digest)))
        trusted = p.verify_registration(reg, "nonce")
        self.assertEqual(trusted, {"subject": "provider-user", "workspace_id": self.client,
                                  "expires_at": self.access["exp"], "email": "me@example.com"})
        reg["access_token"] = self.signed(dict(self.access, jti="another-valid-token"))
        with self.assertRaises(p.PersonalError):
            p.verify_registration(reg, "nonce")

    def test_signed_identity_scope_and_time(self):
        invalid = [
            ("id_token", self.identity, dict(iss="https://elsewhere.invalid")),
            ("id_token", self.identity, dict(aud="other")),
            ("id_token", self.identity, dict(azp="other")),
            ("id_token", self.identity, dict(sub="other")),
            ("id_token", self.identity, dict(nonce="other")),
            ("id_token", self.identity, dict(iat=False)),
            ("id_token", self.identity, dict(iat=float("inf"))),
            ("id_token", self.identity, dict(exp=self.now - 1)),
            ("access_token", self.access, dict(aud="another-api")),
            ("access_token", self.access, dict(iss="untrusted")),
            ("access_token", self.access, dict(client_id="oaiapp_unrelated")),
            ("access_token", self.access, dict(scope="openid resource.invoke")),
            ("access_token", self.access, dict(scope=["chatgpt.tokens.use.direct"])),
            ("access_token", self.access, dict(iat=self.now + 360)),
            ("access_token", self.access, dict(nbf=self.now + 360)),
            ("access_token", self.access, dict(nbf=True)),
            ("access_token", self.access, dict(exp=True)),
        ]
        for field, claims, overrides in invalid:
            with self.subTest(field=field, values=overrides):
                reg = self.credentials()
                reg[field] = self.signed({**claims, **overrides})
                with self.assertRaises(p.PersonalError):
                    p.verify_registration(reg, "nonce")

    def test_reject_opaque_unbound_and_untrusted_keys(self):
        for field, claims, headers in [("id_token", self.identity, {"jku": "https://elsewhere.invalid"}),
                                       ("access_token", self.access, {"kid": "elsewhere"}),
                                       ("id_token", self.identity, {"alg": "HS256"})]:
            with self.subTest(field=field, headers=headers):
                reg = self.credentials()
                reg[field] = self.signed(claims, headers)
                with self.assertRaises(p.PersonalError):
                    p.verify_registration(reg, "nonce")
        for override in [
            {"scope": "openid resource.invoke"},
            {"subject": "someone_else"},
            {"token_type": "ToKeN"},
            {"access_token": "opaque"},
            {"access_token": self.signed(self.access, private=self.untrusted)},
            {"id_token": self.signed(self.identity, private=self.untrusted)},
        ]:
            with self.subTest(field=list(override)):
                with self.assertRaises(p.PersonalError):
                    p.verify_registration({**self.credentials(), **override}, "nonce")
        with self.assertRaises(p.PersonalError):
            p.verify_registration(self.credentials(), "nonce", expected_workspace="oaiapp_unrelated")

    def test_refresh_without_id_and_optional_nonce(self):
        reg = self.credentials()
        del reg["id_token"]
        reg["subject"] = self.base["sub"]
        reg["scopes"] = reg.pop("scope").split()
        checked = p.verify_registration(reg, "old", refreshing=True, expected_workspace=self.client)
        self.assertEqual(checked["subject"], reg["subject"])
        self.assertNotIn("email", checked)
        for kwargs in [{"expected_workspace": None}, {"expected_workspace": "oaiapp_other"}]:
            with self.assertRaises(p.PersonalError):
                p.verify_registration(reg, "", refreshing=True, **kwargs)
        with self.assertRaises(p.PersonalError):
            p.verify_registration({**reg, "subject": "other"}, "", refreshing=True, expected_workspace=self.client)
        with self.assertRaises(p.PersonalError):
            p.verify_registration(reg, "old")
        renewed = self.identity.copy()
        del renewed["nonce"]
        reg["id_token"] = self.signed(renewed)
        self.assertEqual(p.verify_registration(reg, "", refreshing=True, expected_workspace=self.client)["email"],
                         "me@example.com")
        reg["id_token"] = self.signed(self.identity)
        with self.assertRaises(p.PersonalError):
            p.verify_registration(reg, "wrong", refreshing=True, expected_workspace=self.client)

    def test_no_unsigned_email_and_no_untrusted_discovery(self):
        reg = self.credentials()
        reg["email"] = "forged@example.com"
        reg["id_token"] = self.signed(dict(self.identity, email_verified=False))
        self.assertNotIn("email", p.verify_registration(reg, "nonce"))
        self.fetch.reset_mock()
        self.fetch.side_effect = lambda _: {**self.discovery, "jwks_uri": "https://elsewhere.invalid"}
        with self.assertRaises(p.PersonalError):
            p.verify_registration(reg, "nonce")
        self.assertEqual(self.fetch.call_count, 1)

    def test_import_ticket_catalog_host_and_owner_isolation(self):
        with tempfile.TemporaryDirectory() as root:
            a = p.prepare(root,"owner")
            other = p.prepare(root,"another")
            self.assertEqual(a["vm_host_id"],other["vm_host_id"])
            self.assertNotEqual(a["nonce"],other["nonce"])
            reg = self.registration(a)
            public = self.fetch.side_effect
            def fixture(url, **kwargs):
                if url == p.MODELS:
                    self.assertEqual(kwargs["access"], reg["access_token"])
                    return {"models":[{"visibility":"internal","slug":"hidden"},{"visibility":"list",
                                       "slug":"fixture-sol","display_name":"fixture"}]}
                return public(url)
            self.fetch.side_effect = fixture
            with self.assertRaises(p.PersonalError):
                p.import_registration(root,"another",a["import_ticket"],a["nonce"],reg)
            with self.assertRaises(p.PersonalError):
                p.import_registration(root,"owner",a["import_ticket"],other["nonce"],reg)
            for _ in range(2):
                self.assertEqual(p.import_registration(root,"owner",a["import_ticket"],a["nonce"],reg),{"connected":True})
            with self.assertRaises(p.PersonalError):
                p.import_registration(root,"owner",a["import_ticket"],a["nonce"],dict(reg,refresh_token="different"))
            self.assertTrue(p.connected(root,"owner"))
            self.assertFalse(p.connected(root,"another"))
            profiles = p.profiles(root,"owner")
            self.assertEqual(profiles[0]["models"],[{"display_name":"fixture","slug":"fixture-sol"}])
            self.assertNotIn(reg["access_token"],str(profiles))
            self.assertNotIn(reg["refresh_token"],str(profiles))
            self.assertTrue(profiles[0]["active"])
            self.assertEqual((Path(root)/"personal-chatgpt.sqlite3").stat().st_mode & 0o777, 0o600)
            self.assertEqual(reg["ext_agent_host_id"],"urn:uuid:local-test-device")
            self.assertEqual(p.prepare(root,"owner")["vm_host_id"],a["vm_host_id"])

    def registration(self, attempt):
        return {**self.credentials(),"id_token":self.signed(dict(self.identity,nonce=attempt["nonce"])),
                "issuer":self.issuer,"subject":self.base["sub"],"refresh_token":"fixture-refresh",
                "expires_in":3600,"ext_agent_host_id":"urn:uuid:local-test-device"}

    def test_no_visible_model_and_failed_signature_keep_former_profile(self):
        with tempfile.TemporaryDirectory() as root:
            a = p.prepare(root,"owner")
            reg = self.registration(a)
            with patch.object(p,"catalog",return_value=[{"slug":"first","display_name":"first"}]):
                p.import_registration(root,"owner",a["import_ticket"],a["nonce"],reg)
            b = p.prepare(root,"owner")
            new = self.registration(b)
            with patch.object(p,"catalog",side_effect=p.PersonalError(403,"no catalog")), self.assertRaises(p.PersonalError):
                p.import_registration(root,"owner",b["import_ticket"],b["nonce"],new)
            bad = dict(new, id_token=self.signed(dict(self.identity,nonce=b["nonce"]),private=self.untrusted))
            with self.assertRaises(p.PersonalError):
                p.import_registration(root,"owner",b["import_ticket"],b["nonce"],bad)
            self.assertEqual(p.access(root,"owner"), (reg["access_token"],[{"slug":"first","display_name":"first"}]))

    def test_rotating_refresh_only_once_and_invalid_grant_clears_tokens(self):
        with tempfile.TemporaryDirectory() as root:
            a = p.prepare(root,"owner")
            reg = dict(self.registration(a),expires_in=5)
            with patch.object(p,"catalog",return_value=[{"slug":"first","display_name":"first"}]):
                p.import_registration(root,"owner",a["import_ticket"],a["nonce"],reg)
            fresh = self.signed(dict(self.access,jti="refreshed"))
            public = self.fetch.side_effect
            rotations = []
            def rotate(url, **kwargs):
                if url == p.TOKEN_URL:
                    rotations.append(kwargs["data"])
                    return {"access_token":fresh,"refresh_token":"replacement","token_type":"Bearer","expires_in":1700}
                return public(url)
            self.fetch.side_effect = rotate
            with ThreadPoolExecutor(max_workers=2) as pool:
                got = list(pool.map(lambda _:p.access(root,"owner")[0], [1,2]))
            self.assertEqual(got,[fresh,fresh])
            self.assertEqual(rotations,[{"grant_type":"refresh_token","resource":p.RESOURCE,"client_id":self.client,
                                         "refresh_token":"fixture-refresh"}])
            with sqlite3.connect(Path(root)/"personal-chatgpt.sqlite3") as db:
                db.execute("UPDATE profiles SET expiry=?", (int(time.time()),))
            self.fetch.side_effect = p.RemoteError(400,"invalid_grant")
            with self.assertRaises(p.PersonalError):
                p.access(root,"owner")
            self.assertFalse(p.connected(root,"owner"))
            self.assertEqual(p.profiles(root,"owner")[0]["client_id"],self.client)
            with sqlite3.connect(Path(root)/"personal-chatgpt.sqlite3") as db:
                self.assertIsNone(db.execute("SELECT grant_data FROM profiles").fetchone()[0])

    def test_retry_uses_pending_candidate_and_never_exchanges_rotating_token_twice(self):
        with tempfile.TemporaryDirectory() as root:
            a = p.prepare(root,"owner")
            reg = dict(self.registration(a),expires_in=5)
            with patch.object(p,"catalog",return_value=[{"slug":"first","display_name":"first"}]):
                p.import_registration(root,"owner",a["import_ticket"],a["nonce"],reg)
            refreshes = []
            public = self.fetch.side_effect
            def recover(url, **kwargs):
                if url == p.TOKEN_URL:
                    refreshes.append(True)
                    return {"access_token":self.signed(self.access), "refresh_token":"new","expires_in":1700}
                if url == p.DISCOVERY and len(refreshes)==1:
                    refreshes.append(False)
                    raise p.PersonalError(503,"offline")
                return public(url)
            self.fetch.side_effect=recover
            with self.assertRaises(p.PersonalError):
                p.access(root,"owner")
            self.assertTrue(p.access(root,"owner")[0])
            self.assertEqual(refreshes,[True,False])


class StreamTests(unittest.TestCase):
    @staticmethod
    def wire(events):
        return io.BytesIO(b"".join(b"data: " + json.dumps(event).encode() + b"\r\n\r\n" for event in events))

    def test_stream_requires_completion_and_ignores_reasoning(self):
        events = [{"type":"response.reasoning_text.delta","delta":"private"},
                  {"type":"response.output_text.delta","delta":"да"},
                  {"type":"response.completed","response":{"status":"completed"}}]
        self.assertEqual(p.stream_text(self.wire(events)), "да")
        for tail in ([], [{"type":"error"}], [{"type":"response.incomplete"}],
                     [{"type":"response.output_item.added","item":{"type":"function_call"}}],
                     [{"type":"response.completed","response":{"status":"failed"}}]):
            with self.assertRaises(p.PersonalError):
                p.stream_text(self.wire(events[:2]+tail))

    def test_no_tool_request_and_refuse_uncataloged_model(self):
        import email.message
        from contextlib import contextmanager
        replies = self.wire([{"type":"response.output_text.delta","delta":"ok"},
                             {"type":"response.completed","response":{"status":"completed"}}])
        replies.headers=email.message.Message()
        replies.headers["Content-Type"]="text/event-stream"
        calls=[]
        @contextmanager
        def send(url, **kwargs):
            calls.append((url,kwargs))
            yield replies
        with patch.object(p,"exchange",send), patch.object(p,"access",return_value=("private",[{"slug":"visible"}])):
            with self.assertRaises(p.PersonalError):
                p.complete(None,"owner","question","hidden")
            self.assertEqual(p.complete(None,"owner","question"),"ok")
        url,kwargs=calls[0]
        self.assertEqual(url,"https://api.openai.com/v1/responses")
        self.assertEqual(kwargs["data"],{"model":"visible","store":False,"stream":True,
                                         "input":[{"role":"user","content":"question"}]})
        self.assertEqual(kwargs["access"],"private")

    def test_direct_response_can_omit_content_type_but_must_supply_a_completed_stream(self):
        from email.message import Message

        delta = {"type": "response.output_text.delta", "delta": "ok"}
        end = {"type": "response.completed", "response": {"status": "completed"}}
        with patch.object(p, "access", return_value=("fixture", [{"slug": "visible"}])):
            for events, mime, expected in (([delta, end], None, "ok"), ([delta], None, None),
                                            ([delta, end], "text/html", None)):
                with self.subTest(mime=mime, completed=end in events):
                    reply = self.wire(events)
                    reply.headers = Message()
                    if mime:
                        reply.headers["Content-Type"] = mime
                    with patch.object(p, "exchange", return_value=reply):
                        if expected:
                            self.assertEqual(p.complete(None, "owner", "question"), expected)
                        else:
                            with self.assertRaises(p.PersonalError):
                                p.complete(None, "owner", "question")
