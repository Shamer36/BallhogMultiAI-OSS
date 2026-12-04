"""Client for the isolated, owner-authorized personal Google worker."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import re
import socket
import stat
import struct
import sys
import tempfile


SOCKET = Path("/run/messenger-google.sock")
READY = Path("/var/lib/messenger-google-status/ready")
DEFAULT_MODEL = "gemini-4-hydrogen-medium"
# Exact identities published by Google for "agy models". These are candidates;
# only the root-owned local account check enables them for the messenger.
MODEL_NAMES = {DEFAULT_MODEL: "Gemini 4 Hydrogen (Medium)"}
for family, efforts in (
    ("4 Neon", ("XHigh", "High", "Medium", "Low")),
    ("4 Carbon", ("High", "Medium", "Low")),
    ("4 Hydrogen", ("XHigh", "High", "Medium", "Low")),
    ("4 Argon", ("High", "Medium")),
    ("3.8 Flash", ("High", "Medium")),
    ("3.7 Flash", ("High", "Medium")),
    ("3.6 Flash", ("High", "Medium")),
    ("3.1 Pro", ("High",)),
):
    for effort in efforts:
        slug = f"gemini-{family.lower().replace(' ', '-')}-{effort.lower()}"
        MODEL_NAMES[slug] = f"Gemini {family} ({effort})"

MAX_PROMPT = 128 * 1024
MAX_REPLY = 96 * 1024
MAX_FRAME = 768 * 1024
SMOKE_TEXT = "Reply with exactly the word messengerready, without punctuation."
SEARCH_SMOKE_TEXT = "Use search_web to find the download page on the official Python website. Reply with the source URL."
ERRORS = {
    "policy": "gemini не подтвердил режим без инструментов",
    "isolation": "не подтверждены границы изолированной среды",
    "filesystem": "не подтверждена защита файлов и отдельный рабочий каталог",
    "model": "cli не подтвердил выбранную модель и текстового агента",
    "tools": "cli сообщил доступные инструменты или иной режим разрешений",
    "timeout": "gemini не успел ответить",
    "unavailable": "не удалось получить ответ от личного аккаунта google",
}


def _ready_socket():
    try:
        marker, listener = READY.lstat(), SOCKET.lstat()
        return (stat.S_ISREG(marker.st_mode) and marker.st_uid == 0
                and not marker.st_mode & 0o022 and stat.S_ISSOCK(listener.st_mode)
                and listener.st_uid == 0 and stat.S_IMODE(listener.st_mode) == 0o660)
    except OSError:
        return False


def model_choices():
    if not _ready_socket():
        return {}
    # Older installs wrote only "ok" after testing the default.
    default = {DEFAULT_MODEL: MODEL_NAMES[DEFAULT_MODEL]}
    try:
        if READY.stat().st_size > 8192:
            return {}
        raw = READY.read_text(encoding="utf-8").strip()
        if raw == "ok":
            return default
        ids = json.loads(raw)
        if not isinstance(ids, list):
            return {}
        return {key: title for key, title in MODEL_NAMES.items() if key in ids}
    except (OSError, ValueError):
        return {}


def available():
    return bool(model_choices())


def encode_frame(value):
    data = json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()
    if not 0 < len(data) <= MAX_FRAME:
        raise ValueError("слишком большое сообщение")
    return struct.pack("!I", len(data)) + data


def read_frame(stream):
    prefix = stream.read(4)
    if len(prefix) != 4:
        raise ValueError("неполное сообщение")
    size, = struct.unpack("!I", prefix)
    if not 0 < size <= MAX_FRAME:
        raise ValueError("недопустимый размер сообщения")
    body = stream.read(size)
    if len(body) != size:
        raise ValueError("неполное сообщение")
    obj = json.loads(body)
    if not isinstance(obj, dict):
        raise ValueError("недопустимый ответ")
    return obj


def check_text(value, byte_limit):
    if not isinstance(value, str) or not value.strip() or len(value.encode()) > byte_limit:
        raise ValueError("недопустимый размер или формат текста")
    return value


def _exchange(request):
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
            conn.settimeout(89)
            conn.connect(str(SOCKET))
            conn.sendall(encode_frame(request))
            conn.shutdown(socket.SHUT_WR)
            with conn.makefile("rb") as stream:
                result = read_frame(stream)
    except (OSError, ValueError) as exc:
        raise RuntimeError(ERRORS["unavailable"]) from exc
    if result.get("ok") is not True:
        error = result.get("error")
        if request.get("prompt") == SMOKE_TEXT and isinstance(error, str) and re.fullmatch(
            r"(?:init|event|step|warmup)-[a-z_]{1,28}", error
        ):
            raise RuntimeError("gemini checks: " + error)
        raise RuntimeError(ERRORS.get(error, ERRORS["policy"]))
    return check_text(result.get("text"), MAX_REPLY)


def _request(prompt, model=DEFAULT_MODEL):
    message = {"prompt": check_text(prompt, MAX_PROMPT)}
    if model != DEFAULT_MODEL:
        if model not in MODEL_NAMES:
            raise ValueError(ERRORS["model"])
        message["model"] = model
    return _exchange(message)


def complete(prompt, model=None):
    if not available():
        raise RuntimeError("личный аккаунт google ещё не подключён")
    if model is not None and (not isinstance(model, str) or model not in model_choices()):
        raise ValueError(ERRORS["model"])
    return _request(prompt, model or DEFAULT_MODEL)


def refresh_models():
    if not available():
        raise RuntimeError("нужен root и подтверждённый личный вход google")
    catalog = json.loads(_exchange({"check": "models"}))
    if not isinstance(catalog, list) or not catalog or not all(isinstance(item, str) and item in MODEL_NAMES for item in catalog):
        raise ValueError(ERRORS["model"])
    verified = []
    for model in dict.fromkeys(catalog):
        try:
            if _request(SMOKE_TEXT, model).strip() == "messengerready":
                verified.append(model)
        except (ValueError, RuntimeError):
            continue
    if DEFAULT_MODEL not in verified:
        raise RuntimeError("текущая модель gemini не прошла проверку, прежний список сохранён")
    with tempfile.NamedTemporaryFile(mode="w", dir=READY.parent, delete=False) as marker:
        os.fchmod(marker.fileno(), 0o644)
        json.dump(verified, marker)
    os.replace(marker.name, READY)
    print("проверены модели: " + ", ".join(verified))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="проверка личного google через локальный сокет")
    operation = parser.add_mutually_exclusive_group(required=True)
    operation.add_argument("--smoke", action="store_true")
    operation.add_argument("--verify-search", action="store_true")
    operation.add_argument("--check-isolation", action="store_true")
    operation.add_argument("--refresh-models", action="store_true")
    args = parser.parse_args()
    try:
        if args.refresh_models:
            if os.geteuid() != 0:
                raise RuntimeError("проверить модели может только root")
            lock = os.open(READY.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                fcntl.flock(lock, fcntl.LOCK_EX)
                refresh_models()
            finally:
                os.close(lock)
            sys.exit(0)
        if args.check_isolation:
            if _exchange({"check": "isolation"}) != "isolated":
                raise ValueError("проверка изоляции не пройдена")
            print("изолированный процесс доступен")
            sys.exit(0)
        if args.verify_search:
            result = _request(SEARCH_SMOKE_TEXT)
            if not re.search(r"https://(?:www\.)?python\.org/downloads\b", result):
                raise ValueError("контрольный поиск не вернул ссылку на официальный источник")
            print("Gemini завершил веб-поиск и вернул ссылку на официальный источник")
            sys.exit(0)
        if _request(SMOKE_TEXT).strip() != "messengerready":
            raise ValueError("ответ на проверку не совпал")
    except (ValueError, RuntimeError) as err:
        sys.exit(str(err))
    print("личный аккаунт google ответил в проверенном текстовом режиме")
