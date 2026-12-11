"""Хаб-браузер (T10): вкладки, падение мода, отрыв, восстановление.

Логика без дисплея проверяется отдельно; оконные тесты идут только при наличии дисплея
(в CI их запускает оркестратор через Xvfb). Мод с `build_tab` лежит во временной папке,
а `mkga.ui.browser.open_in_tab` подменяется на простой загрузчик этого мода.
"""

from __future__ import annotations

import gc
import importlib.util
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from tests.test_ui import display_available

from mkga import tabs_model
from mkga.tabs_model import HOME, MOD, SERVICE, RESTORE_NOTE, TabsModel

try:
    from mkga.ui import browser
except ImportError:  # нет tkinter: логические проверки ниже пропускаются, оконные и так без дисплея
    browser = None  # type: ignore[assignment]


MOD_MAIN = '''
import tkinter as tk


class TabMod:
    allow_close = True

    def __init__(self, widget, var):
        self.widget = widget
        self.var = var

    def state(self):
        return {"text": self.var.get()}

    def restore(self, state):
        self.var.set(state.get("text", ""))

    def close(self):
        return self.allow_close


def build_tab(ctx, parent):
    frame = tk.Frame(parent)
    var = tk.StringVar(master=frame, value="начало")
    entry = tk.Entry(frame, textvariable=var)
    entry.pack()
    frame.entry = entry
    ctx.tab.on_close(lambda: TabMod.allow_close)
    return TabMod(frame, var)
'''


def write_mod(mods: Path, mod_id: str, name: str, main: str = MOD_MAIN, **extra) -> Path:
    """Установить фейковый мод: манифест и entry-файл с build_tab."""
    folder = mods / mod_id
    folder.mkdir(parents=True)
    data = {
        "id": mod_id,
        "name": name,
        "version": "1.0.0",
        "description": "Тестовый мод",
        "author": "tester",
        "license": "MIT",
        "kind": "app",
        "entry": "main.py",
        "kompas_versions": [24],
    }
    data.update(extra)
    (folder / "mkga-mod.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    (folder / "main.py").write_text(main, encoding="utf-8")
    return folder


def fake_open_in_tab(mod_dir, parent, *, tab, data_root=None, fake_kompas=False, log=None):
    """Минимальный runner: читает mkga-mod.json, зовёт build_tab(ctx, parent)."""
    log = log or (lambda _text: None)
    mod_dir = Path(mod_dir)
    manifest = json.loads((mod_dir / "mkga-mod.json").read_text(encoding="utf-8"))
    if manifest.get("process") == "separate":
        return None
    entry = mod_dir / manifest.get("entry", "main.py")
    if not entry.is_file():
        return None
    name = f"mkga_test_tab_{manifest['id'].replace('-', '_')}_{id(tab)}"
    spec = importlib.util.spec_from_file_location(name, entry)
    if spec is None or spec.loader is None:
        return None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    except Exception as e:
        raise browser.ModTabError(str(e)) from e
    build = getattr(module, "build_tab", None)
    if not callable(build):
        return None
    ctx = SimpleNamespace(
        mod_id=manifest["id"],
        mod_dir=mod_dir,
        data_dir=mod_dir.parent.parent / "data" / manifest["id"],
        log=log,
        tab=tab,
        kompas=lambda: None,
    )
    try:
        return build(ctx, parent)
    except Exception as e:
        raise browser.ModTabError(str(e)) from e


@unittest.skipIf(browser is None, "нет tkinter")
class BrowserLogicTests(unittest.TestCase):
    """Без дисплея: имена страниц и запуск через уже работающий хаб."""

    def test_service_names_and_titles(self):
        self.assertEqual(browser.resolve_service("catalog"), "catalog")
        self.assertEqual(browser.resolve_service("Каталог модов"), "catalog")
        self.assertEqual(browser.resolve_service("Журнал"), "log")
        self.assertIsNone(browser.resolve_service("нет"))
        self.assertEqual(set(browser.SERVICE_TITLES), set(tabs_model.SERVICES))

    def test_run_browser_forwards_to_existing_instance(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch("mkga.single_instance.acquire_or_forward", return_value=None) as acquire:
                result = browser.run_browser("registry", Path(tmp) / "mods")
            self.assertIsNone(result)
            self.assertEqual(acquire.call_args[0][0], {"cmd": "show"})

    def test_run_browser_forwards_open_mod_command(self):
        with tempfile.TemporaryDirectory() as tmp:
            initial = {"cmd": "open_mod", "mod": "components"}
            with mock.patch("mkga.single_instance.acquire_or_forward", return_value=None) as acquire:
                browser.run_browser("registry", Path(tmp) / "mods", initial=initial)
            self.assertEqual(acquire.call_args[0][0], initial)

    def test_tab_model_default_path_used_for_restore(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict("os.environ", {"MKGA_HOME": tmp}, clear=True):
                self.assertEqual(TabsModel.default_path(), Path(tmp) / "hub-tabs.json")

    def test_watchdog_stall_names_the_tab_that_holds_com(self):
        app = object.__new__(browser.BrowserApp)
        app._closing = False
        app.model = TabsModel()
        tab = app.model.open_mod("alpha", "Альфа")
        app.log = mock.Mock()
        app._on_stall(tab.id)
        text = app.log.call_args[0][0]
        self.assertIn("Альфа", text)
        self.assertIn("COM", text)
        app._on_stall(None)
        self.assertIn("свободен", app.log.call_args[0][0])
        # стек главного потока: здесь это сам тест (из потока сторожа это место зависания)
        self.assertIn("Главный поток сейчас здесь", app.log.call_args[0][0])
        self.assertIn("test_ui_browser", app.log.call_args[0][0])


@unittest.skipUnless(display_available(), "нет дисплея для tkinter")
class BrowserWindowTests(unittest.TestCase):
    def setUp(self):
        import tkinter as tk
        self.tk = tk
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)
        self.mods = self.base / "mods"
        self.mods.mkdir()
        write_mod(self.mods, "alpha", "Альфа")
        write_mod(self.mods, "beta", "Бета")
        write_mod(self.mods, "boom", "Сбойный",
                  'def build_tab(ctx, parent):\n    raise RuntimeError("сбой сборки")\n')
        write_mod(self.mods, "separate", "Отдельный", main="", process="separate")
        self.launched: list[str] = []
        self.launcher = lambda mods_dir, mod_id, on_line, on_exit: self.launched.append(mod_id)
        self.patcher = mock.patch("mkga.ui.browser.open_in_tab", side_effect=fake_open_in_tab)
        self.open_mock = self.patcher.start()
        self.app = self.make_app()
        self.app.start()

    def make_app(self):
        return browser.BrowserApp(
            registry="demo",
            mods_dir=self.mods,
            theme_name="light",
            tabs_path=self.base / "hub-tabs.json",
            launcher=self.launcher,
            loader=lambda _src: [],
            start_watchdog=False,
        )

    def tearDown(self):
        if self.app is not None:
            self.app.close()
            self.app = None
        self.patcher.stop()
        gc.collect()
        self._tmp.cleanup()

    def settle(self):
        self.app.main_window.root.update()
        self.app.main_window.root.update_idletasks()

    def texts(self, widget) -> list[str]:
        result = []
        try:
            text = widget.cget("text")
        except Exception:
            text = ""
        if text:
            result.append(str(text))
        for child in widget.winfo_children():
            result.extend(self.texts(child))
        return result

    def mod_tab(self, window, mod_id="alpha"):
        return next(t for t in window.model_window.tabs if t.kind == MOD and t.target == mod_id)

    # --- вкладки одного мода ---------------------------------------------------------------
    def test_open_two_tabs_of_the_same_mod(self):
        win = self.app.main_window
        first = win.open_mod("alpha")
        second = win.open_mod("alpha")
        self.assertIsNotNone(first)
        self.assertIsNotNone(second)
        self.assertEqual([t.instance for t in win.model_window.tabs if t.kind == MOD], [1, 2])
        titles = [win.strip._tabs[t.id].title for t in win.model_window.tabs if t.kind == MOD]
        self.assertEqual(titles, ["Альфа", "Альфа (2)"])
        self.assertIsNot(win._tab_mods[first.id].widget, win._tab_mods[second.id].widget)
        self.assertEqual(win.strip.selected(), second.id)
        self.assertEqual(len(self.app.windows), 1)

    def test_duplicate_restores_state(self):
        win = self.app.main_window
        tab = win.open_mod("alpha")
        win._tab_mods[tab.id].var.set("черновик")
        tab.dirty = True                      # дублирование переносит и незавершённое состояние
        duplicate = win.duplicate_tab(tab.id)
        self.assertIsNotNone(duplicate)
        self.assertEqual(duplicate.instance, 2)
        self.assertEqual(duplicate.state, {"text": "черновик"})
        self.assertEqual(win._tab_mods[duplicate.id].var.get(), "черновик")
        self.assertEqual(win.model_window.active, duplicate.id)
        # исходная вкладка не изменилась
        self.assertEqual(win._tab_mods[tab.id].var.get(), "черновик")

    # --- падение мода не закрывает другие --------------------------------------------------
    def test_crash_is_isolated_in_its_tab(self):
        win = self.app.main_window
        alpha = win.open_mod("alpha")
        boom = win.open_mod("boom")
        self.assertIsNotNone(boom)
        self.assertNotIn(boom.id, win._tab_mods)
        texts = self.texts(win._frames[boom.id])
        self.assertTrue(any("Мод упал: сбой сборки" in text for text in texts), texts)
        self.assertIn("Перезапустить вкладку", texts)
        # другая вкладка жива
        self.assertIn(alpha.id, win._tab_mods)
        self.assertTrue(win._tab_mods[alpha.id].widget.winfo_exists())
        self.assertEqual(len([t for t in win.model_window.tabs if t.kind == MOD]), 2)
        # перезапуск снова показывает ошибку, окно не падает
        win.restart_tab(boom.id)
        self.assertTrue(any("Мод упал: сбой сборки" in text
                            for text in self.texts(win._frames[boom.id])))

    def test_separate_process_mod_does_not_leave_a_tab(self):
        win = self.app.main_window
        result = win.open_mod("separate")
        self.assertIsNone(result)
        self.assertEqual(self.launched, ["separate"])
        self.assertEqual([t.kind for t in win.model_window.tabs], [HOME])
        self.assertEqual(win.strip.keys(), [win.model_window.tabs[0].id])

    # --- закрытие ---------------------------------------------------------------------------
    def test_tab_close_can_be_cancelled_by_mod(self):
        win = self.app.main_window
        tab = win.open_mod("alpha")
        mod = win._tab_mods[tab.id]
        mod.allow_close = False
        self.assertFalse(win.close_tab(tab.id))
        self.assertIsNotNone(win.model_tab(tab.id))
        mod.allow_close = True
        self.assertTrue(win.close_tab(tab.id))
        self.assertIsNone(win.model_tab(tab.id))

    def test_close_others_keeps_home_and_selected(self):
        win = self.app.main_window
        first = win.open_mod("alpha")
        win.open_mod("beta")
        win.open_service("settings")
        win.close_others(first.id)
        self.assertEqual([t.kind for t in win.model_window.tabs], [HOME, MOD])
        self.assertEqual(win.model_window.tabs[1].id, first.id)

    # --- отрыв и возврат -------------------------------------------------------------------
    def test_tear_off_creates_toplevel_and_restores_state(self):
        win = self.app.main_window
        tab = win.open_mod("alpha")
        win._tab_mods[tab.id].var.set("в новом окне")
        tab.dirty = True                      # отрыв сохраняет состояние, а не перезапускает с нуля
        target = win.tear_off(tab.id)
        self.assertIsNotNone(target)
        self.assertFalse(target.main)
        self.assertEqual(len(self.app.windows), 2)
        torn = self.app.windows[target.id]
        self.assertIsInstance(torn.root, self.tk.Toplevel)
        self.assertEqual(torn._tab_mods[tab.id].var.get(), "в новом окне")
        self.assertNotIn(tab.id, [t.id for t in win.model_window.tabs])
        # возврат на полосу главного окна
        back = torn.tear_off(tab.id, target_window_id=win.window_id)
        self.assertEqual(back.id, win.window_id)
        self.assertEqual(len(self.app.windows), 1)
        self.assertEqual(win._tab_mods[tab.id].var.get(), "в новом окне")

    def test_close_last_tab_of_torn_window_closes_it(self):
        win = self.app.main_window
        tab = win.open_mod("alpha")
        target = win.tear_off(tab.id)
        torn = self.app.windows[target.id]
        self.assertTrue(torn.close_tab(tab.id))
        self.assertEqual(len(self.app.model.windows), 1)
        self.assertEqual(len(self.app.windows), 1)
        self.assertFalse(torn.root.winfo_exists())

    def test_closing_torn_window_does_not_cancel_main_timers(self):
        win = self.app.main_window
        tab = win.open_mod("alpha")
        target = win.tear_off(tab.id)
        torn = self.app.windows[target.id]
        fired = []
        win.root.after(20, lambda: fired.append(True))
        torn.close_tab(tab.id)
        for _ in range(100):
            win.root.update()
            if fired:
                break
            time.sleep(0.01)
        self.assertTrue(fired, "таймер главного окна отменён при закрытии оторванного")

    # --- служебные страницы ----------------------------------------------------------------
    def test_service_page_is_one_per_window(self):
        win = self.app.main_window
        win.catalog_loaded = True
        first = win.open_service("catalog")
        again = win.open_service("Каталог модов")
        self.assertIs(first, again)
        self.assertEqual(len([t for t in win.model_window.tabs if t.kind == SERVICE]), 1)
        win.open_service("history")
        win.open_service("log")
        win.open_service("settings")
        self.assertEqual(len([t for t in win.model_window.tabs if t.kind == SERVICE]), 4)
        self.assertIsNotNone(getattr(win, "history_tree", None))
        self.assertIsNotNone(getattr(win, "log_text", None))
        self.assertIsNotNone(getattr(win, "_settings_page", None))

    # --- восстановление --------------------------------------------------------------------
    def test_restore_from_saved_json(self):
        win = self.app.main_window
        tab = win.open_mod("alpha")
        win._tab_mods[tab.id].var.set("сохранено")
        self.app.save_now()
        saved = json.loads((self.base / "hub-tabs.json").read_text(encoding="utf-8"))
        mod_row = next(t for w in saved["windows"] for t in w["tabs"] if t["kind"] == "mod")
        self.assertEqual(mod_row["state"], {"text": "сохранено"})

        self.app.close()
        self.app = self.make_app()
        self.app.start()
        restored = self.mod_tab(self.app.main_window)
        self.assertEqual(self.app.main_window._tab_mods[restored.id].var.get(), "сохранено")

    def test_busy_tab_is_not_resumed_and_writes_note(self):
        win = self.app.main_window
        tab = win.open_mod("alpha")
        win._tab_mods[tab.id].var.set("незавершённое")
        tab.dirty = True
        self.app.save_now()

        self.app.close()
        self.app = self.make_app()
        self.app.start()
        restored = self.mod_tab(self.app.main_window)
        self.assertEqual(self.app.main_window._tab_mods[restored.id].var.get(), "начало")
        self.assertIn(RESTORE_NOTE, self.app.main_window._tab_logs[restored.id])
        self.assertIn(RESTORE_NOTE, self.app.main_window._tab_log_widgets[restored.id].get("1.0", "end"))


if __name__ == "__main__":
    unittest.main()