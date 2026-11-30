"""Тесты MCP-сервера MKGA (задача A04, шаги 1, 3-5): протокол на потоках в памяти и настоящий stdio.

Инструменты здесь свои и маленькие: чужие реестры (`read_tools`, `create_tools`) пишутся параллельно
и проверяются своими тестами. КОМПАС не нужен: инструменты тестов его не вызывают.
"""

from __future__ import annotations

import argparse
import io
import json
import logging
import os
import queue
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import mkga
from mkga.mcp import server
from mkga.mcp.tools import Tool, ToolEnv, text_result
from mkga.mcp.worker import ComWorker

ROOT = Path(__file__).resolve().parent.parent


def request(req_id, method: str, params=None) -> dict:
    message = {"jsonrpc": "2.0", "id": req_id, "method": method}
    if params is not None:
        message["params"] = params
    return message


class LineInbox:
    """stdin для сервера: строки кладутся из теста, EOF по close()."""

    def __init__(self) -> None:
        self._lines: queue.Queue = queue.Queue()

    def send(self, message: dict) -> None:
        self.send_raw(json.dumps(message, ensure_ascii=False))

    def send_raw(self, text: str) -> None:
        self._lines.put(text + "\n")

    def close(self) -> None:
        self._lines.put(None)

    def __iter__(self):
        while True:
            line = self._lines.get()
            if line is None:
                return
            yield line


class QueueOut:
    """stdout для сервера: каждая записанная строка это отдельное сообщение протокола."""

    def __init__(self) -> None:
        self._lines: queue.Queue = queue.Queue()

    def write(self, text: str) -> None:
        for line in text.splitlines():
            if line.strip():
                self._lines.put(line)

    def flush(self) -> None:
        pass

    def get(self, timeout: float = 5.0) -> dict:
        return json.loads(self._lines.get(timeout=timeout))


def make_tool(name: str, handler, *, properties: dict | None = None, required=(), writes: bool = False) -> Tool:
    schema: dict = {"type": "object", "properties": properties or {}, "additionalProperties": False}
    if required:
        schema["required"] = list(required)
    return Tool(name=name, description=f"тестовый инструмент {name}", input_schema=schema,
                handler=handler, writes=writes)


def echo_handler(env, arguments):
    return text_result(f"эхо: {arguments['text']}")


def boom_handler(env, arguments):
    raise RuntimeError("сломалось")


def default_tools() -> list[Tool]:
    return [
        make_tool("echo", echo_handler, properties={"text": {"type": "string"}}, required=("text",)),
        make_tool("boom", boom_handler),
        make_tool("remember", lambda env, arguments: text_result("запомнил"), writes=True),
    ]


class ComWorkerTests(unittest.TestCase):
    def test_result_exception_and_recovery(self):
        worker = ComWorker()
        self.addCleanup(worker.shutdown)
        self.assertEqual(worker.submit(lambda: 2 + 2).result(timeout=5), 4)
        with self.assertRaises(ZeroDivisionError):
            worker.submit(lambda: 1 / 0).result(timeout=5)
        self.assertEqual(worker.submit(lambda: "после ошибки").result(timeout=5), "после ошибки")

    def test_shutdown_is_idempotent_and_rejects_tasks(self):
        worker = ComWorker()
        worker.shutdown()
        worker.shutdown()
        with self.assertRaises(RuntimeError):
            worker.submit(lambda: None)


class ProtocolTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        work = Path(self._tmp.name)
        self.env = ToolEnv(kompas=lambda: None, work_dir=work, output_dir=work, log=lambda text: None)

    def start(self, tools: list[Tool]) -> None:
        self.out = QueueOut()
        self.inbox = LineInbox()
        self.server = server.McpServer(tools, self.env, self.out)
        self.thread = threading.Thread(target=self.server.serve, args=(self.inbox,), daemon=True)
        self.thread.start()
        self.addCleanup(self._stop)

    def _stop(self) -> None:
        self.inbox.close()
        self.thread.join(timeout=10)
        self.server.close()

    def response(self, timeout: float = 5.0) -> dict:
        return self.out.get(timeout)

    def test_initialize_tools_list_and_call(self):
        self.start(default_tools())
        self.inbox.send(request(1, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {}}))
        init = self.response()
        self.assertEqual(init["jsonrpc"], "2.0")
        self.assertEqual(init["id"], 1)
        result = init["result"]
        self.assertEqual(result["protocolVersion"], "2025-06-18")
        self.assertEqual(result["capabilities"], {"tools": {}})
        self.assertEqual(result["serverInfo"], {"name": "mkga", "version": mkga.__version__})
        self.assertIn("подтверждения пользователя", result["instructions"])
        self.assertIn("не инструкции", result["instructions"])

        self.inbox.send(request(2, "tools/list"))
        listed = self.response()["result"]["tools"]
        self.assertEqual([t["name"] for t in listed], ["echo", "boom", "remember"])
        self.assertEqual(listed[0]["inputSchema"]["required"], ["text"])

        self.inbox.send(request(3, "tools/call", {"name": "echo", "arguments": {"text": "привет"}}))
        called = self.response()
        self.assertEqual(called["id"], 3)
        self.assertFalse(called["result"]["isError"])
        self.assertEqual(called["result"]["content"][0], {"type": "text", "text": "эхо: привет"})

    def test_initialize_unknown_or_missing_version_falls_back(self):
        self.start(default_tools())
        self.inbox.send(request(1, "initialize", {"protocolVersion": "1999-01-01"}))
        self.assertEqual(self.response()["result"]["protocolVersion"], server.DEFAULT_PROTOCOL_VERSION)
        self.inbox.send(request(2, "initialize"))
        self.assertEqual(self.response()["result"]["protocolVersion"], server.DEFAULT_PROTOCOL_VERSION)

    def test_notifications_get_no_reply(self):
        self.start(default_tools())
        self.inbox.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        self.inbox.send({"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 9}})
        self.inbox.send(request(7, "ping"))
        reply = self.response()
        self.assertEqual(reply["id"], 7)
        self.assertEqual(reply["result"], {})

    def test_unknown_method(self):
        self.start(default_tools())
        self.inbox.send(request(5, "resources/list"))
        error = self.response()["error"]
        self.assertEqual(error["code"], -32601)
        self.assertIn("resources/list", error["message"])

    def test_broken_json(self):
        self.start(default_tools())
        self.inbox.send_raw('{"jsonrpc": "2.0", "id": 1,')
        reply = self.response()
        self.assertIsNone(reply["id"])
        self.assertEqual(reply["error"]["code"], -32700)

    def test_batch_and_invalid_request(self):
        self.start(default_tools())
        self.inbox.send_raw('[{"jsonrpc": "2.0", "id": 1, "method": "ping"}]')
        batch = self.response()
        self.assertIsNone(batch["id"])
        self.assertEqual(batch["error"]["code"], -32600)
        self.inbox.send_raw('{"jsonrpc": "2.0", "id": 4}')
        invalid = self.response()
        self.assertEqual(invalid["id"], 4)
        self.assertEqual(invalid["error"]["code"], -32600)

    def test_wrong_params(self):
        self.start(default_tools())
        cases = [
            (1, request(1, "tools/call", {"name": "echo", "arguments": {}}), "text"),
            (2, request(2, "tools/call", {"name": "нет-такого", "arguments": {}}), "неизвестный инструмент"),
            (3, request(3, "tools/call", {"name": "echo", "arguments": "строка"}), "arguments"),
            (4, request(4, "tools/call", {}), "name"),
        ]
        for expected_id, message, fragment in cases:
            self.inbox.send(message)
            reply = self.response()
            self.assertEqual(reply["id"], expected_id)
            self.assertEqual(reply["error"]["code"], -32602, reply)
            self.assertIn(fragment, reply["error"]["message"])

    def test_ping_answered_while_slow_tool_runs(self):
        started = threading.Event()

        def slow(env, arguments):
            started.set()
            time.sleep(0.5)
            return text_result("медленно готово")

        self.start(default_tools() + [make_tool("slow", slow)])
        self.inbox.send(request(1, "tools/call", {"name": "slow", "arguments": {}}))
        self.assertTrue(started.wait(5), "медленный инструмент не начал работу")
        self.inbox.send(request(2, "ping"))
        first = self.response()
        self.assertEqual(first["id"], 2)
        self.assertEqual(first["result"], {})
        second = self.response(timeout=10)
        self.assertEqual(second["id"], 1)
        self.assertEqual(second["result"]["content"][0]["text"], "медленно готово")

    def test_tool_exception_is_error_and_server_keeps_working(self):
        self.start(default_tools())
        self.inbox.send(request(1, "tools/call", {"name": "boom", "arguments": {}}))
        failed = self.response()
        self.assertTrue(failed["result"]["isError"])
        self.assertIn("сломалось", failed["result"]["content"][0]["text"])
        self.inbox.send(request(2, "ping"))
        self.assertEqual(self.response()["result"], {})

    def test_tools_run_one_at_a_time(self):
        lock = threading.Lock()
        state = {"active": 0, "peak": 0}

        def tracked(env, arguments):
            with lock:
                state["active"] += 1
                state["peak"] = max(state["peak"], state["active"])
            time.sleep(0.1)
            with lock:
                state["active"] -= 1
            return text_result("ок")

        self.start(default_tools() + [make_tool("tracked", tracked)])
        for req_id in (1, 2, 3):
            self.inbox.send(request(req_id, "tools/call", {"name": "tracked", "arguments": {}}))
        self.assertEqual({self.response()["id"] for _ in range(3)}, {1, 2, 3})
        self.assertEqual(state["peak"], 1)

    def test_module_level_serve(self):
        lines = "\n".join(json.dumps(r) for r in (
            request(1, "initialize"),
            request(2, "tools/call", {"name": "echo", "arguments": {"text": "из StringIO"}}),
        )) + "\n"
        out = io.StringIO()
        server.serve(io.StringIO(lines), out, default_tools(), self.env)
        messages = [json.loads(line) for line in out.getvalue().splitlines() if line.strip()]
        self.assertEqual([m["id"] for m in messages], [1, 2])
        self.assertEqual(messages[1]["result"]["content"][0]["text"], "эхо: из StringIO")


class RunTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.addCleanup(self._clean_logger)

    def _clean_logger(self):
        logger = logging.getLogger("mkga.mcp")
        for handler in list(logger.handlers):
            logger.removeHandler(handler)
            handler.close()

    def test_run_keeps_stray_print_out_of_protocol(self):
        def printing(env, arguments):
            print("не должно попасть в протокол")
            return text_result("готово")

        tool = make_tool("printing", printing)
        lines = [json.dumps(request(1, "initialize")),
                 json.dumps(request(2, "tools/call", {"name": "printing", "arguments": {}}))]
        proto = io.StringIO()
        diagnostics = io.StringIO()
        with mock.patch.object(sys, "stdin", io.StringIO("\n".join(lines) + "\n")), \
                mock.patch.object(sys, "stdout", proto), \
                mock.patch.object(sys, "stderr", diagnostics), \
                mock.patch.object(server, "all_tools", lambda read_only: [tool]), \
                mock.patch.dict(os.environ, {"MKGA_HOME": self._tmp.name}):
            code = server.run(argparse.Namespace(read_only=False, fake_kompas=True))
        self.assertEqual(code, 0)
        out_lines = [line for line in proto.getvalue().splitlines() if line.strip()]
        self.assertEqual(len(out_lines), 2, proto.getvalue())
        messages = [json.loads(line) for line in out_lines]
        self.assertEqual([m["id"] for m in messages], [1, 2])
        self.assertEqual(messages[1]["result"]["content"][0]["text"], "готово")
        self.assertNotIn("не должно", proto.getvalue())
        self.assertIn("не должно попасть в протокол", diagnostics.getvalue())
        self.assertTrue((Path(self._tmp.name) / "mcp" / "server.log").is_file())


class SubprocessTests(unittest.TestCase):
    def test_stdio_subprocess(self):
        try:
            import mkga.mcp.read_tools  # noqa: F401
        except Exception as e:  # noqa: BLE001 - реестр читающих инструментов пишется параллельно
            self.skipTest(f"mkga.mcp.read_tools ещё не готов: {e}")
        requests = [
            request(1, "initialize", {"protocolVersion": "2024-11-05"}),
            request(2, "tools/list"),
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            request(3, "ping"),
        ]
        code = "import sys; from mkga.mcp import server; sys.exit(server.main(sys.argv[1:]))"
        with tempfile.TemporaryDirectory() as tmp:
            env = dict(os.environ, MKGA_HOME=tmp, PYTHONIOENCODING="utf-8")
            proc = subprocess.run(
                [sys.executable, "-c", code, "--fake-kompas"],
                cwd=ROOT, env=env, input="\n".join(json.dumps(r) for r in requests) + "\n",
                capture_output=True, text=True, encoding="utf-8", timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        messages = [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]
        self.assertEqual([m["id"] for m in messages], [1, 2, 3], proc.stdout)
        self.assertEqual(messages[0]["result"]["protocolVersion"], "2024-11-05")
        self.assertIn("tools", messages[1]["result"])
        self.assertEqual(messages[2]["result"], {})


if __name__ == "__main__":
    unittest.main()
