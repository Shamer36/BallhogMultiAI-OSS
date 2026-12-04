"""One systemd socket connection, one fresh Antigravity conversation."""
import asyncio
import json
import os
from pathlib import Path
import pwd
import re
import signal
import sys

# The isolated interpreter omits the script directory; this installation is root-owned.
sys.path.insert(0, "/opt/messenger-google")
from personal_google import DEFAULT_MODEL, MODEL_NAMES, MAX_PROMPT, MAX_REPLY, SMOKE_TEXT, check_text, encode_frame, read_frame


BASE = Path("/opt/messenger-google")
MODEL = DEFAULT_MODEL
WORKSPACE = BASE / "workspace"
INIT_WAIT = 4
MAX_EVENT_BYTES = 384 * 1024
MAX_STREAM_BYTES = 3 * 1024 * 1024
SAFE_STEPS = {"user_input", "agent_response", "checkpoint"}


class PolicyError(ValueError):
    """The CLI could not prove that the configured restrictions were active."""


def checked_init(event, model):
    config = event.get("init")
    if event.get("event") != "init" or not isinstance(config, dict):
        raise PolicyError("policy")
    if config.get("cwd") != str(WORKSPACE):
        raise PolicyError("filesystem")
    if config.get("agent") != "messenger-text" or config.get("model") not in (model, MODEL_NAMES[model]):
        raise PolicyError("model")
    if config.get("permission_mode") != "strict" or config.get("tools") != []:
        raise PolicyError("tools")


async def send_text(proc, text):
    msg = {"event": "user", "message": {"content": text}}
    proc.stdin.write((json.dumps(msg, ensure_ascii=False) + "\n").encode())
    await proc.stdin.drain()


async def exchange(proc, prompt, model=DEFAULT_MODEL):
    consumed = 0

    async def read_event():
        nonlocal consumed
        line = await proc.stdout.readline()
        consumed += len(line)
        if not line or len(line) > MAX_EVENT_BYTES or consumed > MAX_STREAM_BYTES:
            raise ValueError("недопустимый поток")
        event = json.loads(line)
        if not isinstance(event, dict):
            raise PolicyError()
        return event

    async def answer(turn):
        while True:
            event = await read_event()
            if event.get("event") == "step_update":
                step = event.get("step_update", {})
                if (not isinstance(step, dict) or step.get("step_type") not in SAFE_STEPS
                        or any(key in step for key in ("tool", "tool_name", "tool_info", "subagent_info"))):
                    raise PolicyError()
            elif event.get("event") == "result":
                result = event.get("result")
                if (not isinstance(result, dict) or result.get("status") != "SUCCESS"
                        or result.get("num_turns") != turn):
                    raise ValueError("cli не вернул результат")
                return check_text(result.get("response"), MAX_REPLY)
            else:
                raise PolicyError()

    # Some CLI builds open their event stream only after the first input line.
    # Until init confirms the actual tool list, only a fixed synthetic text may be sent.
    try:
        init = await asyncio.wait_for(read_event(), timeout=INIT_WAIT)
    except asyncio.TimeoutError:
        await send_text(proc, SMOKE_TEXT)
        checked_init(await read_event(), model)
        warmup = await answer(1)
        if warmup.strip() != "messengerready":
            raise PolicyError()
        if prompt == SMOKE_TEXT:
            return warmup
        turn = 2
    else:
        checked_init(init, model)
        turn = 1

    await send_text(proc, prompt)
    proc.stdin.close()
    return await answer(turn)


def _effective_isolation():
    account = pwd.getpwnam("messenger-google")
    home = Path(account.pw_dir)
    seed = Path("/run/enrollment")
    if os.getuid() != account.pw_uid or Path.cwd() != WORKSPACE or os.access(WORKSPACE, os.W_OK):
        raise PolicyError("isolation")
    # Check the effective filesystem, including read-only binds, before starting
    # the CLI. This fails closed if someone runs the worker outside the unit.
    private_paths = ("/etc/messenger-gateway", "/opt/messenger-gateway", "/var/lib/messenger-gateway",
                     "/run/messenger-google.sock", "/bin/sh")
    if any(os.path.lexists(path) for path in private_paths) or home.samefile(seed):
        raise PolicyError("isolation")
    protected = (BASE / "agy", BASE / "settings.json",
                 home / ".gemini/config/agents/messenger-text.md")
    if any(path.stat().st_uid != 0 or os.access(path, os.W_OK) for path in protected):
        raise PolicyError("filesystem")
    if not os.statvfs(seed).f_flag & os.ST_RDONLY or not os.access(home, os.W_OK):
        raise PolicyError("filesystem")
    return account


def check_isolation():
    try:
        return _effective_isolation()
    except (OSError, KeyError) as err:
        raise PolicyError("filesystem") from err


def clean_env(account):
    return {"HOME": account.pw_dir, "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8",
                 "USER": account.pw_name, "TMPDIR": "/tmp", "AGY_CLI_DISABLE_AUTO_UPDATE": "1"}


async def stop_process(proc):
    if proc.returncode is None:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        await proc.wait()


def parse_models(output):
    listed = set()
    for line in output.decode("utf-8").splitlines():
        # Terminal colors may be present even for a pipe; accept only whole
        # ID/display-name pairs that match Google's published CLI catalog.
        fields = re.sub(r"\x1b\[[0-9;]*m", "", line).strip().split()
        if fields and fields[0] in MODEL_NAMES and " ".join(fields[1:]) == MODEL_NAMES[fields[0]]:
            listed.add(fields[0])
    if not listed:
        raise PolicyError("model")
    return [model for model in MODEL_NAMES if model in listed]


async def list_models():
    account = check_isolation()
    proc = await asyncio.create_subprocess_exec(
        str(BASE / "agy"), "models",
        stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
        env=clean_env(account), cwd=WORKSPACE, start_new_session=True, limit=65536)
    try:
        try:
            await asyncio.wait_for(proc.stdout.readexactly(65537), timeout=30)
        except asyncio.IncompleteReadError as end:
            output = end.partial
        else:
            raise PolicyError("model")
        if await asyncio.wait_for(proc.wait(), timeout=3) != 0:
            raise PolicyError("model")
        return parse_models(output)
    finally:
        await stop_process(proc)


async def generate(prompt, model=DEFAULT_MODEL):
    if not isinstance(model, str) or model not in MODEL_NAMES:
        raise PolicyError("model")
    account = check_isolation()
    proc = await asyncio.create_subprocess_exec(
        str(BASE / "agy"), "--settings", str(BASE / "settings.json"), "--agent", "messenger-text",
        "--model", model, "--sandbox", "--disable-slash-commands", "--print-timeout", "58s",
        "--input-format", "stream-json", "--output-format", "stream-json", "--log-file", "/dev/null",
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
        env=clean_env(account), cwd=WORKSPACE, start_new_session=True, limit=MAX_EVENT_BYTES)
    try:
        text = await asyncio.wait_for(exchange(proc, prompt, model), timeout=70)
        proc.stdin.close()
        if await asyncio.wait_for(proc.wait(), timeout=5) != 0:
            raise ValueError("cli завершился с ошибкой")
        return text
    finally:
        await stop_process(proc)


def main():
    try:
        request = read_frame(sys.stdin.buffer)
        if request == {"check": "isolation"}:
            check_isolation()
            response = {"ok": True, "text": "isolated"}
        elif request == {"check": "models"}:
            response = {"ok": True, "text": json.dumps(asyncio.run(list_models()))}
        elif set(request) in ({"prompt"}, {"prompt", "model"}):
            prompt = check_text(request["prompt"], MAX_PROMPT)
            response = {"ok": True, "text": asyncio.run(generate(prompt, request.get("model", DEFAULT_MODEL)))}
        else:
            raise ValueError("неверный запрос")
    except PolicyError as err:
        response = {"ok": False, "error": str(err) or "policy"}
    except (TimeoutError, asyncio.TimeoutError):
        response = {"ok": False, "error": "timeout"}
    except (ValueError, KeyError, OSError, RuntimeError):
        response = {"ok": False, "error": "unavailable"}
    sys.stdout.buffer.write(encode_frame(response))
    sys.stdout.buffer.flush()


if __name__ == "__main__":
    main()
