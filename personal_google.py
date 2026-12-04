"""Client for the isolated, owner-authorized personal Google worker."""
import argparse
import json
from pathlib import Path
import socket
import stat
import struct
import sys


SOCKET = Path("/run/messenger-google.sock")
READY = Path("/var/lib/messenger-google-status/ready")
MAX_PROMPT = 128 * 1024
MAX_REPLY = 96 * 1024
MAX_FRAME = 768 * 1024
SMOKE_TEXT = "Reply with exactly the word messengerready, without punctuation."
ERRORS = {
    "policy": "gemini не подтвердил режим без инструментов",
    "isolation": "не подтверждены границы изолированной среды",
    "filesystem": "не подтверждена защита файлов и отдельный рабочий каталог",
    "model": "cli не подтвердил выбранную модель и текстового агента",
    "tools": "cli сообщил доступные инструменты или иной режим разрешений",
    "timeout": "gemini не успел ответить",
    "unavailable": "не удалось получить ответ от личного аккаунта google",
}


def available():
    try:
        marker, listener = READY.lstat(), SOCKET.lstat()
        return (stat.S_ISREG(marker.st_mode) and marker.st_uid == 0
                and not marker.st_mode & 0o022 and stat.S_ISSOCK(listener.st_mode)
                and listener.st_uid == 0 and stat.S_IMODE(listener.st_mode) == 0o660)
    except OSError:
        return False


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
        raise RuntimeError(ERRORS.get(result.get("error"), ERRORS["unavailable"]))
    return check_text(result.get("text"), MAX_REPLY)


def _request(prompt):
    return _exchange({"prompt": check_text(prompt, MAX_PROMPT)})


def complete(prompt):
    if not available():
        raise RuntimeError("личный аккаунт google ещё не подключён")
    return _request(prompt)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="проверка личного google через локальный сокет")
    operation = parser.add_mutually_exclusive_group(required=True)
    operation.add_argument("--smoke", action="store_true")
    operation.add_argument("--check-isolation", action="store_true")
    args = parser.parse_args()
    try:
        if args.check_isolation:
            if _exchange({"check": "isolation"}) != "isolated":
                raise ValueError("проверка изоляции не пройдена")
            print("изолированный процесс доступен")
            sys.exit(0)
        if _request(SMOKE_TEXT).strip() != "messengerready":
            raise ValueError("ответ на проверку не совпал")
    except (ValueError, RuntimeError) as err:
        sys.exit(str(err))
    print("личный аккаунт google ответил в проверенном текстовом режиме")
