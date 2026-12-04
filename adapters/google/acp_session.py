"""One isolated conversation with public web search over Antigravity ACP."""
import asyncio
import json
import os
from pathlib import Path
import signal

from personal_google import SEARCH_SMOKE_TEXT

BASE = Path("/opt/messenger-google")
WORKSPACE = BASE / "workspace"
MAX_OUTPUT = 2 * 1024 * 1024


class ACPError(Exception):
    pass


def failure_reason(error):
    message = json.dumps(error, ensure_ascii=False).casefold()
    if "not currently available in your location" in message or "unsupported_location" in message:
        return "google refused acp because of location eligibility"
    if "eligibility" in message or "not eligible" in message:
        return "google refused acp at the account eligibility check"
    if any(term in message for term in ("authentication required", "sign in", "not authenticated")):
        return "acp did not accept the saved google sign-in"
    if any(term in message for term in ("quota", "rate limit", "resource_exhausted")):
        return "google reported a usage limit"
    return "acp returned an error"


class Conversation:
    def __init__(self, process):
        self.process = process
        self.sequence = 0
        self.total = 0
        self.text = []
        self.search_calls = set()
        self.search_completed = False

    async def send(self, message):
        self.process.stdin.write((json.dumps({"jsonrpc": "2.0", **message}) + "\n").encode())
        await self.process.stdin.drain()

    async def request(self, method, params):
        self.sequence += 1
        await self.send({"id": self.sequence, "method": method, "params": params})
        while raw := await self.process.stdout.readline():
            self.total += len(raw)
            if self.total > MAX_OUTPUT:
                raise ACPError("acp returned too much output")
            data = json.loads(raw)
            if not isinstance(data, dict):
                raise ACPError("acp sent an invalid message")
            if "method" in data:
                await self.handle_message(data)
            elif data.get("id") == self.sequence:
                if "error" in data:
                    raise ACPError(f"{method}: {failure_reason(data['error'])}")
                if not isinstance(data.get("result"), dict):
                    raise ACPError(f"{method}: invalid response")
                return data["result"]
        raise ACPError(f"{method}: acp exited without a response")

    async def handle_message(self, message):
        method = message["method"]
        if "id" in message:
            if method == "session/request_permission":
                await self.send({"id": message["id"], "result": {"outcome": {"outcome": "cancelled"}}})
            else:
                await self.send({"id": message["id"], "error": {"code": -32601, "message": "Client actions are disabled"}})
            raise ACPError("acp requested an unavailable client action")
        if method != "session/update":
            return
        update = message.get("params", {}).get("update", {})
        kind = update.get("sessionUpdate")
        if kind in {"tool_call", "tool_call_update"}:
            call_id = update.get("toolCallId")
            if not isinstance(call_id, str) or not call_id:
                raise ACPError("acp returned a tool call without an id")
            if kind == "tool_call" and update.get("kind") == "search":
                self.search_calls.add(call_id)
            if call_id not in self.search_calls or update.get("kind", "search") != "search":
                raise ACPError("acp attempted a tool outside public web search")
            if update.get("status") == "completed":
                self.search_completed = True
        if kind == "agent_message_chunk":
            content = update.get("content", {})
            if content.get("type") == "text" and isinstance(content.get("text"), str):
                self.text.append(content["text"])

    async def run(self, prompt, model):
        initialized = await self.request("initialize", {
            "protocolVersion": 1, "clientCapabilities": {},
            "clientInfo": {"name": "BallhogMultiAI", "version": "1.0.0"},
        })
        if initialized.get("protocolVersion") != 1:
            raise ACPError("acp did not confirm protocol version 1")
        session = await self.request("session/new", {"cwd": str(WORKSPACE), "mcpServers": []})
        session_id = session.get("sessionId")
        if self.search_calls or not isinstance(session_id, str) or not session_id:
            raise ACPError("acp did not open a restricted session")
        modes = session.get("modes")
        # ACP's mode is separate from the CLI toolPermission setting. Default
        # follows that setting; Auto may change how reviews are handled.
        if not isinstance(modes, dict) or modes.get("currentModeId") != "default":
            raise ACPError("acp did not confirm the default execution mode")
        models = session.get("models")
        if not isinstance(models, dict):
            raise ACPError("acp did not identify a model")
        current_model = models.get("currentModelId")
        available = {choice.get("modelId") for choice in models.get("availableModels", [])
                     if isinstance(choice, dict) and isinstance(choice.get("modelId"), str)}
        if current_model != model:
            if model not in available:
                raise ACPError("requested gemini model is not available in acp")
            await self.request("session/set_model", {"sessionId": session_id, "modelId": model})
        response = await self.request("session/prompt", {
            "sessionId": session_id, "prompt": [{"type": "text", "text": prompt}],
        })
        if prompt == SEARCH_SMOKE_TEXT and not self.search_completed:
            raise ACPError("no successful web search in the test trace")
        answer = "".join(self.text).strip()
        if response.get("stopReason") != "end_turn" or not answer:
            raise ACPError("acp did not complete the text response")
        return answer


async def generate(prompt, model, environment):
    process = await asyncio.create_subprocess_exec(
        str(BASE / "agy"), "acp", "--stdio", "--sandbox", "--agent", "messenger-text",
        "--include-default-customizations=false", "--log-file", "/dev/null",
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
        cwd=WORKSPACE, env=environment, start_new_session=True, limit=MAX_OUTPUT,
    )
    try:
        return await asyncio.wait_for(Conversation(process).run(prompt, model), timeout=70)
    finally:
        if process.returncode is None:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        await process.wait()
