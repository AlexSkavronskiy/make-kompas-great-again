"""Тесты клиентов провайдеров: локальный HTTP-сервер в потоке, без выхода в сеть."""

from __future__ import annotations

import json
import socket
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from mkga.ai.config import Provider
from mkga.ai.messages import ProviderError
from mkga.ai.providers import make_client


def sse(event: str, data) -> str:
    """Событие формата Anthropic (event + data)."""
    if isinstance(data, (dict, list)):
        data = json.dumps(data, ensure_ascii=False)
    return f"event: {event}\ndata: {data}\n\n"


def odata(payload) -> str:
    """Событие формата OpenAI (только data)."""
    return "data: " + json.dumps(payload, ensure_ascii=False) + "\n\n"


def json_step(payload, status: int = 200, headers: dict | None = None) -> dict:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    merged = {"Content-Type": "application/json"}
    merged.update(headers or {})
    return {"status": status, "headers": merged, "body": body, "raw_body": True}


def sse_step(chunks: list[str], headers: dict | None = None) -> dict:
    return {"sse": [chunk.encode("utf-8") for chunk in chunks], "headers": headers or {}}


class ScriptHandler(BaseHTTPRequestHandler):
    """Обработчик, который берёт заготовленный ответ из server.script."""

    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # noqa: A003 - тишина в консоли тестов
        pass

    def finish(self):
        try:
            super().finish()
        except Exception:  # noqa: BLE001 - соединение могло быть оборвано клиентом
            pass

    def handle_one_request(self):
        try:
            super().handle_one_request()
        except (ConnectionError, OSError):
            self.close_connection = True

    # --- HTTP-методы ---

    def do_GET(self):
        self._handle()

    def do_POST(self):
        self._handle()

    def _handle(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else b""
        with self.server.lock:  # type: ignore[attr-defined]
            self.server.requests.append({  # type: ignore[attr-defined]
                "method": self.command,
                "path": self.path,
                "headers": {k.lower(): v for k, v in self.headers.items()},
                "body": body,
            })
            script = self.server.script  # type: ignore[attr-defined]
            step = script.pop(0) if script else None
        if step is None:
            self._send(500, {"Content-Type": "application/json"},
                       b'{"error":{"message":"unexpected request"}}')
            return
        if step.get("abort"):
            self._abort()
            return
        if "sse" in step:
            self._send_sse(step["sse"], step.get("headers"))
        else:
            self._send(step.get("status", 200), step.get("headers"), step.get("body", b""))

    # --- ответы ---

    def _send(self, status: int, headers: dict | None, body: bytes):
        self.close_connection = True
        merged = {"Connection": "close"}
        merged.update(headers or {})
        if "Content-Length" not in merged:
            merged["Content-Length"] = str(len(body))
        self.send_response(status)
        for key, value in merged.items():
            self.send_header(key, value)
        self.end_headers()
        try:
            if body:
                self.wfile.write(body)
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass

    def _send_sse(self, chunks: list[bytes], headers: dict | None):
        self.close_connection = True
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        try:
            for chunk in chunks:
                self.wfile.write(chunk)
                self.wfile.flush()
                time.sleep(0.005)
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass

    def _abort(self):
        self.close_connection = True
        try:
            self.connection.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            self.connection.close()
        except OSError:
            pass


class ProviderClientTests(unittest.TestCase):
    def setUp(self):
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), ScriptHandler)
        self.httpd.daemon_threads = True
        self.httpd.requests = []
        self.httpd.script = []
        self.httpd.lock = threading.Lock()
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        host, port = self.httpd.server_address[:2]
        self.base = f"http://{host}:{port}"

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)

    # --- вспомогательное ---

    def script(self, *steps):
        self.httpd.script.extend(steps)

    def requests(self):
        with self.httpd.lock:
            return list(self.httpd.requests)

    def last_request(self) -> dict:
        return self.requests()[-1]

    def last_body(self) -> dict:
        return json.loads(self.last_request()["body"].decode("utf-8"))

    def provider(self, kind: str = "openai_compatible", **kwargs) -> Provider:
        params = dict(name="Test", kind=kind, base_url=self.base,
                      model="test-model", models=["test-model"], context_window=128000)
        params.update(kwargs)
        return Provider(**params)

    @staticmethod
    def user(text: str = "Привет") -> dict:
        return {"role": "user", "content": [{"type": "text", "text": text}]}

    # ------------------------------------------------------------------ Anthropic

    def test_anthropic_stream_text_and_limits(self):
        reset = (datetime.now(timezone.utc) + timedelta(seconds=60)).strftime("%Y-%m-%dT%H:%M:%SZ")
        self.script(sse_step(
            [
                sse("message_start", {"type": "message_start", "message": {
                    "model": "claude-test",
                    "usage": {"input_tokens": 10, "cache_read_input_tokens": 5}}}),
                sse("content_block_start", {"type": "content_block_start", "index": 0,
                                            "content_block": {"type": "text", "text": ""}}),
                sse("content_block_delta", {"type": "content_block_delta", "index": 0,
                                            "delta": {"type": "text_delta", "text": "При"}}),
                sse("content_block_delta", {"type": "content_block_delta", "index": 0,
                                            "delta": {"type": "text_delta", "text": "вет"}}),
                sse("content_block_stop", {"type": "content_block_stop", "index": 0}),
                sse("message_delta", {"type": "message_delta", "delta": {"stop_reason": "end_turn"},
                                      "usage": {"output_tokens": 7}}),
                sse("message_stop", {"type": "message_stop"}),
            ],
            headers={
                "anthropic-ratelimit-requests-limit": "100",
                "anthropic-ratelimit-requests-remaining": "99",
                "anthropic-ratelimit-tokens-limit": "10000",
                "anthropic-ratelimit-tokens-remaining": "9000",
                "anthropic-ratelimit-tokens-reset": reset,
            },
        ))
        client = make_client(self.provider(kind="anthropic"), "sk-ant-test")
        deltas: list[str] = []
        reply = client.chat([self.user("Привет")], system="Ты помощник", tools=[],
                            on_text=deltas.append)

        self.assertEqual(reply.text, "Привет")
        self.assertEqual("".join(deltas), reply.text)
        self.assertEqual(reply.usage.input_tokens, 15)
        self.assertEqual(reply.usage.output_tokens, 7)
        self.assertEqual(reply.usage.cache_read_tokens, 5)
        self.assertEqual(reply.stop_reason, "end")
        self.assertEqual(reply.model, "claude-test")
        self.assertEqual(reply.limits.requests_limit, 100)
        self.assertEqual(reply.limits.requests_remaining, 99)
        self.assertEqual(reply.limits.tokens_limit, 10000)
        self.assertEqual(reply.limits.tokens_remaining, 9000)
        self.assertIsNotNone(reply.limits.reset_seconds)
        self.assertTrue(50 <= reply.limits.reset_seconds <= 65)

        request = self.last_request()
        self.assertEqual(request["path"], "/v1/messages")
        self.assertEqual(request["headers"].get("x-api-key"), "sk-ant-test")
        self.assertEqual(request["headers"].get("anthropic-version"), "2023-06-01")
        body = self.last_body()
        self.assertTrue(body["stream"])
        self.assertEqual(body["model"], "test-model")
        self.assertEqual(body["system"], "Ты помощник")
        self.assertEqual(body["max_tokens"], 4096)
        self.assertNotIn("tools", body)

    def test_anthropic_stream_tool_use_and_request_conversion(self):
        self.script(sse_step([
            sse("message_start", {"type": "message_start", "message": {
                "model": "claude-test", "usage": {"input_tokens": 12}}}),
            sse("content_block_start", {"type": "content_block_start", "index": 0,
                                        "content_block": {"type": "tool_use", "id": "tu_9",
                                                          "name": "make_part"}}),
            sse("content_block_delta", {"type": "content_block_delta", "index": 0,
                                        "delta": {"type": "input_json_delta",
                                                  "partial_json": '{"name":'}}),
            sse("content_block_delta", {"type": "content_block_delta", "index": 0,
                                        "delta": {"type": "input_json_delta",
                                                  "partial_json": ' "деталь"}'}}),
            sse("content_block_stop", {"type": "content_block_stop", "index": 0}),
            sse("message_delta", {"type": "message_delta", "delta": {"stop_reason": "tool_use"},
                                  "usage": {"output_tokens": 12}}),
            sse("message_stop", {"type": "message_stop"}),
        ]))
        messages = [
            {"role": "user", "content": [
                {"type": "text", "text": "Посмотри деталь"},
                {"type": "image", "mime": "image/png", "data": "AAAA"},
            ]},
            {"role": "assistant", "content": [
                {"type": "text", "text": "Сейчас"},
                {"type": "tool_call", "id": "tu_1", "name": "read_part",
                 "arguments": {"path": "a.m3d"}},
            ]},
            {"role": "tool", "tool_call_id": "tu_1", "name": "read_part", "is_error": False,
             "content": [{"type": "text", "text": "ok"}]},
            {"role": "tool", "tool_call_id": "tu_2", "name": "read_part", "is_error": True,
             "content": [{"type": "text", "text": "fail"}]},
            {"role": "user", "content": [{"type": "text", "text": "Продолжай"}]},
        ]
        client = make_client(self.provider(kind="anthropic"), "sk-ant")
        reply = client.chat(messages, system="Система",
                            tools=[{"name": "read_part", "description": "Читает",
                                    "input_schema": {"type": "object", "properties": {}}}])

        self.assertEqual(reply.text, "")
        self.assertEqual(len(reply.tool_calls), 1)
        self.assertEqual(reply.tool_calls[0].id, "tu_9")
        self.assertEqual(reply.tool_calls[0].name, "make_part")
        self.assertEqual(reply.tool_calls[0].arguments, {"name": "деталь"})
        self.assertEqual(reply.stop_reason, "tool_use")
        self.assertEqual(reply.usage.input_tokens, 12)
        self.assertEqual(reply.usage.output_tokens, 12)

        body = self.last_body()
        self.assertEqual([t["name"] for t in body["tools"]], ["read_part"])
        self.assertIn("input_schema", body["tools"][0])
        out = body["messages"]
        self.assertEqual(len(out), 3, out)
        self.assertEqual(out[0]["role"], "user")
        self.assertEqual([b["type"] for b in out[0]["content"]], ["text", "image"])
        self.assertEqual(out[0]["content"][1]["source"],
                         {"type": "base64", "media_type": "image/png", "data": "AAAA"})
        self.assertEqual(out[1]["role"], "assistant")
        self.assertEqual([b["type"] for b in out[1]["content"]], ["text", "tool_use"])
        self.assertEqual(out[1]["content"][1]["input"], {"path": "a.m3d"})
        self.assertEqual(out[2]["role"], "user")
        self.assertEqual([b["type"] for b in out[2]["content"]],
                         ["tool_result", "tool_result", "text"])
        self.assertEqual(out[2]["content"][0]["tool_use_id"], "tu_1")
        self.assertTrue(out[2]["content"][1].get("is_error"))
        self.assertEqual(out[2]["content"][2]["text"], "Продолжай")

    # ------------------------------------------------------------------ OpenAI

    def test_openai_stream_text_usage_and_limits(self):
        self.script(sse_step(
            [
                odata({"model": "gpt-test", "choices": [
                    {"index": 0, "delta": {"role": "assistant", "content": "При"}}]}),
                odata({"model": "gpt-test", "choices": [
                    {"index": 0, "delta": {"content": "вет"}, "finish_reason": None}]}),
                odata({"model": "gpt-test", "choices": [
                    {"index": 0, "delta": {}, "finish_reason": "stop"}]}),
                odata({"choices": [], "usage": {
                    "prompt_tokens": 20, "completion_tokens": 5,
                    "prompt_tokens_details": {"cached_tokens": 8}}}),
                "data: [DONE]\n\n",
            ],
            headers={
                "x-ratelimit-limit-requests": "60",
                "x-ratelimit-remaining-requests": "59",
                "x-ratelimit-limit-tokens": "100000",
                "x-ratelimit-remaining-tokens": "99000",
                "x-ratelimit-reset-tokens": "1m30s",
            },
        ))
        client = make_client(self.provider(), "sk-test")
        deltas: list[str] = []
        reply = client.chat([self.user("Привет")], system="Ты помощник", tools=[],
                            on_text=deltas.append)

        self.assertEqual(reply.text, "Привет")
        self.assertEqual("".join(deltas), "Привет")
        self.assertEqual(reply.stop_reason, "end")
        self.assertEqual(reply.model, "gpt-test")
        self.assertEqual(reply.usage.input_tokens, 20)
        self.assertEqual(reply.usage.output_tokens, 5)
        self.assertEqual(reply.usage.cache_read_tokens, 8)
        self.assertEqual(reply.limits.tokens_remaining, 99000)
        self.assertEqual(reply.limits.requests_limit, 60)
        self.assertEqual(reply.limits.reset_seconds, 90.0)

        request = self.last_request()
        self.assertEqual(request["path"], "/chat/completions")
        self.assertEqual(request["headers"].get("authorization"), "Bearer sk-test")
        body = self.last_body()
        self.assertTrue(body["stream"])
        self.assertEqual(body["stream_options"], {"include_usage": True})
        self.assertNotIn("reasoning_effort", body)
        self.assertEqual(body["messages"][0], {"role": "system", "content": "Ты помощник"})
        self.assertEqual(body["messages"][1], {"role": "user", "content": "Привет"})

    def test_openai_stream_tool_calls_split(self):
        self.script(sse_step([
            odata({"choices": [{"index": 0, "delta": {"tool_calls": [
                {"index": 0, "id": "call_1", "type": "function",
                 "function": {"name": "read_part", "arguments": '{"pa'}}]}}]}),
            odata({"choices": [{"index": 0, "delta": {"tool_calls": [
                {"index": 0, "function": {"arguments": 'th": "a.m3d"}'}}]}}]}),
            odata({"choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]}),
            "data: [DONE]\n\n",
        ]))
        client = make_client(self.provider(), "sk-test")
        reply = client.chat([self.user()], system="", tools=[])
        self.assertEqual(len(reply.tool_calls), 1)
        self.assertEqual(reply.tool_calls[0].id, "call_1")
        self.assertEqual(reply.tool_calls[0].name, "read_part")
        self.assertEqual(reply.tool_calls[0].arguments, {"path": "a.m3d"})
        self.assertEqual(reply.stop_reason, "tool_use")

    def test_openai_stream_tool_call_without_id(self):
        self.script(sse_step([
            odata({"choices": [{"index": 0, "delta": {"tool_calls": [
                {"index": 0, "function": {"name": "read_part", "arguments": "{}"}}]}}]}),
            "data: [DONE]\n\n",
        ]))
        client = make_client(self.provider(), "sk-test")
        reply = client.chat([self.user()], system="", tools=[])
        self.assertEqual(reply.tool_calls[0].id, "call_1")
        self.assertEqual(reply.tool_calls[0].arguments, {})

    def test_openai_invalid_arguments_json(self):
        self.script(sse_step([
            odata({"choices": [{"index": 0, "delta": {"tool_calls": [
                {"index": 0, "id": "c9", "function": {"name": "f", "arguments": "не json"}}]}}]}),
            "data: [DONE]\n\n",
        ]))
        reply = make_client(self.provider(), "sk-test").chat([self.user()], system="", tools=[])
        self.assertEqual(reply.tool_calls[0].arguments, {"_raw": "не json"})

    def test_openai_non_stream_json_fallback(self):
        self.script(json_step({
            "model": "gpt-json",
            "choices": [{
                "message": {"role": "assistant", "content": "Ответ",
                            "tool_calls": [{"id": "c1", "type": "function",
                                            "function": {"name": "f", "arguments": '{"x": 1}'}}]},
                "finish_reason": "tool_calls",
            }],
            "usage": {"prompt_tokens": 3, "completion_tokens": 4},
        }))
        client = make_client(self.provider(), "sk-test")
        reply = client.chat([self.user()], system="", tools=[])
        self.assertEqual(reply.text, "Ответ")
        self.assertEqual(reply.model, "gpt-json")
        self.assertEqual(reply.tool_calls[0].arguments, {"x": 1})
        self.assertEqual(reply.stop_reason, "tool_use")
        self.assertEqual(reply.usage.input_tokens, 3)
        self.assertEqual(reply.usage.output_tokens, 4)

    def test_openai_request_body_without_key_and_tool_images(self):
        self.script(sse_step([
            odata({"choices": [{"index": 0, "delta": {"content": "ok"},
                                "finish_reason": "stop"}]}),
            "data: [DONE]\n\n",
        ]))
        messages = [
            {"role": "user", "content": [
                {"type": "text", "text": "Привет"},
                {"type": "image", "mime": "image/jpeg", "data": "QUJD"},
            ]},
            {"role": "assistant", "content": [
                {"type": "tool_call", "id": "c1", "name": "read_part",
                 "arguments": {"path": "a.m3d"}},
            ]},
            {"role": "tool", "tool_call_id": "c1", "name": "read_part", "is_error": False,
             "content": [{"type": "text", "text": "готово"},
                         {"type": "image", "mime": "image/png", "data": "AAAA"}]},
        ]
        client = make_client(self.provider(), None)
        client.chat(messages, system="Ты помощник",
                    tools=[{"name": "read_part", "description": "d",
                            "input_schema": {"type": "object"}}])

        request = self.last_request()
        self.assertNotIn("authorization", request["headers"])
        body = self.last_body()
        self.assertNotIn("reasoning_effort", body)
        self.assertEqual(body["tools"][0]["type"], "function")
        self.assertEqual(body["tools"][0]["function"]["name"], "read_part")
        self.assertEqual(body["tools"][0]["function"]["parameters"], {"type": "object"})

        out = body["messages"]
        self.assertEqual(out[0], {"role": "system", "content": "Ты помощник"})
        self.assertEqual(out[1]["role"], "user")
        self.assertEqual(out[1]["content"][0], {"type": "text", "text": "Привет"})
        self.assertEqual(out[1]["content"][1]["image_url"]["url"],
                         "data:image/jpeg;base64,QUJD")
        self.assertEqual(out[2]["role"], "assistant")
        self.assertIsNone(out[2]["content"])
        self.assertEqual(out[2]["tool_calls"][0]["function"]["arguments"], '{"path": "a.m3d"}')
        self.assertEqual(out[3], {"role": "tool", "tool_call_id": "c1", "content": "готово"})
        self.assertEqual(out[4]["role"], "user")
        self.assertEqual(out[4]["content"][0]["text"], "Картинки из результатов инструментов:")
        self.assertEqual(out[4]["content"][1]["image_url"]["url"], "data:image/png;base64,AAAA")
        self.assertEqual(len(out), 5)

    # ------------------------------------------------------------------ ошибки

    def test_error_auth(self):
        self.script(json_step({"error": {"message": "bad key"}}, status=401))
        client = make_client(self.provider(), "sk-test")
        with self.assertRaises(ProviderError) as ctx:
            client.chat([self.user()], system="", tools=[])
        self.assertEqual(ctx.exception.kind, "auth")
        self.assertEqual(ctx.exception.status, 401)
        self.assertIn("Неверный ключ или нет доступа", str(ctx.exception))

    def test_error_rate_limit_with_retry_after(self):
        self.script(json_step({"error": {"message": "slow down"}}, status=429,
                              headers={"Retry-After": "7"}))
        client = make_client(self.provider(), "sk-test")
        with self.assertRaises(ProviderError) as ctx:
            client.chat([self.user()], system="", tools=[])
        self.assertEqual(ctx.exception.kind, "rate_limit")
        self.assertEqual(ctx.exception.retry_after, 7.0)

    def test_error_server(self):
        self.script(json_step({"error": {"message": "boom"}}, status=500))
        client = make_client(self.provider(), "sk-test")
        with self.assertRaises(ProviderError) as ctx:
            client.chat([self.user()], system="", tools=[])
        self.assertEqual(ctx.exception.kind, "server")
        self.assertEqual(ctx.exception.status, 500)

    def test_error_bad_request_includes_server_message(self):
        self.script(json_step({"error": {"message": "Unknown model: foo"}}, status=400))
        client = make_client(self.provider(), "sk-test")
        with self.assertRaises(ProviderError) as ctx:
            client.chat([self.user()], system="", tools=[])
        self.assertEqual(ctx.exception.kind, "bad_request")
        self.assertIn("Unknown model: foo", str(ctx.exception))

    def test_retry_once_on_connection_reset(self):
        self.script({"abort": True}, json_step({
            "choices": [{"message": {"role": "assistant", "content": "ок"},
                         "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 2},
        }))
        client = make_client(self.provider(), "sk-test")
        reply = client.chat([self.user()], system="", tools=[])
        self.assertEqual(reply.text, "ок")
        self.assertEqual(len(self.requests()), 2)

    def test_http_error_is_not_retried(self):
        self.script(json_step({"error": {"message": "nope"}}, status=401))
        client = make_client(self.provider(), "sk-test")
        with self.assertRaises(ProviderError):
            client.chat([self.user()], system="", tools=[])
        self.assertEqual(len(self.requests()), 1)

    def test_key_never_leaks(self):
        secret = "sk-super-secret-key-123"
        self.script(json_step({"error": {"message": "bad key"}}, status=401))
        client = make_client(self.provider(), secret)
        with self.assertRaises(ProviderError) as ctx:
            client.chat([self.user()], system="", tools=[])
        self.assertNotIn(secret, str(ctx.exception))
        self.assertNotIn(secret, repr(client))
        self.assertIn("Test", repr(client))

    # ------------------------------------------------------------------ отмена

    def test_cancel_stops_stream(self):
        self.script(sse_step([
            odata({"choices": [{"index": 0, "delta": {"content": "раз"}}]}),
            odata({"choices": [{"index": 0, "delta": {"content": "два"}}]}),
            odata({"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]}),
            "data: [DONE]\n\n",
        ]))
        cancel = threading.Event()
        seen: list[str] = []

        def on_text(piece: str) -> None:
            seen.append(piece)
            cancel.set()

        client = make_client(self.provider(), "sk-test")
        with self.assertRaises(ProviderError) as ctx:
            client.chat([self.user()], system="", tools=[], on_text=on_text, cancel=cancel)
        self.assertEqual(ctx.exception.kind, "cancelled")
        self.assertEqual(ctx.exception.args[0], "Остановлено")
        self.assertEqual(seen, ["раз"])

    # ------------------------------------------------------------------ модели и баланс

    def test_list_models_anthropic(self):
        self.script(json_step({"data": [{"id": "claude-a"}, {"id": "claude-b"}]}))
        client = make_client(self.provider(kind="anthropic"), "sk-ant")
        models = client.list_models()
        self.assertEqual([m.id for m in models], ["claude-a", "claude-b"])
        self.assertIsNone(models[0].context_window)
        request = self.last_request()
        self.assertEqual(request["path"], "/v1/models")
        self.assertEqual(request["headers"].get("x-api-key"), "sk-ant")
        self.assertEqual(request["headers"].get("anthropic-version"), "2023-06-01")

    def test_list_models_openai(self):
        self.script(json_step({"data": [
            {"id": "m1", "context_length": 8192},
            {"id": "m2", "context_window": 4096},
            {"id": "m3"},
        ]}))
        client = make_client(self.provider(), "sk-test")
        models = client.list_models()
        self.assertEqual([(m.id, m.context_window) for m in models],
                         [("m1", 8192), ("m2", 4096), ("m3", None)])
        request = self.last_request()
        self.assertEqual(request["path"], "/models")
        self.assertEqual(request["headers"].get("authorization"), "Bearer sk-test")

    def test_account_deepseek_balance(self):
        self.script(json_step({"is_available": True, "balance_infos": [
            {"currency": "CNY", "total_balance": "110.00"}]}))
        client = make_client(self.provider(preset="deepseek"), "sk-test")
        info = client.account()
        self.assertIsNotNone(info)
        self.assertEqual(info.text, "Баланс: 110.00 CNY")
        self.assertAlmostEqual(info.balance, 110.0)
        self.assertEqual(info.currency, "CNY")
        self.assertEqual(self.last_request()["path"], "/user/balance")

    def test_account_openrouter_key(self):
        self.script(json_step({"data": {"usage": 1.5, "limit": 10.0, "limit_remaining": 8.5}}))
        client = make_client(self.provider(preset="openrouter"), "sk-test")
        info = client.account()
        self.assertIsNotNone(info)
        self.assertEqual(info.text, "Израсходовано 1.50 из 10.00 $")
        self.assertAlmostEqual(info.used, 1.5)
        self.assertAlmostEqual(info.limit, 10.0)
        self.assertEqual(self.last_request()["path"], "/key")

    def test_account_openrouter_without_limit(self):
        self.script(json_step({"data": {"usage": 2.0, "limit": None}}))
        info = make_client(self.provider(preset="openrouter"), "sk-test").account()
        self.assertEqual(info.text, "Израсходовано 2.00 $ (без лимита)")

    def test_account_none_for_unknown_preset(self):
        client = make_client(self.provider(preset=""), "sk-test")
        self.assertIsNone(client.account())


if __name__ == "__main__":
    unittest.main()
