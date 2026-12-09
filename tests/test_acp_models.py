"""A19: выбор модели Claude Code / Codex через ACP configOptions, настройка окна и шапка."""

from __future__ import annotations

import functools
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from mkga.ai import acp
from mkga.ai.acp import AcpSession, agent_spec, flatten_config_options

TESTS = Path(__file__).resolve().parent
FAKE = TESTS / "fake_acp_agent.py"
MOD_DIR = TESTS.parent / "mods" / "agent"
if str(MOD_DIR) not in sys.path:
    sys.path.insert(0, str(MOD_DIR))

from mkga_agent import acp_ui  # noqa: E402
from tests.test_ui import display_available  # noqa: E402


class AcpModelTestBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.cwd = self._tmp.name

    def make_session(self, scenario: str = "config", **kwargs) -> AcpSession:
        session = AcpSession(agent_spec("claude-code"), cwd=self.cwd,
                             command=[sys.executable, str(FAKE), scenario], **kwargs)
        self.addCleanup(session.close)
        return session

    def run_prompt(self, session: AcpSession, text: str, *, timeout: float = 10.0):
        events: list[dict] = []
        box: dict = {}

        def run() -> None:
            try:
                box["messages"] = session.prompt(
                    text, events.append, lambda tool, options: None)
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


class ConfigOptionTests(AcpModelTestBase):
    def test_config_options_from_session_new_and_set(self):
        session = self.make_session()
        session.start()

        option = session.model_option()
        self.assertIsNotNone(option)
        self.assertEqual(option["id"], "model")
        self.assertEqual(option["category"], "model")
        self.assertEqual(option["currentValue"], "sonnet")
        self.assertEqual(flatten_config_options(option["options"]),
                         [{"value": "opus", "name": "Opus"}, {"value": "sonnet", "name": "Sonnet"}])

        returned = session.set_config_option("model", "opus")
        self.assertEqual(returned[0]["currentValue"], "opus")
        self.assertEqual(session.model_option()["currentValue"], "opus")

        events, _ = self.run_prompt(session, "какая модель?")
        text = "".join(event.get("delta", "") for event in events if event.get("type") == "text")
        self.assertIn("Opus", text)
        self.assertIn("модель", text)

    def test_config_option_update_notification(self):
        session = self.make_session("config")
        session.start()
        options = [{
            "id": "model", "name": "Модель", "category": "model", "type": "select",
            "currentValue": "opus",
            "options": [{"value": "opus", "name": "Opus"}, {"value": "sonnet", "name": "Sonnet"}],
        }]
        session._on_notification("session/update", {
            "sessionId": "s1",
            "update": {"sessionUpdate": "config_option_update", "configOptions": options},
        })
        self.assertEqual(session.config_options, options)
        self.assertEqual(session.model_option()["currentValue"], "opus")

    def test_legacy_models_fallback_and_set_model(self):
        session = self.make_session("legacy")
        session.start()

        option = session.model_option()
        self.assertIsNotNone(option)
        self.assertEqual(option["id"], "model")
        self.assertEqual(option["category"], "model")
        self.assertEqual([item["value"] for item in option["options"]], ["opus", "sonnet"])
        self.assertEqual(option["currentValue"], "sonnet")

        session.set_config_option("model", "opus")
        self.assertEqual(session.model_option()["currentValue"], "opus")
        events, _ = self.run_prompt(session, "кто отвечает?")
        text = "".join(event.get("delta", "") for event in events if event.get("type") == "text")
        self.assertIn("Opus", text)

    def test_flatten_grouped_options(self):
        flat = [{"value": "a", "name": "A"}, {"value": "b", "name": "B", "description": "d"}]
        self.assertEqual(flatten_config_options(flat), flat)
        grouped = [
            {"group": "g1", "name": "Группа", "options": flat[:1]},
            {"group": "g2", "name": "Ещё", "options": flat[1:]},
        ]
        self.assertEqual(flatten_config_options(grouped), flat)
        self.assertEqual(flatten_config_options(None), [])
        self.assertEqual(flatten_config_options([None, {"value": "x", "name": "X"}]),
                         [{"value": "x", "name": "X"}])


class ModelSettingsTests(unittest.TestCase):
    """Выбор модели в настройках мода: без дисплея."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        base = Path(self._tmp.name)
        from mkga.runner import ModContext

        self.ctx = ModContext(mod_dir=base, data_dir=base / "data", mod_id="agent")

    def test_save_load_and_key(self):
        self.assertEqual(acp_ui.model_setting_key("claude-code"), "acp_model.claude-code")
        self.assertEqual(acp_ui.load_saved_model(self.ctx, "claude-code"), "")
        acp_ui.save_model(self.ctx, "claude-code", "opus")
        self.assertEqual(self.ctx.settings.get("acp_model.claude-code"), "opus")
        self.assertEqual(acp_ui.load_saved_model(self.ctx, "claude-code"), "opus")
        self.assertEqual(acp_ui.load_saved_model(self.ctx, "codex"), "")

        # Новые настройки читают тот же settings.json: выбор пережил перезапуск.
        from mkga.runner import ModContext
        again = ModContext(mod_dir=Path(self.ctx.mod_dir), data_dir=self.ctx.data_dir, mod_id="agent")
        self.assertEqual(acp_ui.load_saved_model(again, "claude-code"), "opus")

    def test_model_values_include_groups(self):
        option = {"options": [
            {"group": "g", "name": "Группа",
             "options": [{"value": "opus", "name": "Opus"}, {"value": "sonnet"}]},
        ]}
        self.assertEqual(acp_ui.model_values(option), [("opus", "Opus"), ("sonnet", "sonnet")])
        self.assertEqual(acp_ui.model_values(None), [])

    def test_bridge_applies_saved_model_after_session_start(self):
        from mkga_agent.acp_ui import AcpBridge

        base = Path(self.ctx.data_dir)
        acp_ui.save_model(self.ctx, "claude-code", "opus")
        posts: list[tuple] = []

        class Window:
            def post(self, *args):
                posts.append(args)

        with mock.patch.dict("os.environ", {"MKGA_HOME": str(base / "home")}):
            bridge = AcpBridge(
                Window(),
                session_factory=functools.partial(AcpSession, command=[sys.executable, str(FAKE), "config"]),
                mcp_server={},
                model_getter=lambda spec: acp_ui.load_saved_model(self.ctx, spec.id))
            self.addCleanup(bridge.close)
            session, fresh = bridge._ensure(agent_spec("claude-code"), "conv")
            self.assertTrue(fresh)
            self.assertEqual(session.model_option()["currentValue"], "opus")

            same, fresh_again = bridge._ensure(agent_spec("claude-code"), "conv")
            self.assertIs(same, session)
            self.assertFalse(fresh_again)

        kinds = [item[0] for item in posts]
        self.assertIn("acp_models", kinds)
        payload = next(item[1] for item in posts if item[0] == "acp_models")
        self.assertEqual(payload["spec"].id, "claude-code")
        self.assertEqual(payload["options"][0]["currentValue"], "opus")


@unittest.skipUnless(display_available(), "нужен дисплей для tkinter")
class AcpModelWindowTests(unittest.TestCase):
    """Список моделей и шапка окна (пропускается без дисплея)."""

    def setUp(self):
        import tkinter as tk

        from mkga.ai.config import Config, Provider
        from mkga.ai.credentials import MemoryKeyStore
        from mkga.ai.history import HistoryStore
        from mkga.runner import ModContext
        from mkga.ui.theme import LIGHT
        from mkga_agent.ui import AgentWindow

        self.tk = tk
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        config = Config(
            providers=[Provider(name="Тест", kind="openai_compatible",
                                base_url="http://127.0.0.1:9", model="m1", models=["m1"])],
            active="Тест")
        config.path = base / "providers.json"
        config.save()
        self.ctx = ModContext(mod_dir=base, data_dir=base / "data", mod_id="agent",
                              connect=lambda: None)
        self.window = AgentWindow(
            self.ctx, palette=LIGHT, config=config, history=HistoryStore(base / "conversations"),
            keys=MemoryKeyStore(), tools=[], auto_kompas=False)
        self.addCleanup(self._close)
        self.window.select_acp(agent_spec("claude-code"))

    def _close(self):
        try:
            self.window.close()
        except Exception:  # noqa: BLE001 - окно могло уже закрыться
            pass

    def test_dropdown_saves_choice_and_header_shows_model(self):
        spec = agent_spec("claude-code")
        options = [{
            "id": "model", "name": "Модель", "category": "model", "type": "select",
            "currentValue": "sonnet",
            "options": [{"value": "opus", "name": "Opus"}, {"value": "sonnet", "name": "Sonnet"}],
        }]
        self.window._on_acp_models({"spec": spec, "options": options})
        self.window.root.update()
        self.assertIn("Opus", self.window.acp_model_box.cget("values"))
        self.assertIn("Sonnet", self.window.acp_model_box.cget("values"))
        self.assertEqual(self.window._acp_model_var.get(), "Sonnet")
        self.assertIn("Sonnet", self.window.title_var.get())

        self.window._acp_model_var.set("Opus")
        self.window._on_acp_model_selected()
        self.assertEqual(self.ctx.settings.get("acp_model.claude-code"), "opus")
        self.assertIn("Opus", self.window.title_var.get())

        self.window._on_acp_models({"spec": spec, "options": []})
        self.window.root.update()
        self.assertIn("модель выбирает агент", self.window.acp_model_note.cget("text"))


if __name__ == "__main__":
    unittest.main()