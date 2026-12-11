"""Моды во вкладках хаба (T10): open_in_tab, вкладка ModWindow и команда open.

Тесты без дисплея проверяют решения runner и CLI. Настоящие Tk-виджеты создаются только
в классе с проверкой display_available().
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

from mkga.__main__ import main
from mkga.launcher import mod_command, open_command
from mkga.manifest import ManifestError, parse_manifest
from mkga.runner import ModTabError, open_in_tab
from tests.helpers import good_manifest

ROOT = Path(__file__).resolve().parent.parent


def _tab_class(body: str) -> str:
    """Класс результата build_tab, который не требует Tk."""
    return (
        "class _Tab:\n"
        "    def __init__(self, widget):\n"
        "        self.widget = widget\n"
        "    def state(self):\n"
        "        return {}\n"
        "    def restore(self, state):\n"
        "        pass\n"
        "    def close(self):\n"
        "        return True\n"
        f"{body}\n"
    )


class _TabHandle:
    def __init__(self) -> None:
        self.titles: list[str] = []
        self.dirty: list[bool] = []
        self.callbacks: list = []

    def set_title(self, title: str) -> None:
        self.titles.append(title)

    def set_dirty(self, dirty: bool) -> None:
        self.dirty.append(dirty)

    def on_close(self, callback) -> None:
        self.callbacks.append(callback)


class ModTabsTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.mod = self.tmp / "mods" / "demo-mod"
        self.mod.mkdir(parents=True)
        self.data_root = self.tmp / "data"
        self.log_lines: list[str] = []

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def write_mod(self, code: str, **manifest_changes) -> None:
        manifest = good_manifest(kompas_versions=[24])
        manifest.update(manifest_changes)
        (self.mod / "mkga-mod.json").write_text(
            json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
        (self.mod / "main.py").write_text(code, encoding="utf-8")

    def open(self, **kwargs):
        return open_in_tab(self.mod, object(), tab=_TabHandle(), data_root=self.data_root,
                           log=self.log_lines.append, **kwargs)

    # --- решение: вкладка или отдельный процесс -------------------------------------------------
    def test_separate_manifest_returns_none_without_loading_code(self) -> None:
        self.write_mod("raise RuntimeError('этот файл даже не должен загрузиться')\n", process="separate")
        self.assertIsNone(self.open())

    def test_real_kompas_tab_connects_directly_and_logs_version_once(self) -> None:
        # Вкладка подключается обычным connect() в потоке вызова: ядро (com_iface, model3d) берёт у
        # объектов _oleobj_, которого нет у посредника com_thread.ComProxy (живой v25, 11.12.2026).
        from unittest import mock
        from mkga.core.fake import make_fake_kompas
        self.write_mod("import tkinter\n"
                       "def build_tab(ctx, parent):\n"
                       "    import builtins; builtins._mkga_tab_ctx = ctx\n"
                       "    return object()\n")
        fake = make_fake_kompas()
        with mock.patch("mkga.core.kompas.connect", return_value=fake) as connect:
            try:
                self.open()
            except Exception:
                pass
            import builtins
            ctx = builtins._mkga_tab_ctx
            del builtins._mkga_tab_ctx
            self.assertIs(ctx.kompas(), fake)
            ctx.reset_kompas()                     # окно переподключается в каждом рабочем потоке
            self.assertIs(ctx.kompas(), fake)
        self.assertEqual(connect.call_count, 2)
        self.assertEqual(sum("24.0.3" in line for line in self.log_lines), 1, self.log_lines)

    def test_entry_without_build_tab_returns_none(self) -> None:
        self.write_mod("def run(ctx):\n    return 'окно'\n")
        self.assertIsNone(self.open())

    def test_missing_entry_is_mod_tab_error_with_traceback(self) -> None:
        self.write_mod("def run(ctx):\n    pass\n")
        (self.mod / "main.py").unlink()
        with self.assertRaises(ModTabError) as caught:
            self.open()
        self.assertIn("не удалось загрузить код", str(caught.exception))
        self.assertIn("Traceback", "".join(self.log_lines))

    def test_raising_build_tab_is_mod_tab_error_with_traceback(self) -> None:
        self.write_mod("def build_tab(ctx, parent):\n    raise RuntimeError('мод сломался')\n")
        with self.assertRaises(ModTabError) as caught:
            self.open()
        self.assertIn("мод сломался", str(caught.exception))
        self.assertIn("RuntimeError", "".join(self.log_lines))

    # --- результат build_tab --------------------------------------------------------------------
    def test_tab_mod_result_is_returned_as_is(self) -> None:
        self.write_mod(_tab_class(
            "MARK = object()\n"
            "def build_tab(ctx, parent):\n"
            "    return _Tab(MARK)\n"
        ))
        first = self.open()
        second = self.open()
        self.assertIsNotNone(first)
        self.assertEqual(first.state(), {})
        self.assertIsNone(first.restore({"x": 1}))
        self.assertIs(first.close(), True)
        self.assertIs(first.widget, second.widget)  # один entry-модуль на путь

    def test_bare_widget_is_wrapped(self) -> None:
        self.write_mod("def build_tab(ctx, parent):\n    return 'голый виджет'\n")
        with mock.patch("mkga.runner._is_widget", side_effect=lambda value: value == "голый виджет"):
            tab = self.open()
        self.assertIsNotNone(tab)
        self.assertEqual(tab.widget, "голый виджет")
        self.assertEqual(tab.state(), {})
        self.assertIsNone(tab.restore({}))
        self.assertIs(tab.close(), True)

    def test_invalid_result_is_an_error(self) -> None:
        self.write_mod("def build_tab(ctx, parent):\n    return 42\n")
        with self.assertRaises(ModTabError) as caught:
            self.open()
        self.assertIn("build_tab", str(caught.exception))

    # --- контекст -------------------------------------------------------------------------------
    def test_context_has_data_versions_tab_and_fake_kompas(self) -> None:
        handle = _TabHandle()
        self.write_mod(_tab_class(
            "def build_tab(ctx, parent):\n"
            "    return _Tab((ctx.mod_id, ctx.data_dir, ctx.tested_versions, ctx.tab,\n"
            "                  ctx.backups is not None, ctx.kompas().version))\n"
        ))
        tab = open_in_tab(self.mod, object(), tab=handle, data_root=self.data_root,
                          fake_kompas=True, log=self.log_lines.append)
        self.assertIsNotNone(tab)
        mod_id, data_dir, tested, ctx_tab, has_backups, version = tab.widget
        self.assertEqual(mod_id, "demo-mod")
        self.assertEqual(data_dir, self.data_root / "demo-mod")
        self.assertTrue(data_dir.is_dir())
        self.assertEqual(tested, (24,))
        self.assertIs(ctx_tab, handle)
        self.assertTrue(has_backups)
        self.assertEqual(version, (24, 0, 3, 0))


class ManifestProcessTests(unittest.TestCase):
    def test_missing_process_means_tab(self) -> None:
        self.assertEqual(parse_manifest(good_manifest()).process, "tab")

    def test_process_values(self) -> None:
        self.assertEqual(parse_manifest(good_manifest(process="tab")).process, "tab")
        self.assertEqual(parse_manifest(good_manifest(process="separate")).process, "separate")

    def test_bad_process(self) -> None:
        with self.assertRaises(ManifestError):
            parse_manifest(good_manifest(process="window"))


class OpenCommandTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_open_command_matches_run_command_shape(self) -> None:
        self.assertEqual(open_command("C:/m", "demo-mod")[-4:], ["--mods-dir", "C:/m", "open", "demo-mod"])
        self.assertEqual(open_command("C:/m", "demo-mod")[:-4], mod_command("C:/m", "demo-mod")[:-4])

    def test_open_forwards_to_running_hub(self) -> None:
        from mkga import single_instance as si

        seen: list[dict] = []
        arrived = threading.Event()

        def handler(cmd: dict) -> None:
            seen.append(cmd)
            arrived.set()

        with mock.patch.dict(os.environ, {"MKGA_HOME": str(self.tmp)}):
            server = si.InstanceServer(handler)
            try:
                code = main(["open", "demo-mod"])
                self.assertEqual(code, 0)
                self.assertTrue(arrived.wait(2))
            finally:
                server.close()
        self.assertEqual(seen[0]["cmd"], "open_mod")
        self.assertEqual(seen[0]["mod"], "demo-mod")

    def test_open_starts_browser_with_initial_command(self) -> None:
        calls: list[tuple] = []
        fake = types.ModuleType("mkga.ui.browser")

        def run_browser(registry, mods_dir, initial=None):
            calls.append((registry, mods_dir, initial))

        fake.run_browser = run_browser
        with mock.patch.dict(os.environ, {"MKGA_HOME": str(self.tmp)}), \
                mock.patch("mkga.single_instance.send_command", return_value=False), \
                mock.patch.dict(sys.modules, {"mkga.ui.browser": fake}):
            code = main(["--registry", "reg.json", "--mods-dir", str(self.tmp / "mods"),
                         "open", "demo-mod"])
        self.assertEqual(code, 0)
        self.assertEqual(calls, [("reg.json", self.tmp / "mods",
                                  {"cmd": "open_mod", "mod": "demo-mod"})])

    def test_open_falls_back_to_run_when_browser_is_missing(self) -> None:
        with mock.patch("mkga.single_instance.send_command", return_value=False), \
                mock.patch.dict(sys.modules, {"mkga.ui.browser": None}), \
                mock.patch("mkga.__main__.run_mod", return_value=0) as run:
            code = main(["--mods-dir", str(self.tmp / "mods"), "open", "demo-mod"])
        self.assertEqual(code, 0)
        run.assert_called_once()
        self.assertEqual(run.call_args.args[:2], (self.tmp / "mods", "demo-mod"))

    def test_gui_tabs_sets_environment_before_launch(self) -> None:
        fake = types.ModuleType("mkga.gui")
        fake.launch = mock.Mock()
        with mock.patch.dict(os.environ, {"MKGA_HUB_TABS": "0"}), \
                mock.patch.dict(sys.modules, {"mkga.gui": fake}):
            self.assertEqual(main(["gui", "--tabs"]), 0)
            self.assertEqual(os.environ.get("MKGA_HUB_TABS"), "1")
        self.assertNotEqual(os.environ.get("MKGA_HUB_TABS"), "1")  # patch.dict вернул окружение
        fake.launch.assert_called_once()

    def test_gui_default_is_tabs_and_classic_is_old_hub(self) -> None:
        from mkga import gui
        mods = Path(self.tmp / "mods")
        with mock.patch("mkga.ui.browser.run_browser") as run_browser, \
                mock.patch.object(gui, "run_hub") as run_hub:
            gui.launch("reg", mods)
            run_browser.assert_called_once_with("reg", mods)
            run_hub.assert_not_called()
            run_browser.reset_mock()
            gui.launch("reg", mods, classic=True)
            run_hub.assert_called_once_with("reg", mods)
            run_browser.assert_not_called()

    def test_gui_classic_env_uses_old_hub(self) -> None:
        from mkga import gui
        mods = Path(self.tmp / "mods")
        with mock.patch.dict(os.environ, {"MKGA_HUB_CLASSIC": "1"}), \
                mock.patch("mkga.ui.browser.run_browser") as run_browser, \
                mock.patch.object(gui, "run_hub") as run_hub:
            gui.launch("reg", mods)
            run_hub.assert_called_once_with("reg", mods)
            run_browser.assert_not_called()

    def test_gui_classic_flag_passed_from_cli(self) -> None:
        fake = types.ModuleType("mkga.gui")
        fake.launch = mock.Mock()
        with mock.patch.dict(sys.modules, {"mkga.gui": fake}):
            self.assertEqual(main(["gui", "--classic"]), 0)
        fake.launch.assert_called_once()
        self.assertIs(fake.launch.call_args.kwargs.get("classic"), True)

    def test_gui_default_flag_is_classic_false(self) -> None:
        fake = types.ModuleType("mkga.gui")
        fake.launch = mock.Mock()
        with mock.patch.dict(sys.modules, {"mkga.gui": fake}):
            self.assertEqual(main(["gui"]), 0)
        fake.launch.assert_called_once()
        self.assertIs(fake.launch.call_args.kwargs.get("classic"), False)


try:
    import tkinter as tk
except ImportError:
    tk = None

from tests.test_ui import display_available  # noqa: E402


@unittest.skipUnless(display_available(), "нет дисплея для tkinter")
class TkTabTests(unittest.TestCase):
    def setUp(self) -> None:
        from mkga.ui.theme import LIGHT, apply_theme

        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.root = tk.Tk()
        self.root.title("Хаб")
        self.theme = apply_theme(self.root, LIGHT)
        self.frame = tk.Frame(self.root)
        self.frame.pack(fill="both", expand=True)
        self.root.update()

    def tearDown(self) -> None:
        try:
            self.root.destroy()
        except tk.TclError:
            pass
        self._tmp.cleanup()

    def test_mod_window_builds_inside_parent_without_own_root(self) -> None:
        from mkga.runner import ModContext
        from mkga.ui.window import ModWindow

        ctx = ModContext(mod_dir=self.tmp, data_dir=self.tmp / "data", mod_id="demo-mod")
        win = ModWindow(ctx, "Тест", parent=self.frame)
        self.assertTrue(win.embedded)
        self.assertIs(win.root, self.root)
        self.assertIs(win.page.master, self.frame)
        self.assertEqual(self.root.title(), "Хаб")
        self.assertIsNone(win.mainloop())
        self.assertIsNone(win.run())
        self.assertIs(win.close(), True)
        self.assertTrue(self.root.winfo_exists())

    def test_open_in_tab_with_real_widget_returns_adapter(self) -> None:
        mod = self.tmp / "widget-mod"
        mod.mkdir()
        (mod / "mkga-mod.json").write_text(json.dumps(
            good_manifest(id="widget-mod", kompas_versions=[24]), ensure_ascii=False), encoding="utf-8")
        (mod / "main.py").write_text(
            "from tkinter import ttk\n"
            "def build_tab(ctx, parent):\n"
            "    return ttk.Label(parent, text='Вкладка')\n", encoding="utf-8")
        tab = open_in_tab(mod, self.frame, tab=_TabHandle(), data_root=self.tmp / "data",
                          fake_kompas=True, log=lambda text: None)
        self.assertIsNotNone(tab)
        self.assertEqual(tab.widget.winfo_class(), "TLabel")
        self.assertEqual(tab.state(), {})
        self.assertIs(tab.close(), True)

    def test_template_builds_mod_window_tab(self) -> None:
        from mkga.tab_api import TabMod

        tab = open_in_tab(ROOT / "mods" / "_template", self.frame, tab=_TabHandle(),
                          data_root=self.tmp / "data", fake_kompas=True,
                          log=lambda text: None)
        self.assertIsNotNone(tab)
        self.assertIsInstance(tab, TabMod)
        self.assertEqual(tab.widget.winfo_class(), "TFrame")
        self.assertIs(tab.close(), True)
        self.assertTrue(self.root.winfo_exists())

    def test_components_builds_tab(self) -> None:
        from mkga.tab_api import TabMod

        tab = open_in_tab(ROOT / "mods" / "components", self.frame, tab=_TabHandle(),
                          data_root=self.tmp / "data", fake_kompas=True, log=lambda text: None)
        self.assertIsNotNone(tab)
        self.assertIsInstance(tab, TabMod)
        self.assertTrue(tab.widget.winfo_exists())
        state = tab.state()
        self.assertIn("standard", state)
        self.assertIn("size", state)
        self.assertIs(tab.close(), True)
        self.assertTrue(self.root.winfo_exists())

    def test_two_components_tabs_are_independent(self) -> None:
        first = open_in_tab(ROOT / "mods" / "components", self.frame, tab=_TabHandle(),
                            data_root=self.tmp / "data", fake_kompas=True, log=lambda text: None)
        second = open_in_tab(ROOT / "mods" / "components", self.frame, tab=_TabHandle(),
                             data_root=self.tmp / "data", fake_kompas=True, log=lambda text: None)
        self.assertIsNotNone(first)
        self.assertIsNotNone(second)
        self.assertIsNot(first.widget, second.widget)
        self.assertIsNot(first.win, second.win)

    def test_components_tab_state_roundtrip(self) -> None:
        first = open_in_tab(ROOT / "mods" / "components", self.frame, tab=_TabHandle(),
                            data_root=self.tmp / "data", fake_kompas=True, log=lambda text: None)
        win = first.win
        std_id = "din-912"
        if std_id not in win.catalog.standards:
            self.skipTest("din-912 нет в каталоге")
        win._select_standard(std_id)
        values = list(win.size_box.cget("values"))
        if len(values) < 2:
            self.skipTest("нет второго типоразмера")
        size = values[1]
        win.size_var.set(size)
        win._on_size_changed()
        state = first.state()
        self.assertEqual(state["standard"], std_id)
        self.assertEqual(state["size"], size)

        second = open_in_tab(ROOT / "mods" / "components", self.frame, tab=_TabHandle(),
                             data_root=self.tmp / "data", fake_kompas=True, log=lambda text: None)
        second.restore(state)
        self.assertEqual(second.win.std.id, std_id)
        self.assertEqual(second.win.size_var.get(), size)

    def test_versions_builds_tab(self) -> None:
        from mkga.tab_api import TabMod

        tab = open_in_tab(ROOT / "mods" / "versions", self.frame, tab=_TabHandle(),
                          data_root=self.tmp / "data", fake_kompas=True, log=lambda text: None)
        self.assertIsNotNone(tab)
        self.assertIsInstance(tab, TabMod)
        self.assertTrue(tab.widget.winfo_exists())
        self.assertEqual(tab.state(), {})
        self.assertTrue(self.root.winfo_exists())

    def test_agent_builds_tab(self) -> None:
        from mkga.tab_api import TabMod

        tab = open_in_tab(ROOT / "mods" / "agent", self.frame, tab=_TabHandle(),
                          data_root=self.tmp / "data", fake_kompas=True, log=lambda text: None)
        self.assertIsNotNone(tab)
        self.assertIsInstance(tab, TabMod)
        self.assertTrue(tab.widget.winfo_exists())
        self.assertEqual(tab.state(), {})
        self.assertIs(tab.close(), True)
        self.assertTrue(self.root.winfo_exists())

    def test_bom_builds_tab_and_restores_its_fields(self) -> None:
        from mkga.tab_api import TabMod

        tab = open_in_tab(ROOT / "mods" / "bom", self.frame, tab=_TabHandle(),
                          data_root=self.tmp / "data", fake_kompas=True, log=lambda text: None)
        self.assertIsNotNone(tab)
        self.assertIsInstance(tab, TabMod)
        self.assertTrue(tab.widget.winfo_exists())
        tab.restore({"assembly": "C:/проект/рама.a3d", "bar": "3000", "kerf": "2"})
        state = tab.state()
        self.assertEqual((state["assembly"], state["bar"], state["kerf"]), ("C:/проект/рама.a3d", "3000", "2"))
        self.assertIs(tab.close(), True)
        self.assertTrue(self.root.winfo_exists())


if __name__ == "__main__":
    unittest.main()
