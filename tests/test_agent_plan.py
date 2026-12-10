"""A24: план работы агента в окне — блок «План (N из M)», обновление на месте, история хранит последний план.

Часть тестов без дисплея (реестр инструментов, история, подписи), часть с Tk (блок плана, его обновление и
сворачивание, план из инструмента `plan_update` своего чата).
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MOD_DIR = ROOT / "mods" / "agent"
if str(MOD_DIR) not in sys.path:
    sys.path.insert(0, str(MOD_DIR))

from tests.test_ui import display_available  # noqa: E402

from mkga.ai.history import Conversation, HistoryStore  # noqa: E402
from mkga.mcp.tools import all_tools, window_tools  # noqa: E402
from mkga_agent.render import tool_label  # noqa: E402


class ToolLabelTests(unittest.TestCase):
    def test_mkga_tools_have_russian_labels(self) -> None:
        self.assertEqual(tool_label("part_inspect"), "Читаю деталь…")
        self.assertEqual(tool_label("recipe_preview"), "Строю предпросмотр…")
        self.assertEqual(tool_label("recipe_create"), "Создаю деталь…")
        self.assertEqual(tool_label("plan_update"), "Составляю план…")

    def test_mcp_prefix_is_stripped(self) -> None:
        self.assertEqual(tool_label("mcp__mkga__part_inspect"), "Читаю деталь…")
        self.assertEqual(tool_label("mcp__mkga__recipe_validate"), "Проверяю рецепт…")

    def test_unknown_name_kept_as_is(self) -> None:
        self.assertEqual(tool_label("Что-то своё"), "Что-то своё")
        self.assertEqual(tool_label(""), "инструмент")


class PlanUpdateToolTests(unittest.TestCase):
    def test_plan_update_is_window_only(self) -> None:
        names = {tool.name for tool in all_tools()}
        self.assertNotIn("plan_update", names, "plan_update не должен попадать во внешний MCP-сервер")
        window = window_tools()
        self.assertEqual([tool.name for tool in window], ["plan_update"])

    def test_plan_update_writes_nothing_and_has_closed_schema(self) -> None:
        tool = window_tools()[0]
        self.assertFalse(tool.writes)
        schema = tool.input_schema
        self.assertEqual(schema["type"], "object")
        self.assertIs(schema["additionalProperties"], False)
        self.assertEqual(schema["required"], ["steps"])

    def test_plan_update_handler_returns_ack(self) -> None:
        tool = window_tools()[0]
        result = tool.handler(None, {"steps": [{"content": "Шаг", "status": "pending"}]})
        self.assertFalse(result.is_error)
        self.assertIn("План записан", result.text())


class PlanHistoryTests(unittest.TestCase):
    def test_plan_survives_save_and_load(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = HistoryStore(Path(tmp) / "conversations")
            conv = store.new(provider="Тест", model="m1")
            conv.plan = [{"content": "Шаг 1", "status": "completed", "priority": "high"},
                         {"content": "Шаг 2", "status": "in_progress", "priority": ""}]
            store.save(conv)
            loaded = store.load(conv.id)
            self.assertEqual(loaded.plan, conv.plan)

    def test_missing_plan_is_empty(self) -> None:
        self.assertEqual(Conversation.from_dict({"messages": []}).plan, [])


@unittest.skipUnless(display_available(), "нужен дисплей для tkinter")
class PlanRenderTests(unittest.TestCase):
    def setUp(self) -> None:
        import tkinter as tk

        self.tk = tk
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)
        from mkga.ai.config import Config, Provider
        from mkga.ai.credentials import MemoryKeyStore
        from mkga.runner import ModContext
        from mkga.ui.theme import LIGHT
        from mkga_agent.ui import AgentWindow

        config = Config(
            providers=[Provider(name="Тест", kind="openai_compatible",
                                base_url="http://127.0.0.1:9", model="m1", models=["m1"])],
            active="Тест")
        config.path = self.base / "providers.json"
        config.save()
        ctx = ModContext(mod_dir=self.base, data_dir=self.base / "data",
                         mod_id="agent", connect=lambda: None)
        self.window = AgentWindow(ctx, palette=LIGHT, config=config,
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

    def _text(self) -> str:
        return self.window.text.get("1.0", "end")

    def _plan(self, *statuses) -> list[dict]:
        return [{"content": f"Шаг {i}", "status": status} for i, status in enumerate(statuses, 1)]

    def test_title_counts_completed_of_total(self) -> None:
        self.window.render.add_plan(self._plan("completed", "in_progress", "pending"))
        self.window.root.update()
        self.assertIn("План (1 из 3)", self._text())

    def test_plan_updates_in_place(self) -> None:
        render = self.window.render
        render.add_plan(self._plan("pending", "pending"))
        render.add_plan(self._plan("completed", "completed"))
        self.window.root.update()
        text = self._text()
        self.assertIn("План (2 из 2)", text)
        self.assertEqual(text.count("План ("), 1, "старый план не должен оставаться")

    def test_collapses_when_all_done_and_toggles(self) -> None:
        render = self.window.render
        render.add_plan(self._plan("completed", "completed"))
        self.window.root.update()
        elide = str(self.window.text.tag_cget("plan_steps", "elide"))
        self.assertIn(elide, ("1", "true", "True"), "всё выполнено: шаги сворачиваются")
        render._toggle_plan()
        self.window.root.update()
        elide = str(self.window.text.tag_cget("plan_steps", "elide"))
        self.assertIn(elide, ("0", "false", "False"), "щёлчок по заголовку раскрывает шаги")

    def test_tool_lines_use_human_labels(self) -> None:
        render = self.window.render
        render.add_tool_start("t1", "part_inspect", {"path": "a.m3d"})
        render.add_tool_result("t1", "part_inspect", False,
                               {"role": "tool", "tool_call_id": "t1", "name": "part_inspect",
                                "is_error": False, "content": [{"type": "text", "text": "ок"}]})
        self.window.root.update()
        text = self._text()
        self.assertIn("Читаю деталь…", text)
        self.assertNotIn("⚙ part_inspect", text)


@unittest.skipUnless(display_available(), "нужен дисплей для tkinter")
class PlanWindowTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)
        from mkga.ai.config import Config, Provider
        from mkga.ai.credentials import MemoryKeyStore
        from mkga.ai.history import HistoryStore
        from mkga.runner import ModContext
        from mkga.ui.theme import LIGHT
        from mkga_agent.ui import AgentWindow

        config = Config(
            providers=[Provider(name="Тест", kind="openai_compatible",
                                base_url="http://127.0.0.1:9", model="m1", models=["m1"])],
            active="Тест")
        config.path = self.base / "providers.json"
        config.save()
        self.ctx = ModContext(mod_dir=self.base, data_dir=self.base / "data",
                              mod_id="agent", connect=lambda: None)
        self.history = HistoryStore(self.base / "conversations")
        self.window = AgentWindow(self.ctx, palette=LIGHT, config=config,
                                  history=self.history, keys=MemoryKeyStore(),
                                  auto_kompas=False)
        self.window.root.update()

    def tearDown(self) -> None:
        try:
            self.window.close()
        except Exception:  # noqa: BLE001
            pass
        self.window = None
        self._tmp.cleanup()

    def test_plan_update_tool_renders_block_and_stores_plan(self) -> None:
        event = {"type": "tool_start", "id": "p1", "name": "plan_update",
                 "arguments": {"steps": [{"content": "Читаю деталь", "status": "in_progress"},
                                         {"content": "Строю", "status": "pending"}]}}
        self.window._on_agent_event(event)
        self.window.root.update()
        self.assertIn("План (0 из 2)", self.window.text.get("1.0", "end"))
        self.assertNotIn("plan_update", self.window.text.get("1.0", "end"))  # без строки «⚙ plan_update»
        self.assertEqual(self.window.conversation.plan,
                         [{"content": "Читаю деталь", "status": "in_progress", "priority": ""},
                          {"content": "Строю", "status": "pending", "priority": ""}])

    def test_open_conversation_shows_saved_plan(self) -> None:
        conv = self.history.new(provider="Тест", model="m1")
        conv.plan = [{"content": "Шаг 1", "status": "completed", "priority": ""}]
        self.history.save(conv)
        self.window.open_conversation(conv.id)
        self.window.root.update()
        self.assertIn("План (1 из 1)", self.window.text.get("1.0", "end"))

    def test_tools_include_plan_update_in_window(self) -> None:
        names = {tool.name for tool in self.window._get_tools()}
        self.assertIn("plan_update", names)


if __name__ == "__main__":
    unittest.main()
