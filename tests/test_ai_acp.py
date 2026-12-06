"""Тесты клиента ACP (`mkga/ai/acp.py`) и подставного агента (`tests/fake_acp_agent.py`)."""

from __future__ import annotations

import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from mkga.ai.acp import (
    AGENTS, AcpError, AcpSession, agent_spec, history_preamble, mkga_mcp_server, resolve_command,
)

TESTS = Path(__file__).resolve().parent
FAKE = TESTS / "fake_acp_agent.py"
ROOT = TESTS.parent


class AcpTestBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.cwd = self._tmp.name

    def make_session(self, scenario: str = "basic", **kwargs) -> AcpSession:
        session = AcpSession(agent_spec("claude-code"), cwd=self.cwd,
                             command=[sys.executable, str(FAKE), scenario], **kwargs)
        self.addCleanup(session.close)
        return session

    def run_prompt(self, session: AcpSession, text: str, *, cancel=None, ask=None,
                   timeout: float = 10.0):
        events: list[dict] = []
        box: dict = {}

        def run() -> None:
            try:
                box["messages"] = session.prompt(
                    text, events.append, ask or (lambda tool, options: None), cancel)
            except BaseException as e:  # noqa: BLE001 - тест должен показать ошибку, а не зависнуть
                box["error"] = e

        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        thread.join(timeout)
        if thread.is_alive():
            session.close()
            self.fail(f"prompt не завершился за {timeout} с")
        if "error" in box:
            raise box["error"]
        return events, box.get("messages", [])


class BasicTurnTests(AcpTestBase):
    def test_basic_turn_events_text_tools_and_messages(self):
        session = self.make_session()
        session.start()
        self.assertEqual(session.session_id, "s1")
        self.assertEqual(session.agent_info, {"name": "fake"})

        events, messages = self.run_prompt(session, "мир")
        kinds = [e["type"] for e in events]

        self.assertEqual(kinds[-1], "done")
        self.assertEqual(kinds.count("tool_start"), 1)
        self.assertEqual(kinds.count("tool_result"), 1)
        self.assertIn("thought", kinds)
        self.assertIn("plan", kinds)
        self.assertEqual("".join(e["delta"] for e in events if e["type"] == "text"),
                         "Привет: мир")
        self.assertLess(kinds.index("tool_start"), kinds.index("tool_result"))
        self.assertLess(kinds.index("tool_result"), kinds.index("assistant"))

        plan = next(e for e in events if e["type"] == "plan")
        self.assertEqual(plan["entries"], [{"content": "Шаг 1", "status": "pending",
                                            "priority": "high"}])
        start = next(e for e in events if e["type"] == "tool_start")
        self.assertEqual(start["id"], "t1")
        self.assertEqual(start["name"], "Чтение")
        self.assertEqual(start["arguments"], {"path": "a.txt"})
        result = next(e for e in events if e["type"] == "tool_result")
        self.assertFalse(result["is_error"])
        self.assertEqual(result["name"], "Чтение")
        self.assertEqual(result["message"]["role"], "tool")
        self.assertEqual(result["message"]["content"], [{"type": "text", "text": "ok"}])

        assistant = next(e for e in events if e["type"] == "assistant")
        self.assertEqual(assistant["message"]["content"],
                         [{"type": "text", "text": "Привет: мир"}])
        self.assertEqual([m["role"] for m in messages], ["tool", "assistant"])
        self.assertEqual(messages[-1]["content"][0]["text"], "Привет: мир")

    def test_garbage_line_is_ignored(self):
        session = self.make_session()
        session.start()
        events, _ = self.run_prompt(session, "ещё")
        self.assertNotIn("error", [e["type"] for e in events])
        self.assertEqual("".join(e["delta"] for e in events if e["type"] == "text"),
                         "Привет: ещё")

    def test_mcp_servers_and_cwd_are_sent(self):
        servers = [mkga_mcp_server(False)]
        session = self.make_session(mcp_servers=servers)
        session.start()
        events, _ = self.run_prompt(session, "servers?")
        text = "".join(e["delta"] for e in events if e["type"] == "text")
        self.assertIn(json.dumps(servers, ensure_ascii=False), text)
        self.assertIn(json.dumps(str(Path(self.cwd).resolve()), ensure_ascii=False), text)

    def test_modes_and_set_mode(self):
        session = self.make_session()
        session.start()
        self.assertEqual(session.modes["currentModeId"], "default")
        self.assertEqual([m["id"] for m in session.modes["availableModes"]], ["default", "plan"])
        session.set_mode("plan")
        self.assertEqual(session.modes["currentModeId"], "plan")

    def test_limit_stop_reason(self):
        session = self.make_session("limit")
        session.start()
        events, _ = self.run_prompt(session, "много")
        kinds = [e["type"] for e in events]
        self.assertIn("limit", kinds)
        self.assertEqual(kinds[-1], "done")
        self.assertEqual("".join(e["delta"] for e in events if e["type"] == "text"), "При")


class AttachmentPromptTests(AcpTestBase):
    """A17: агент объявляет promptCapabilities, задание уходит блоками (картинка, ресурс)."""

    def test_prompt_capabilities_and_blocks(self):
        session = self.make_session("media")
        session.start()
        self.assertEqual(session.prompt_capabilities, {"image": True, "embeddedContext": True})
        blocks = [{"type": "text", "text": "построй"},
                  {"type": "image", "mimeType": "image/png", "data": "AAAA"},
                  {"type": "resource", "resource": {"uri": "file:///tmp/a.txt", "mimeType": "text/plain",
                                                    "text": "Ø20"}}]
        events, _messages = self.run_prompt(session, blocks)
        text = "".join(e.get("delta", "") for e in events if e.get("type") == "text")
        self.assertIn("блоки: text,image,resource", text)

    def test_no_capabilities_by_default(self):
        session = self.make_session()
        session.start()
        self.assertEqual(session.prompt_capabilities, {})


class PermissionTests(AcpTestBase):
    def _ask(self, answer):
        calls = []

        def ask(tool, options):
            calls.append((tool, options))
            return answer

        return ask, calls

    def test_permission_allow(self):
        ask, calls = self._ask("allow_once")
        session = self.make_session("permission")
        session.start()
        events, messages = self.run_prompt(session, "запиши", ask=ask)

        self.assertEqual(calls[0][0].id, "t2")
        self.assertEqual(calls[0][0].title, "Запись файла")
        self.assertEqual(calls[0][0].kind, "edit")
        self.assertEqual(calls[0][0].arguments, {"path": "C:/x/a.txt"})
        self.assertEqual([o["optionId"] for o in calls[0][1]], ["allow_once", "reject_once"])

        result = next(e for e in events if e["type"] == "tool_result")
        self.assertFalse(result["is_error"])
        self.assertEqual(result["message"]["content"],
                         [{"type": "text", "text": "Изменён файл C:/x/a.txt"}])
        self.assertEqual("".join(e["delta"] for e in events if e["type"] == "text"), "записано")
        self.assertEqual([m["role"] for m in messages], ["tool", "assistant"])

    def test_permission_reject(self):
        ask, _ = self._ask("reject_once")
        session = self.make_session("permission")
        session.start()
        events, _ = self.run_prompt(session, "запиши", ask=ask)

        result = next(e for e in events if e["type"] == "tool_result")
        self.assertTrue(result["is_error"])
        self.assertEqual(result["message"]["content"], [{"type": "text", "text": "ошибка"}])
        self.assertEqual("".join(e["delta"] for e in events if e["type"] == "text"), "отклонено")

    def test_permission_cancel_returns_none(self):
        ask, _ = self._ask(None)
        session = self.make_session("permission")
        session.start()
        events, _ = self.run_prompt(session, "запиши", ask=ask)

        kinds = [e["type"] for e in events]
        self.assertNotIn("tool_result", kinds)
        self.assertEqual(kinds[-2:], ["cancelled", "done"])

    def test_cancel_during_slow_turn(self):
        session = self.make_session("slow")
        session.start()
        cancel = threading.Event()
        timer = threading.Timer(0.2, cancel.set)
        timer.start()
        try:
            events, _ = self.run_prompt(session, "долго", cancel=cancel)
        finally:
            timer.cancel()
        kinds = [e["type"] for e in events]
        self.assertEqual(kinds[-2:], ["cancelled", "done"])


class AuthAndFailureTests(AcpTestBase):
    def test_auth_flow_and_terminal_login_command(self):
        session = self.make_session("auth")
        with self.assertRaises(AcpError) as caught:
            session.start()
        self.assertEqual(caught.exception.kind, "auth")
        self.assertEqual(caught.exception.code, -32000)
        self.assertTrue(session.alive)

        methods = {m["id"]: m for m in session.auth_methods}
        self.assertIn("term", methods)
        command = [sys.executable, str(FAKE), "auth"]
        self.assertEqual(session.login_command(methods["term"]), command + ["--login"])
        self.assertIsNone(session.login_command(methods["login"]))

        session.authenticate("login")
        session.new_session()
        self.assertEqual(session.session_id, "s1")

    def test_crash_reports_exited_with_stderr(self):
        session = self.make_session("crash")
        session.start()
        events, _ = self.run_prompt(session, "падай")
        errors = [e for e in events if e["type"] == "error"]
        self.assertEqual(len(errors), 1)
        self.assertEqual(errors[0]["kind"], "exited")
        self.assertIn("boom", errors[0]["message"])
        self.assertEqual(events[-1]["type"], "done")

    def test_missing_adapter(self):
        spec = agent_spec("claude-code")
        self.assertIsNone(resolve_command(spec, which=lambda name: None))
        with mock.patch("mkga.ai.acp.resolve_command", return_value=None):
            session = AcpSession(spec, cwd=self.cwd)
            self.addCleanup(session.close)
            with self.assertRaises(AcpError) as caught:
                session.start()
        self.assertEqual(caught.exception.kind, "missing")

    def test_protocol_version_mismatch(self):
        session = self.make_session("v2")
        with self.assertRaises(AcpError) as caught:
            session.start()
        self.assertEqual(caught.exception.kind, "protocol")
        self.assertFalse(session.alive)


class ResolveCommandTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.spec = agent_spec("claude-code")

    def _package(self, base: Path, bin_value) -> Path:
        package = base / "node_modules" / self.spec.package
        (package / "dist").mkdir(parents=True)
        js = package / "dist" / "index.js"
        js.write_text("// fake\n", encoding="utf-8")
        (package / "package.json").write_text(json.dumps({"bin": bin_value}), encoding="utf-8")
        return js

    def test_windows_npm_wrapper_uses_node_and_package_bin(self):
        npm = self.root / "npm"
        npm.mkdir()
        js = self._package(npm, {"claude-agent-acp": "dist/index.js"})
        wrapper = npm / "claude-agent-acp.cmd"
        wrapper.write_text("@echo off\n", encoding="utf-8")
        node = self.root / "node.exe"
        node.write_text("", encoding="utf-8")

        def which(name):
            return {self.spec.bin: str(wrapper), "node": str(node)}.get(name)

        self.assertEqual(resolve_command(self.spec, which=which), [str(node), str(js.resolve())])

    def test_linux_npm_wrapper_uses_prefix_lib(self):
        prefix = self.root / "prefix"
        (prefix / "bin").mkdir(parents=True)
        package = prefix / "lib" / "node_modules" / self.spec.package
        (package / "dist").mkdir(parents=True)
        js = package / "dist" / "index.js"
        js.write_text("// fake\n", encoding="utf-8")
        (package / "package.json").write_text(json.dumps({"bin": "dist/index.js"}), encoding="utf-8")
        launcher = prefix / "bin" / self.spec.bin
        launcher.write_text("#!/bin/sh\n", encoding="utf-8")
        node = self.root / "node"
        node.write_text("", encoding="utf-8")

        def which(name):
            return {self.spec.bin: str(launcher), "node": str(node)}.get(name)

        self.assertEqual(resolve_command(self.spec, which=which), [str(node), str(js.resolve())])

    def test_exe_is_run_directly(self):
        exe = self.root / "claude-agent-acp.exe"
        exe.write_text("", encoding="utf-8")
        self.assertEqual(resolve_command(self.spec, which=lambda name: str(exe) if name == self.spec.bin else None),
                         [str(exe)])

    def test_non_npm_file_without_extension(self):
        exe = self.root / "claude-agent-acp"
        exe.write_text("", encoding="utf-8")
        self.assertEqual(resolve_command(self.spec, which=lambda name: str(exe) if name == self.spec.bin else None),
                         [str(exe)])

    def test_wrapper_without_package_is_missing(self):
        wrapper = self.root / "claude-agent-acp.cmd"
        wrapper.write_text("", encoding="utf-8")
        self.assertIsNone(resolve_command(
            self.spec, which=lambda name: str(wrapper) if name == self.spec.bin else None))


class McpServerTests(unittest.TestCase):
    def test_from_sources(self):
        with mock.patch.object(sys, "executable", "/usr/bin/python3"):
            server = mkga_mcp_server()
            read_only = mkga_mcp_server(True)
        self.assertEqual(server["name"], "mkga")
        self.assertEqual(server["command"], "/usr/bin/python3")
        self.assertEqual(server["args"], ["-m", "mkga", "mcp"])
        self.assertEqual(read_only["args"], ["-m", "mkga", "mcp", "--read-only"])
        env = {item["name"]: item["value"] for item in server["env"]}
        self.assertEqual(Path(env["PYTHONPATH"]).resolve(), ROOT)

    def test_frozen_has_no_env(self):
        with mock.patch.object(sys, "frozen", True, create=True), \
                mock.patch.object(sys, "executable", r"C:\MKGA\MKGA.exe"):
            server = mkga_mcp_server(True)
        self.assertEqual(server["command"], r"C:\MKGA\mkga-cli.exe")
        self.assertEqual(server["args"], ["mcp", "--read-only"])
        self.assertEqual(server["env"], [])


class HistoryPreambleTests(unittest.TestCase):
    def test_roles_and_tool_skipped(self):
        messages = [
            {"role": "user", "content": [{"type": "text", "text": "Привет"}]},
            {"role": "assistant", "content": [{"type": "text", "text": "Здравствуйте"},
                                              {"type": "tool_call", "id": "c1", "name": "x",
                                               "arguments": {}}]},
            {"role": "tool", "tool_call_id": "c1", "name": "x", "is_error": False,
             "content": [{"type": "text", "text": "секрет инструмента"}]},
        ]
        text = history_preamble(messages)
        self.assertIn("Предыдущая часть разговора", text)
        self.assertIn("Человек: Привет", text)
        self.assertIn("Агент: Здравствуйте", text)
        self.assertNotIn("секрет инструмента", text)

    def test_empty_and_only_tool(self):
        self.assertEqual(history_preamble([]), "")
        self.assertEqual(history_preamble([{"role": "tool", "content": [
            {"type": "text", "text": "нет"}]}]), "")

    def test_truncation_keeps_the_end(self):
        messages = [
            {"role": "user", "content": [{"type": "text", "text": "старое " * 100}]},
            {"role": "assistant", "content": [{"type": "text", "text": "свежее " * 40}]},
        ]
        text = history_preamble(messages, limit=60)
        self.assertTrue(text.startswith("…\n"), text)
        self.assertIn("свежее", text)
        self.assertNotIn("старое", text)


class LiveFindingsTests(unittest.TestCase):
    """Находки живой проверки с настоящим claude-agent-acp 0.114.0 (04.12.2026)."""

    def test_local_bin_layout(self):
        from mkga.ai.acp import agent_spec, resolve_command

        with tempfile.TemporaryDirectory() as tmp:
            modules = Path(tmp) / "node_modules"
            package = modules / "@agentclientprotocol" / "claude-agent-acp"
            (package / "dist").mkdir(parents=True)
            (package / "dist" / "index.js").write_text("//", encoding="utf-8")
            (package / "package.json").write_text('{"bin": {"claude-agent-acp": "dist/index.js"}}', encoding="utf-8")
            (modules / ".bin").mkdir()
            wrapper = modules / ".bin" / "claude-agent-acp.cmd"
            wrapper.write_text("@echo off", encoding="utf-8")
            found = {"claude-agent-acp": str(wrapper), "node": "node.exe"}
            command = resolve_command(agent_spec("claude-code"), which=found.get)
            self.assertEqual(command[0], "node.exe")
            self.assertEqual(Path(command[1]), (package / "dist" / "index.js").resolve())

    def test_manual_mode_preferred(self):
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "mods" / "agent"))
        from mkga_agent.acp_ui import prefer_manual

        class Session:
            def __init__(self, current):
                self.modes = {"currentModeId": current,
                              "availableModes": [{"id": "default", "name": "Manual"}, {"id": "auto", "name": "Auto"}]}
                self.calls = []

            def set_mode(self, mode):
                self.calls.append(mode)

        auto = Session("auto")
        prefer_manual(auto)
        self.assertEqual(auto.calls, ["default"])          # Claude Code стартует в «Auto»
        manual = Session("default")
        prefer_manual(manual)
        self.assertEqual(manual.calls, [])
        other = Session("auto")
        other.modes["availableModes"] = [{"id": "read-only"}]   # у агента нет такого режима: не трогаем
        prefer_manual(other)
        self.assertEqual(other.calls, [])


if __name__ == "__main__":
    unittest.main()
