"""Exercise the local callback and the site-to-PC pairing boundary without a live account."""
import http.client
import io
import json
import socket
import ssl
import tempfile
import threading
import time
import unittest
import zipfile
from contextlib import closing, contextmanager
from http.server import ThreadingHTTPServer
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.error import URLError
from urllib.request import urlopen
from unittest.mock import patch

import accounts
import chatgpt_desktop as desktop
import personal_chatgpt as plan
import server


@contextmanager
def gateway():
    with tempfile.TemporaryDirectory() as root, ThreadingHTTPServer(("127.0.0.1", 0), server.Gateway) as httpd:
        httpd.accounts = accounts.Accounts(root)
        httpd.owner_email = "owner@example.test"
        httpd.self_hosted_chatgpt = True
        httpd.providers = {}
        httpd.origin = "https://messenger.example.test"
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        try:
            yield httpd
        finally:
            httpd.shutdown()


def browser_headers(httpd, email):
    token = httpd.accounts.authenticate({
        "email": email, "password": "synthetic test password", "invite": httpd.accounts.issue(email),
    }, registering=True)
    return token, {"Origin": httpd.origin, "Cookie": f"{accounts.COOKIE}={token}",
                   "X-CSRF-Token": httpd.accounts.session(token)["csrf_token"]}


def post(httpd, path, headers=None, body=None):
    with closing(http.client.HTTPConnection(*httpd.server_address, timeout=5)) as conn:
        conn.request("POST", path, json.dumps(body or {}), {"Content-Type": "application/json", **(headers or {})})
        response = conn.getresponse()
        return response.status, response.read()


class DesktopPairingTests(unittest.TestCase):
    def test_connection_failure_diagnostics_keep_raw_network_errors_private(self):
        for cause, expected in ((socket.gaierror("private host"), "DNS"),
                                (ssl.SSLCertVerificationError("private host"), "сертификата TLS"),
                                (TimeoutError("private host"), "время ожидания")):
            with self.subTest(cause=cause), patch.object(plan, "build_opener") as opener:
                opener.return_value.open.side_effect = URLError(cause)
                with self.assertRaises(plan.ProviderConnectionError) as failed:
                    plan.get_json(plan.DISCOVERY)
                self.assertEqual(failed.exception.endpoint, plan.DISCOVERY)
                self.assertIn(expected, failed.exception.detail)
                self.assertNotIn("private host", failed.exception.detail)

    def test_owner_download_native_separation_and_session_bound_transfer(self):
        with gateway() as httpd:
            owner_token, owner = browser_headers(httpd, httpd.owner_email)
            _, guest = browser_headers(httpd, "guest@example.test")
            start, finish = server.CHATGPT_DESKTOP_START, server.CHATGPT_DESKTOP_IMPORT
            self.assertEqual(post(httpd, start)[0], 401)
            self.assertEqual(post(httpd, start, guest)[0], 403)
            self.assertEqual(post(httpd, start, {**owner, "X-CSRF-Token": "bad"})[0], 403)
            status, data = post(httpd, start, owner)
            self.assertEqual(status, 200)
            with zipfile.ZipFile(io.BytesIO(data)) as bundle:
                self.assertEqual(set(bundle.namelist()), {"__main__.py", "personal_chatgpt.py", "pairing.json"})
                offer = json.loads(bundle.read("pairing.json"))
            self.assertEqual(offer["origin"], httpd.origin)
            self.assertNotIn(owner_token.encode(), data)

            status, data = post(httpd, "/api/personal/chatgpt/prepare", owner)
            self.assertEqual(status, 200)
            native = json.loads(data)
            self.assertEqual(native["vm_host_id"], offer["vm_host_id"])
            registration = {"issuer": plan.ISSUER, "subject": "fixture", "client_id": "oaiapp_fixture",
                            "access_token": "fixture-access", "refresh_token": "fixture-refresh", "token_type": "Bearer",
                            "scope": desktop.SCOPES, "expires_in": 3600}

            def send(pair, path=finish, nonce=None, extra=None):
                return post(httpd, path, {"Authorization": "Bearer " + pair["import_ticket"], **(extra or {})},
                            {"nonce": nonce or pair["nonce"], "import_ticket": pair["import_ticket"],
                             "registration": registration})[0]

            with patch.object(plan, "verify_registration", return_value={"subject": "fixture",
                    "workspace_id": "oaiapp_fixture", "expires_at": int(time.time()) + 600}) as verify, \
                    patch.object(plan, "catalog", return_value=[]):
                self.assertEqual(send(native), 403)
                self.assertEqual(send(offer, nonce="wrong"), 403)
                self.assertEqual(send(offer, extra={"Origin": httpd.origin}), 403)
                self.assertEqual(send(offer, "/api/personal/chatgpt/import", extra=owner), 403)
                verify.assert_not_called()
                self.assertEqual(send(offer), 200)
                self.assertEqual(send(offer), 200)
                registration["refresh_token"] = "different"
                self.assertEqual(send(offer), 409)
                verify.assert_called_once()
                _, data = post(httpd, start, owner)
                with zipfile.ZipFile(io.BytesIO(data)) as bundle:
                    next_offer = json.loads(bundle.read("pairing.json"))
                self.assertEqual(next_offer["current"]["client"], "oaiapp_fixture")
                httpd.accounts.logout(owner_token)
                self.assertEqual(send(next_offer), 403)

    def test_local_listener_binds_state_nonce_and_pkce(self):
        offer = {"nonce": "site-nonce", "expires_at": int(time.time()) + 10}
        host = "urn:uuid:11111111-1111-4111-8111-111111111111"
        received = {}

        def open_browser(url):
            params = {name: values[0] for name, values in parse_qs(urlsplit(url).query).items()}
            received.update(params)

            def callback():
                query = {"code": "fixture-code", "state": params["state"], "client_id": "oaiapp_fixture"}
                with urlopen(params["redirect_uri"] + "?" + urlencode(query), timeout=3):
                    pass

            threading.Thread(target=callback, daemon=True).start()
            return True

        with patch.object(desktop.webbrowser, "open", side_effect=open_browser), \
                patch.object(desktop, "get_json", return_value={"access_token": "fixture"}) as exchange, \
                patch.object(desktop, "verify_registration", return_value={"subject": "owner"}) as verify:
            result = desktop.local_sign_in(offer, host, None)
        self.assertEqual(received["client_id"], "dynamic_agent_client")
        self.assertEqual(received["nonce"], offer["nonce"])
        self.assertEqual(received["ext_agent_host_id"], host)
        self.assertEqual(exchange.call_args.kwargs["data"]["redirect_uri"], received["redirect_uri"])
        verifier = exchange.call_args.kwargs["data"]["code_verifier"]
        repeated = desktop.authorization_url(offer, received["redirect_uri"], received["state"], verifier, host)
        self.assertEqual(parse_qs(urlsplit(repeated).query)["code_challenge"], [received["code_challenge"]])
        self.assertEqual(result["subject"], "owner")
        self.assertEqual(verify.call_args.args[1], offer["nonce"])
        self.assertIsNone(desktop.callback_fields("/auth/callback?state=bad", received["state"], None))
