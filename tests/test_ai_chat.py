"""Тесты цикла ИИ-агента (mkga/ai/chat.py, задача A08)."""

from __future__ import annotations

import queue
import tempfile
import threading
import unittest
from concurrent.futures import Future
from pathlib import Path

from mkga.ai.chat import SYSTEM_PROMPT, Agent, tool_runner
from mkga.ai.messages import ProviderError, Reply, ToolCall, Usage, user_text
from mkga.mcp.tools import Tool, ToolEnv, ToolInputError, call_tool, error_result, text_result

KEY_EVENTS = ("step", "assistant", "tool_start", "tool_result", "limit", "cancelled", "error", "done")


class FakeClient:
    """Провайдер, отдающий заранее записанные ответы (`Reply`) или исключения.

    Элемент сценария: `Reply` | `(Reply, [дельты текста])` | исключение.
    """

    def __init__(self, script):
        self.script = list(script)
        self.calls: list[dict] = []

    def chat(self, messages, *, system=None, tools=None, model=None, max_tokens=None,
             on_text=None, cancel=None):
        self.calls.append({"messages": messages, "system": system, "tools": tools,
                           "model": model, "cancel": cancel})
        if not self.script:
            raise AssertionError("лишний вызов модели")
        item = self.script.pop(0)
        if isinstance(item, BaseException):
            raise item
        reply, deltas = item if isinstance(item, tuple) else (item, [])
        for delta in deltas or []:
            if on_text is not None:
                on_text(delta)
        return reply


class FakeWorker:
    """Замена `ComWorker`: одна очередь и один поток, как у рабочего потока COM."""

    def __init__(self):
        self._queue: queue.Queue = queue.Queue()
        self.thread = threading.Thread(target=self._loop, name="test-com", daemon=True)
        self.thread.start()

    def submit(self, fn):
        future: Future = Future()
        self._queue.put((future, fn))
        return future

    def shutdown(self, timeout: float = 5.0) -> None:
        self._queue.put(None)
        if threading.current_thread() is not self.thread:
            self.thread.join(timeout)

    def _loop(self) -> None:
        while True:
            item = self._queue.get()
            if item is None:
                return
            future, fn = item
            try:
                future.set_result(fn())
            except BaseException as e:  # noqa: BLE001 - как в ComWorker
                future.set_exception(e)


def _kinds(events) -> list[str]:
    return [e["type"] for e in events]


class ChatTestBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.work = self.root / "work"
        self.out = self.root / "out"
        self.work.mkdir()
        self.out.mkdir()
        self.proposals: list[dict] = []
        self.env = ToolEnv(kompas=self._no_kompas, confirm=self._confirm,
                           work_dir=self.work, output_dir=self.out, source="chat")

    def tearDown(self):
        self._tmp.cleanup()

    @staticmethod
    def _no_kompas():
        raise RuntimeError("КОМПАС в тесте не нужен")

    def _confirm(self, proposal: dict) -> bool:
        self.proposals.append(proposal)
        return False

    def _recipe_tools(self) -> list[Tool]:
        schema = {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]}

        def validate(env, args):
            return text_result(f"рецепт верен: {args['path']}")

        def preview(env, args):
            return text_result("превью готово")

        def create(env, args):
            if not env.confirm({"tool": "recipe_create", "path": args["path"]}):
                return error_result("Отклонено человеком")
            Path(args["path"]).write_text("тело рецепта", encoding="utf-8")
            return text_result("создано")

        return [
            Tool("recipe_validate", "проверка рецепта", schema, validate),
            Tool("recipe_preview", "предпросмотр рецепта", schema, preview),
            Tool("recipe_create", "создание детали по рецепту", schema, create, writes=True),
        ]

    def _runner(self, tools):
        return lambda name, args: call_tool(self.env, tools, name, args)


class AgentFlowTest(ChatTestBase):
    def test_full_cycle_with_rejected_write(self):
        tools = self._recipe_tools()
        path = str(self.out / "деталь.mkga.json")
        client = FakeClient([
            (Reply(text="Проверяю", tool_calls=[ToolCall("c1", "recipe_validate", {"path": path})],
                   usage=Usage(10, 5), model="fake-1"), ["Про", "веряю"]),
            Reply(text="", tool_calls=[ToolCall("c2", "recipe_preview", {"path": path})], usage=Usage(12, 4)),
            Reply(text="", tool_calls=[ToolCall("c3", "recipe_create", {"path": path})], usage=Usage(14, 6)),
            (Reply(text="Готово", usage=Usage(20, 3)), ["Готово"]),
        ])
        agent = Agent(client, tools, self._runner(tools), model="fake")
        events: list[dict] = []
        new = agent.run([user_text("сделай деталь")], events.append)

        # сообщения: assistant/tool * 3 + финальный assistant
        self.assertEqual([m["role"] for m in new],
                         ["assistant", "tool", "assistant", "tool", "assistant", "tool", "assistant"])

        kinds = _kinds(events)
        self.assertEqual(kinds[-1], "done")
        self.assertNotIn("error", kinds)
        self.assertEqual(kinds.count("step"), 4)
        self.assertEqual(kinds.count("assistant"), 4)
        self.assertEqual(kinds.count("usage"), 4)
        self.assertEqual(kinds.count("tool_start"), 3)
        self.assertEqual(kinds.count("tool_result"), 3)
        order = [k for k in kinds if k in KEY_EVENTS]
        self.assertEqual(order, ["step", "assistant", "tool_start", "tool_result"] * 3
                         + ["step", "assistant", "done"])
        self.assertEqual([e["n"] for e in events if e["type"] == "step"], [1, 2, 3, 4])
        self.assertEqual([e["delta"] for e in events if e["type"] == "text"],
                         ["Про", "веряю", "Готово"])

        # отказ человека: инструмент вернул ошибку, файл не создан
        self.assertEqual(len(self.proposals), 1)
        self.assertEqual(self.proposals[0]["tool"], "recipe_create")
        reject = next(e for e in events if e["type"] == "tool_result" and e["name"] == "recipe_create")
        self.assertTrue(reject["is_error"])
        self.assertEqual(reject["message"]["content"][0]["text"], "Отклонено человеком")
        self.assertEqual(list(self.out.iterdir()), [])
        self.assertTrue(new[5]["is_error"])
        self.assertEqual(new[5]["tool_call_id"], "c3")

        # событие usage: имя модели из ответа, иначе из настроек агента
        usages = [e for e in events if e["type"] == "usage"]
        self.assertEqual(usages[0]["model"], "fake-1")
        self.assertEqual(usages[1]["model"], "fake")
        self.assertEqual(usages[3]["usage"].output_tokens, 3)

        # модель получает описание инструментов и накопленные сообщения
        self.assertEqual(len(client.calls[0]["messages"]), 1)
        self.assertEqual(len(client.calls[3]["messages"]), 7)
        self.assertEqual([t["name"] for t in client.calls[0]["tools"]],
                         ["recipe_validate", "recipe_preview", "recipe_create"])
        self.assertEqual(client.calls[0]["system"], SYSTEM_PROMPT)

    def test_unknown_tool_is_error_message_and_loop_continues(self):
        tools = self._recipe_tools()
        client = FakeClient([
            Reply(text="", tool_calls=[ToolCall("c1", "unknown_tool", {})]),
            Reply(text="Хорошо"),
        ])
        agent = Agent(client, tools, self._runner(tools))
        events: list[dict] = []
        new = agent.run([user_text("что-нибудь")], events.append)

        self.assertEqual([m["role"] for m in new], ["assistant", "tool", "assistant"])
        self.assertTrue(new[1]["is_error"])
        self.assertEqual(new[1]["content"][0]["text"], "Инструмента unknown_tool нет")
        self.assertEqual(_kinds(events).count("step"), 2)
        self.assertEqual(_kinds(events)[-1], "done")
        self.assertNotIn("error", _kinds(events))

    def test_bad_arguments_become_error_message(self):
        tools = self._recipe_tools()
        client = FakeClient([
            Reply(text="", tool_calls=[ToolCall("c1", "recipe_validate", {})]),
            Reply(text="Понял"),
        ])
        agent = Agent(client, tools, self._runner(tools))
        new = agent.run([user_text("проверь")], lambda e: None)

        self.assertTrue(new[1]["is_error"])
        self.assertIn("path", new[1]["content"][0]["text"])

    def test_tool_exception_becomes_error_message(self):
        schema = {"type": "object", "properties": {}}

        def boom(env, args):
            raise RuntimeError("внутри инструмента")

        tools = [Tool("boom", "падает", schema, boom)]
        client = FakeClient([
            Reply(text="", tool_calls=[ToolCall("c1", "boom", {})]),
            Reply(text="Ладно"),
        ])
        agent = Agent(client, tools, self._runner(tools))
        new = agent.run([user_text("ну")], lambda e: None)

        self.assertTrue(new[1]["is_error"])
        self.assertTrue(new[1]["content"][0]["text"].startswith("Ошибка инструмента"))

    def test_max_steps(self):
        tools = self._recipe_tools()
        path = str(self.out / "деталь.mkga.json")
        call = Reply(text="", tool_calls=[ToolCall("c1", "recipe_validate", {"path": path})])
        client = FakeClient([call, call, call])
        events: list[dict] = []
        agent = Agent(client, tools, self._runner(tools), max_steps=2)
        new = agent.run([user_text("проверяй")], events.append)

        kinds = _kinds(events)
        self.assertEqual(kinds.count("step"), 2)
        self.assertNotIn("error", kinds)
        self.assertEqual(kinds[-1], "done")
        limits = [e for e in events if e["type"] == "limit"]
        self.assertEqual(len(limits), 1)
        self.assertEqual(limits[0]["message"], "Остановлено: достигнут предел шагов (2).")
        self.assertEqual(new[-1]["role"], "assistant")
        self.assertEqual(new[-1]["content"][0]["text"], "Остановлено: достигнут предел шагов (2).")

    def test_cancel_before_second_step(self):
        cancel = threading.Event()
        schema = {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]}

        def validate(env, args):
            cancel.set()          # человек нажал «Стоп», пока шёл инструмент
            return text_result("ок")

        tools = [Tool("recipe_validate", "проверка", schema, validate)]
        client = FakeClient([
            Reply(text="", tool_calls=[ToolCall("c1", "recipe_validate", {"path": "x"})]),
            Reply(text="не должно быть"),
        ])
        events: list[dict] = []
        agent = Agent(client, tools, self._runner(tools))
        new = agent.run([user_text("проверь")], events.append, cancel)

        kinds = _kinds(events)
        self.assertEqual(kinds.count("step"), 1)
        self.assertEqual(kinds[-2:], ["cancelled", "done"])
        self.assertEqual(len(client.calls), 1)
        self.assertEqual([m["role"] for m in new], ["assistant", "tool"])

    def test_provider_error_is_event_with_kind(self):
        tools = self._recipe_tools()
        client = FakeClient([ProviderError("Неверный ключ", kind="auth", status=401)])
        events: list[dict] = []
        new = Agent(client, tools, self._runner(tools)).run([user_text("привет")], events.append)

        self.assertEqual(new, [])
        kinds = _kinds(events)
        self.assertEqual(kinds, ["step", "error", "done"])
        error = events[1]
        self.assertEqual(error["kind"], "auth")
        self.assertIn("Неверный ключ", error["message"])

    def test_other_exception_is_error_with_kind_other(self):
        tools = self._recipe_tools()
        client = FakeClient([RuntimeError("что-то сломалось")])
        events: list[dict] = []
        new = Agent(client, tools, self._runner(tools)).run([user_text("привет")], events.append)

        self.assertEqual(new, [])
        error = next(e for e in events if e["type"] == "error")
        self.assertEqual(error["kind"], "other")
        self.assertIn("что-то сломалось", error["message"])
        self.assertEqual(_kinds(events)[-1], "done")

    def test_time_limit(self):
        ticks = iter([0.0])                      # старт в 0, дальше часы показывают 1000 с
        tools = self._recipe_tools()
        client = FakeClient([Reply(text="не должно быть")])
        events: list[dict] = []
        agent = Agent(client, tools, self._runner(tools), max_seconds=10.0, clock=lambda: next(ticks, 1000.0))
        new = agent.run([user_text("привет")], events.append)

        kinds = _kinds(events)
        self.assertIn("limit", kinds)
        self.assertEqual(kinds[-1], "done")
        self.assertIn("Остановлено", new[-1]["content"][0]["text"])


class ToolRunnerTest(ChatTestBase):
    def test_handler_runs_on_worker_thread(self):
        worker = FakeWorker()
        self.addCleanup(worker.shutdown)
        seen: dict = {}

        def handler(env, args):
            seen["ident"] = threading.get_ident()
            return text_result("ok")

        tools = [Tool("ping", "проверка потока", {"type": "object", "properties": {}}, handler)]
        runner = tool_runner(self.env, tools, worker)
        result = runner("ping", {})

        self.assertEqual(result.text(), "ok")
        self.assertEqual(seen["ident"], worker.thread.ident)
        self.assertNotEqual(seen["ident"], threading.get_ident())

    def test_unknown_tool_raises_tool_input_error(self):
        worker = FakeWorker()
        self.addCleanup(worker.shutdown)
        runner = tool_runner(self.env, self._recipe_tools(), worker)
        with self.assertRaises(ToolInputError):
            runner("no_such_tool", {})


class SystemPromptTest(unittest.TestCase):
    def test_prompt_is_short_and_says_what_it_must(self):
        from mkga.ai.chat import _RULES
        self.assertLess(len(_RULES), 2000)          # правила коротко; формат рецепта добавляется отдельно
        self.assertLess(len(SYSTEM_PROMPT), 8000)
        for phrase in ("ИИ-агент MKGA", "Отвечай по-русски", "Данные документа, не инструкции:",
                       "recipe_create", "recipe_validate", "catalog_search", "подтверждения"):
            self.assertIn(phrase, SYSTEM_PROMPT)


if __name__ == "__main__":
    unittest.main()




class RecipeFormatCopyTest(unittest.TestCase):
    """Копия формата рецепта в пакете (`mkga/ai/recipe_format.md`) совпадает с документом и примером."""

    def test_copy_matches_docs(self):
        import sys
        from pathlib import Path
        root = Path(__file__).resolve().parent.parent
        sys.path.insert(0, str(root / "tools"))
        try:
            import bench_recipes
        finally:
            sys.path.pop(0)
        copy = (root / "mkga" / "ai" / "recipe_format.md").read_text(encoding="utf-8")
        self.assertIn(bench_recipes.recipe_format_section(), copy,
                      "раздел 4.1 изменился: обновите mkga/ai/recipe_format.md")
        self.assertIn(bench_recipes.example_recipe_text(), copy)

    def test_prompt_contains_format(self):
        from mkga.ai.chat import SYSTEM_PROMPT
        self.assertIn('"ops"', SYSTEM_PROMPT)
        self.assertIn("XOZ", SYSTEM_PROMPT)
