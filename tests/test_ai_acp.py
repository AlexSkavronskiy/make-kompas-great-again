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

        plans = [e for e in events if e["type"] == "plan"]
        self.assertEqual(len(plans), 3)
        self.assertEqual(plans[0]["entries"], [
            {"content": "Шаг 1", "status": "in_progress", "priority": "high"},
            {"content": "Шаг 2", "status": "pending", "priority": "medium"},
            {"content": "Шаг 3", "status": "pending", "priority": "low"},
        ])
        self.assertEqual(plans[-1]["entries"], [
            {"content": "Шаг 1", "status": "completed", "priority": "high"},
            {"content": "Шаг 2", "status": "completed", "priority": "medium"},
            {"content": "Шаг 3", "status": "completed", "priority": "low"},
        ])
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


class LogoutTests(AcpTestBase):
    """A15: выход из подписки делает сам агент (метод ACP `logout` или команда `/logout`)."""

    def logout(self, scenario: str, agent: str = "claude-code"):
        import functools

        from mkga.ai import accounts

        factory = functools.partial(AcpSession, command=[sys.executable, str(FAKE), scenario])
        return accounts.logout(agent_spec(agent), cwd=self.cwd, session_factory=factory, timeout=10.0)

    def test_capability_and_logout_method(self):
        session = self.make_session("logout")
        session.start(open_session=False)
        self.assertIsNone(session.session_id)               # без session/new
        self.assertTrue(session.can_logout)
        session.logout()
        with self.assertRaises(AcpError) as caught:
            session.new_session()
        self.assertEqual(caught.exception.kind, "auth")     # после выхода агент просит вход

    def test_no_capability_refuses(self):
        session = self.make_session("basic")
        session.start()
        self.assertFalse(session.can_logout)
        with self.assertRaises(AcpError):
            session.logout()

    def test_logout_by_acp_method_then_agent_asks_login(self):
        result = self.logout("logout")
        self.assertEqual((result.status, result.method), ("done", "acp"), result.text)
        self.assertIn("войти заново", result.text)

    def test_logout_by_slash_command_for_codex(self):
        result = self.logout("slash_logout", "codex")
        self.assertEqual((result.status, result.method), ("done", "prompt"), result.text)

    def test_logout_unsupported_gives_manual_hint(self):
        result = self.logout("no_logout", "claude-code")
        self.assertEqual(result.status, "manual")
        self.assertIn("claude auth logout", result.text)

    def test_already_logged_out(self):
        result = self.logout("auth", "codex")
        self.assertEqual(result.status, "already")
        self.assertTrue(result.ok)

    def test_missing_adapter(self):
        from mkga.ai import accounts

        with mock.patch("mkga.ai.acp.resolve_command", lambda spec, **kw: None):
            result = accounts.logout(agent_spec("codex"), cwd=self.cwd)
        self.assertEqual(result.status, "missing")
        self.assertIn("npm install", result.text)


class PermissionsFileTests(unittest.TestCase):
    """A14: сохранённые правила Claude Code в `.claude/settings.local.json` рабочей папки, только через сессию."""

    def setUp(self):
        from mkga.core.safe_io import BackupStore

        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        base = Path(self._tmp.name)
        self.cwd = base / "acp" / "claude-code"
        self.store = BackupStore(base / "backups", trash=lambda p: p.unlink())
        self.begin = lambda title: self.store.begin("agent", title)

    def path(self):
        from mkga.ai import accounts

        return accounts.permissions_path("claude-code", self.cwd)

    def test_paths_per_agent(self):
        from mkga.ai import accounts

        self.assertEqual(self.path(), self.cwd / ".claude" / "settings.local.json")
        self.assertIsNone(accounts.permissions_path("codex", self.cwd))      # у Codex файла правил MKGA не знает
        self.assertEqual(accounts.saved_rules(None), {})

    def test_read_only_preset_has_only_reading_tools(self):
        from mkga.ai import accounts
        from mkga.mcp.tools import all_tools

        writes = {tool.name for tool in all_tools() if tool.writes}
        names = {tool.name for tool in all_tools()}
        for tool in accounts.READ_ONLY_TOOLS:
            self.assertIn(tool, names)
            self.assertNotIn(tool, writes)
        self.assertNotIn("recipe_preview", accounts.READ_ONLY_TOOLS)     # строит деталь в КОМПАС
        self.assertTrue(all(rule.startswith("mcp__mkga__") for rule in accounts.read_only_rules()))
        self.assertEqual(mkga_mcp_server()["name"], accounts.MCP_SERVER)

    def test_allow_read_only_then_reset_and_undo(self):
        from mkga.ai import accounts

        path = self.path()
        path.parent.mkdir(parents=True)
        original = {"permissions": {"allow": ["mcp__mkga__kompas_status", "Bash(ls:*)"], "deny": ["WebFetch"]},
                    "enabledMcpjsonServers": ["x"]}
        path.write_text(json.dumps(original), encoding="utf-8")
        self.assertFalse(accounts.has_read_only_preset(path))

        session = accounts.allow_read_only(path, self.begin)
        self.assertIsNotNone(session)
        self.assertTrue(accounts.has_read_only_preset(path))
        rules = accounts.saved_rules(path)
        self.assertEqual(rules["allow"].count("mcp__mkga__kompas_status"), 1)      # без повторов
        self.assertIn("Bash(ls:*)", rules["allow"])
        self.assertNotIn("mcp__mkga__recipe_create", rules["allow"])
        self.assertIsNone(accounts.allow_read_only(path, self.begin))            # уже всё разрешено

        before_reset = path.read_text(encoding="utf-8")
        reset = accounts.reset_permissions(path, self.begin)
        self.assertIsNotNone(reset)
        self.assertEqual(accounts.saved_rules(path), {})
        data = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(data, {"enabledMcpjsonServers": ["x"]})                # остальное не тронуто
        self.assertIsNone(accounts.reset_permissions(path, self.begin))          # нечего сбрасывать

        report = self.store.undo(reset.info.id)                                  # передумали: откат
        self.assertTrue(report.ok, report)
        self.assertEqual(path.read_text(encoding="utf-8"), before_reset)

    def test_preset_creates_file(self):
        from mkga.ai import accounts

        path = self.path()
        self.assertFalse(path.exists())
        accounts.allow_read_only(path, self.begin)
        self.assertEqual(accounts.saved_rules(path)["allow"], accounts.read_only_rules())
        self.assertTrue(self.store.sessions())                                   # запись есть в журнале отката

    def test_broken_file_is_not_touched(self):
        from mkga.ai import accounts

        path = self.path()
        path.parent.mkdir(parents=True)
        path.write_text("{не json", encoding="utf-8")
        with self.assertRaises(accounts.PermissionsError):
            accounts.reset_permissions(path, self.begin)
        with self.assertRaises(accounts.PermissionsError):
            accounts.allow_read_only(path, self.begin)
        self.assertEqual(path.read_text(encoding="utf-8"), "{не json")
        self.assertEqual(accounts.saved_rules(path), {})


class RemoveProviderTests(unittest.TestCase):
    """A15: «Удалить ключ» убирает подключение из providers.json через сессию и ключ из хранилища."""

    def setUp(self):
        from mkga.ai.config import Config, Provider
        from mkga.ai.credentials import MemoryKeyStore
        from mkga.core.safe_io import BackupStore

        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        base = Path(self._tmp.name)
        self.config = Config(providers=[
            Provider(name="DeepSeek", kind="openai_compatible", base_url="https://api.deepseek.com", model="m"),
            Provider(name="Ollama", kind="openai_compatible", base_url="http://127.0.0.1:11434/v1", model="q"),
        ], active="DeepSeek")
        self.config.path = base / "chat" / "providers.json"
        self.config.save()
        self.keys = MemoryKeyStore()
        self.keys.set("DeepSeek", "sk-СЕКРЕТ")
        self.store = BackupStore(base / "backups", trash=lambda p: p.unlink())
        self.begin = lambda title: self.store.begin("agent", title)

    def test_remove_with_key(self):
        from mkga.ai import accounts
        from mkga.ai.config import Config

        before = self.config.path.read_text(encoding="utf-8")
        session = accounts.remove_provider(self.config, "DeepSeek", self.keys, self.begin)
        self.assertIsNone(self.keys.get("DeepSeek"))
        self.assertIsNone(self.config.get("DeepSeek"))
        self.assertEqual(self.config.active, "Ollama")
        saved = Config().load(self.config.path)
        self.assertEqual([p.name for p in saved.providers], ["Ollama"])
        self.assertEqual(saved.active, "Ollama")
        self.assertNotIn("СЕКРЕТ", self.config.path.read_text(encoding="utf-8"))
        self.assertTrue(self.store.undo(session.info.id).ok)                   # файл возвращается из журнала
        self.assertEqual(self.config.path.read_text(encoding="utf-8"), before)

    def test_key_delete_failure_rolls_back_file(self):
        from mkga.ai import accounts
        from mkga.ai.credentials import KeyStoreError

        before = self.config.path.read_text(encoding="utf-8")

        def broken(name):
            raise KeyStoreError("Диспетчер учётных данных недоступен")

        self.keys.delete = broken
        with self.assertRaises(KeyStoreError):
            accounts.remove_provider(self.config, "DeepSeek", self.keys, self.begin)
        self.assertEqual(self.config.path.read_text(encoding="utf-8"), before)
        self.assertIsNotNone(self.config.get("DeepSeek"))

    def test_local_without_key(self):
        from mkga.ai import accounts

        accounts.remove_provider(self.config, "Ollama", self.keys, self.begin)
        self.assertEqual([p.name for p in self.config.providers], ["DeepSeek"])
        self.assertEqual(self.keys.get("DeepSeek"), "sk-СЕКРЕТ")              # чужой ключ цел
        with self.assertRaises(KeyError):
            accounts.remove_provider(self.config, "Нет такого", self.keys, self.begin)


if __name__ == "__main__":
    unittest.main()
