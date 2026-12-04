"""One-time local OpenAI sign-in. Download the pairing file while signed into BallhogMultiAI."""
# MIT License
# Copyright (c) 2026 BallhogMultiAI contributors
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import sys
import time
import uuid
import webbrowser
import zipfile
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import Request, build_opener

from personal_chatgpt import (DISCOVERY, ISSUER, JWKS, RESOURCE, TOKEN_URL, NoRedirect, PersonalError,
                              ProviderConnectionError, get_json, verify_registration)

AUTHORIZE = ISSUER + "/api/accounts/authorize"
SCOPES = "openid profile email offline_access resource.invoke chatgpt.tokens.use.direct"
IMPORT_PATH = "/api/personal/chatgpt/desktop/import"
STEPS = {DISCOVERY: "проверка связи с OpenAI", JWKS: "загрузка ключей проверки подписи", TOKEN_URL: "обмен кода входа"}


class LinkError(Exception):
    pass


def installation_host_id():
    directory = Path.home() / ".ballhog-chatgpt"
    directory.mkdir(mode=0o700, exist_ok=True)
    path = directory / "host-id"
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        value = path.read_text(encoding="ascii").strip()
        if not value.startswith("urn:uuid:") or uuid.UUID(value).urn != value:
            raise LinkError("не удалось прочитать идентификатор этого ПК")
        return value
    value = uuid.uuid4().urn
    with os.fdopen(fd, "w", encoding="ascii") as output:
        output.write(value + "\n")
    return value


def authorization_url(offer, redirect, state, verifier, host, client=None):
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).rstrip(b"=")
    fields = {
        "client_id": client or "dynamic_agent_client", "ext_agent_host_id": host,
        "response_type": "code", "redirect_uri": redirect, "scope": SCOPES, "resource": RESOURCE,
        "state": state, "nonce": offer["nonce"], "code_challenge_method": "S256", "code_challenge": challenge,
    }
    if not client:
        fields["agent_name_hint"] = "BallhogMultiAI"
    return AUTHORIZE + "?" + urlencode(fields)


def callback_fields(path, state, client):
    url = urlsplit(path)
    if url.path != "/auth/callback" or url.netloc or url.scheme:
        return None
    query = parse_qs(url.query, max_num_fields=16, keep_blank_values=True)
    if any(len(values) != 1 for values in query.values()):
        return None
    fields = {key: values[0] for key, values in query.items()}
    returned_state = fields.get("state", "")
    if not returned_state.isascii() or not hmac.compare_digest(returned_state, state):
        return None
    if "error" in fields:
        return {"error": True}
    returned_client = fields.get("client_id", client or "")
    code = fields.get("code", "")
    if (not re.fullmatch(r"oaiapp_[A-Za-z0-9_-]{1,240}", returned_client)
            or client and client != returned_client
            or not re.fullmatch(r"[!-~]{1,4096}", code)):
        return {"error": True}
    return {"code": code, "client_id": returned_client}


def local_sign_in(offer, host, current):
    state, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(48)
    client = current["client"] if current else None
    callback = None

    class Listener(HTTPServer):
        def get_request(self):
            connection, address = super().get_request()
            connection.settimeout(3)
            return connection, address

        def handle_error(self, request, client_address):
            pass

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            pass

        def do_GET(self):
            nonlocal callback
            if self.headers.get("Host") == f"127.0.0.1:{self.server.server_port}":
                try:
                    callback = callback_fields(self.path, state, client)
                except ValueError:
                    pass
            content = ("вернись в терминал BallhogMultiAI." if callback else "страница не найдена.").encode()
            self.send_response(200 if callback else 404)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(content)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.end_headers()
            self.wfile.write(content)

    with Listener(("127.0.0.1", 0), Handler) as listener:
        redirect = f"http://127.0.0.1:{listener.server_port}/auth/callback"
        listener.timeout = 1
        if not webbrowser.open(authorization_url(offer, redirect, state, verifier, host, client)):
            raise LinkError("не удалось открыть браузер на этом ПК")
        print("подтверди вход и доступ к плану в браузере.", flush=True)
        while callback is None and time.time() < offer["expires_at"]:
            listener.handle_request()
    if callback is None or time.time() >= offer["expires_at"]:
        raise LinkError("время подключения истекло. скачай новый файл с сайта")
    if "error" in callback:
        raise LinkError("OpenAI не завершил вход. начни подключение заново")

    tokens = get_json(TOKEN_URL, form=True, data={
        "grant_type": "authorization_code", "client_id": callback["client_id"], "code": callback["code"],
        "code_verifier": verifier, "redirect_uri": redirect, "resource": RESOURCE,
    })
    tokens.update({"client_id": callback["client_id"], "issuer": ISSUER, "ext_agent_host_id": host})
    if current:
        tokens["subject"] = current["subject"]
    tokens["subject"] = verify_registration(tokens, offer["nonce"])["subject"]
    return tokens


def transfer(offer, registration):
    payload = json.dumps({"nonce": offer["nonce"], "registration": registration}).encode()
    req = Request(offer["origin"] + IMPORT_PATH, data=payload, headers={
        "Content-Type": "application/json", "Authorization": "Bearer " + offer["import_ticket"],
    })
    try:
        with build_opener(NoRedirect()).open(req, timeout=55) as response:
            result = json.loads(response.read(4096))
    except HTTPError as exc:
        status = exc.code
        exc.close()
        if status in (401, 403, 409):
            raise LinkError("сайт отклонил перенос. войди на сайт и скачай новый файл подключения") from None
        raise LinkError(f"сайт не завершил подключение (HTTP {status})") from None
    except (OSError, URLError, ValueError):
        raise LinkError("сайт не подтвердил перенос. проверь подключение на сайте") from None
    if not isinstance(result, dict) or result.get("connected") is not True:
        raise LinkError("сайт не подтвердил перенос")


def main():
    try:
        import cryptography.hazmat.primitives.asymmetric.rsa  # validate dependencies before starting OAuth

        with zipfile.ZipFile(sys.argv[0]) as bundle:
            offer = json.loads(bundle.read("pairing.json"))
        if not re.fullmatch(r"https://[A-Za-z0-9.-]+(?::[0-9]+)?", offer["origin"]):
            raise LinkError("файл подключения должен указывать на HTTPS-адрес мессенджера")
        if time.time() >= offer["expires_at"]:
            raise LinkError("время подключения истекло. скачай новый файл с сайта")
        host = installation_host_id()
        if host == offer["vm_host_id"]:
            raise LinkError("запусти файл на своём ПК")
        print("подключение ChatGPT к " + offer["origin"], flush=True)
        get_json(DISCOVERY)
        current = offer.get("current")
        if current and input(f"Enter — переподключить {current['label']}, n — другой аккаунт: ").strip():
            current = None
        transfer(offer, local_sign_in(offer, host, current))
        print("ChatGPT подключён. вернись на сайт и проверь состояние подключения.")
        return 0
    except ImportError:
        print("для проверки подписи установи cryptography или запусти файл через uv.", file=sys.stderr)
    except ProviderConnectionError as exc:
        step = STEPS.get(exc.endpoint, "запрос к OpenAI")
        print(f"{step} на этом ПК: {exc.detail}.", file=sys.stderr)
    except (LinkError, PersonalError) as exc:
        print(str(exc), file=sys.stderr)
    except (OSError, ValueError, KeyError, TypeError, zipfile.BadZipFile, EOFError):
        print("не удалось начать подключение. проверь файл и настройки этого ПК.", file=sys.stderr)
    except KeyboardInterrupt:
        print("подключение отменено.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
