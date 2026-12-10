"""Тесты окна ИИ-агента (мод agent): переписка, инструменты, раскладка, провайдеры, ключи."""

from __future__ import annotations

import gc
import sys
import tempfile
import time
import tkinter as tk
import unittest
from pathlib import Path

MOD_DIR = Path(__file__).resolve().parent.parent / "mods" / "agent"
if str(MOD_DIR) not in sys.path:
    sys.path.insert(0, str(MOD_DIR))

from tests.test_ui import display_available  # noqa: E402

from mkga.ai import chat as chat_mod  # noqa: E402
from mkga.ai.config import Config, Provider  # noqa: E402
from mkga.ai.credentials import MemoryKeyStore  # noqa: E402
from mkga.ai.history import HistoryStore  # noqa: E402
from mkga.ai.messages import ProviderError, Reply, ToolCall, Usage  # noqa: E402
from mkga.mcp.tools import ToolResult  # noqa: E402
from mkga.runner import ModContext  # noqa: E402
from mkga.ui.theme import LIGHT  # noqa: E402

from mkga_agent.clients_ui import ClientsDialog  # noqa: E402
from mkga_agent.providers_ui import ProvidersDialog  # noqa: E402
from mkga_agent.ui import AgentWindow  # noqa: E402

KEY = "sk-test-СЕКРЕТ-7f3a9c"


class FakeTool:
    """Минимальное описание инструмента для `mkga.ai.messages.tool_specs`."""

    name = "echo"
    description = "Пробный инструмент"
    input_schema = {"type": "object", "properties": {}}


class FakeClient:
    """Клиент провайдера: отдаёт заранее подготовленные ответы."""

    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = []

    def chat(self, messages, *, system, tools, model=None, max_tokens=4096,
             on_text=None, cancel=None):
        self.calls.append(messages)
        reply = self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]
        if on_text is not None and reply.text:
            on_text(reply.text)
        return reply

    def account(self):
        return None

    def list_models(self):
        return []


class SlowClient:
    """Отвечает очень долго, чтобы проверить кнопку «Стоп»."""

    def chat(self, messages, *, system, tools, model=None, max_tokens=4096,
             on_text=None, cancel=None):
        for _ in range(2000):
            if cancel is not None and cancel.is_set():
                raise ProviderError("Остановлено", kind="cancelled")
            time.sleep(0.005)
        return Reply(text="поздно")

    def account(self):
        return None

    def list_models(self):
        return []


@unittest.skipUnless(display_available(), "нужен дисплей для tkinter")
class AgentWindowTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.config = Config(
            providers=[Provider(name="Тест", kind="openai_compatible",
                                base_url="http://127.0.0.1:9", model="m1", models=["m1"],
                                show_usage=True)],
            active="Тест")
        self.config.path = self.base / "providers.json"
        self.config.save()
        self.history = HistoryStore(self.base / "conversations")
        self.keys = MemoryKeyStore()
        self.keys.set("Тест", KEY)
        self.window = None
        self.original_call_tool = getattr(chat_mod, "call_tool", None)
        chat_mod.call_tool = self._call_tool

    def tearDown(self) -> None:
        if self.window is not None:
            try:
                self.window.close()
            except Exception:  # noqa: BLE001 - окно могло уже закрыться
                pass
            self.window = None
        if self.original_call_tool is not None:
            chat_mod.call_tool = self.original_call_tool
        gc.collect()
        self.tmp.cleanup()

    @staticmethod
    def _call_tool(env, tools, name, arguments):
        return ToolResult(content=[{"type": "text", "text": "эхо: ок"}], is_error=False)

    # ------------------------------------------------------------------ вспомогательное

    def _make(self, replies, tools=None):
        client = FakeClient(replies)
        self.ctx = ModContext(mod_dir=self.base, data_dir=self.base / "data",
                              mod_id="agent", connect=lambda: None)
        self.window = AgentWindow(
            self.ctx, palette=LIGHT, config=self.config, history=self.history,
            keys=self.keys, client_factory=lambda provider, key: client,
            tools=[] if tools is None else tools, auto_kompas=False)
        self.assertIs(self.window.client_factory("Тест", None), client)
        return self.window

    def _pump(self, seconds: float = 5.0, until=None) -> bool:
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            try:
                self.window.root.update()
            except tk.TclError:
                return bool(until()) if until is not None else True
            if until is not None and until():
                return True
            time.sleep(0.01)
        return bool(until()) if until is not None else True

    def _send(self, text: str) -> None:
        self.window.input.delete("1.0", "end")
        self.window.input.insert("1.0", text)
        self.window._on_send()

    # ------------------------------------------------------------------ тесты

    def test_window_opens(self) -> None:
        window = self._make([Reply(text="привет")])
        window.root.update()
        self.assertTrue(window.root.winfo_exists())
        self.assertEqual(window.send_btn.cget("text"), "Отправить")

    def test_send_returns_text_and_saves(self) -> None:
        window = self._make([Reply(text="Ответ модели", usage=Usage(input_tokens=12,
                                                                    output_tokens=3))])
        self._send("Привет")
        self.assertTrue(self._pump(6, lambda: not window._running), "агент не завершился")
        transcript = window.text.get("1.0", "end")
        self.assertIn("Привет", transcript)
        self.assertIn("Ответ модели", transcript)
        items = self.history.list()
        self.assertEqual(len(items), 1)
        saved = self.history.load(items[0].id)
        text = "".join(block.get("text", "") for message in saved.messages
                       for block in message.get("content", [])
                       if isinstance(block, dict) and block.get("type") == "text")
        self.assertIn("Ответ модели", text)
        self.assertEqual(saved.last_input_tokens, 12)

    def test_tool_call_line(self) -> None:
        replies = [
            Reply(text="", tool_calls=[ToolCall(id="c1", name="echo", arguments={"x": 1})],
                  stop_reason="tool_use", usage=Usage(input_tokens=10, output_tokens=2)),
            Reply(text="Готово"),
        ]
        window = self._make(replies, tools=[FakeTool()])
        self._send("сделай")
        self.assertTrue(self._pump(8, lambda: not window._running), "агент не завершился")
        transcript = window.text.get("1.0", "end")
        self.assertIn("echo", transcript)
        self.assertIn("✓", transcript)
        self.assertIn("Готово", transcript)

    def test_layout_switch(self) -> None:
        window = self._make([Reply(text="x")])
        window.root.update()
        window.root.geometry(f"{window.theme.px(420)}x{window.theme.px(600)}")
        window.root.update()
        self.assertTrue(self._pump(3, lambda: not window.sidebar.winfo_ismapped()),
                        "боковая панель не скрылась")
        self.assertFalse(bool(window.sidebar.winfo_ismapped()))

        window._apply_layout(window.theme.px(1300))
        window.root.update_idletasks()
        self.assertTrue(bool(window.sidebar.winfo_ismapped()), "боковая панель не показана")
        self.assertTrue(bool(window.info.winfo_ismapped()), "панель расхода не показана")

    def test_stop_sets_cancel(self) -> None:
        window = self._make([Reply(text="x")])
        window.client_factory = lambda provider, key: SlowClient()
        self._send("долго")
        self.assertTrue(self._pump(3, lambda: window._running), "агент не запустился")
        window._on_send()   # кнопка «Стоп»
        self.assertTrue(window._cancel.is_set())
        self.assertTrue(self._pump(6, lambda: not window._running), "агент не остановился")

    def test_providers_dialog_opens(self) -> None:
        window = self._make([Reply(text="x")])
        window.root.update()
        dialog = ProvidersDialog(window)
        try:
            window.root.update()
            self.assertTrue(dialog.winfo_exists())
            self.assertIn("Тест", dialog.tree.get_children(""))
            self.assertEqual(dialog.key_var.get(), "")
        finally:
            dialog.destroy()
            window.root.update()

    def test_providers_wizard_key_first(self) -> None:
        """Новое подключение: без ключа список моделей не запрашивается, после проверки ключа
        модели и окно контекста заполняются, «Сохранить» кладёт ключ в хранилище."""
        from mkga.ai.providers import ModelInfo

        class ListClient:
            def list_models(self):
                return [ModelInfo("m-small", 64000), ModelInfo("m-big", 128000)]

        window = self._make([Reply(text="x")])
        calls = []
        window.client_factory = lambda provider, key: calls.append(key) or ListClient()
        dialog = ProvidersDialog(window)
        try:
            dialog._add_preset("deepseek")
            window.root.update()
            self.assertTrue(dialog.form_page.winfo_ismapped())
            self.assertTrue(dialog._draft)
            self.assertIsNone(self.config_get(window, "DeepSeek"), "черновик не сохраняется сам")
            dialog.model_var.set("")
            dialog._check()
            self.assertEqual(calls, [], "без ключа сеть не трогаем")
            self.assertIn("ключ", dialog.status_label.cget("text").lower())
            dialog.key_var.set("sk-new")
            dialog._check()
            self.assertTrue(self._pump(3, lambda: "m-small" in dialog._models), "модели не загрузились")
            self.assertEqual(calls, ["sk-new"])
            self.assertEqual(dialog.model_var.get(), "m-small")
            self.assertEqual(dialog.ctx_var.get(), "64000")
            self.assertTrue(dialog._save())
            self.assertEqual(window.keys.get("DeepSeek"), "sk-new")
            self.assertIsNotNone(self.config_get(window, "DeepSeek"))
            self.assertEqual(dialog.key_var.get(), "")
        finally:
            dialog.destroy()
            window.root.update()

    def test_providers_wizard_local_has_no_key(self) -> None:
        window = self._make([Reply(text="x")])
        dialog = ProvidersDialog(window)
        try:
            dialog._add_preset("ollama")
            window.root.update()
            self.assertFalse(dialog.key_row.winfo_ismapped())
            self.assertEqual(dialog.check_btn.cget("text"), "Проверить подключение")
        finally:
            dialog.destroy()
            window.root.update()

    def test_clients_dialog_connects_claude_code(self) -> None:
        """«По подписке»: кнопка «Подключить» пишет сервер mkga в ~/.claude.json через сессию отката."""
        import json
        from unittest import mock

        from mkga.core.safe_io import BackupStore
        from mkga.mcp import client_install

        home = self.base / "home"
        home.mkdir()
        (home / ".claude.json").write_text('{"keep": 1}', encoding="utf-8")
        env = {"USERPROFILE": str(home), "HOME": str(home), "LOCALAPPDATA": str(self.base / "L"),
               "APPDATA": str(self.base / "R")}
        store = BackupStore(self.base / "store", trash=lambda p: p.unlink())
        real = client_install.connect
        window = self._make([Reply(text="x")])
        with mock.patch.dict("os.environ", env), \
                mock.patch.object(client_install, "connect",
                                  lambda cid, read_only=False: real(cid, read_only, store=store)):
            dialog = ClientsDialog(window)
            try:
                window.root.update()
                self.assertEqual(str(dialog.rows["claude-code"]["connect"].cget("text")), "Подключить")
                dialog.connect("claude-code")
                data = json.loads((home / ".claude.json").read_text(encoding="utf-8"))
                self.assertEqual(data["keep"], 1)
                self.assertIn("mkga", data["mcpServers"])
                self.assertEqual(str(dialog.rows["claude-code"]["connect"].cget("text")), "Обновить")
            finally:
                dialog.destroy()
                window.root.update()

    # ------------------------------------------------------------------ Claude Code / Codex по ACP

    def _acp_window(self, scenario: str):
        """Окно с выбранным «Claude Code · подписка», агент — тестовый `tests/fake_acp_agent.py`."""
        import functools
        from unittest import mock

        from mkga.ai import acp

        patcher = mock.patch.dict("os.environ", {"MKGA_HOME": str(self.base / "home")})
        patcher.start()
        self.addCleanup(patcher.stop)
        window = self._make([Reply(text="x")])
        fake = Path(__file__).resolve().parent / "fake_acp_agent.py"
        window.acp.session_factory = functools.partial(
            acp.AcpSession, command=[sys.executable, str(fake), scenario])
        window.acp.mcp_server = {}
        spec = acp.agent_spec("claude-code")
        window.select_acp(spec)
        self.assertEqual(window._model_var.get(), "Claude Code · подписка")
        return window

    def test_acp_agent_asks_permission_in_transcript(self) -> None:
        window = self._acp_window("permission")
        self._send("запиши файл")
        self.assertTrue(self._pump(10, lambda: window.acp._cards), "нет карточки разрешения")
        card = window.acp._cards[0]
        self.assertIn("Запись файла", card.label.cget("text"))
        self.assertEqual([b.cget("text") for b in card.buttons], ["Разрешить", "Отклонить"])
        card.buttons[0].invoke()
        self.assertTrue(self._pump(10, lambda: not window._running), "ход агента не завершился")
        transcript = window.text.get("1.0", "end")
        self.assertIn("записано", transcript)
        self.assertTrue(card.done)
        saved = self.history.load(self.history.list()[0].id)
        self.assertEqual(saved.provider, "acp:claude-code")

    def test_acp_agent_missing_shows_install_command(self) -> None:
        from unittest import mock

        from mkga.ai import acp

        window = self._acp_window("basic")
        window.acp.session_factory = acp.AcpSession          # настоящий поиск адаптера
        with mock.patch.object(acp, "resolve_command", lambda spec, **kw: None):
            self._send("привет")
            self.assertTrue(self._pump(10, lambda: not window._running), "ход не завершился")
        transcript_cards = [w for w in window.text.window_names()]
        self.assertTrue(transcript_cards, "нет карточки установки")
        self.assertIn("адаптер не установлен", window._status_var.get())

    def test_acp_agent_answers_and_keeps_context_process(self) -> None:
        window = self._acp_window("basic")
        self._send("Как дела")
        self.assertTrue(self._pump(10, lambda: not window._running), "ход не завершился")
        transcript = window.text.get("1.0", "end")
        self.assertIn("Привет: Как дела", transcript)
        self.assertIn("План (", transcript)
        first = window.acp._session
        self.assertTrue(first is not None and first.alive)
        self._send("Ещё")
        self.assertTrue(self._pump(10, lambda: not window._running), "второй ход не завершился")
        self.assertIs(window.acp._session, first)              # тот же процесс: контекст у агента
        window.new_conversation()
        self.assertIsNone(window.acp._session)
        self.assertFalse(first.alive)

    # ------------------------------------------------------------------ «Подключить ИИ»

    def _npm_layout(self) -> Path:
        """Папка как после `npm install -g @agentclientprotocol/claude-agent-acp` (обёртка .cmd и пакет)."""
        npm = self.base / "npm"
        package = npm / "node_modules" / "@agentclientprotocol" / "claude-agent-acp"
        (package / "dist").mkdir(parents=True)
        (package / "dist" / "index.js").write_text("// агент", encoding="utf-8")
        (package / "package.json").write_text('{"bin": {"claude-agent-acp": "dist/index.js"}}', encoding="utf-8")
        (npm / "claude-agent-acp.cmd").write_text("@echo off", encoding="utf-8")
        return npm

    def test_connect_dialog_one_entry_for_everything(self) -> None:
        from mkga_agent.connect_ui import ConnectDialog
        from mkga_agent.ui import CONNECT_LABEL

        window = self._make([Reply(text="x")])
        self.assertIn(CONNECT_LABEL, window.model_box.cget("values"))
        self.assertFalse(hasattr(window, "providers_btn") or hasattr(window, "clients_btn"))
        dialog = ConnectDialog(window, which=lambda name: None)
        try:
            window.root.update()
            self.assertEqual(set(dialog.tiles), {"claude-code", "codex", "antigravity", "keys"})
            dialog.tiles["claude-code"].command()
            window.root.update()
            # нет Node.js: первый шаг предлагает скачать, остальное недоступно
            self.assertEqual(str(dialog.rows["node"]["button"].cget("text")), "Скачать Node.js")
            self.assertIn("disabled", dialog.start_btn.state())
            opened = []
            dialog.opener = opened.append
            dialog.download_node()
            self.assertTrue(opened and "nodejs.org" in opened[0])
        finally:
            dialog.close()
            window.root.update()

    def test_connect_dialog_subscription_steps_and_start(self) -> None:
        import functools
        from unittest import mock

        from mkga.ai import acp
        from mkga_agent.connect_ui import ConnectDialog

        patcher = mock.patch.dict("os.environ", {"MKGA_HOME": str(self.base / "home")})
        patcher.start()
        self.addCleanup(patcher.stop)
        npm = self._npm_layout()
        tools = {"node": sys.executable, "claude-agent-acp": str(npm / "claude-agent-acp.cmd")}
        launched = []
        fake = Path(__file__).resolve().parent / "fake_acp_agent.py"
        window = self._make([Reply(text="x")])
        dialog = ConnectDialog(window, "claude-code", which=tools.get,
                               launcher=lambda *a, **k: launched.append(a[0]),
                               session_factory=functools.partial(acp.AcpSession,
                                                                 command=[sys.executable, str(fake), "auth"]))
        try:
            window.root.update()
            self.assertEqual(str(dialog.rows["node"]["mark"].cget("text")), "✓")
            self.assertEqual(str(dialog.rows["adapter"]["mark"].cget("text")), "✓")
            self.assertNotIn("disabled", dialog.start_btn.state())
            # вход: агент просит войти -> «Войти» (способ агента) -> вход есть
            dialog.check_login()
            self.assertTrue(self._pump(10, lambda: dialog._login_state == "need"), dialog._login_state)
            self.assertEqual(str(dialog.rows["login"]["button"].cget("text")), "Войти")
            dialog.login()
            self.assertTrue(self._pump(10, lambda: dialog._login_state == "ok"), dialog._login_state)
            self.assertEqual(str(dialog.rows["login"]["mark"].cget("text")), "✓")
            dialog.start()
            window.root.update()
            self.assertEqual(window._acp_spec.id, "claude-code")
            self.assertEqual(window._model_var.get(), "Claude Code · подписка")
        finally:
            try:
                dialog.close()
            except tk.TclError:
                pass
            window.root.update()

    def test_connect_dialog_install_opens_console(self) -> None:
        import os as os_module

        from mkga_agent.connect_ui import ConnectDialog

        launched = []
        window = self._make([Reply(text="x")])
        dialog = ConnectDialog(window, "codex", which={"node": sys.executable}.get,
                               launcher=lambda *a, **k: launched.append(a[0]))
        try:
            window.root.update()
            self.assertEqual(str(dialog.rows["adapter"]["button"].cget("text")), "Установить")
            dialog.install()
            if os_module.name == "nt":
                self.assertEqual(launched, [["cmd", "/k", "npm install -g @agentclientprotocol/codex-acp"]])
        finally:
            dialog.close()
            window.root.update()

    # ------------------------------------------------------------------ A14: разрешения агента

    def _card_texts(self, window) -> list[str]:
        """Тексты всех карточек в переписке (подписи внутри встроенных окон)."""
        texts = []

        def walk(widget):
            for child in widget.winfo_children():
                if isinstance(child, tk.Label):
                    texts.append(str(child.cget("text")))
                walk(child)

        walk(window.text)
        return texts

    def _buttons(self, window, caption: str) -> list:
        from tkinter import ttk

        found = []

        def walk(widget):
            for child in widget.winfo_children():
                if isinstance(child, ttk.Button) and str(child.cget("text")) == caption:
                    found.append(child)
                walk(child)

        walk(window.text)
        return found

    def test_permission_intro_once_and_read_only_preset(self) -> None:
        import json

        from mkga.ai import accounts
        from mkga_agent import account_ui

        window = self._acp_window("permission")
        self._send("запиши файл")
        self.assertTrue(self._pump(10, lambda: window.acp._cards), "нет карточки разрешения")
        intro = [t for t in self._card_texts(window) if t.startswith("Агент спрашивает перед каждым")]
        self.assertEqual(len(intro), 1, "нет пояснения над первой карточкой")
        self.assertIn("Запись файлов MKGA всё равно подтверждает", intro[0])
        # набор «чтение КОМПАС всегда»: правила в .claude/settings.local.json рабочей папки, через сессию
        preset = self._buttons(window, account_ui.READ_ONLY_LABEL)
        self.assertEqual(len(preset), 1)
        preset[0].invoke()
        path = account_ui.permissions_file(window._acp_spec)
        data = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(data["permissions"]["allow"],
                             accounts.read_only_rules(account_ui.work_dir(window._acp_spec)))
        self.assertTrue(any("Разрешить ИИ-агенту чтение" in info.title for info in window.ctx.store().sessions()))
        window.acp._cards[0].buttons[0].invoke()
        self.assertTrue(self._pump(10, lambda: not window._running), "ход агента не завершился")
        # второй вопрос в том же разговоре: пояснения второй раз нет
        self._send("ещё запиши")
        self.assertTrue(self._pump(10, lambda: len(window.acp._cards) >= 1 and not window.acp._cards[-1].done),
                        "нет второй карточки")
        intro = [t for t in self._card_texts(window) if t.startswith("Агент спрашивает перед каждым")]
        self.assertEqual(len(intro), 1)
        window.acp._cards[-1].buttons[-1].invoke()
        self.assertTrue(self._pump(10, lambda: not window._running))

    def test_reset_permissions_and_undo(self) -> None:
        import json

        from mkga_agent import account_ui

        window = self._acp_window("basic")
        path = account_ui.permissions_file(window._acp_spec)
        path.parent.mkdir(parents=True, exist_ok=True)
        original = json.dumps({"permissions": {"allow": ["mcp__mkga__kompas_status", "Bash(dir)"]}, "model": "x"})
        path.write_text(original, encoding="utf-8")
        asked = []
        result = account_ui.reset_permissions(window, confirm=lambda text: asked.append(text) or True)
        self.assertEqual(result, "Разрешения агента сброшены")
        self.assertIn("Claude Code: 2", asked[0])
        self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {"model": "x"})
        self.assertIsNone(window.acp._session)                 # агент перечитает правила при следующем сообщении
        undo = self._buttons(window, "Вернуть как было")
        self.assertEqual(len(undo), 1)
        undo[0].invoke()
        self.assertEqual(path.read_text(encoding="utf-8"), original)
        # отказ человека: ничего не меняется
        self.assertEqual(account_ui.reset_permissions(window, confirm=lambda text: False), "")
        self.assertEqual(path.read_text(encoding="utf-8"), original)
        # нечего сбрасывать
        path.unlink()
        self.assertIn("нет", account_ui.reset_permissions(window, confirm=lambda text: True))

    def test_connect_subscription_page_explains_permissions(self) -> None:
        from unittest import mock

        from mkga_agent import account_ui
        from mkga_agent.connect_ui import ConnectDialog

        patcher = mock.patch.dict("os.environ", {"MKGA_HOME": str(self.base / "home")})
        patcher.start()
        self.addCleanup(patcher.stop)
        window = self._make([Reply(text="x")])
        dialog = ConnectDialog(window, "claude-code", which=lambda name: None)
        try:
            window.root.update()
            self.assertEqual(str(dialog.permission_note.cget("text")), account_ui.PERMISSION_NOTE)
            self.assertIsNotNone(dialog.read_only_btn)
            dialog.allow_read_only(confirm=lambda text: "Создание и запись" in text)
            self.assertIn("разрешено всегда", str(dialog.message.cget("text")))
            path = account_ui.permissions_file(dialog.spec)
            self.assertTrue(path.is_file())
            dialog.show_subscription("codex")                    # у Codex файла правил MKGA не знает: кнопки нет
            window.root.update()
            self.assertIsNone(dialog.read_only_btn)
        finally:
            dialog.close()
            window.root.update()

    # ------------------------------------------------------------------ A15: отключить, удалить ключ, выйти

    def test_disconnect_provider_removes_key_and_model(self) -> None:
        import json
        from unittest import mock

        from mkga_agent.connect_ui import ConnectDialog

        patcher = mock.patch.dict("os.environ", {"MKGA_HOME": str(self.base / "home")})
        patcher.start()
        self.addCleanup(patcher.stop)
        window = self._make([Reply(text="ответ")])
        self._send("привет")
        self.assertTrue(self._pump(6, lambda: not window._running))
        conversations = len(self.history.list())
        self.assertIn("Тест · m1", window.model_box.cget("values"))
        dialog = ConnectDialog(window, which=lambda name: None)
        try:
            window.root.update()
            self.assertIn(("provider", "Тест"), dialog.disconnect_btns)
            dialog.disconnect_btns[("provider", "Тест")].invoke()
            window.root.update()
            self.assertEqual(str(dialog.action_btns["remove"].cget("text")), "Удалить ключ")
            dialog.action_btns["remove"].invoke()
            window.root.update()
            self.assertIsNone(self.keys.get("Тест"))
            self.assertIsNone(window.config.get("Тест"))
            saved = json.loads((self.base / "providers.json").read_text(encoding="utf-8"))
            self.assertEqual(saved["providers"], [])
            self.assertNotIn("Тест · m1", window.model_box.cget("values"))
            self.assertEqual(len(self.history.list()), conversations)          # диалоги остались
            self.assertIn("ключ удалён", str(dialog.message.cget("text")))
            self.assertTrue(any("Удалить подключение ИИ" in info.title for info in window.ctx.store().sessions()))
        finally:
            dialog.close()
            window.root.update()

    def test_disconnect_subscription_logout_closes_conversation(self) -> None:
        import functools

        from mkga.ai import acp
        from mkga_agent.connect_ui import ConnectDialog

        window = self._acp_window("basic")
        self._send("Как дела")
        self.assertTrue(self._pump(10, lambda: not window._running))
        first = window.acp._session
        self.assertTrue(first is not None and first.alive)
        npm = self._npm_layout()
        tools = {"node": sys.executable, "claude-agent-acp": str(npm / "claude-agent-acp.cmd")}
        fake = Path(__file__).resolve().parent / "fake_acp_agent.py"
        dialog = ConnectDialog(window, which=tools.get,
                               session_factory=functools.partial(acp.AcpSession,
                                                                 command=[sys.executable, str(fake), "logout"]))
        try:
            window.root.update()
            self.assertIn(("acp", "claude-code"), dialog.disconnect_btns)
            dialog.show_disconnect("acp", "claude-code")
            window.root.update()
            self.assertEqual(set(dialog.action_btns), {"logout", "forget", "copy"})
            dialog.action_btns["copy"].invoke()
            self.assertEqual(window.root.clipboard_get(), "npm uninstall -g @agentclientprotocol/claude-agent-acp")
            dialog.logout()
            self.assertTrue(self._pump(10, lambda: getattr(dialog, "logout_result", None) is not None))
            self.assertEqual(dialog.logout_result.status, "done", dialog.logout_result.text)
            self.assertIsNone(window.acp._session)              # разговор с агентом закрыт
            self.assertFalse(first.alive)
            self.assertTrue(self._buttons(window, "Подключить ИИ"), "окно не предлагает «Подключить ИИ»")
        finally:
            dialog.close()
            window.root.update()

    def test_forget_agent_hides_it_until_connected_again(self) -> None:
        from unittest import mock

        from mkga.ai import acp
        from mkga_agent.connect_ui import ConnectDialog, connected_items

        window = self._acp_window("basic")
        spec = acp.agent_spec("claude-code")
        with mock.patch.object(acp, "resolve_command", lambda s, **kw: ["agent"]):
            dialog = ConnectDialog(window, which=lambda name: None)
            try:
                window.root.update()
                dialog.show_disconnect("acp", "claude-code")
                dialog.action_btns["forget"].invoke()
                window.root.update()
                self.assertIsNone(window._acp_spec)
                self.assertNotIn("Claude Code · подписка", window.model_box.cget("values"))
                self.assertIn("Codex · подписка", window.model_box.cget("values"))
                self.assertNotIn("claude-code", [i for _k, i, _l in connected_items(window, lambda n: None)])
            finally:
                dialog.close()
                window.root.update()
            window.select_acp(spec)                               # снова через «Подключить ИИ»
            window._refresh_models()
            self.assertIn("Claude Code · подписка", window.model_box.cget("values"))

    @staticmethod
    def config_get(window, name):
        return window.config.get(name)

    def test_key_never_leaks(self) -> None:
        window = self._make([Reply(text="ответ")])
        self._send("привет")
        self.assertTrue(self._pump(6, lambda: not window._running), "агент не завершился")
        self.assertNotIn(KEY, window.text.get("1.0", "end"))
        self.assertNotIn(KEY, (self.base / "providers.json").read_text(encoding="utf-8"))
        for path in (self.base / "conversations").glob("*.json"):
            self.assertNotIn(KEY, path.read_text(encoding="utf-8"))

    # ------------------------------------------------------------------ вложения (A17)

    def _png_file(self, name: str = "чертёж.png") -> Path:
        from mkga.ai.attachments import encode_png

        path = self.base / name
        path.write_bytes(encode_png(4, 3, (b"\x00" + b"\x10\x20\x30" * 4) * 3))
        return path

    def test_attach_and_send_image_to_model(self) -> None:
        window = self._make([Reply(text="Вижу чертёж")])
        asked = []
        window._confirm_attachments = lambda lines: asked.append(lines) or True
        path = self._png_file()
        original = path.read_bytes()
        self.assertEqual(window.attachments.add_paths([path]), 1)
        window.root.update()
        self.assertEqual(len(window.attachments.tiles), 1)
        self.assertTrue(window.attachments.frame.winfo_ismapped())
        self.assertEqual(str(window.send_btn.cget("state")), "normal")       # можно отправить без текста
        self._send("построй по чертежу")
        self.assertTrue(self._pump(6, lambda: not window._running), "агент не завершился")
        self.assertEqual(len(asked), 1)                     # модель m1 неизвестна: человек предупреждён
        self.assertIn("Неизвестно", asked[0][0])
        client = window.client_factory("Тест", None)
        sent = client.calls[0][-1]["content"]
        self.assertIn("image", [b["type"] for b in sent])
        self.assertEqual(window.attachments.items, [])
        self.assertFalse(window.attachments.frame.winfo_ismapped())
        transcript = window.text.get("1.0", "end")
        self.assertIn("Вложение: чертёж.png", transcript)
        saved = self.history.load(self.history.list()[0].id)
        block = [b for b in saved.messages[0]["content"] if b.get("type") == "attachment"][0]
        copy = self.history.attachment_path(block["file"])
        self.assertTrue(copy.is_file())
        self.assertEqual(copy.parent.parent, self.base / "conversations")
        self.assertEqual(path.read_bytes(), original)       # файл человека только прочитан
        window.new_conversation()
        window.open_conversation(saved.id)
        self.assertIn("Вложение: чертёж.png", window.text.get("1.0", "end"))

    def test_attach_cross_removes_and_bad_file_explained(self) -> None:
        window = self._make([Reply(text="x")])
        window.attachments.add_paths([self._png_file("a.png"), self._png_file("b.png")])
        window.root.update()
        window.attachments.tiles[0].close_button.invoke()
        window.root.update()
        self.assertEqual([a.name for a in window.attachments.items], ["b.png"])
        kompas = self.base / "деталь.m3d"
        kompas.write_bytes(b"\x00\x01kompas")
        self.assertEqual(window.attachments.add_paths([kompas]), 0)
        self.assertIn("файл КОМПАС", window.text.get("1.0", "end"))

    def test_text_only_model_warns_before_sending(self) -> None:
        self.config.providers[0].model = "deepseek-chat"
        self.config.providers[0].models = ["deepseek-chat"]
        window = self._make([Reply(text="x")])
        asked = []
        window._confirm_attachments = lambda lines: asked.append(lines) or False
        window.attachments.add_paths([self._png_file()])
        self._send("смотри")
        window.root.update()
        self.assertEqual(len(asked), 1)
        self.assertIn("не принимает картинки", asked[0][0])
        self.assertFalse(window._running)
        self.assertEqual(window.client_factory("Тест", None).calls, [])
        self.assertEqual(len(window.attachments.items), 1)          # отмена: вложения остались
        self.assertEqual(self.history.list(), [])

    def test_ctrl_v_without_windows_pastes_text(self) -> None:
        from types import SimpleNamespace

        window = self._make([Reply(text="x")])
        event = SimpleNamespace(keysym="v", keycode=55)
        if sys.platform != "win32":
            self.assertIsNone(window.attachments.on_ctrl_key(event))
            self.assertFalse(window.attachments.paste())
            self.assertFalse(window.attachments.enable_drop())

    def test_acp_agent_gets_image_block(self) -> None:
        window = self._acp_window("media")
        window.attachments.add_paths([self._png_file()])
        self._send("построй")
        self.assertTrue(self._pump(10, lambda: not window._running), "ход не завершился")
        transcript = window.text.get("1.0", "end")
        self.assertIn("блоки: text,image", transcript)
        self.assertIn("Вложение: чертёж.png", transcript)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
