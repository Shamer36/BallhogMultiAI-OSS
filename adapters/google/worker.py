"""One private socket connection, one fresh Antigravity conversation."""
import asyncio
import json
import os
from pathlib import Path
import pwd
import signal
import sys

# The isolated interpreter omits the script directory; this installation is root-owned.
sys.path.insert(0, "/opt/messenger-google")
from personal_google import MAX_PROMPT, MAX_REPLY, SMOKE_TEXT, check_text, encode_frame, read_frame


BASE = Path("/opt/messenger-google")
MODEL = "gemini-4-hydrogen-medium"
WORKSPACE = BASE / "workspace"
INIT_WAIT = 4
MAX_EVENT_BYTES = 384 * 1024
MAX_STREAM_BYTES = 3 * 1024 * 1024
SAFE_STEPS = {"user_input", "agent_response", "checkpoint"}


class PolicyError(ValueError):
    """The CLI could not prove that the configured restrictions were active."""


def checked_init(event):
    config = event.get("init")
    if event.get("event") != "init" or not isinstance(config, dict):
        raise PolicyError("policy")
    if config.get("cwd") != str(WORKSPACE):
        raise PolicyError("filesystem")
    if config.get("agent") != "messenger-text" or config.get("model") not in (MODEL, "Gemini 4 Hydrogen (Medium)"):
        raise PolicyError("model")
    if config.get("permission_mode") != "strict" or config.get("tools") != []:
        raise PolicyError("tools")


async def send_text(proc, text):
    msg = {"event": "user", "message": {"content": text}}
    proc.stdin.write((json.dumps(msg, ensure_ascii=False) + "\n").encode())
    await proc.stdin.drain()


async def exchange(proc, prompt):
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
        checked_init(await read_event())
        warmup = await answer(1)
        if warmup.strip() != "messengerready":
            raise PolicyError()
        if prompt == SMOKE_TEXT:
            return warmup
        turn = 2
    else:
        checked_init(init)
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


async def generate(prompt):
    account = check_isolation()
    clean_env = {"HOME": account.pw_dir, "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8",
                 "USER": account.pw_name, "TMPDIR": "/tmp", "AGY_CLI_DISABLE_AUTO_UPDATE": "1"}
    proc = await asyncio.create_subprocess_exec(
        str(BASE / "agy"), "--settings", str(BASE / "settings.json"), "--agent", "messenger-text",
        "--model", MODEL, "--sandbox", "--disable-slash-commands", "--print-timeout", "58s",
        "--input-format", "stream-json", "--output-format", "stream-json", "--log-file", "/dev/null",
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
        env=clean_env, cwd=WORKSPACE, start_new_session=True, limit=MAX_EVENT_BYTES)
    try:
        text = await asyncio.wait_for(exchange(proc, prompt), timeout=70)
        proc.stdin.close()
        if await asyncio.wait_for(proc.wait(), timeout=5) != 0:
            raise ValueError("cli завершился с ошибкой")
        return text
    finally:
        if proc.returncode is None:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            await proc.wait()


def main():
    try:
        request = read_frame(sys.stdin.buffer)
        if request == {"check": "isolation"}:
            check_isolation()
            response = {"ok": True, "text": "isolated"}
        elif set(request) == {"prompt"}:
            prompt = check_text(request["prompt"], MAX_PROMPT)
            response = {"ok": True, "text": asyncio.run(generate(prompt))}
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
