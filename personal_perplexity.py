"""Owner-scoped Perplexity Computer connection and durable pay-once task receipts."""
import base64
import hashlib
import http.client
import json
import os
import re
import secrets
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

ORIGIN = "https://www.perplexity.ai"
ISSUER = ORIGIN + "/rest/computer/mcp"
RESOURCE = ISSUER
PROTOCOL = "2026-07-28"
SCOPE = "asi:query"
MAX_BODY = 1024 * 1024
PENDING = "computer ещё выполняет запрос. повтори отправку этого сообщения, чтобы проверить тот же запрос."
UNCERTAIN = "отправка в computer не подтверждена. проверь задачи в perplexity. автоматический повтор остановлен."
RECONNECT = "подключи личный аккаунт perplexity ещё раз."
BAD_RESPONSE = "perplexity вернул неожиданный ответ."


class PersonalError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


class RemoteError(Exception):
    def __init__(self, status, code=""):
        self.status = status
        self.code = code


def object_value(value):
    if not isinstance(value, dict):
        raise PersonalError(502, BAD_RESPONSE)
    return value


def opaque(value, limit=16384):
    return isinstance(value, str) and 0 < len(value) <= limit and value.isascii() and all(32 < ord(c) < 127 for c in value)


def read_response(reply, rpc_id):
    """Stop reading SSE as soon as our JSON-RPC response arrives."""
    if reply.headers.get_content_type() != "text/event-stream":
        data = reply.read(MAX_BODY + 1)
        if len(data) > MAX_BODY:
            raise PersonalError(502, BAD_RESPONSE)
        return object_value(json.loads(data))

    deadline = time.monotonic() + 16
    total, pieces = 0, []
    while time.monotonic() < deadline:
        line = reply.readline(MAX_BODY - total + 1)
        total += len(line)
        if total > MAX_BODY:
            break
        stripped = line.rstrip(b"\r\n")
        if stripped.startswith(b"data:"):
            pieces.append(stripped[5:].lstrip(b" "))
        elif not stripped and pieces:
            value = object_value(json.loads(b"\n".join(pieces)))
            if rpc_id is not None and value.get("id") == rpc_id:
                return value
            pieces.clear()
        if not line:
            break
    raise PersonalError(502, BAD_RESPONSE)


def request(url, data=None, headers=None, *, form=False, rpc_id=None):
    heads = {"Accept": "application/json"}
    if data is not None:
        heads["Content-Type"] = "application/x-www-form-urlencoded" if form else "application/json"
        data = urlencode(data).encode() if form else json.dumps(data, ensure_ascii=False).encode()
    heads.update(headers or {})
    req = Request(url, data=data, headers=heads)
    try:
        with build_opener(NoRedirect()).open(req, timeout=12) as result:
            return read_response(result, rpc_id)
    except HTTPError as exc:
        # Only extract a fixed OAuth discriminator. Provider text may contain secrets.
        with exc:
            body = exc.read(8192)
        code = ""
        try:
            error = json.loads(body)
            if isinstance(error, dict) and error.get("error") == "invalid_grant":
                code = "invalid_grant"
        except (ValueError, RecursionError):
            pass
        raise RemoteError(exc.code, code) from None
    except (OSError, URLError, http.client.HTTPException, ValueError, RecursionError):
        raise PersonalError(502, "нет ответа от perplexity. попробуй позже.") from None


@contextmanager
def database(state_dir):
    root = Path(state_dir)
    if not root.is_dir() or root.stat().st_mode & 0o077:
        raise PersonalError(503, "приватное хранилище подключений недоступно.")
    path = root / "personal-perplexity.sqlite3"
    fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        if os.fstat(fd).st_mode & 0o077:
            raise PersonalError(503, "приватное хранилище подключений недоступно.")
    finally:
        os.close(fd)
    db = sqlite3.connect(path, timeout=16, isolation_level=None)
    db.row_factory = sqlite3.Row
    try:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS oauth_pending (
              user_id TEXT PRIMARY KEY, state_hash TEXT NOT NULL, verifier TEXT NOT NULL,
              redirect_uri TEXT NOT NULL, client TEXT NOT NULL, expires INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS connections (
              user_id TEXT PRIMARY KEY, client TEXT NOT NULL, token TEXT NOT NULL,
              refresh TEXT NOT NULL, expires INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS turns (
              user_id TEXT NOT NULL, chat TEXT NOT NULL, message TEXT NOT NULL, digest TEXT NOT NULL,
              task TEXT, thread TEXT, PRIMARY KEY(user_id,chat,message));
        """)
        yield db
    finally:
        db.close()


def validate_redirect(uri):
    if not isinstance(uri, str):
        raise PersonalError(400, "неверный адрес возврата на айфон.")
    match = re.fullmatch(r"http://127\.0\.0\.1:([1-9][0-9]{3,4})/perplexity/callback", uri)
    if not match or not 1024 <= int(match.group(1)) <= 65535:
        raise PersonalError(400, "неверный адрес возврата на айфон.")


def start(state_dir, user_id, redirect_uri):
    validate_redirect(redirect_uri)
    try:
        resource = request(ORIGIN + "/.well-known/oauth-protected-resource/rest/computer/mcp")
        auth = request(ORIGIN + "/.well-known/oauth-authorization-server/rest/computer/mcp")
        pinned = {"issuer": ISSUER, "authorization_endpoint": ISSUER + "/authorize",
                  "registration_endpoint": ISSUER + "/register", "token_endpoint": ISSUER + "/token"}
        if (resource.get("resource") != RESOURCE or ISSUER not in resource.get("authorization_servers", [])
                or any(auth.get(k) != v for k, v in pinned.items())
                or "S256" not in auth.get("code_challenge_methods_supported", [])):
            raise PersonalError(502, "настройки входа perplexity изменились.")
        registration = request(pinned["registration_endpoint"], {
            "client_name": "BallhogMultiAI", "redirect_uris": [redirect_uri],
            "token_endpoint_auth_method": "none", "response_types": ["code"],
            "grant_types": ["authorization_code", "refresh_token"], "scope": SCOPE,
        })
    except RemoteError:
        raise PersonalError(502, "perplexity не разрешил начать вход.") from None
    client = registration.get("client_id")
    if not opaque(client, 1024):
        raise PersonalError(502, BAD_RESPONSE)
    state, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    now = int(time.time())
    with database(state_dir) as db:
        db.execute("DELETE FROM oauth_pending WHERE expires<=?", (now,))
        db.execute("INSERT OR REPLACE INTO oauth_pending VALUES(?,?,?,?,?,?)",
                   (user_id, hashlib.sha256(state.encode()).hexdigest(), verifier, redirect_uri, client, now + 600))
    fields = {"client_id": client, "redirect_uri": redirect_uri, "response_type": "code", "state": state,
              "code_challenge": challenge, "code_challenge_method": "S256", "resource": RESOURCE, "scope": SCOPE}
    return {"authorization_url": pinned["authorization_endpoint"] + "?" + urlencode(fields), "state": state}


def token_fields(body, previous=""):
    token = body.get("access_token")
    refresh = body.get("refresh_token", previous)
    if (str(body.get("token_type")).lower() != "bearer" or not opaque(token)
            or not isinstance(body.get("scope", SCOPE), str)
            or SCOPE not in body.get("scope", SCOPE).split() or (refresh and not opaque(refresh))
            or not isinstance(refresh, str)):
        raise PersonalError(502, BAD_RESPONSE)
    try:
        # RFC 6749 allows a missing lifetime; avoid assuming the token never expires.
        lifetime = int(body.get("expires_in", 3600))
    except (TypeError, ValueError, OverflowError):
        raise PersonalError(502, BAD_RESPONSE) from None
    if not 0 < lifetime <= 10 * 366 * 86400:
        raise PersonalError(502, BAD_RESPONSE)
    return token, refresh, int(time.time()) + lifetime


def rpc(token, method, params):
    request_id = secrets.token_hex(12)
    meta = {"io.modelcontextprotocol/protocolVersion": PROTOCOL,
            "io.modelcontextprotocol/clientInfo": {"name": "BallhogMultiAI", "version": "1.0"},
            "io.modelcontextprotocol/clientCapabilities": {"extensions": {"io.modelcontextprotocol/tasks": {}}}}
    payload = {"jsonrpc": "2.0", "id": request_id, "method": method, "params": {**params, "_meta": meta}}
    headers = {"Authorization": "Bearer " + token, "Accept": "application/json, text/event-stream",
               "MCP-Protocol-Version": PROTOCOL, "Mcp-Method": method}
    if method == "tools/call":
        headers["Mcp-Name"] = params["name"]
    body = request(RESOURCE, payload, headers, rpc_id=request_id)
    if body.get("id") != request_id or body.get("jsonrpc") != "2.0" or "error" in body:
        raise PersonalError(502, BAD_RESPONSE)
    return object_value(body.get("result"))


def tool_body(result):
    content = result.get("structuredContent")
    if content is None:
        blocks = result.get("content")
        if not isinstance(blocks, list) or not blocks or not isinstance(blocks[0], dict):
            raise PersonalError(502, BAD_RESPONSE)
        try:
            content = json.loads(blocks[0]["text"])
        except (KeyError, ValueError, TypeError, RecursionError):
            raise PersonalError(502, BAD_RESPONSE) from None
    return object_value(content)


def finish(state_dir, user_id, code, state):
    if not opaque(code, 4096) or not isinstance(state, str) or not re.fullmatch(r"[A-Za-z0-9_-]{43}", state):
        raise PersonalError(400, "неверное подтверждение входа perplexity.")
    with database(state_dir) as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT * FROM oauth_pending WHERE user_id=? AND state_hash=? AND expires>?",
                         (user_id, hashlib.sha256(state.encode()).hexdigest(), int(time.time()))).fetchone()
        if not row:
            raise PersonalError(400, "вход perplexity истёк. начни заново.")
        db.execute("UPDATE oauth_pending SET expires=0, verifier='' WHERE user_id=?", (user_id,))
        db.commit()
        try:
            body = request(ISSUER + "/token", {"grant_type": "authorization_code", "client_id": row["client"],
                           "code": code, "code_verifier": row["verifier"], "redirect_uri": row["redirect_uri"],
                           "resource": RESOURCE}, form=True)
            token, refresh, expires = token_fields(body)
            # Documented read-only call, never starts a task or spends credits.
            usage = rpc(token, "tools/call", {"name": "usage_get", "arguments": {}})
            if usage.get("isError") or not {"included", "credits", "seat"} <= tool_body(usage).keys():
                raise PersonalError(502, "computer не подтвердил доступ к личному аккаунту.")
        except RemoteError:
            raise PersonalError(409, "perplexity не подтвердил подключение. начни вход заново.") from None
        db.execute("BEGIN IMMEDIATE")
        claimed = db.execute("DELETE FROM oauth_pending WHERE user_id=? AND state_hash=? AND expires=0",
                             (user_id, row["state_hash"]))
        if claimed.rowcount != 1:
            raise PersonalError(409, "начат новый вход в perplexity. заверши его.")
        db.execute("INSERT OR REPLACE INTO connections VALUES(?,?,?,?,?)",
                   (user_id, row["client"], token, refresh, expires))
        db.commit()


def connected(state_dir, user_id):
    with database(state_dir) as db:
        return bool(db.execute("SELECT 1 FROM connections WHERE user_id=? AND (expires>? OR refresh!='')",
                               (user_id, int(time.time()))).fetchone())


def access_token(state_dir, user_id):
    with database(state_dir) as db:
        # One writer may exchange a rotating refresh token at a time, across processes.
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT * FROM connections WHERE user_id=?", (user_id,)).fetchone()
        if not row:
            raise PersonalError(409, RECONNECT)
        if row["expires"] > time.time() + 20:
            return row["token"]
        if not row["refresh"]:
            raise PersonalError(409, RECONNECT)
        try:
            result = request(ISSUER + "/token", {"grant_type": "refresh_token", "client_id": row["client"],
                             "refresh_token": row["refresh"], "resource": RESOURCE}, form=True)
        except RemoteError as exc:
            if exc.code == "invalid_grant":
                db.execute("DELETE FROM connections WHERE user_id=?", (user_id,))
                db.commit()
                raise PersonalError(409, RECONNECT) from None
            raise PersonalError(502, "perplexity временно не обновил вход.") from None
        token, refresh, expires = token_fields(result, row["refresh"])
        db.execute("UPDATE connections SET token=?,refresh=?,expires=? WHERE user_id=?",
                   (token, refresh, expires, user_id))
        db.commit()
        return token


def has_turn(state_dir, user_id, chat_id, message_id):
    with database(state_dir) as db:
        return bool(db.execute("SELECT 1 FROM turns WHERE user_id=? AND chat=? AND message=?",
                               (user_id, chat_id, message_id)).fetchone())


def finished(body):
    event = body.get("event")
    if event == "insufficient_credits":
        raise PersonalError(402, "кредиты личного perplexity computer исчерпаны.")
    if event == "access_denied":
        raise PersonalError(403, "личному аккаунту недоступен perplexity computer.")
    if event != "complete" or body.get("task_status") != "completed":
        raise PersonalError(502, "computer не подтвердил завершение задачи.")
    text = body.get("text")
    if not isinstance(text, str) or not text.strip():
        raise PersonalError(502, BAD_RESPONSE)
    sources = body.get("sources")
    if isinstance(sources, list):
        refs = []
        for n, source in enumerate(sources[:50], start=1):
            url = source.get("url") if isinstance(source, dict) else None
            if (isinstance(url, str) and len(url) <= 2048 and url.startswith(("https://", "http://"))
                    and not any(c.isspace() or ord(c) < 32 for c in url) and url not in text):
                refs.append(f"[{n}] {url}")
        if refs:
            text = text.rstrip() + "\n\n" + "\n".join(refs)
    return text.strip()


def complete(state_dir, user_id, chat_id, message_id, prompt):
    if not isinstance(prompt, str) or not prompt.strip() or len(prompt.encode()) > 280000:
        raise PersonalError(400, "слишком большой запрос к computer.")
    key = (user_id, chat_id, message_id)
    digest = hashlib.sha256(prompt.encode()).hexdigest()
    token = access_token(state_dir, user_id)
    with database(state_dir) as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT * FROM turns WHERE user_id=? AND chat=? AND message=?", key).fetchone()
        if row and row["digest"] != digest:
            raise PersonalError(409, "этот запрос к computer уже существует с другим текстом.")
        if row and not row["task"]:
            raise PersonalError(503, UNCERTAIN)
        if not row:
            # Commit before the call. A crash or lost response can never submit twice.
            db.execute("INSERT INTO turns VALUES(?,?,?,?,NULL,NULL)", (*key, digest))
        db.commit()
        try:
            if row:
                task = row["task"]
                result = rpc(token, "tasks/get", {"taskId": task})
            else:
                try:
                    result = rpc(token, "tools/call", {"name": "call_perplexity_computer", "arguments": {
                        "message": prompt, "incognito": True, "mode": "light"}})
                except PersonalError:
                    raise PersonalError(503, UNCERTAIN) from None
                if result.get("resultType") != "task":
                    body = tool_body(result)
                    # Documented preflight account refusal: nothing was sent.
                    if body.get("event") in {"insufficient_credits", "access_denied"} and not body.get("thread_id"):
                        db.execute("DELETE FROM turns WHERE user_id=? AND chat=? AND message=?", key)
                    return finished(body)
                task = result.get("taskId")
                if not opaque(task, 2048):
                    raise PersonalError(503, UNCERTAIN)
                thread = object_value(result.get("_meta", {})).get("ai.perplexity/threadId")
                db.execute("UPDATE turns SET task=?,thread=? WHERE user_id=? AND chat=? AND message=?",
                           (task, thread if opaque(thread, 128) else None, *key))
            limit = time.monotonic() + 30
            while result.get("status") == "working":
                interval = result.get("pollIntervalMs", 5000)
                if not isinstance(interval, int) or interval < 0:
                    raise PersonalError(502, BAD_RESPONSE)
                delay = max(1, interval / 1000)
                if time.monotonic() + delay >= limit:
                    raise PersonalError(503, PENDING)
                time.sleep(delay)
                result = rpc(token, "tasks/get", {"taskId": task})
            if result.get("status") == "input_required":
                raise PersonalError(503, "computer ждёт твоего решения. открой задачу в личном perplexity, затем проверь сообщение ещё раз.")
            if result.get("status") != "completed":
                raise PersonalError(502, "computer не завершил задачу.")
            return finished(tool_body(object_value(result.get("result"))))
        except RemoteError as exc:
            if exc.status == 401:
                if not row:
                    # An authentication failure before a task ID is recorded is retryable
                    # only when the rejected HTTP request was the submission itself.
                    db.execute("DELETE FROM turns WHERE user_id=? AND chat=? AND message=? AND task IS NULL", key)
                db.execute("UPDATE connections SET expires=0 WHERE user_id=? AND token=?", (user_id, token))
                raise PersonalError(503, "вход в computer истёк. повтори после обновления подключения.") from None
            if row or db.execute("SELECT task FROM turns WHERE user_id=? AND chat=? AND message=?", key).fetchone()[0]:
                raise PersonalError(503, "не удалось проверить задачу computer. повтори проверку.") from None
            raise PersonalError(503, UNCERTAIN) from None
