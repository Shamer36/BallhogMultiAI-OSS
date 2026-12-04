"""Model discovery and paid-speed policy for the four messenger transports."""
from collections import OrderedDict
from hashlib import sha256
from http.client import HTTPException
import json
import re
from threading import Lock
from time import monotonic
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

API_MODELS = {
    "claude": "https://api.anthropic.com/v1/models?limit=1000",
    "perplexity": "https://api.perplexity.ai/v1/models",
    "gpt": "https://api.openai.com/v1/models",
}
# Claude Messages Fast mode, not the enterprise Priority Tier commitment.
# https://platform.claude.com/docs/en/build-with-claude/fast-mode
CLAUDE_FAST = frozenset({"claude-opus-5", "claude-opus-5-5", "claude-fable-5-2", "claude-mythos-5-2"})
# Perplexity silently ignores service_tier on other models; require the
# documented pair in addition to the live catalog. https://docs.perplexity.ai/docs/agent-api/models
PERPLEXITY_PRIORITY = frozenset({
    "openai/gpt-6.2-sol", "openai/gpt-6.2-astra", "openai/gpt-6.1-sol",
    "openai/gpt-6-astra", "openai/gpt-6-sol", "openai/gpt-6-luna",
    "openai/gpt-5.6-sol", "openai/gpt-5.6-terra", "openai/gpt-5.6-luna", "openai/gpt-5.5",
})
GEMINI_DEFAULT = "gemini-4-hydrogen-medium"
ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,159}\Z")
MAX_BYTES = 2 * 1024 * 1024
MAX_MODELS = 1000
CACHE_SECONDS = 45
_cache = OrderedDict()
_cache_lock = Lock()


class ModelOptionError(ValueError):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _identifier(value):
    return isinstance(value, str) and ID.fullmatch(value) is not None


def _load(agent, token):
    headers = {"Accept": "application/json"}
    if agent == "claude":
        headers.update({"x-api-key": token, "anthropic-version": "2023-06-01"})
    else:
        headers["Authorization"] = "Bearer " + token
    request = Request(API_MODELS[agent], headers=headers)
    try:
        until = monotonic() + 5.0
        with build_opener(NoRedirect()).open(request, timeout=3) as reply:
            body = bytearray()
            while monotonic() < until:
                chunk = reply.read1(65536)
                if not chunk:
                    break
                body.extend(chunk)
                if len(body) > MAX_BYTES:
                    raise ValueError()
            else:
                raise TimeoutError()
        payload = json.loads(body)
        rows = payload.get("models" if agent == "gpt" else "data")
        if not isinstance(rows, list) or len(rows) > MAX_MODELS or payload.get("has_more") is True:
            raise ValueError()
    except HTTPError as err:
        err.close()
        if err.code in (401, 403):
            raise ModelOptionError(403, "провайдер отклонил доступ к каталогу моделей") from None
        raise ModelOptionError(503, "провайдер временно не выдал каталог моделей") from None
    except (ValueError, OSError, URLError, HTTPException, AttributeError, RecursionError):
        raise ModelOptionError(503, "не удалось прочитать каталог моделей провайдера") from None
    return rows


def _rows(agent, token):
    if not isinstance(token, str) or not 1 <= len(token) <= 32768 or not token.isascii() or not token.isprintable():
        raise ModelOptionError(409, "сначала подключи провайдера")
    cache_key = (agent, sha256(token.encode("ascii")).digest())
    with _cache_lock:
        hit = _cache.get(cache_key)
        if hit and hit[0] > monotonic():
            _cache.move_to_end(cache_key)
            return hit[1]
    result = _load(agent, token)
    with _cache_lock:
        _cache[cache_key] = (monotonic() + CACHE_SECONDS, result)
        _cache.move_to_end(cache_key)
        while len(_cache) > 16:
            _cache.popitem(last=False)
    return result


def supports_chatgpt_fast(row):
    # This mirrors ModelPreset.supports_fast_mode() in openai/codex. Its
    # ServiceTier::Fast.request_value() is "priority", including on older catalogs.
    tiers = row.get("service_tiers")
    legacy = row.get("additional_speed_tiers")
    return ((isinstance(tiers, list) and any(isinstance(t, dict) and t.get("id") == "priority" for t in tiers))
            or (isinstance(legacy, list) and "fast" in legacy))


def _option(agent, model, label, paid=False):
    if not isinstance(label, str) or not label.strip() or len(label) > 180 or not label.isprintable():
        label = model
    speeds = ["standard"]
    if paid or agent == "claude" and model in CLAUDE_FAST or agent == "perplexity" and model in PERPLEXITY_PRIORITY:
        speeds.append("fast")
    return {"id": model, "label": label, "speeds": speeds}


def discover(agent, credentials=None, *, personal_models=None, personal_computer_connected=False):
    """Use only the active account's credentials or already authenticated model list.

    A configured Perplexity effort profile can be the default. It is labelled as
    an automatic model selection and never grants a paid priority tier.
    Computer fallback has no selectable model in this MCP integration.
    """
    default = None
    if agent in ("claude", "perplexity"):
        if not isinstance(credentials, (tuple, list)) or len(credentials) != 2:
            if agent == "perplexity" and personal_computer_connected:
                raise ModelOptionError(409, "в подключении Perplexity Computer модель выбирает сам сервис")
            raise ModelOptionError(409, "сначала подключи провайдера")
        token, default = credentials
        rows = _rows(agent, token)
    elif agent == "gpt":
        # Passing the active OAuth access token performs a fresh, briefly
        # cached account lookup. The server may instead supply an already
        # authenticated list for that same profile.
        rows = personal_models if personal_models is not None else _rows(agent, credentials)
    elif agent == "gemini":
        if not isinstance(personal_models, dict):
            raise ModelOptionError(409, "сначала подключи личный аккаунт Google")
        if len(personal_models) > MAX_MODELS:
            raise ModelOptionError(503, "слишком большой каталог моделей")
        rows = [{"slug": k, "display_name": v} for k, v in personal_models.items()]
        default = GEMINI_DEFAULT
    else:
        raise ModelOptionError(400, "неизвестный агент")
    if not isinstance(rows, list) or len(rows) > MAX_MODELS:
        raise ModelOptionError(503, "не удалось прочитать каталог моделей провайдера")
    choices = {}
    for entry in rows:
        if not isinstance(entry, dict):
            continue
        model = entry.get("slug" if agent in ("gpt", "gemini") else "id")
        if not _identifier(model) or model in choices:
            continue
        if agent == "gpt":
            # personal_chatgpt.catalog() already filters visibility and removes
            # that field. Raw live results must explicitly say "list".
            visibility = entry.get("visibility", "list" if personal_models is not None else None)
            if visibility != "list":
                continue
        if agent == "perplexity" and (entry.get("object") != "model" or model.count("/") != 1):
            continue
        if agent == "claude" and (entry.get("type") != "model" or not model.startswith("claude-")):
            continue
        paid = agent == "gpt" and supports_chatgpt_fast(entry)
        choices[model] = _option(agent, model, entry.get("display_name", model), paid)
    if not choices:
        raise ModelOptionError(409, "провайдер не вернул доступных моделей")
    if agent == "perplexity" and isinstance(default, str) and re.fullmatch(
            r"(?:fast|low|medium|high|xhigh)(?:@\d{4}-\d{2}-\d{2}\.\d+)?", default):
        choices[default] = _option(agent, default, f"автовыбор Perplexity (профиль {default})")
    if default not in choices:
        # Keep the actual configured gateway default when present in the
        # catalog. An unavailable configured API model is never auto-replaced
        # by a newer, potentially more expensive, model.
        default = next(iter(choices)) if agent == "gpt" else None
    return {"agent": agent, "default_model": default, "models": list(choices.values())}


def authorize(catalog, model, speed="standard"):
    """Permit only the exact choice from the server-discovered account catalog."""
    if not _identifier(model) or speed not in ("standard", "fast"):
        raise ModelOptionError(400, "проверь модель и скорость")
    for option in catalog["models"]:
        if option["id"] == model and speed in option["speeds"]:
            return model, speed
    raise ModelOptionError(409, "модель или выбранная скорость недоступна для этого подключения")


def transport(agent, model, speed="standard", *, personal_models=None):
    """Return extra JSON fields and HTTP headers, only after catalog authorization."""
    if agent not in ("gpt", "claude", "gemini", "perplexity") or not _identifier(model):
        raise ModelOptionError(400, "неизвестная модель или агент")
    if speed == "standard":
        standard = {"claude": {"service_tier": "standard_only"}, "gpt": {"service_tier": "default"}}
        return standard.get(agent, {}), {}
    if speed == "fast":
        if agent == "gpt" and isinstance(personal_models, list):
            account = discover("gpt", personal_models=personal_models)
            authorize(account, model, speed)
            return {"service_tier": "priority"}, {}
        if agent == "claude" and model in CLAUDE_FAST:
            headers = {"anthropic-beta": "fast-mode-2026-02-01"} if model == "claude-opus-5" else {}
            return {"speed": "fast"}, headers
        if agent == "perplexity" and model in PERPLEXITY_PRIORITY:
            return {"service_tier": "priority"}, {}
    raise ModelOptionError(409, "выбранная скорость недоступна для этой модели")


def speed_note(agent, response_dict):
    """Report the observed upstream result for a turn that requested paid speed."""
    tier = None
    if isinstance(response_dict, dict):
        if agent == "claude":
            usage = response_dict.get("usage")
            if isinstance(usage, dict):
                tier = usage.get("speed")
        elif agent in ("gpt", "perplexity"):
            tier = response_dict.get("service_tier")
    if (agent == "claude" and tier == "fast") or (agent in ("gpt", "perplexity") and tier in ("priority", "fast")):
        return "провайдер подтвердил ускоренный режим."
    if tier in ("default", "standard", "standard_only", "flex", "scale"):
        return "запрошен ускоренный режим. провайдер обработал запрос в другом режиме."
    return "ускоренный режим запрошен. провайдер не подтвердил фактическую скорость."
