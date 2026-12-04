"""Invitation-only model gateway. Use a TLS proxy for account mode."""
import argparse
import hashlib
import hmac
import io
import json
import mimetypes
import re
import threading
import sqlite3
import zipfile
from functools import partial
from http.cookies import SimpleCookie, CookieError
import uuid
from collections import OrderedDict, deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

import model_options
import personal_chatgpt
import personal_google
from accounts import Accounts, AuthError, COOKIE, LIFETIME, digest, single_owner_email

ROOT = Path(__file__).resolve().parent
ASSETS = {
    "index.html", "style.css", "app.js", "app.webmanifest", "sw.js",
    "icons/icon-192.png", "icons/icon-512.png", "icons/apple-touch-icon.png",
}
PROVIDERS = {
    "perplexity": ("PERPLEXITY", "https://api.perplexity.ai/v1/agent"),
    "claude": ("ANTHROPIC", "https://api.anthropic.com/v1/messages"),
}
AGENTS = set(PROVIDERS) | {"gpt", "gemini"}
HANDLES = {"gpt": "chatgpt"}
MENTION = re.compile(r"(?<![\w./+@-])@(chatgpt|gpt|claude|gemini|perplexity)(?![\w@-])", re.I)
NON_MENTION = re.compile(r"`[^`]*`|(?:https?://|mailto:)\S+|\]\([^)]*\)", re.I)
MAX_BODY = 256 * 1024
MAX_REPLY = 1024 * 1024
CHATGPT_DESKTOP_START = "/api/personal/chatgpt/desktop"
CHATGPT_DESKTOP_IMPORT = "/api/personal/chatgpt/desktop/import"


class Problem(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def read_options(path):
    options = {}
    if path.exists():
        for number, line in enumerate(path.read_text().splitlines(), 1):
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            key, sep, value = line.partition("=")
            if not sep or not re.fullmatch(r"[A-Z][A-Z_0-9]*", key.strip()):
                raise ValueError(f"invalid .env entry at line {number}")
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                value = value[1:-1]
            options[key.strip()] = value
    return options


def checked_origin(options):
    origin = options.get("APP_ORIGIN", "").rstrip("/")
    if origin and not re.fullmatch(r"https://[A-Za-z0-9.-]+(?::[0-9]+)?", origin):
        raise ValueError("APP_ORIGIN must be an HTTPS origin")
    return origin


def settings(options=None):
    if options is None:
        options = read_options(ROOT / ".env")
    available = {}
    for agent, (prefix, _) in PROVIDERS.items():
        key = options.get(f"{prefix}_API_KEY")
        model = options.get(f"{prefix}_MODEL")
        if key and not model:
            raise ValueError(f"set {prefix}_MODEL in .env")
        if key:
            available[agent] = (key, model)
    return available, checked_origin(options)


def checked_string(value, limit, field):
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise Problem(400, f"проверь поле {field}")
    return value


def agent_list(values):
    if not isinstance(values, list) or not 1 <= len(values) <= len(AGENTS):
        raise Problem(400, "выбери участников чата")
    if any(not isinstance(a, str) or a not in AGENTS for a in values) or len(set(values)) != len(values):
        raise Problem(400, "неизвестный или повторяющийся агент")
    return values


def validate(data, available):
    if not isinstance(data, dict):
        raise Problem(400, "ожидается сообщение")
    for key in ("chat_id", "message_id"):
        checked_string(data.get(key), 128, key)
    checked_string(data.get("text"), 16000, "text")
    if data.get("target", "chat") != "chat":
        raise Problem(409, "для этой среды ещё не подключён исполнитель")
    members = set(agent_list(data.get("members")))
    options = data.get("model_options", {})
    if not isinstance(options, dict) or not options.keys() <= members:
        raise Problem(400, "настройки моделей должны принадлежать участникам чата")
    for choice in options.values():
        if not isinstance(choice, dict) or choice.keys() - {"model", "speed"}:
            raise Problem(400, "проверь настройки модели")
        checked_string(choice.get("model"), 160, "model")
        if choice.get("speed", "standard") not in ("standard", "fast"):
            raise Problem(400, "проверь скорость модели")
    recipients = agent_list(data.get("recipients"))
    if not set(recipients) <= members:
        raise Problem(400, "адресат отсутствует в чате")
    history = data.get("history", [])
    if not isinstance(history, list) or len(history) > 250:
        raise Problem(400, "слишком длинная история")
    seen = set()
    for msg in history:
        if not isinstance(msg, dict) or not isinstance(msg.get("author"), str) or msg["author"] not in members | {"user", "me"}:
            raise Problem(400, "неизвестный автор сообщения")
        key = checked_string(msg.get("id"), 128, "history.id")
        if key in seen:
            raise Problem(400, "повтор сообщения в истории")
        seen.add(key)
        checked_string(msg.get("text"), 32000, "history.text")
    reply = data.get("reply_to")
    if reply is not None:
        checked_string(reply, 128, "reply_to")
        matched = next((msg for msg in history if msg["id"] == reply), None)
        if not matched or matched["author"] not in members or recipients != [matched["author"]]:
            raise Problem(400, "ответ должен быть адресован автору выбранного сообщения")
    if set(recipients) - available.keys():
        raise Problem(409, "у выбранного агента ещё нет подключения")
    delegate = data.get("allow_delegation", False)
    if not isinstance(delegate, bool):
        raise Problem(400, "неверный режим упоминаний")
    return members, recipients, history, delegate and reply is None


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


class PerplexityCreditsExhausted(Problem):
    def __init__(self, can_connect=False):
        next_step = ("подключи личный аккаунт perplexity computer в настройках или пополни баланс."
                     if can_connect else "проверь баланс api в настройках провайдера.")
        super().__init__(402, "для этого запроса недостаточно api-кредитов perplexity. " + next_step)


# Match Perplexity's documented migration from synchronous Sonar to Agent API.
SONAR_EFFORT = {"sonar": "fast", "sonar-pro": "fast", "sonar-reasoning-pro": "low", "sonar-deep-research": "high"}


def perplexity_request(model, instruction, messages):
    selection = SONAR_EFFORT.get(model, model)
    return {"model" if "/" in selection else "effort": selection,
            "input": [{"type": "message", **message} for message in messages],
            "instructions": instruction, "tools": [{"type": "web_search"}], "max_output_tokens": 1500}


def perplexity_text(response):
    if response.get("status", "completed") != "completed":
        raise Problem(502, "perplexity: сервис не подтвердил завершение ответа")
    parts = []
    results = {}
    for item in response["output"]:
        if item.get("type") == "message" and item.get("role", "assistant") == "assistant":
            parts.extend(block["text"] for block in item["content"] if block.get("type") == "output_text")
        elif item.get("type") == "search_results":
            for entry in item.get("results", []):
                url = entry.get("url")
                if isinstance(url, str) and len(url) <= 4096 and re.fullmatch(r"https?://[^\s]+", url):
                    results[str(entry.get("id"))] = url
    answer = "\n".join(parts).strip()
    cited = dict.fromkeys(re.findall(r"\[(\d+)\]", answer))
    links = [f"[{n}] {results[n]}" for n in cited if n in results]
    if links:
        # Keep the optional routing directive last when a cited response delegates.
        lines = answer.splitlines()
        directive = lines.pop() if lines and lines[-1].strip().lower().startswith("delegate:") else None
        lines.extend(["", "источники", *links])
        if directive:
            lines.append(directive)
        answer = "\n".join(lines)
    return answer


def perplexity_error(error):
    # The API FAQ documents HTTP 402 for exhausted credits; an unspecified
    # payment failure alone is not consent to charge a personal subscription.
    if error.code == 402:
        try:
            body = json.loads(error.read(8193))
            detail = body.get("error", body.get("detail", body))
            if isinstance(detail, dict):
                codes = [detail.get("code"), detail.get("type")]
                detail = detail.get("message", "")
            else:
                codes = []
            text = detail.strip().lower().rstrip(".") if isinstance(detail, str) else ""
            explicit = ("insufficient credits", "insufficient api credits", "out of credits",
                        "you have run out of credits", "your account has run out of credits")
            if "insufficient_credits" in codes or any(text == m or text.startswith(m + ". ") for m in explicit):
                return PerplexityCreditsExhausted()
        except (OSError, ValueError, AttributeError, RecursionError):
            pass
    reasons = {401: "провайдер отклонил ключ api", 402: "проверь платёжные настройки api",
               403: "провайдер запретил доступ", 429: "достигнут лимит запросов, попробуй позже"}
    reason = reasons.get(error.code, "провайдер отклонил запрос")
    return Problem(502, f"perplexity: {reason} (http {error.code})")


def completion(agent, credentials, instruction, messages, *, speed=None):
    key, model = credentials
    headers = {"Content-Type": "application/json"}
    if agent == "claude":
        headers.update({"x-api-key": key, "anthropic-version": "2023-06-01"})
        body = {"model": model, "max_tokens": 1500, "system": instruction, "messages": messages}
    elif agent == "perplexity":
        headers["Authorization"] = f"Bearer {key}"
        body = perplexity_request(model, instruction, messages)
    else:
        raise Problem(503, "провайдер ещё не подключён")
    if speed is not None:
        fields, extra_headers = model_options.transport(agent, model, speed)
        body.update(fields)
        headers.update(extra_headers)
    req = Request(PROVIDERS[agent][1], json.dumps(body).encode(), headers=headers)
    try:
        with build_opener(NoRedirect()).open(req, timeout=45) as response:
            raw = response.read(MAX_REPLY + 1)
        if len(raw) > MAX_REPLY:
            raise ValueError("too large")
        result = json.loads(raw)
        if agent == "perplexity":
            text = perplexity_text(result)
        else:
            text = "\n".join(chunk["text"] for chunk in result["content"] if chunk.get("type") == "text")
        if not isinstance(text, str) or not text.strip():
            raise ValueError("empty response")
        answer = text.strip()
        if speed == "fast":
            return model_options.speed_note(agent, result) + "\n\n" + answer
        return answer
    except HTTPError as exc:
        if agent == "perplexity":
            try:
                raise perplexity_error(exc) from None
            finally:
                exc.close()
        raise Problem(502, f"{agent}: сервис вернул ошибку {exc.code}") from None
    except (TimeoutError, URLError, OSError, ValueError, KeyError, TypeError, IndexError, AttributeError, RecursionError):
        raise Problem(502, f"{agent}: не удалось получить ответ от сервиса") from None


def agent_mentions(raw, eligible):
    visible, handoffs = [], []
    fence = None
    in_explanation = False
    for line in raw.splitlines():
        stripped = line.lstrip()
        if stripped.startswith(("```", "~~~")):
            if fence is None:
                fence = stripped[:3]
            elif stripped.startswith(fence):
                fence = None
            visible.append(line)
            continue
        explicit = fence is None and not in_explanation and stripped.casefold().startswith("delegate:")
        if not explicit:
            visible.append(line)
        if fence or stripped.startswith(">"):
            continue
        remaining = stripped
        if in_explanation:
            _, closing, remaining = remaining.partition("[[/explanation]]")
            if not closing:
                continue
            in_explanation = False
        if "[[explanation]]" in remaining:
            before, _, after = remaining.partition("[[explanation]]")
            _, closing, after = after.partition("[[/explanation]]")
            in_explanation = not closing
            remaining = before + after if closing else before
        for match in MENTION.finditer(NON_MENTION.sub(" ", remaining)):
            handle = match.group(1).lower()
            agent = "gpt" if handle == "chatgpt" else handle
            if agent in eligible and agent not in handoffs:
                handoffs.append(agent)
    return "\n".join(visible).strip(), handoffs


def route(data, available, saved, complete=completion, complete_followup=None):
    members, recipients, history, delegate = validate(data, available)
    first_parent = data.get("reply_to") or data["message_id"]
    next_agents = deque((agent, first_parent, False) for agent in recipients)
    scheduled = set(recipients)
    answered = set()
    followup_scheduled = False
    messages = []
    while next_agents:
        agent, parent, followup = next_agents.popleft()
        key = (agent, "followup") if followup else agent
        if key not in saved:
            eligible = members & available.keys() - {agent} if delegate and not followup else set()
            if followup_scheduled:
                eligible -= answered
            instruction = f"ты {HANDLES.get(agent, agent)}, участник личного мессенджера. отвечай на языке пользователя. "
            if eligible:
                instruction += ("если хочешь, чтобы другой участник ответил, обратись к нему через @имя в ответе. "
                                "для простого упоминания без запроса ответа пиши имя без @. доступны: " +
                                ", ".join("@" + HANDLES.get(a, a) for a in sorted(eligible)) + ". ")
            payload = {
                "history": [m for m in history if m["id"] != data["message_id"]][-40:],
                "request": data["text"], "reply_to": data.get("reply_to"),
                "current_turn": messages,
            }
            if data.get("reply_to"):
                payload["quoted_message"] = next(m for m in history if m["id"] == data["reply_to"])
            if parent != first_parent:
                payload["handoff_message"] = next({k: msg[k] for k in ("id", "author", "text")}
                                                  for msg in messages if msg["id"] == parent)
                instruction += "тебя позвал другой участник. ответь на его сообщение из поля handoff_message. "
            respond = complete_followup if followup and complete_followup else complete
            raw = respond(agent, available[agent], instruction, [
                {"role": "user", "content": json.dumps(payload, ensure_ascii=False)}
            ])
            answer, handoffs = agent_mentions(raw, eligible)
            _, displayed = agent_mentions(answer, handoffs)
            tags = ["@" + HANDLES.get(a, a) for a in handoffs if a not in displayed]
            if tags:
                answer = (answer + "\n" + " ".join(tags)).strip()
            if not answer:
                raise Problem(502, f"{agent}: пустой ответ")
            reply = {"id": uuid.uuid4().hex, "author": agent, "text": answer, "reply_to": parent}
            saved[key] = (reply, handoffs)
        msg, handoffs = saved[key]
        messages.append(msg)
        answered.add(agent)
        for other in handoffs:
            if other not in scheduled:
                scheduled.add(other)
                next_agents.append((other, msg["id"], False))
            elif other not in answered:
                next_agents = deque((queued, msg["id"] if queued == other and source == first_parent else source, repeat)
                                    for queued, source, repeat in next_agents)
            elif not followup_scheduled:
                followup_scheduled = True
                next_agents.append((other, msg["id"], True))
    return {"messages": messages}


class ProviderContext:
    """Scopes each provider and handoff to the authenticated messenger account."""
    def __init__(self, server, identity):
        self.providers = dict(server.providers)
        self.server_origin = getattr(server, "origin", None)
        self.catalogs = {}
        self.owner = None
        self.state_dir = None
        self.chatgpt_enabled = False
        if getattr(server, "self_hosted_chatgpt", False):
            self.providers.pop("gpt", None)
        user = identity.get("user", {})
        allowed = getattr(server, "owner_email", "")
        if server.accounts and allowed and identity.get("authenticated") and user["email"].casefold() == allowed:
            self.owner = user["id"]
            self.state_dir = server.accounts.path.parent
            self.chatgpt_enabled = getattr(server, "self_hosted_chatgpt", False)
            if self.chatgpt_enabled and personal_chatgpt.connected(self.state_dir, self.owner):
                self.providers["gpt"] = None
            if personal_google.available():
                self.providers["gemini"] = None

    def catalog(self, agent):
        if agent not in self.providers:
            raise Problem(409, "сначала подключи этого агента")
        if agent in self.catalogs:
            return self.catalogs[agent]
        personal = None
        if agent == "gpt":
            if not self.owner or not self.chatgpt_enabled:
                raise Problem(409, "для выбора модели подключи личный аккаунт chatgpt")
            personal = personal_chatgpt.model_choices(self.state_dir, self.owner)
        elif agent == "gemini":
            personal = personal_google.model_choices()
        credentials = self.providers[agent]
        if agent == "perplexity" and credentials[1] in SONAR_EFFORT:
            credentials = (credentials[0], SONAR_EFFORT[credentials[1]])
        self.catalogs[agent] = model_options.discover(agent, credentials, personal_models=personal)
        return self.catalogs[agent]

    def selection(self, data, agent):
        choice = data.get("model_options", {}).get(agent)
        if choice is None:
            return None
        return model_options.authorize(self.catalog(agent), choice["model"], choice.get("speed", "standard"))

    def preflight(self, data, saved):
        # Check the selected recipients before billing the first one. A handoff
        # is validated only when a response actually requests that participant.
        for agent in data["recipients"]:
            if agent in saved or agent not in data.get("model_options", {}):
                continue
            if agent == "perplexity" and self.owner:
                import personal_perplexity as computer
                try:
                    if computer.has_turn(self.state_dir, self.owner, data["chat_id"], data["message_id"]):
                        continue
                except computer.PersonalError as error:
                    raise Problem(502 if error.status == 401 else error.status, str(error)) from None
            self.selection(data, agent)

    def status(self):
        linked = []
        connectable = []
        profiles = []
        if self.owner:
            connectable.append("perplexity")
            if self.chatgpt_enabled:
                connectable.append("gpt")
                if "gpt" in self.providers:
                    linked.append("gpt")
                    profiles = personal_chatgpt.profiles(self.state_dir, self.owner)
            import personal_perplexity as computer
            try:
                if computer.connected(self.state_dir, self.owner):
                    linked.append("perplexity")
            except computer.PersonalError:
                raise Problem(503, "хранилище подключений временно недоступно") from None
            if "gemini" in self.providers:
                linked.append("gemini")
        return {"configured": bool(self.providers), "agents": sorted(self.providers), "devices": [],
                "personal_connectable": connectable, "personal_connected": linked, "chatgpt_profiles": profiles,
                "chatgpt_desktop_link": bool(self.chatgpt_enabled and self.server_origin)}

    def authorization(self, path, body):
        if not self.owner:
            raise Problem(403, "подключение личного сервиса доступно только владельцу")
        if path.startswith("/api/personal/chatgpt/"):
            if not self.chatgpt_enabled:
                raise Problem(403, "подключение ChatGPT выключено в настройках этой установки")
            if path.endswith("/prepare"):
                return personal_chatgpt.prepare(self.state_dir, self.owner)
            if path.endswith("/import"):
                return personal_chatgpt.import_registration(
                    self.state_dir, self.owner, body.get("import_ticket"), body.get("nonce"), body.get("registration")
                )
            if path.endswith("/select"):
                client = checked_string(body.get("client_id"), 512, "client_id")
                personal_chatgpt.select_profile(self.state_dir, self.owner, client)
                return {"selected": True}
            raise Problem(404, "неизвестное действие")
        import personal_perplexity as computer
        try:
            if path.endswith("/start"):
                redirect = checked_string(body.get("redirect_uri"), 256, "redirect_uri")
                return computer.start(self.state_dir, self.owner, redirect)
            code = checked_string(body.get("code"), 4096, "code")
            state = checked_string(body.get("state"), 512, "state")
            computer.finish(self.state_dir, self.owner, code, state)
            return {"connected": True}
        except computer.PersonalError as error:
            raise Problem(502 if error.status == 401 else error.status, str(error)) from None

    def complete(self, data, agent, credentials, instruction, messages, *, followup=False):
        if agent not in self.providers:
            raise Problem(403, "агент отсутствует в этом аккаунте")
        if agent == "gpt" and self.chatgpt_enabled:
            prompt = instruction + "\n\n" + "\n".join(m["content"] for m in messages)
            choice = self.selection(data, agent)
            if choice:
                return personal_chatgpt.complete(self.state_dir, self.owner, prompt, choice[0], speed=choice[1])
            return personal_chatgpt.complete(self.state_dir, self.owner, prompt)
        if agent == "gemini":
            prompt = instruction + "\n\n" + "\n".join(m["content"] for m in messages)
            choice = self.selection(data, agent)
            try:
                if choice:
                    return personal_google.complete(prompt, model=choice[0])
                return personal_google.complete(prompt)
            except (ValueError, RuntimeError) as error:
                raise Problem(502, str(error)) from None

        def call_api():
            choice = self.selection(data, agent)
            if choice:
                return completion(agent, (credentials[0], choice[0]), instruction, messages, speed=choice[1])
            return completion(agent, credentials, instruction, messages)

        if agent != "perplexity" or not self.owner:
            return call_api()

        import personal_perplexity as computer
        message_id = data["message_id"]
        if followup:
            message_id = uuid.uuid5(uuid.NAMESPACE_URL, "BallhogMultiAI followup:" + message_id).hex
        turn = (self.state_dir, self.owner, data["chat_id"], message_id)
        try:
            if not computer.has_turn(*turn):
                try:
                    return call_api()
                except PerplexityCreditsExhausted:
                    if not computer.connected(self.state_dir, self.owner):
                        raise PerplexityCreditsExhausted(can_connect=True) from None
            prompt = (instruction + "\nдай текстовый ответ. используй только публичные источники. "
                      "не обращайся к личным коннекторам и не изменяй внешние данные.\n\n"
                      + "\n".join(m["content"] for m in messages))
            answer = computer.complete(*turn, prompt)
            marker = "через личный аккаунт perplexity computer · режим light"
            if agent in data.get("model_options", {}):
                marker += ". выбранные модель и скорость api здесь не применяются."
            return marker + "\n\n" + answer
        except computer.PersonalError as error:
            raise Problem(502 if error.status == 401 else error.status, str(error)) from None


class Gateway(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        # Exclude user input, headers, query strings and provider data from logs.
        pass

    def send_data(self, status, body, mime, *, cookie=None, filename=None):
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        if filename is not None:
            self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
        if cookie is not None:
            ttl = LIFETIME if cookie else 0
            self.send_header("Set-Cookie", f"{COOKIE}={cookie}; Path=/; Max-Age={ttl}; Secure; HttpOnly; SameSite=Strict")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def json(self, status, obj, cookie=None):
        self.send_data(status, json.dumps(obj, ensure_ascii=False).encode(), "application/json; charset=utf-8", cookie=cookie)

    def token(self):
        cookies = SimpleCookie()
        try:
            cookies.load(self.headers.get("Cookie", ""))
        except CookieError:
            return ""
        return cookies[COOKIE].value if COOKIE in cookies else ""

    def identity(self, required=False):
        if not self.server.accounts:
            return {"mode": "preview", "authenticated": False}
        session = self.server.accounts.session(self.token())
        if not session and required:
            raise AuthError(401, "войди в свой аккаунт")
        return session or {"mode": "accounts", "authenticated": False}

    def body_json(self, limit):
        if self.headers.get_content_type() != "application/json":
            raise Problem(415, "ожидается json")
        size = int(self.headers.get("Content-Length") or 0)
        if not 0 < size <= limit:
            raise Problem(413, "проверь размер сообщения")
        data = json.loads(self.rfile.read(size))
        if not isinstance(data, dict):
            raise Problem(400, "ожидается объект json")
        return data

    def do_GET(self):
        url = urlsplit(self.path)
        path = url.path
        if path in {"/api/session", "/api/status", "/api/model-options"}:
            try:
                identity = self.identity(required=path != "/api/session")
            except AuthError as exc:
                self.json(exc.status, {"error": str(exc)})
                return
            except sqlite3.Error:
                self.json(503, {"error": "хранилище аккаунтов временно недоступно"})
                return
        if path == "/api/session":
            self.json(200, identity)
            return
        if path == "/api/status":
            try:
                self.json(200, ProviderContext(self.server, identity).status())
            except (sqlite3.Error, OSError, Problem, personal_chatgpt.PersonalError):
                self.json(503, {"error": "хранилище подключений временно недоступно"})
            return
        if path == "/api/model-options":
            try:
                if not identity.get("authenticated"):
                    raise Problem(401, "войди в свой аккаунт")
                try:
                    query = parse_qs(url.query, strict_parsing=True, keep_blank_values=True, max_num_fields=1)
                except ValueError:
                    raise Problem(400, "выбери одного агента") from None
                agents = query.get("agent", [])
                if len(agents) != 1 or agents[0] not in AGENTS:
                    raise Problem(400, "выбери одного агента")
                self.json(200, ProviderContext(self.server, identity).catalog(agents[0]))
            except personal_chatgpt.PersonalError as exc:
                self.json(502 if exc.status == 401 else exc.status, {"error": str(exc)})
            except (Problem, model_options.ModelOptionError) as exc:
                self.json(exc.status, {"error": str(exc)})
            except (sqlite3.Error, OSError):
                self.json(503, {"error": "хранилище подключений временно недоступно"})
            return
        name = "index.html" if path == "/" else path.removeprefix("/")
        if name not in ASSETS or not (ROOT / name).is_file():
            self.json(404, {"error": "файл не найден"})
            return
        self.send_data(200, (ROOT / name).read_bytes(), mimetypes.guess_type(name)[0] or "application/octet-stream")

    do_HEAD = do_GET

    def prepare_chatgpt_desktop(self, context):
        if not context.chatgpt_enabled or not context.server_origin:
            raise Problem(403, "подключение ChatGPT для этой установки недоступно")
        self.body_json(8192)
        offer = personal_chatgpt.prepare(context.state_dir, context.owner, session_hash=digest(self.token()))
        offer["origin"] = context.server_origin
        data = io.BytesIO()
        with zipfile.ZipFile(data, "w", compression=zipfile.ZIP_DEFLATED) as bundle:
            bundle.write(ROOT / "chatgpt_desktop.py", "__main__.py")
            bundle.write(ROOT / "personal_chatgpt.py", "personal_chatgpt.py")
            bundle.writestr("pairing.json", json.dumps(offer))
        self.send_data(200, data.getvalue(), "application/octet-stream", filename="Ballhog-ChatGPT.pyz")

    def import_chatgpt_desktop(self):
        accounts = self.server.accounts
        owner = getattr(self.server, "owner_email", "")
        if not accounts or not owner or not getattr(self.server, "self_hosted_chatgpt", False):
            raise Problem(404, "адрес не найден")
        prefix, _, ticket = self.headers.get("Authorization", "").partition(" ")
        if (prefix != "Bearer" or not re.fullmatch(r"[A-Za-z0-9_-]{43}", ticket)
                or "Origin" in self.headers or "Sec-Fetch-Site" in self.headers):
            raise Problem(403, "нужен действующий файл подключения с сайта")

        def session_owner(session_hash):
            row = accounts.active_session(session_hash)
            if row and row["email"].casefold() == owner:
                return row["id"]
            return None

        body = self.body_json(96 * 1024)
        result = personal_chatgpt.import_registration(
            accounts.path.parent, None, ticket, body.get("nonce"), body.get("registration"), desktop_owner=session_owner
        )
        self.json(200, result)

    def do_POST(self):
        path = self.path
        personal_paths = {"/api/personal/perplexity/start", "/api/personal/perplexity/finish",
                          "/api/personal/chatgpt/prepare", "/api/personal/chatgpt/import", "/api/personal/chatgpt/select"}
        if path not in {"/api/login", "/api/register", "/api/logout", "/api/messages",
                        CHATGPT_DESKTOP_START, CHATGPT_DESKTOP_IMPORT} | personal_paths:
            self.json(404, {"error": "адрес не найден"})
            return
        try:
            if path == CHATGPT_DESKTOP_IMPORT:
                self.import_chatgpt_desktop()
                return
            if path in {"/api/login", "/api/register"}:
                self.check_origin()
                if not self.server.accounts:
                    raise Problem(404, "здесь доступен локальный просмотр")
                session = self.server.accounts.authenticate(self.body_json(8192), path == "/api/register")
                self.json(200, self.server.accounts.session(session), cookie=session)
                return
            identity = self.identity(required=True)
            self.check_origin()
            if self.server.accounts and not hmac.compare_digest(
                    self.headers.get("X-CSRF-Token", "").encode(), identity["csrf_token"].encode()):
                raise Problem(403, "обнови страницу для продолжения")
            if path == "/api/logout":
                if self.server.accounts:
                    self.server.accounts.logout(self.token())
                self.json(200, {"authenticated": False}, cookie="")
                return
            context = ProviderContext(self.server, identity)
            if path == CHATGPT_DESKTOP_START:
                self.prepare_chatgpt_desktop(context)
                return
            if path in personal_paths:
                limit = 96 * 1024 if path == "/api/personal/chatgpt/import" else 8192
                self.json(200, context.authorization(path, self.body_json(limit)))
                return
            if not context.providers:
                raise Problem(503, "модели ещё не подключены")
            data = self.body_json(MAX_BODY)
            validate(data, context.providers)
            with self.server.turn_lock:
                key = (identity["user"]["id"], data["chat_id"], data["message_id"])
                digest = hashlib.sha256(json.dumps(data, sort_keys=True).encode()).digest()
                saved_digest, saved = self.server.receipts.setdefault(key, (digest, {}))
                if saved_digest != digest:
                    raise Problem(409, "сообщение с таким id уже существует")
                self.server.receipts.move_to_end(key)
                if len(self.server.receipts) > 128:
                    self.server.receipts.popitem(last=False)
                context.preflight(data, saved)
                result = route(data, context.providers, saved, complete=partial(context.complete, data),
                               complete_followup=partial(context.complete, data, followup=True))
            self.json(200, result)
        except PerplexityCreditsExhausted as exc:
            self.json(exc.status, {"error": str(exc), "error_code": "perplexity_credits_exhausted"})
        except personal_chatgpt.PersonalError as exc:
            self.json(502 if exc.status == 401 else exc.status, {"error": str(exc)})
        except (Problem, AuthError, model_options.ModelOptionError) as exc:
            self.json(exc.status, {"error": str(exc)})
        except sqlite3.Error:
            self.json(503, {"error": "хранилище аккаунтов временно недоступно"})
        except (ValueError, RecursionError):
            self.json(400, {"error": "проверь формат сообщения"})

    def check_origin(self):
        origin = self.headers.get("Origin")
        if self.headers.get("Sec-Fetch-Site") == "cross-site":
            raise Problem(403, "источник запроса не разрешён")
        host = self.headers.get("Host", "")
        if self.server.accounts:
            if not self.server.origin or origin != self.server.origin:
                raise Problem(403, "проверь https-адрес мессенджера")
        elif origin and origin not in {f"http://{host}", f"https://{host}"}:
            raise Problem(403, "источник запроса не разрешён")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=3000)
    parser.add_argument("--auth-mode", choices=["preview", "accounts"], default="preview")
    parser.add_argument("--state-dir", type=Path)
    args = parser.parse_args()
    options = read_options(ROOT / ".env")
    only_email = single_owner_email(options)
    personal_chat = options.get("CHATGPT_SELF_HOSTED", "0") == "1"
    if personal_chat and not only_email:
        parser.error("CHATGPT_SELF_HOSTED=1 requires PERSONAL_OWNER_ONLY=1")
    if only_email is not None and args.auth_mode != "accounts":
        parser.error("PERSONAL_OWNER_ONLY=1 requires --auth-mode accounts")
    providers, origin = settings(options)
    accounts = None
    if args.auth_mode == "accounts":
        if args.host not in ("127.0.0.1", "localhost") or not args.state_dir:
            parser.error("accounts require --state-dir and loopback binding behind a TLS proxy")
        accounts = Accounts(args.state_dir, only_email=only_email)
    elif providers:
        parser.error("use --auth-mode accounts and --state-dir to enable configured providers")
    with ThreadingHTTPServer((args.host, args.port), Gateway) as server:
        server.providers, server.accounts, server.origin = providers, accounts, origin
        server.owner_email = options.get("PERSONAL_OWNER_EMAIL", "").strip().casefold()
        server.self_hosted_chatgpt = personal_chat
        server.turn_lock = threading.Lock()
        server.receipts = OrderedDict()
        print(f"messenger listening on {args.host}:{args.port}", flush=True)
        server.serve_forever()


if __name__ == "__main__":
    main()
