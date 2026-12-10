"""A27 (п. 3): строка «Выделено: …» над запросом и пункт «Приложить выделенное» в окне агента.

Проверяется без настоящего КОМПАСа: строка выделения появляется после проверки КОМПАС и пропадает без него,
меню «+» содержит пункт «Приложить выделенное», а сам пункт добавляет описание выделения в строку запроса.
"""

from __future__ import annotations

import sys
import tempfile
import time
import tkinter as tk
import unittest
from pathlib import Path
from unittest import mock

MOD_DIR = Path(__file__).resolve().parent.parent / "mods" / "agent"
if str(MOD_DIR) not in sys.path:
    sys.path.insert(0, str(MOD_DIR))

from tests.test_ui import display_available  # noqa: E402

from mkga.ai.config import Config, Provider  # noqa: E402
from mkga.ai.credentials import MemoryKeyStore  # noqa: E402
from mkga.ai.history import HistoryStore  # noqa: E402
from mkga.core.fake import FakeDocument, FakeSelectedFace, make_fake_kompas  # noqa: E402
from mkga.runner import ModContext  # noqa: E402
from mkga.ui.theme import LIGHT  # noqa: E402

from mkga_agent.ui import AgentWindow  # noqa: E402


def _config(base: Path) -> Config:
    config = Config(
        providers=[Provider(name="Тест", kind="openai_compatible",
                            base_url="http://127.0.0.1:9", model="m1", models=["m1"])],
        active="Тест")
    config.path = base / "providers.json"
    config.save()
    return config


class _FakeMenu:
    """Ловит пункты меню, чтобы проверить содержимое без настоящего всплывающего окна."""

    def __init__(self, *args, **kwargs):
        self.labels: list[str] = []
        self.commands: list = []

    def add_command(self, **kwargs):
        self.labels.append(str(kwargs.get("label") or ""))
        self.commands.append(kwargs.get("command"))

    def add_separator(self):
        pass

    def tk_popup(self, *args):
        pass

    def grab_release(self):
        pass


@unittest.skipUnless(display_available(), "нужен дисплей для tkinter")
class AgentSelectionTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)
        self.ctx = ModContext(mod_dir=self.base, data_dir=self.base / "data",
                              mod_id="agent", connect=lambda: None)
        self.window = AgentWindow(self.ctx, palette=LIGHT, config=_config(self.base),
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

    def _kompas_with_selection(self):
        doc = FakeDocument("Пластина.m3d")
        doc.DocumentType = 4  # ksDocumentPart
        doc.select_objects(FakeSelectedFace("plane", point=(0, 0, 10), normal=(0, 0, 1), area=100),
                           FakeSelectedFace("cylinder", point=(8, 5, 0), radius=3, hole=True))
        return make_fake_kompas(documents=[doc])

    def test_selection_line_hidden_without_kompas(self) -> None:
        window = self.window
        self.assertEqual(window.selection_var.get(), "")
        self.assertFalse(window.selection_label.winfo_ismapped())

    def test_selection_line_shows_after_kompas_check(self) -> None:
        window = self.window
        kompas = self._kompas_with_selection()
        with mock.patch.object(window.ctx, "kompas", return_value=kompas):
            window.check_kompas()
            self.assertTrue(self._pump(5, lambda: window._kompas_connected), "проверка не завершилась")
        self.assertTrue(self._pump(1, lambda: bool(window.selection_var.get())))
        self.assertIn("Выделено:", window.selection_var.get())
        self.assertIn("грани", window.selection_var.get())
        self.assertTrue(window.selection_label.winfo_ismapped())

    def test_selection_line_hidden_when_nothing_selected(self) -> None:
        window = self.window
        doc = FakeDocument("Пустая.m3d")
        doc.DocumentType = 4
        kompas = make_fake_kompas(documents=[doc])
        with mock.patch.object(window.ctx, "kompas", return_value=kompas):
            window.check_kompas()
            self.assertTrue(self._pump(5, lambda: window._kompas_connected), "проверка не завершилась")
        self.assertTrue(self._pump(1, lambda: window._kompas_connected))
        self.assertEqual(window.selection_var.get(), "")
        self.assertFalse(window.selection_label.winfo_ismapped())

    def test_plus_menu_has_append_selection(self) -> None:
        window = self.window
        menu = _FakeMenu()
        with mock.patch.object(tk, "Menu", lambda *a, **k: menu):
            window._show_plus_menu()
        self.assertEqual(menu.labels, ["Прикрепить файл", "Приложить выделенное"])
        self.assertEqual(menu.commands[1], window._append_selection)

    def test_append_selection_fills_input(self) -> None:
        window = self.window
        kompas = self._kompas_with_selection()
        with mock.patch.object(window.ctx, "kompas", return_value=kompas):
            window._append_selection()
            self.assertTrue(self._pump(5, lambda: "Выделено в КОМПАС" in window._input_text()),
                            "описание не добавлено")
        text = window._input_text()
        self.assertIn("Выделено в КОМПАС:", text)
        self.assertIn("грань плоская", text)
        self.assertIn("отверстие Ø6", text)

    def test_append_selection_keeps_existing_text(self) -> None:
        window = self.window
        window._fill_input("Сделай отверстия")
        kompas = self._kompas_with_selection()
        with mock.patch.object(window.ctx, "kompas", return_value=kompas):
            window._append_selection()
            self.assertTrue(self._pump(5, lambda: "Выделено в КОМПАС" in window._input_text()),
                            "описание не добавлено")
        text = window._input_text()
        self.assertTrue(text.startswith("Сделай отверстия"))
        self.assertIn("Выделено в КОМПАС:", text)


if __name__ == "__main__":
    unittest.main()
