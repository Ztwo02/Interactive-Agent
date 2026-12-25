"""Deterministic engine checks. Set IA_CLI_TESTS=1 to run the bundled CLI offline."""
import asyncio
import json
import os
import unittest
from unittest.mock import patch
from uuid import uuid4

from claude_agent_sdk import ResultMessage, StreamEvent

from backend.engine import Engine, Stopped


class RecordingClient:
    def __init__(self):
        self.frames = []
        self.messages = asyncio.Queue()
        self.closed = False
        self.interrupted = False
        self.write_failure = False

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        self.closed = True

    async def query(self, prompts):
        async for prompt in prompts:
            self.frames.append(prompt)
            if self.write_failure and "priority" in prompt:
                raise OSError("private-gateway-diagnostic")

    async def receive_messages(self):
        while True:
            yield await self.messages.get()

    async def interrupt(self):
        self.interrupted = True


def result(rid, ok=True, ids=None):
    return ResultMessage(
        "success" if ok else "error_during_execution", 15, 12, not ok, 1, "session",
        user_message_uuid=rid, user_message_uuids=ids, usage={"input_tokens": 10, "output_tokens": 5},
    )


def stream(rid, content):
    return StreamEvent(str(uuid4()), "session", {
        "type": "content_block_delta", "delta": {"type": "text_delta", "text": content},
    }, user_message_uuid=rid)


class EngineTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.host = str(uuid4())
        self.guide = str(uuid4())
        self.client = RecordingClient()
        self.commands = asyncio.Queue()
        self.events = []
        self.change = asyncio.Event()
        self.tasks = []

    async def asyncTearDown(self):
        for task in self.tasks:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)

    async def emit(self, run_id, kind, data):
        self.events.append((run_id, kind, data))
        self.change.set()

    async def wait(self, rid, kind, timeout=3):
        async with asyncio.timeout(timeout):
            while True:
                for target, event, data in self.events:
                    if (target, event) == (rid, kind):
                        return data
                self.change.clear()
                await self.change.wait()

    async def start(self, mode="bailian"):
        task = asyncio.create_task(Engine(mode, "test-model").run(
            self.host, "first question", [{"role": "user", "content": "previous question"}],
            self.commands, self.emit,
        ))
        self.tasks.append(task)
        await self.wait(self.host, "ready", 15)
        return task

    async def send(self, level, rid=None):
        await self.commands.put({"run_id": rid or self.guide, "priority": level, "text": "new constraint"})

    async def test_demo_priority_order_and_no_fake_tokens(self):
        with patch.dict(os.environ, IA_DEMO_SECONDS="0.05"):
            task = await self.start("demo")
            await self.send("next")
            await self.wait(self.guide, "written")
            urgent = str(uuid4())
            await self.send("now", urgent)
            await asyncio.wait_for(task, 3)
        results = [(rid, data["subtype"]) for rid, kind, data in self.events if kind == "result"]
        self.assertEqual(results, [(self.host, "error_during_execution"),
                                   (urgent, "success"), (self.guide, "success")])
        for _, kind, data in self.events:
            if kind == "result":
                self.assertIsNone(data["input_tokens"])
                self.assertIsNone(data["output_tokens"])

    async def test_real_adapter_priority_and_delayed_original_delta(self):
        with patch("backend.engine._client", return_value=self.client):
            task = await self.start()
            await self.send("now")
            await self.wait(self.guide, "written")
            self.assertNotIn("priority", self.client.frames[0])
            self.assertIn("previous question", self.client.frames[0]["message"]["content"])
            self.assertEqual(self.client.frames[1]["priority"], "now")
            self.assertEqual(self.client.frames[1]["uuid"], self.guide)
            for frame in [stream(self.host, "old"), stream(None, " tail"), result(self.host, False),
                          stream(self.guide, "new"), result(self.guide)]:
                self.client.messages.put_nowait(frame)
            await asyncio.wait_for(task, 2)
        self.assertEqual([(rid, d["text"]) for rid, k, d in self.events if k == "delta"],
                         [(self.host, "old"), (self.host, " tail"), (self.guide, "new")])
        self.assertTrue((await self.wait(self.host, "result"))["is_error"])
        self.assertFalse((await self.wait(self.guide, "result"))["is_error"])
        self.assertTrue(self.client.closed)

    async def test_merged_prompts_only_report_usage_on_primary(self):
        with patch("backend.engine._client", return_value=self.client):
            task = await self.start()
            await self.send("next")
            await self.wait(self.guide, "written")
            await self.send("next")
            self.client.messages.put_nowait(result(self.guide, ids=[self.host, self.guide]))
            await asyncio.wait_for(task, 2)
        self.assertEqual(len(self.client.frames), 2)
        self.assertIsNone((await self.wait(self.host, "result"))["output_tokens"])
        self.assertEqual((await self.wait(self.guide, "result"))["output_tokens"], 5)

    async def test_fail_closed_on_foreign_uuid(self):
        with patch("backend.engine._client", return_value=self.client):
            task = await self.start()
            self.client.messages.put_nowait(stream(str(uuid4()), "unrelated"))
            with self.assertRaises(RuntimeError):
                await asyncio.wait_for(task, 2)
        self.assertFalse(any(k == "delta" for _, k, _ in self.events))
        self.assertTrue(self.client.closed)

    async def test_write_uncertain_is_not_replayed_or_exposed(self):
        self.client.write_failure = True
        with patch("backend.engine._client", return_value=self.client):
            task = await self.start()
            await self.send("now")
            with self.assertRaises(RuntimeError) as ctx:
                await asyncio.wait_for(task, 2)
        self.assertNotIn("private-gateway-diagnostic", str(ctx.exception))
        self.assertEqual(len(self.client.frames), 2)
        await self.wait(self.guide, "unknown")
        self.assertTrue(self.client.closed)

    async def test_final_error_without_sdk_exception(self):
        with patch("backend.engine._client", return_value=self.client):
            task = await self.start()
            self.client.messages.put_nowait(result(self.host, False))
            with self.assertRaises(RuntimeError):
                await asyncio.wait_for(task, 2)
        self.assertTrue((await self.wait(self.host, "result"))["is_error"])
        self.assertTrue(self.client.closed)

    async def test_stop_and_cancel_close_client(self):
        with patch("backend.engine._client", return_value=self.client):
            task = await self.start()
            await self.commands.put({"stop": True})
            with self.assertRaises(Stopped):
                await asyncio.wait_for(task, 2)
            self.assertTrue(self.client.interrupted)
            self.assertTrue(self.client.closed)
            self.client.closed = False
            self.events.clear()
            task = await self.start()
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            self.assertTrue(self.client.closed)

    @unittest.skipUnless(os.getenv("IA_CLI_TESTS") == "1", "opt-in local CLI + loopback gateway")
    async def test_cli_against_loopback_gateway(self):
        for level in ("now", "next", "merged"):
            with self.subTest(level=level):
                await self._trial(level)

    async def _trial(self, level):
        self.events.clear()
        first_request = asyncio.Event()
        proceed = asyncio.Event()
        requests = []

        async def gateway(reader, writer):
            try:
                header = (await reader.readuntil(b"\r\n\r\n")).decode()
                length = next(int(x.split(":")[1]) for x in header.splitlines()
                              if x.lower().startswith("content-length:"))
                body = json.loads(await reader.readexactly(length))
                index = len(requests)
                requests.append(body)
                if index == 0:
                    first_request.set()
                    await proceed.wait()
                writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nConnection: close\r\n\r\n")

                def frame(kind, **fields):
                    value = json.dumps(dict(type=kind, **fields))
                    writer.write(f"event: {kind}\ndata: {value}\n\n".encode())

                frame("message_start", message=dict(
                    id=f"msg_{index}", type="message", role="assistant", content=[],
                    model=body["model"], stop_reason=None, stop_sequence=None,
                    usage={"input_tokens": 10 + index, "output_tokens": 0},
                ))
                frame("content_block_start", index=0, content_block={"type": "text", "text": ""})
                frame("content_block_delta", index=0, delta={"type": "text_delta", "text": f"reply {index}"})
                frame("content_block_stop", index=0)
                frame("message_delta", delta={"stop_reason": "end_turn", "stop_sequence": None},
                      usage={"output_tokens": 5 + index})
                frame("message_stop")
                await writer.drain()
            except (ConnectionError, asyncio.IncompleteReadError):
                pass  # An urgent prompt closes the first request before its response.
            finally:
                writer.close()

        server = await asyncio.start_server(gateway, "127.0.0.1", 0)
        url = f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}/apps/anthropic"
        async with server:
            with patch.dict(os.environ, IA_BASE_URL=url, DASHSCOPE_API_KEY="local-test-only"):
                try:
                    task = await self.start()
                    await asyncio.wait_for(first_request.wait(), 8)
                    await self.send("now" if level == "now" else "next")
                    await self.wait(self.guide, "written")
                    primary = self.guide
                    if level == "merged":
                        primary = str(uuid4())
                        await self.send("next", primary)
                        await self.wait(primary, "written")
                    await asyncio.sleep(0.3)
                    proceed.set()
                    await asyncio.wait_for(task, 12)
                finally:
                    proceed.set()
        self.assertEqual(len(requests), 2)
        self.assertEqual((await self.wait(self.host, "result"))["is_error"], level == "now")
        self.assertEqual((await self.wait(primary, "delta"))["text"], "reply 1")
        self.assertEqual((await self.wait(primary, "result"))["input_tokens"], 11)
        self.assertEqual((await self.wait(primary, "result"))["output_tokens"], 6)
        if level == "merged":
            self.assertEqual((await self.wait(self.guide, "result"))["shared_with"], primary)
