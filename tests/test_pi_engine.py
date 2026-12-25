"""Pi RPC protocol tests. The optional real CLI test uses a loopback stream."""
import asyncio
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from backend.engine import Stopped
from backend.pi_engine import PiEngine, _configure


class FakePi:
    def __init__(self):
        self.stdin = self
        self.stdout = asyncio.StreamReader()
        self.sent = []
        self.closed = False

    def write(self, line):
        self.sent.append(json.loads(line))

    async def drain(self):
        pass

    def close(self):
        self.closed = True

    async def communicate(self):
        pass

    def send(self, **payload):
        self.stdout.feed_data((json.dumps(payload) + "\n").encode())

    def accept(self, index, ok=True):
        item = self.sent[index]
        self.send(type="response", id=item["id"], command=item["type"], success=ok,
                  data={"disposition": "queued" if index else "started"})

    def echo(self, index):
        self.send(type="message_end", message={"role": "user", "content": self.sent[index]["message"]})

    def answer(self, text):
        self.send(type="message_update", assistantMessageEvent={"type": "text_delta", "delta": text})
        self.send(type="message_end", message={"role": "assistant", "content": text,
                  "stopReason": "stop", "usage": {"input": 2, "output": 4}})


class PiTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.fake = FakePi()
        self.control = asyncio.Queue()
        self.events = []
        self.task = None

    async def asyncTearDown(self):
        if self.task is not None:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)

    async def emit(self, rid, kind, data):
        self.events.append((rid, kind, data))

    async def start(self, fake=True, model="test-only"):
        if fake:
            mock = patch("backend.pi_engine._launch", return_value=self.fake)
            mock.start()
            self.addCleanup(mock.stop)
        self.task = asyncio.create_task(PiEngine(model).run(
            "host", "!never-a-shell-command", [], self.control, self.emit))
        if fake:
            await self.wait(lambda: len(self.fake.sent) == 1)
            self.fake.accept(0)
            self.fake.echo(0)
        await self.wait(lambda: ("host", "echo", {}) in self.events, 12)

    async def wait(self, predicate, seconds=2):
        async with asyncio.timeout(seconds):
            while not predicate():
                if self.task.done():
                    await self.task
                    self.fail("Session ended early")
                await asyncio.sleep(.01)

    def guide(self, rid, priority):
        self.control.put_nowait({"run_id": rid, "priority": priority, "text": "!same\ntext"})

    async def test_priority_receipts_do_not_reassign_previous_reply(self):
        await self.start()
        self.guide("later", "next")
        self.guide("later", "next")
        self.guide("urgent", "now")
        await self.wait(lambda: len(self.fake.sent) == 3)
        self.assertEqual([m["type"] for m in self.fake.sent], ["prompt", "follow_up", "steer"])
        self.assertFalse(any(m["message"].startswith("!") for m in self.fake.sent))
        self.fake.accept(1)
        self.fake.accept(2)
        self.fake.answer("first")
        self.fake.send(type="agent_end")
        self.fake.echo(2)
        self.fake.answer("second")
        self.fake.echo(1)
        self.fake.answer("third")
        await self.wait(lambda: len([k for r, k, d in self.events if k == "result"]) == 3)
        self.assertFalse(self.task.done())
        self.fake.send(type="agent_settled", aborted=False)
        await asyncio.wait_for(self.task, 3)
        self.assertEqual([(r, d["text"]) for r, k, d in self.events if k == "delta"],
                         [("host", "first"), ("urgent", "second"), ("later", "third")])
        self.assertTrue(self.fake.closed)

    async def test_no_echo_leaves_guide_unknown(self):
        await self.start()
        self.guide("new", "next")
        await self.wait(lambda: len(self.fake.sent) == 2)
        self.fake.accept(1)
        self.fake.answer("original")
        self.fake.send(type="agent_settled", aborted=False)
        with self.assertRaises(RuntimeError):
            await asyncio.wait_for(self.task, 2)
        self.assertIn(("new", "unknown", {}), self.events)
        self.assertNotIn(("new", "echo", {}), self.events)

    async def test_deterministic_rejection_is_not_unknown(self):
        await self.start()
        self.guide("new", "now")
        await self.wait(lambda: len(self.fake.sent) == 2)
        self.fake.accept(1, ok=False)
        self.fake.answer("original")
        self.fake.send(type="agent_settled", aborted=False)
        await asyncio.wait_for(self.task, 2)
        self.assertEqual([k for r, k, d in self.events if r == "new"], ["rejected"])

    async def test_unrecognized_user_echo_never_gets_attributed(self):
        await self.start()
        self.fake.answer("correct")
        self.fake.send(type="message_end", message={"role": "user", "content": "foreign"})
        self.fake.answer("unsafe")
        with self.assertRaises(RuntimeError):
            await asyncio.wait_for(self.task, 2)
        self.assertNotIn("unsafe", repr(self.events))

    async def test_provider_error_and_missing_usage(self):
        await self.start()
        self.fake.send(type="message_end", message={"role": "assistant", "content": [],
                       "stopReason": "error", "errorMessage": "sensitive-diagnostic",
                       "usage": {"input": 0, "output": 0}})
        self.fake.send(type="agent_settled", aborted=False)
        with self.assertRaises(RuntimeError) as err:
            await asyncio.wait_for(self.task, 2)
        self.assertNotIn("sensitive-diagnostic", str(err.exception) + repr(self.events))
        result = self.events[-1][2]
        self.assertTrue(result["is_error"])
        self.assertIsNone(result["input_tokens"])
        self.assertIsNone(result["output_tokens"])

    async def test_host_failure_survives_successful_guidance(self):
        await self.start()
        self.guide("guide", "now")
        await self.wait(lambda: len(self.fake.sent) == 2)
        self.fake.accept(1)
        self.fake.send(type="message_end", message={
            "role": "assistant", "content": [], "stopReason": "error",
            "errorMessage": '400 {"code":"Arrearage","message":"sensitive-diagnostic"}',
        })
        self.fake.echo(1)
        self.fake.answer("guide succeeded")
        self.fake.send(type="agent_settled", aborted=False)
        with self.assertRaises(RuntimeError):
            await asyncio.wait_for(self.task, 2)
        self.assertEqual([(r, d.get("error_code")) for r, k, d in self.events if k == "result"],
                         [("host", "Arrearage"), ("guide", None)])
        self.assertNotIn("sensitive-diagnostic", repr(self.events))

    async def test_guide_failure_does_not_fail_the_answered_host(self):
        await self.start()
        self.guide("guide", "next")
        await self.wait(lambda: len(self.fake.sent) == 2)
        self.fake.accept(1)
        self.fake.answer("host succeeded")
        self.fake.echo(1)
        self.fake.send(type="message_end", message={
            "role": "assistant", "content": [], "stopReason": "error",
            "errorMessage": "401 sensitive-diagnostic",
        })
        self.fake.send(type="agent_settled", aborted=False)
        await asyncio.wait_for(self.task, 2)
        self.assertEqual([(r, d.get("error_code")) for r, k, d in self.events if k == "result"],
                         [("host", None), ("guide", "InvalidApiKey")])
        self.assertNotIn("sensitive-diagnostic", repr(self.events))

    async def test_abort_and_free_child(self):
        await self.start()
        self.control.put_nowait({"stop": True})
        with self.assertRaises(Stopped):
            await asyncio.wait_for(self.task, 2)
        self.assertTrue(self.fake.closed)
        self.assertEqual(self.fake.sent[-1]["type"], "abort")

    def test_config_isolated_and_credentials_not_saved(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(
            os.environ, DASHSCOPE_API_KEY="fake-test-credential", IA_PI_BASE_URL="",
            IA_PROVIDER="bailian", IA_MODEL="", NODE_OPTIONS="untrusted", IA_ACCESS_TOKEN="other-token",
        ):
            folder = Path(tmp)
            env = _configure(folder, "test-only")
            self.assertEqual(env["HOME"], tmp)
            self.assertEqual(env["PI_CODING_AGENT_DIR"], str(folder / "agent"))
            self.assertNotIn("NODE_OPTIONS", env)
            self.assertNotIn("IA_ACCESS_TOKEN", env)
            models = (folder / "agent" / "models.json").read_text()
            self.assertNotIn("fake-test-credential", models)
            self.assertIn("$DASHSCOPE_API_KEY", models)
            os.environ["IA_PI_BASE_URL"] = "http://example.invalid"
            with self.assertRaises(ValueError):
                _configure(folder, "test-only")

    @unittest.skipUnless(os.getenv("IA_PI_TESTS") == "1", "Requires local Pi and loopback ports")
    async def test_real_pi_steers_before_follow_up(self):
        await self.gateway_trial("bailian", "/compatible-mode/v1", "deepseek-v4.1-flash-1214")

    @unittest.skipUnless(os.getenv("IA_PI_TESTS") == "1", "Requires local Pi and loopback ports")
    async def test_real_pi_deepseek_direct(self):
        await self.gateway_trial("deepseek", "", "deepseek-flash")

    @unittest.skipUnless(os.getenv("IA_PI_TESTS") == "1", "Requires local Pi and loopback ports")
    async def test_real_pi_billing_error_is_sanitized(self):
        async def reject(reader, writer):
            try:
                await reader.readuntil(b"\r\n\r\n")
                body = json.dumps({"error": {
                    "message": "Account in arrears, sensitive-diagnostic",
                    "type": "Arrearage", "code": "Arrearage",
                }}).encode()
                writer.write(b"HTTP/1.1 400 Bad Request\r\nContent-Type: application/json\r\n"
                             + f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode() + body)
                await writer.drain()
            finally:
                writer.close()

        server = await asyncio.start_server(reject, "127.0.0.1", 0)
        url = f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}/compatible-mode/v1"
        async with server:
            with patch.dict(os.environ, IA_PI_BASE_URL=url, IA_PROVIDER="bailian", IA_MODEL="",
                            DASHSCOPE_API_KEY="synthetic-test-key", DEEPSEEK_API_KEY=""):
                with self.assertRaises(RuntimeError):
                    await asyncio.wait_for(PiEngine("test").run("host", "ping", [], self.control, self.emit), 12)
        result, = [data for _, kind, data in self.events if kind == "result"]
        self.assertEqual(result.get("error_code"), "Arrearage")
        self.assertNotIn("sensitive-diagnostic", repr(self.events))
        self.assertNotIn("synthetic-test-key", repr(self.events))

    async def gateway_trial(self, provider, prefix, model):
        calls, requests = [], []
        first, proceed = asyncio.Event(), asyncio.Event()

        async def gateway(reader, writer):
            try:
                headers = await reader.readuntil(b"\r\n\r\n")
                size = int(next(line.partition(b":")[2] for line in headers.lower().splitlines()
                                if line.startswith(b"content-length:")))
                body = json.loads(await reader.readexactly(size))
                requests.append(headers.lower().splitlines())
                index = len(calls)
                calls.append(body)
                if index == 0:
                    first.set()
                    await asyncio.wait_for(proceed.wait(), 8)
                writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nConnection: close\r\n\r\n")
                chunks = [
                    {"choices": [{"index": 0, "delta": {"role": "assistant", "content": f"response {index}"},
                                  "finish_reason": None}]},
                    {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
                    {"choices": [], "usage": {"prompt_tokens": 12, "completion_tokens": 7, "total_tokens": 19}},
                ]
                for chunk in chunks:
                    data = dict(id=f"msg-{index}", object="chat.completion.chunk", created=123,
                                model=model, **chunk)
                    writer.write(("data: " + json.dumps(data) + "\n\n").encode())
                writer.write(b"data: [DONE]\n\n")
                await writer.drain()
            finally:
                writer.close()

        server = await asyncio.start_server(gateway, "127.0.0.1", 0)
        url = f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}{prefix}"
        async with server:
            with patch.dict(os.environ, IA_PI_BASE_URL=url, IA_PROVIDER=provider, IA_MODEL=model,
                            DASHSCOPE_API_KEY="test-bailian", DEEPSEEK_API_KEY="test-deepseek"):
                try:
                    await self.start(fake=False, model=model)
                    await asyncio.wait_for(first.wait(), 10)
                    self.guide("later", "next")
                    self.guide("urgent", "now")
                    await self.wait(lambda: len([k for r, k, d in self.events if k == "written"]) == 2, 6)
                    proceed.set()
                    await asyncio.wait_for(self.task, 12)
                finally:
                    proceed.set()
        self.assertEqual(len(calls), 3)
        for headers, body in zip(requests, calls):
            self.assertEqual(headers[0].split()[1], f"{prefix}/chat/completions".encode())
            self.assertEqual([h for h in headers if h.startswith(b"authorization:")],
                             [f"authorization: bearer test-{provider}".encode()])
            self.assertEqual(body["model"], model)
            self.assertNotIn("test-bailian", str(body))
            self.assertNotIn("test-deepseek", str(body))
            self.assertFalse(body.get("tools"))
        self.assertEqual([(r, d["text"]) for r, k, d in self.events if k == "delta"],
                         [("host", "response 0"), ("urgent", "response 1"), ("later", "response 2")])
        self.assertEqual([(r, d["input_tokens"], d["output_tokens"])
                          for r, k, d in self.events if k == "result"],
                         [("host", 12, 7), ("urgent", 12, 7), ("later", 12, 7)])
