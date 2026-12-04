import asyncio
import importlib.util
import io
import json
from pathlib import Path
import socket
import struct
import tempfile
import threading
import unittest
from unittest.mock import patch

import personal_google as client


spec = importlib.util.spec_from_file_location(
    "ballhog_google_worker", Path(__file__).resolve().parents[1] / "adapters/google/worker.py")
worker = importlib.util.module_from_spec(spec)
spec.loader.exec_module(worker)


def initial(**changes):
    config = {"cwd": str(worker.WORKSPACE), "tools": [], "permission_mode": "strict",
              "agent": "messenger-text", "model": worker.MODEL, **changes}
    return {"event": "init", "init": config}


def result(text="ответ", count=1):
    return {"event": "result", "result": {"status": "SUCCESS", "response": text, "num_turns": count}}


class ProtocolTest(unittest.TestCase):
    def test_bad_frame_and_oversized_prompt(self):
        for frame in (b"", struct.pack("!I", client.MAX_FRAME + 1), b"\0\0\0\x04xy"):
            with self.subTest(frame=frame), self.assertRaises(ValueError):
                client.read_frame(io.BytesIO(frame))
        with self.assertRaises(ValueError):
            client.check_text("ю" * client.MAX_PROMPT, client.MAX_PROMPT)

    def test_client_uses_only_local_socket(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "google.sock"
            with socket.socket(socket.AF_UNIX) as server:
                server.bind(str(path))
                server.listen(1)
                def respond():
                    with server.accept()[0] as peer, peer.makefile("rb") as stream:
                        message = client.read_frame(stream)
                        peer.sendall(client.encode_frame({"ok": True, "text": message["prompt"]}))
                thread = threading.Thread(target=respond)
                thread.start()
                with patch.object(client, "SOCKET", path), patch.object(client, "available", return_value=True):
                    self.assertEqual(client.complete("/любой\nтекст"), "/любой\nтекст")
                thread.join(2)
                self.assertFalse(thread.is_alive())

    def test_unavailable_never_calls_worker(self):
        with patch.object(client, "available", return_value=False), patch.object(client, "_request") as send:
            with self.assertRaises(RuntimeError):
                client.complete("личное сообщение")
            send.assert_not_called()


class FakeInput(io.BytesIO):
    async def drain(self):
        pass

    def close(self):
        # Keep written input available for assertions.
        pass


class FakeProcess:
    def __init__(self, events):
        self.stdin = FakeInput()
        self.stdout = asyncio.StreamReader()
        for event in events:
            self.stdout.feed_data((json.dumps(event) + "\n").encode())
        self.stdout.feed_eof()


class PolicyTest(unittest.IsolatedAsyncioTestCase):
    async def test_plain_answer(self):
        proc = FakeProcess([initial(), {"event":"step_update", "step_update":{"step_type":"agent_response"}},
                            result()])
        self.assertEqual(await worker.exchange(proc, "/a\n@b"), "ответ")
        self.assertEqual(json.loads(proc.stdin.getvalue())["message"]["content"], "/a\n@b")

    async def test_rejects_unproven_session_before_private_text(self):
        for override in ({"tools": ["run_command"]}, {"tools": None}, {"permission_mode": "auto"},
                         {"cwd": "/"}, {"model": "claude"}, {"agent": "default"}):
            with self.subTest(override=override):
                proc = FakeProcess([initial(**override)])
                with self.assertRaises(worker.PolicyError):
                    await worker.exchange(proc, "секретный текст")
                self.assertEqual(proc.stdin.getvalue(), b"")

    async def test_never_accepts_tool_steps_or_unknown_event(self):
        for update in ({"step_type": "tool"}, {"step_type": "agent_response", "tool_info": {}},
                       {"step_type": "agent_response", "subagent_info": {}}, {"step_type": "new_tool"}):
            with self.subTest(update=update):
                proc = FakeProcess([initial(), {"event":"step_update","step_update":update}, result()])
                with self.assertRaises(worker.PolicyError):
                    await worker.exchange(proc, "тест")

    async def test_input_driven_cli_gets_only_canary_until_attestation(self):
        for tools in ([], ["read_file"]):
            stream = asyncio.StreamReader()
            proc = FakeProcess([])
            proc.stdout = stream
            class InputDriven(FakeInput):
                def write(self, data):
                    bytes_written = super().write(data)
                    first_message = json.loads(data)["message"]["content"] == client.SMOKE_TEXT
                    events = [initial(tools=tools), result("messengerready")] if first_message else [result(count=2)]
                    for event in events:
                        stream.feed_data((json.dumps(event) + "\n").encode())
                    return bytes_written
            proc.stdin = InputDriven()
            with self.subTest(tools=tools), patch.object(worker, "INIT_WAIT", 0.001):
                if tools:
                    with self.assertRaises(worker.PolicyError):
                        await worker.exchange(proc, "private text")
                    self.assertNotIn(b"private text", proc.stdin.getvalue())
                else:
                    self.assertEqual(await worker.exchange(proc, "private text"), "ответ")
                    self.assertIn(b"private text", proc.stdin.getvalue())

    async def test_soft_denied_cli_and_unexpected_turn_rejected(self):
        bad = result()
        bad["result"]["status"] = "ERROR"
        for info in (bad, result(count=2)):
            with self.subTest(info=info), self.assertRaises(ValueError):
                await worker.exchange(FakeProcess([initial(), info]), "тест")


if __name__ == "__main__":
    unittest.main()
