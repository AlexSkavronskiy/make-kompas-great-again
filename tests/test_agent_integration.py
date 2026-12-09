"""Интеграция A20-A23 в окне «ИИ-агент»: картинки, уведомления, разрешения, карточка модели."""

from __future__ import annotations

import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
MOD_DIR = ROOT / "mods" / "agent"
if str(MOD_DIR) not in sys.path:
    sys.path.insert(0, str(MOD_DIR))

from mkga.ai import permission_policy
from mkga.ai.acp import AcpSession, ToolInfo, agent_spec
from mkga.mcp.tools import DATA_MARKER
from tests.test_acp_images import PNG_B64
from tests.test_ui import display_available


class AcpImageIntegrationTests(unittest.TestCase):
    """A20: картинки из tool_call/tool_call_update попадают в сообщение ровно один раз."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)

    def test_tool_call_and_update_do_not_duplicate_images(self) -> None:
        session = AcpSession(agent_spec("claude-code"), cwd=self._tmp.name)
        events: list[dict] = []
        session._on_event = events.append
        content = [
            {"type": "content", "content": {"type": "text", "text": "готово"}},
            {"type": "content", "content": {"type": "image", "data": PNG_B64,
                                               "mimeType": "image/png", "name": "part.png"}},
        ]
        session._tool_call({"toolCallId": "t1", "title": "part_image", "status": "completed",
                            "content": content})
        session._tool_call_update({"toolCallId": "t1", "title": "part_image", "status": "completed",
                                   "content": content})

        results = [event for event in events if event.get("type") == "tool_result"]
        self.assertEqual(len(results), 1)
        message = results[0]["message"]
        images = [block for block in message["content"] if block.get("type") == "image"]
        self.assertEqual(len(images), 1)
        self.assertEqual(images[0]["name"], "part.png")
        self.assertEqual(len(session._turn_messages), 1)


class PermissionAutoDecisionTests(unittest.TestCase):
    """A22: безопасные инструменты MKGA разрешаются без карточки, но со строкой в переписке."""

    OPTIONS = [
        {"optionId": "once", "name": "Разрешить", "kind": "allow_once"},
        {"optionId": "no", "name": "Нет", "kind": "reject_once"},
    ]

    class Window:
        def __init__(self) -> None:
            self.posts: list[tuple] = []

        def post(self, *args) -> None:
            self.posts.append(args)

    def test_auto_decision_posts_note_and_no_permission_card(self) -> None:
        from mkga_agent.acp_ui import AcpBridge

        window = self.Window()
        bridge = AcpBridge(window)
        tool = ToolInfo("t1", "mcp__mkga__kompas_status", "read", {})
        answer = bridge._ask_permission(tool, self.OPTIONS, threading.Event())
        self.assertEqual(answer, "once")
        kinds = [item[0] for item in window.posts]
        self.assertNotIn("acp_permission", kinds)
        self.assertIn(("acp_note", "Разрешено автоматически: mcp__mkga__kompas_status"),
                      window.posts)

    def test_write_tool_still_waits_for_card(self) -> None:
        from mkga_agent.acp_ui import AcpBridge

        bridge = AcpBridge(self.Window())
        tool = ToolInfo("t2", "mcp__mkga__recipe_create", "edit", {})
        self.assertIsNone(permission_policy.auto_decision(tool, self.OPTIONS, set()))


@unittest.skipUnless(display_available(), "нужен дисплей для tkinter")
class AgentWindowIntegrationTests(unittest.TestCase):
    def setUp(self) -> None:
        import tkinter as tk

        self.tk = tk
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)
        from mkga.ai.config import Config, Provider
        from mkga.ai.credentials import MemoryKeyStore
        from mkga.ai.history import HistoryStore
        from mkga.runner import ModContext
        from mkga.ui.theme import LIGHT
        from mkga_agent.ui import AgentWindow

        self.config = Config(
            providers=[Provider(name="Тест", kind="openai_compatible",
                                base_url="http://127.0.0.1:9", model="m1", models=["m1"])],
            active="Тест")
        self.config.path = self.base / "providers.json"
        self.config.save()
        self.ctx = ModContext(mod_dir=self.base, data_dir=self.base / "data",
                              mod_id="agent", connect=lambda: None)
        self.window = AgentWindow(
            self.ctx, palette=LIGHT, config=self.config,
            history=HistoryStore(self.base / "conversations"),
            keys=MemoryKeyStore(), tools=[], auto_kompas=False)
        self.window.root.update()

    def tearDown(self) -> None:
        try:
            self.window.close()
        except Exception:  # noqa: BLE001 - окно могло уже закрыться
            pass
        self.window = None
        self._tmp.cleanup()

    # ------------------------------------------------------------------ A21

    def test_permission_notifies_when_window_inactive(self) -> None:
        notifications: list[tuple] = []

        class FakeNotifier:
            def __init__(self) -> None:
                self.sound = False

            def is_active(self) -> bool:
                return False

            def notify(self, *args) -> None:
                notifications.append(args)

            def close(self) -> None:
                pass

        self.window.notifier = FakeNotifier()
        tool = ToolInfo("t1", "kompas_status", "read", {})
        payload = {"tool": tool, "options": [{"optionId": "once", "name": "Да", "kind": "allow_once"}],
                   "reply": lambda _option: None}
        with mock.patch.object(self.window, "notify_event", wraps=self.window.notify_event) as notify_event:
            self.window.acp.show_permission(payload)
            notify_event.assert_called_once_with("permission", "kompas_status")
        self.assertEqual(len(notifications), 1)
        self.assertEqual(notifications[0][0], "ИИ-агент")
        self.assertIn("kompas_status", notifications[0][1])
        self.assertTrue(callable(notifications[0][2]))

    # ------------------------------------------------------------------ A20

    def test_renderer_adds_tool_image_once(self) -> None:
        message = {"role": "tool", "tool_call_id": "img1", "name": "part_image",
                   "is_error": False,
                   "content": [{"type": "text", "text": "картинка"},
                                {"type": "image", "mime": "image/png",
                                 "data": PNG_B64, "name": "part.png"}]}
        self.window.render.add_tool_result("img1", "part_image", False, message)
        self.window.render.add_tool_result("img1", "part_image", False, message)
        self.window.root.update()
        tags = [tag for tag in self.window.text.tag_names() if tag.startswith("image_link_")]
        self.assertEqual(len(tags), 1)

    # ------------------------------------------------------------------ A23

    def test_create_tool_result_adds_result_card(self) -> None:
        from mkga_agent.result_ui import ResultCard

        part = self.base / "Втулка.m3d"
        part.write_bytes(b"m3d")
        payload = {"path": str(part), "opened": False,
                   "summary": {"props": {"title": "Втулка 20x6x20"}}}
        text = "Деталь создана\n" + DATA_MARKER + "\n" + json.dumps(payload, ensure_ascii=False)
        message = {"role": "tool", "tool_call_id": "create1", "name": "recipe_create",
                   "is_error": False, "content": [{"type": "text", "text": text}]}
        self.window.render.add_tool_result("create1", "recipe_create", False, message)
        self.window.root.update()
        cards = [child for child in self.window.text.winfo_children()
                 if isinstance(child, ResultCard)]
        self.assertEqual(len(cards), 1)
        self.assertEqual(cards[0].model.path, part)
        self.assertEqual(cards[0].model.name, "Втулка 20x6x20")
        self.assertEqual(cards[0].open_callback, self.window.open_created_path)

    def test_create_card_opens_through_worker_not_tk_thread(self) -> None:
        from mkga_agent.result_ui import ResultCard

        part = self.base / "Фланец.m3d"
        part.write_bytes(b"m3d")
        message = {"role": "tool", "tool_call_id": "create2", "name": "recipe_create",
                   "is_error": False,
                   "content": [{"type": "text", "text": "готово\n" + DATA_MARKER + "\n"
                                + json.dumps({"path": str(part)})}]}
        submitted: list = []

        class Worker:
            def submit(self, fn):
                submitted.append(fn)

            def shutdown(self, timeout=5.0):
                pass

        self.window._com_worker = Worker()
        self.window.render.add_tool_result("create2", "recipe_create", False, message)
        self.window.root.update()
        card = next(child for child in self.window.text.winfo_children()
                    if isinstance(child, ResultCard))
        with mock.patch.object(self.window.ctx, "kompas") as kompas:
            card.open_button.invoke()
            kompas.assert_not_called()           # COM не вызывается в потоке Tk
            self.assertEqual(len(submitted), 1)
            submitted[0]()
            kompas.assert_called_once_with()

    def test_paths_in_assistant_text_become_links(self) -> None:
        part = self.base / "Деталь 1.m3d"
        part.write_bytes(b"m3d")
        opened: list[Path] = []
        self.window.render.path_dirs = [self.base]
        self.window.render.open_path_callback = opened.append
        self.window.render.add_assistant(f"Готово: {part}")
        self.window.root.update()
        tags = [tag for tag in self.window.text.tag_names() if tag.startswith("path_link_")]
        self.assertEqual(len(tags), 1)
        ranges = self.window.text.tag_ranges(tags[0])
        self.assertEqual(self.window.text.get(*ranges), str(part))
        self.window.render._open_path(part)
        self.assertEqual(opened, [part])


if __name__ == "__main__":
    unittest.main()