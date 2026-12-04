"""ChatGPT plan grants for the user's own, explicitly enabled open-source VM."""
import base64
import hashlib
import hmac
import json
import math
import os
import re
import secrets
import socket
import sqlite3
import ssl
import time
import uuid
from contextlib import contextmanager
from datetime import datetime
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

ISSUER = "https://auth.openai.com"
RESOURCE = "https://api.openai.com/v1"
DISCOVERY = ISSUER + "/.well-known/openid-configuration"
JWKS = ISSUER + "/.well-known/jwks.json"
TOKEN_URL = ISSUER + "/api/accounts/oauth/token"
REVOKE_URL = ISSUER + "/api/accounts/oauth/revoke"
MODELS = RESOURCE + "/models"
RESPONSES = RESOURCE + "/responses"
RELOGIN = "выполни вход в chatgpt заново на этом устройстве."
INVALID = "openai не подтвердил данные подключения."
LIMIT = 1024 * 1024


class PersonalError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


class ProviderConnectionError(PersonalError):
    def __init__(self, endpoint, error):
        super().__init__(502, "нет ответа от openai. попробуй позже.")
        self.endpoint = endpoint
        reason = error.reason if isinstance(error, URLError) else error
        if isinstance(reason, ssl.SSLCertVerificationError):
            self.detail = "проверка сертификата TLS не прошла"
        elif isinstance(reason, ssl.SSLError):
            self.detail = "не удалось установить соединение TLS"
        elif isinstance(reason, socket.gaierror):
            self.detail = "DNS не смог найти адрес сервера или прокси"
        elif isinstance(reason, TimeoutError):
            self.detail = "истекло время ожидания соединения или ответа"
        elif isinstance(reason, ConnectionError):
            self.detail = "соединение отклонено или прервано"
        else:
            self.detail = "не удалось завершить HTTPS-запрос"


class RemoteError(PersonalError):
    def __init__(self, status, code):
        self.upstream_status = status
        self.code = code
        if status == 429:
            message = "достигнут лимит chatgpt. проверь использование в chatgpt → настройки."
        elif status == 401:
            message = RELOGIN
        elif status == 403:
            message = "chatgpt отклонил доступ для этой регистрации или рабочей области."
        else:
            message = f"openai не завершил запрос (http {status})."
        super().__init__(502 if status == 401 else status, message)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def secret(value, maximum=32768):
    return isinstance(value, str) and 0 < len(value) <= maximum and value.isascii() and all(32 < ord(c) < 127 for c in value)


def object_value(value):
    if not isinstance(value, dict):
        raise PersonalError(502, INVALID)
    return value


@contextmanager
def exchange(url, *, access=None, data=None, form=False, stream=False):
    if url not in (DISCOVERY, JWKS, MODELS, RESPONSES, TOKEN_URL, REVOKE_URL):
        raise PersonalError(400, "неизвестный адрес сервиса")
    headers = {"Accept":"text/event-stream" if stream else "application/json"}
    if access:
        if url not in (MODELS, RESPONSES) or not secret(access):
            raise PersonalError(400, INVALID)
        headers["Authorization"] = "Bearer " + access
    if data is not None:
        headers["Content-Type"] = "application/x-www-form-urlencoded" if form else "application/json"
        data = urlencode(data).encode() if form else json.dumps(data, ensure_ascii=False).encode()
    try:
        req = Request(url, data=data, headers=headers)
        with build_opener(NoRedirect()).open(req, timeout=30 if stream else 12) as result:
            yield result
    except HTTPError as exc:
        # Never pass external text or token-related details to logs or the browser.
        code = None
        try:
            with exc:
                body = json.loads(exc.read(8192))
            error = body.get("error")
            raw = error.get("code") if isinstance(error, dict) else error
            if isinstance(raw, str) and re.fullmatch(r"[a-z0-9_]{1,100}", raw):
                code = raw
        except (ValueError, AttributeError, OSError, HTTPException, RecursionError):
            pass
        raise RemoteError(exc.code, code) from None
    except (OSError, URLError, HTTPException) as exc:
        raise ProviderConnectionError(url, exc) from None


def get_json(url, **kwargs):
    with exchange(url, **kwargs) as result:
        raw = result.read(LIMIT+1)
    if len(raw) > LIMIT:
        raise PersonalError(502, INVALID)
    try:
        return object_value(json.loads(raw))
    except (ValueError, RecursionError):
        raise PersonalError(502, INVALID) from None


def _oidc_require(condition):
    if not condition:
        raise ValueError("invalid SIWC credential")


def _oidc_bytes(segment):
    _oidc_require(isinstance(segment, str) and re.fullmatch(r"[A-Za-z0-9_-]+", segment))
    decoded = base64.urlsafe_b64decode(segment + "=" * (-len(segment) % 4))
    _oidc_require(base64.urlsafe_b64encode(decoded).rstrip(b"=") == segment.encode("ascii"))
    return decoded


def _oidc_object(pairs):
    obj = dict(pairs)
    _oidc_require(len(pairs) == len(obj))
    return obj


def _oidc_json(segment):
    obj = json.loads(_oidc_bytes(segment).decode("utf-8"), object_pairs_hook=_oidc_object)
    _oidc_require(isinstance(obj, dict))
    return obj


def _oidc_string(value, limit=1024):
    return isinstance(value, str) and 0 < len(value) <= limit and value.isascii() and all(
        32 < ord(char) < 127 for char in value
    )


def _oidc_claims(token, keys, now):
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import padding, rsa

    _oidc_require(isinstance(token, str) and 0 < len(token) <= 64 * 1024)
    header_segment, payload, signature_segment = token.split(".")
    header = _oidc_json(header_segment)
    _oidc_require(header.get("alg") == "RS256" and _oidc_string(header.get("kid"), 256)
                  and "crit" not in header and header.get("b64", True) is True
                  and not {"jwk", "jku", "x5u"}.intersection(header))
    matches = [key for key in keys if isinstance(key, dict) and key.get("kid") == header["kid"]]
    _oidc_require(len(matches) == 1)
    key = matches[0]
    _oidc_require(key.get("kty") == "RSA" and key.get("alg", "RS256") == "RS256"
                  and key.get("use", "sig") == "sig"
                  and isinstance(key.get("key_ops", ["verify"]), list)
                  and "verify" in key.get("key_ops", ["verify"]))
    n = int.from_bytes(_oidc_bytes(key["n"]), "big")
    e = int.from_bytes(_oidc_bytes(key["e"]), "big")
    _oidc_require(2048 <= n.bit_length() <= 8192 and 3 <= e < 2**32 and e % 2 == 1)
    verifier = rsa.RSAPublicNumbers(e, n).public_key()
    signing_input = (header_segment + "." + payload).encode("ascii")
    try:
        verifier.verify(_oidc_bytes(signature_segment), signing_input, padding.PKCS1v15(), hashes.SHA256())
    except InvalidSignature:
        raise ValueError("invalid SIWC signature") from None
    claims = _oidc_json(payload)
    _oidc_require(claims.get("iss") == ISSUER and _oidc_string(claims.get("sub")))
    for name in ("iat", "exp", "nbf"):
        if name == "nbf" and name not in claims:
            continue
        value = claims.get(name)
        _oidc_require(type(value) in (float, int) and 0 < value < 2**53 and math.isfinite(value))
    _oidc_require(claims["iat"] <= now + 60 and claims["exp"] > max(now, claims["iat"]))
    if "nbf" in claims:
        _oidc_require(claims["nbf"] <= now + 60 and claims["nbf"] < claims["exp"])
    return claims


def _oidc_scopes(value):
    scopes = value.split(" ") if isinstance(value, str) else value
    _oidc_require(isinstance(scopes, list) and all(_oidc_string(s, 256) for s in scopes))
    return set(scopes)


def verify_registration(reg: dict, nonce: str, *, refreshing=False, expected_workspace=None) -> dict:
    """Authenticate an imported grant or fresh token response for a saved registration."""
    try:
        _oidc_require(isinstance(reg, dict))
        client = reg.get("client_id")
        _oidc_require(_oidc_string(client) and client != "dynamic_agent_client")
        _oidc_require(expected_workspace is None or client == expected_workspace)
        if refreshing:
            _oidc_require(expected_workspace == client and _oidc_string(reg.get("subject")))
        grants = [_oidc_scopes(reg[name]) for name in ("scope", "scopes") if name in reg]
        _oidc_require(grants and all("chatgpt.tokens.use.direct" in scopes for scopes in grants))
        if "token_type" in reg:
            _oidc_require(isinstance(reg["token_type"], str) and reg["token_type"].lower() == "bearer")
        # Never fetch addresses from token headers, token claims or imported credentials.
        discovery = get_json(DISCOVERY)
        _oidc_require(isinstance(discovery, dict) and discovery.get("issuer") == ISSUER
                      and discovery.get("jwks_uri") == JWKS
                      and isinstance(discovery.get("id_token_signing_alg_values_supported"), list)
                      and "RS256" in discovery["id_token_signing_alg_values_supported"])
        jwks = get_json(JWKS)
        _oidc_require(isinstance(jwks, dict) and isinstance(jwks.get("keys"), list))
        now = time.time()
        access = _oidc_claims(reg.get("access_token"), jwks["keys"], now)
        _oidc_require(access.get("aud") in (RESOURCE, [RESOURCE])
                      and access.get("client_id") == client and isinstance(access.get("scope"), str)
                      and "chatgpt.tokens.use.direct" in _oidc_scopes(access["scope"]))
        if "subject" in reg:
            _oidc_require(reg["subject"] == access["sub"])
        trusted = {"subject": access["sub"], "workspace_id": client, "expires_at": int(access["exp"])}
        if refreshing and "id_token" not in reg:
            return trusted
        identity = _oidc_claims(reg.get("id_token"), jwks["keys"], now)
        _oidc_require(identity.get("aud") in (client, [client])
                      and identity.get("azp", client) == client and identity["sub"] == access["sub"])
        if not refreshing or "nonce" in identity:
            _oidc_require(_oidc_string(nonce) and _oidc_string(identity.get("nonce"))
                          and hmac.compare_digest(identity["nonce"], nonce))
        if "at_hash" in identity:
            # OIDC Core 3.1.3.8: RS256 uses the left half of SHA-256 over the ASCII access token.
            digest = hashlib.sha256(reg["access_token"].encode("ascii")).digest()[:16]
            expected = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
            _oidc_require(_oidc_string(identity["at_hash"]) and hmac.compare_digest(expected, identity["at_hash"]))
        email = identity.get("email")
        if identity.get("email_verified") is True and isinstance(email, str) and 0 < len(email) <= 254 and email.isprintable():
            trusted["email"] = email
        return trusted
    except ImportError:
        raise PersonalError(503, "проверка подписи chatgpt недоступна на сервере.") from None
    except (ValueError, KeyError, TypeError, RecursionError, OverflowError):
        raise PersonalError(400, "не удалось подтвердить подлинность регистрации chatgpt.") from None


def catalog(access):
    raw = get_json(MODELS, access=access).get("models")
    if not isinstance(raw, list):
        raise PersonalError(502, INVALID)
    models = []
    for model in raw:
        if isinstance(model, dict) and model.get("visibility") == "list" and secret(model.get("slug"), 160):
            name = model.get("display_name", model["slug"])
            if isinstance(name, str) and name.isprintable() and len(name) <= 180:
                entry = {"slug": model["slug"], "display_name": name}
                # These are per-model catalog capabilities, never infer them from the slug.
                tiers = model.get("service_tiers")
                if isinstance(tiers, list):
                    entry["service_tiers"] = [{"id": t["id"]} for t in tiers if isinstance(t, dict)
                                              and t.get("id") in ("default", "priority", "fast")]
                legacy = model.get("additional_speed_tiers")
                if isinstance(legacy, list) and "fast" in legacy:
                    entry["additional_speed_tiers"] = ["fast"]
                models.append(entry)
    if not models:
        raise PersonalError(403, "для этой регистрации chatgpt не показал доступные модели.")
    return models


def now():
    return int(time.time())


def host_id():
    return "urn:uuid:" + str(uuid.uuid4())


@contextmanager
def database(state_dir, write=False):
    import fcntl

    root = Path(state_dir)
    if not root.is_dir() or root.stat().st_mode & 0o077:
        raise PersonalError(503, "приватное хранилище chatgpt недоступно.")
    path = root / "personal-chatgpt.sqlite3"
    fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        if os.fstat(fd).st_mode & 0o077:
            raise PersonalError(503, "проверь права доступа к хранилищу chatgpt.")
        if write:
            fcntl.flock(fd, fcntl.LOCK_EX)
        db = sqlite3.connect(path, timeout=15)
        db.row_factory = sqlite3.Row
        try:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS vm (singleton INTEGER PRIMARY KEY CHECK(singleton=1), host TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS imports (owner TEXT PRIMARY KEY, ticket TEXT, nonce TEXT, expiry INTEGER, done TEXT);
                CREATE TABLE IF NOT EXISTS desktop_imports (
                    owner TEXT PRIMARY KEY, ticket TEXT NOT NULL UNIQUE, nonce TEXT NOT NULL,
                    expiry INTEGER NOT NULL, done TEXT, session_hash BLOB NOT NULL);
                CREATE TABLE IF NOT EXISTS profiles (
                    owner TEXT NOT NULL, client TEXT NOT NULL, subject TEXT NOT NULL, workspace TEXT NOT NULL,
                    label TEXT NOT NULL, catalog TEXT NOT NULL, grant_data TEXT, expiry INTEGER NOT NULL,
                    renewal TEXT, candidate TEXT, PRIMARY KEY (owner,client));
                CREATE TABLE IF NOT EXISTS active (owner TEXT PRIMARY KEY, client TEXT NOT NULL);
            """)
            yield db
        finally:
            db.close()
    except sqlite3.Error:
        raise PersonalError(503, "хранилище chatgpt временно недоступно.") from None
    finally:
        os.close(fd)


def sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


def prepare(state_dir, user_id, *, session_hash=None):
    ticket, nonce = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    expiry = now() + 900
    offer = {"import_ticket": ticket, "nonce": nonce}
    with database(state_dir, write=True) as db, db:
        db.execute("INSERT OR IGNORE INTO vm VALUES(1,?)", (host_id(),))
        offer["vm_host_id"] = db.execute("SELECT host FROM vm WHERE singleton=1").fetchone()[0]
        fields = (user_id, sha(ticket), sha(nonce), expiry)
        if session_hash is None:
            db.execute("INSERT OR REPLACE INTO imports VALUES(?,?,?,?,NULL)", fields)
        else:
            db.execute("INSERT OR REPLACE INTO desktop_imports VALUES(?,?,?,?,NULL,?)", (*fields, session_hash))
            offer["expires_at"] = expiry
            current = db.execute("""SELECT p.client,p.subject,p.label FROM profiles p JOIN active a
                                   ON p.owner=a.owner AND p.client=a.client WHERE p.owner=?""", (user_id,)).fetchone()
            if current:
                offer["current"] = dict(current)
    return offer


def refresh_after(value):
    if value is None:
        return 0
    if type(value) is int and value >= 0:
        return value
    if isinstance(value, str) and len(value) <= 64:
        if value.isascii() and value.isdecimal():
            return int(value)
        try:
            date = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if date.tzinfo:
                return int(date.timestamp())
        except (ValueError, OSError, OverflowError):
            pass
    raise PersonalError(400, "некорректное время обновления chatgpt.")


def grant_fields(reg):
    values = {k: reg.get(k) for k in ("issuer","subject","client_id","id_token","access_token","refresh_token",
                                       "token_type","expires_in","scope","earliest_refresh_at")}
    if not (values["issuer"] == ISSUER and secret(values["subject"],1024) and secret(values["client_id"],256)
            and values["client_id"] != "dynamic_agent_client" and secret(values["access_token"]) and secret(values["refresh_token"]) and
            isinstance(values["token_type"], str) and values["token_type"].lower() == "bearer" and
            type(values["expires_in"]) is int and 0 < values["expires_in"] <= 86400 and
            isinstance(values["scope"], str) and len(values["scope"]) <= 4096):
        raise PersonalError(400, "проверь выданные openai данные регистрации.")
    values["earliest_refresh_at"] = refresh_after(values["earliest_refresh_at"])
    return values


def import_registration(state_dir, user_id, import_ticket, nonce, registration, *, desktop_owner=None):
    if not (secret(import_ticket,128) and secret(nonce,128) and isinstance(registration, dict)):
        raise PersonalError(400, "некорректный перенос регистрации.")
    values = grant_fields(registration)
    with database(state_dir, write=True) as db:
        ticket_hash = sha(import_ticket)
        if desktop_owner is None:
            attempt = db.execute("SELECT * FROM imports WHERE owner=?", (user_id,)).fetchone()
        else:
            attempt = db.execute("SELECT * FROM desktop_imports WHERE ticket=?", (ticket_hash,)).fetchone()
            user_id = attempt["owner"] if attempt else None
        if (not attempt or attempt["expiry"] <= now() or not hmac.compare_digest(attempt["ticket"], sha(import_ticket))
                or not hmac.compare_digest(attempt["nonce"], sha(nonce))):
            raise PersonalError(403, "попытка переноса истекла. начни вход заново.")
        if desktop_owner is not None and desktop_owner(attempt["session_hash"]) != user_id:
            raise PersonalError(403, "сеанс на сайте завершён. начни вход заново.")
        fingerprint = sha(json.dumps(values, sort_keys=True))
        if attempt["done"]:
            if hmac.compare_digest(attempt["done"], fingerprint):
                return {"connected":True}
            raise PersonalError(409, "попытка переноса уже использована.")
        info = verify_registration(values, nonce)
        values["original_nonce"] = nonce
        client = values["client_id"]
        old = db.execute("SELECT subject,workspace FROM profiles WHERE owner=? AND client=?", (user_id, client)).fetchone()
        if old and (old["subject"] != info["subject"] or old["workspace"] != info["workspace_id"]):
            raise PersonalError(403, "данные chatgpt не совпадают с сохранённой регистрацией.")
        models = catalog(values["access_token"])
        if desktop_owner is not None and (attempt["expiry"] <= now() or desktop_owner(attempt["session_hash"]) != user_id):
            raise PersonalError(403, "сеанс подключения завершён. начни вход заново.")
        name = info.get("email") or "chatgpt"
        label = f"{name} · {sha(client)[:8]}"
        expiry = min(info["expires_at"], now()+values["expires_in"])
        with db:
            db.execute("INSERT OR REPLACE INTO profiles VALUES(?,?,?,?,?,?,?,?,NULL,NULL)",
                       (user_id, client, info["subject"], info["workspace_id"], label, json.dumps(models),
                        json.dumps(values), expiry))
            db.execute("INSERT OR REPLACE INTO active VALUES(?,?)", (user_id, client))
            if desktop_owner is None:
                db.execute("UPDATE imports SET done=? WHERE owner=?", (fingerprint, user_id))
            else:
                db.execute("UPDATE desktop_imports SET done=? WHERE owner=?", (fingerprint, user_id))
        return {"connected":True}


def profiles(state_dir, user_id):
    with database(state_dir) as db:
        rows = db.execute("""SELECT p.client,p.label,p.catalog,p.grant_data IS NOT NULL AS usable,
                            a.client AS active_client FROM profiles p LEFT JOIN active a ON a.owner=p.owner
                            WHERE p.owner=? ORDER BY p.label""", (user_id,)).fetchall()
    return [{"client_id":r["client"], "label":r["label"], "active":r["active_client"] == r["client"],
             "connected":bool(r["usable"]), "models":json.loads(r["catalog"])} for r in rows]


def select_profile(state_dir, user_id, client_id):
    if not secret(client_id, 256):
        raise PersonalError(400, INVALID)
    with database(state_dir, write=True) as db, db:
        if not db.execute("SELECT 1 FROM profiles WHERE owner=? AND client=? AND grant_data IS NOT NULL",
                          (user_id, client_id)).fetchone():
            raise PersonalError(409, RELOGIN)
        db.execute("INSERT OR REPLACE INTO active VALUES(?,?)", (user_id, client_id))


def connected(state_dir, user_id):
    with database(state_dir) as db:
        return bool(db.execute("""SELECT 1 FROM active JOIN profiles USING(owner,client)
                                 WHERE owner=? AND grant_data IS NOT NULL AND COALESCE(renewal,'')!='uncertain'""",
                               (user_id,)).fetchone())


def access(state_dir, user_id):
    with database(state_dir, write=True) as db:
        p = db.execute("SELECT * FROM profiles JOIN active USING(owner,client) WHERE owner=?", (user_id,)).fetchone()
        if not p or not p["grant_data"] or p["renewal"] == "uncertain":
            raise PersonalError(409, RELOGIN)
        values = json.loads(p["grant_data"])
        selected = json.loads(p["catalog"])
        if not p["candidate"] and p["expiry"] > now() and (p["expiry"]-now() > 60 or
                                                            now() < values["earliest_refresh_at"]):
            return values["access_token"], selected
        if not p["candidate"] and now() < values["earliest_refresh_at"]:
            raise PersonalError(503, "обновление chatgpt станет доступно позже.")
        key = (user_id,p["client"])
        if p["candidate"]:
            fresh = json.loads(p["candidate"])
        else:
            # Mark a possible rotation before the network call. Never send a possibly
            # spent refresh token again after a crash or an unconfirmed response.
            with db:
                db.execute("UPDATE profiles SET renewal='uncertain' WHERE owner=? AND client=?", key)
            try:
                fresh = get_json(TOKEN_URL, form=True, data={"grant_type":"refresh_token","client_id":p["client"],
                                 "refresh_token":values["refresh_token"],"resource":RESOURCE})
            except RemoteError as err:
                if err.code in ("invalid_grant","invalid_refresh_token","token_expired","refresh_token_expired",
                                "refresh_token_invalidated","refresh_token_reused"):
                    with db:
                        db.execute("UPDATE profiles SET grant_data=NULL,candidate=NULL WHERE owner=? AND client=?", key)
                    raise PersonalError(409, RELOGIN) from None
                if err.upstream_status < 500:
                    with db:
                        db.execute("UPDATE profiles SET renewal=NULL WHERE owner=? AND client=?", key)
                raise
            with db:
                db.execute("UPDATE profiles SET candidate=?, renewal=NULL WHERE owner=? AND client=?",
                           (json.dumps(fresh), *key))
        merged = grant_fields({**values, "id_token":None, "refresh_token":None, "access_token":None,
                               "expires_in":None, "earliest_refresh_at":None, **fresh})
        if merged["client_id"] != p["client"] or merged["subject"] != p["subject"]:
            raise PersonalError(409, RELOGIN)
        if merged["id_token"] is None:
            del merged["id_token"]
        info = verify_registration(merged, values.get("original_nonce"), refreshing=True,
                                   expected_workspace=p["workspace"])
        if info["subject"] != p["subject"]:
            raise PersonalError(409, RELOGIN)
        merged["original_nonce"] = values.get("original_nonce")
        if not merged.get("id_token"):
            merged["id_token"] = values["id_token"]  # retained only as a future login hint
        expiry = min(info["expires_at"], now()+merged["expires_in"])
        with db:
            db.execute("UPDATE profiles SET grant_data=?,expiry=?,candidate=NULL WHERE owner=? AND client=?",
                       (json.dumps(merged), expiry, *key))
        return merged["access_token"], selected


def model_choices(state_dir, user_id):
    """Refresh the active user's catalog on demand, without running a model."""
    token, _ = access(state_dir, user_id)
    current = catalog(token)
    with database(state_dir, write=True) as db, db:
        profile = db.execute("SELECT profiles.* FROM profiles JOIN active USING(owner,client) WHERE owner=?",
                             (user_id,)).fetchone()
        if not profile or not profile["grant_data"] or json.loads(profile["grant_data"])["access_token"] != token:
            raise PersonalError(409, "аккаунт chatgpt изменился. открой выбор модели ещё раз.")
        db.execute("UPDATE profiles SET catalog=? WHERE owner=? AND client=?",
                   (json.dumps(current), user_id, profile["client"]))
    return current


def stream_text(reply, requested_fast=False):
    text = []
    size = 0
    deadline = time.monotonic() + 85
    buffer = bytearray()
    event_parts = []
    while time.monotonic() < deadline:
        chunk = reply.read1(65536)
        if not chunk:
            break
        size += len(chunk)
        if size > 2*LIMIT:
            break
        buffer.extend(chunk)
        while b"\n" in buffer:
            line, _, rest = buffer.partition(b"\n")
            buffer = rest
            line = line.rstrip(b"\r")
            if line.startswith(b"data:"):
                event_parts.append(line[5:].lstrip(b" "))
            elif not line and event_parts:
                try:
                    event = object_value(json.loads(b"\n".join(event_parts)))
                except (ValueError, RecursionError):
                    raise PersonalError(502, INVALID) from None
                event_parts.clear()
                kind = event.get("type")
                if kind in ("response.failed","response.incomplete","error"):
                    raise PersonalError(502, "chatgpt не подтвердил завершение ответа.")
                if kind in ("response.output_item.added", "response.output_item.done"):
                    item = event.get("item")
                    if not isinstance(item, dict) or item.get("type") not in ("message","reasoning"):
                        raise PersonalError(502, "chatgpt вернул неподдерживаемый тип результата.")
                if kind == "response.output_text.delta":
                    delta = event.get("delta")
                    if not isinstance(delta, str):
                        raise PersonalError(502, INVALID)
                    text.append(delta)
                if kind == "response.completed":
                    done = object_value(event.get("response"))
                    output = done.get("output", [])
                    if (done.get("status") != "completed" or not isinstance(output, list)
                            or any(not isinstance(item, dict) or item.get("type") not in ("message","reasoning")
                                   for item in output)):
                        raise PersonalError(502, INVALID)
                    answer = "".join(text).strip()
                    if not answer or len(answer.encode()) > 128*1024:
                        raise PersonalError(502, "chatgpt не вернул ожидаемый текстовый ответ.")
                    if requested_fast:
                        from model_options import speed_note
                        return speed_note("gpt", done) + "\n\n" + answer
                    return answer
    raise PersonalError(502, "поток chatgpt прерван до подтверждения ответа.")


def complete(state_dir, user_id, prompt, model=None, *, speed=None):
    if not isinstance(prompt, str) or not prompt.strip() or len(prompt.encode()) > 280000:
        raise PersonalError(400, "проверь размер текста для chatgpt.")
    token, choices = access(state_dir, user_id)
    slug = model if model is not None else choices[0]["slug"]
    if slug not in {m["slug"] for m in choices}:
        raise PersonalError(400, "выбери доступную этому аккаунту модель chatgpt.")
    body = {"model":slug, "store":False, "stream":True, "input":[{"role":"user","content":prompt}]}
    if speed is not None:
        from model_options import transport, ModelOptionError
        try:
            fields, _ = transport("gpt", slug, speed, personal_models=choices)
        except ModelOptionError as error:
            raise PersonalError(error.status, str(error)) from None
        body.update(fields)
    with exchange(RESPONSES, access=token, data=body, stream=True) as reply:
        # The direct plan endpoint can omit Content-Type on a valid SSE stream.
        # stream_text still requires valid events and a successful terminal event.
        if "Content-Type" in reply.headers and reply.headers.get_content_type() != "text/event-stream":
            raise PersonalError(502, "openai вернул неожиданный формат ответа chatgpt.")
        return stream_text(reply, requested_fast=speed == "fast")
