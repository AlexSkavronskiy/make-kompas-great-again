"""Графика хаба со вкладками: разворот, изменение размера, переключение, закрытие, темы, масштаб 100% и 200%.

Поломка 11.12.2026 (Windows, 2880x1800 при 200%): самая широкая вкладка раздувала окно шире экрана,
`fit_min_size` клал всю страницу в прокручиваемый Canvas, и Windows оставлял на экране чёрные прямоугольники
и обрывки старой раскладки при развороте, колесе мыши и переключении вкладок. Здесь проверяется геометрия, которая
к этому вела, на настоящих модах из `mods/` и фейковом КОМПАС. Снимки экрана до и после полной перерисовки
(сама поломка пикселей) снимает `tools/check_tabs_render.py` на Windows.
"""

from __future__ import annotations

import gc
import os
import shutil
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

try:
    from mkga.ui import browser
    from mkga.ui.theme import enable_dpi_awareness
    # Как настоящий хаб: процесс знает масштаб Windows до первого окна Tk, иначе при 200% Windows отдаёт
    # тесту экран вдвое меньше (1440 вместо 2880) и растягивает окна сам.
    enable_dpi_awareness()
except ImportError:  # нет tkinter
    browser = None  # type: ignore[assignment]

from tests.test_ui import display_available  # noqa: E402  после enable_dpi_awareness

ROOT = Path(__file__).resolve().parent.parent
TAB_MODS = ("components", "versions", "agent", "bom")


def _wide_mod(mods: Path) -> None:
    """Мод, которому нужно 6000x4000 px: так ведёт себя каталог на экране, где шрифты крупнее."""
    from tests.test_ui_browser import write_mod
    write_mod(mods, "wide", "Широкий", (
        "import tkinter as tk\n"
        "def build_tab(ctx, parent):\n"
        "    frame = tk.Frame(parent, width=6000, height=4000)\n"
        "    frame.pack_propagate(False)\n"
        "    tk.Label(frame, text='x' * 50).pack()\n"
        "    return frame\n"))


@unittest.skipUnless(display_available(), "нет дисплея для tkinter")
class WideTabGeometryTests(unittest.TestCase):
    """Широкая вкладка не уводит окно в прокрутку и не делает его шире экрана."""

    def setUp(self):
        from tests.test_ui_browser import fake_open_in_tab
        self._tmp = tempfile.TemporaryDirectory()
        base = Path(self._tmp.name)
        self.mods = base / "mods"
        self.mods.mkdir()
        _wide_mod(self.mods)
        self.patcher = mock.patch("mkga.ui.browser.open_in_tab", side_effect=fake_open_in_tab)
        self.patcher.start()
        self.app = browser.BrowserApp(registry="demo", mods_dir=self.mods, theme_name="light",
                                      tabs_path=base / "tabs.json", launcher=lambda *a, **k: None,
                                      loader=lambda _s: [], start_watchdog=False, bundled=[])
        self.app.start()

    def tearDown(self):
        self.app.close()
        self.patcher.stop()
        gc.collect()
        self._tmp.cleanup()

    def test_wide_tab_does_not_scroll_or_overflow(self):
        win = self.app.main_window
        root = win.root
        win.open_mod("wide")
        root.update()
        win.fit_min_size()                       # mainloop зовёт его перед показом окна
        root.update()
        sw, sh = root.winfo_screenwidth(), root.winfo_screenheight()
        self.assertFalse(win.scrolling, "страница хаба не должна попадать в прокручиваемый Canvas")
        min_w, min_h = root.minsize()
        self.assertLessEqual(min_w, sw * 0.6)
        self.assertLessEqual(min_h, sh * 0.6)
        self.assertLessEqual(root.winfo_width(), sw)
        self.assertLessEqual(root.winfo_height(), sh)
        self.assertLess(win.page.winfo_reqwidth(), sw, "вкладка не должна раздувать запрошенный размер окна")

    def test_scrolling_cannot_be_turned_on(self):
        win = self.app.main_window
        win._set_scrolling(True)
        self.assertFalse(win.scrolling)


def _mods_available() -> bool:
    return all((ROOT / "mods" / m / "mkga-mod.json").is_file() for m in ("components", "versions", "agent"))


class _RealModsBase(unittest.TestCase):
    """Хаб с настоящими модами из mods/ во вкладках и фейковым КОМПАС. Подкласс задаёт тему и экран."""

    theme = "light"
    screen = "2880x1800@200"

    def setUp(self):
        from mkga.runner import open_in_tab
        self._env = mock.patch.dict(os.environ, {"MKGA_FAKE_SCREEN": self.screen, "MKGA_NO_UPDATE_CHECK": "1"})
        self._env.start()
        self._tmp = tempfile.TemporaryDirectory()
        base = Path(self._tmp.name)
        mods = base / "mods"
        mods.mkdir()
        for mod in TAB_MODS:
            shutil.copytree(ROOT / "mods" / mod, mods / mod)
        self.app = browser.BrowserApp(registry="demo", mods_dir=mods, theme_name=self.theme,
                                      tabs_path=base / "tabs.json", data_root=base / "data", fake_kompas=True,
                                      open_in_tab_fn=open_in_tab, launcher=lambda *a, **k: None,
                                      loader=lambda _s: [], bundled=[], log_dir=base / "log",
                                      start_watchdog=False)
        self.app.start()
        self.win = self.app.main_window
        self.root = self.win.root
        for mod in TAB_MODS:
            self.app.open_mod(mod)
            self.settle()
        self.win.fit_min_size()
        self.settle()

    def tearDown(self):
        self.app.close()
        gc.collect()
        self._tmp.cleanup()
        self._env.stop()

    def settle(self, seconds: float = 0.05):
        end = time.monotonic() + seconds
        while True:
            self.root.update()
            if time.monotonic() >= end:
                break
            time.sleep(0.01)

    def tabs(self):
        return list(self.app.model.windows[0].tabs)

    def select(self, tab):
        self.win._on_strip_select(tab.id)
        self.app._sync_all()
        self.settle()

    def screen_size(self):
        from mkga.ui.theme import screen_size
        return screen_size(self.root)

    def maximize(self, on: bool):
        sw, sh = self.screen_size()
        if on:
            self.root.geometry(f"{min(sw, self.root.winfo_screenwidth())}x"
                               f"{min(sh, self.root.winfo_screenheight()) - 60}+0+0")
        else:
            self.root.geometry(f"{self.theme_px(1240)}x{self.theme_px(740)}+0+0")
        self.settle(0.1)

    def theme_px(self, value: int) -> int:
        return self.win.theme.px(value)

    def assert_clean(self, where: str):
        """Окно не в прокрутке, не шире экрана; видна ровно одна вкладка, и она занимает всю область содержимого."""
        win, root = self.win, self.root
        self.assertFalse(win.scrolling, f"{where}: страница в прокрутке")
        # экран подменён MKGA_FAKE_SCREEN: окно хаба считает размеры от него, а не от экрана Xvfb/раннера
        screen_w = max(self.screen_size()[0], root.winfo_screenwidth())
        self.assertLessEqual(root.winfo_width(), screen_w, f"{where}: окно шире экрана")
        root.update_idletasks()
        content_w, content_h = win.content.winfo_width(), win.content.winfo_height()
        shown = [key for key, frame in win.frames.items() if frame.winfo_manager()]
        self.assertEqual(shown, [win._shown_tab], f"{where}: на экране не одна вкладка: {shown}")
        frame = win.frames[win._shown_tab]
        self.assertTrue(frame.winfo_viewable(), f"{where}: активная вкладка не показана")
        self.assertEqual((frame.winfo_width(), frame.winfo_height()), (content_w, content_h),
                         f"{where}: вкладка не заполняет область содержимого")
        for key, other in win.frames.items():
            if key != win._shown_tab:
                self.assertFalse(other.winfo_viewable(), f"{where}: скрытая вкладка {key} видна")
        mod = win._tab_mods.get(win._shown_tab)
        widget = getattr(mod, "widget", None)
        if widget is not None:
            self.assertTrue(widget.winfo_viewable(), f"{where}: мод во вкладке не показан")
            self.assertLessEqual(widget.winfo_width(), content_w, f"{where}: мод шире вкладки")

    def test_all_mods_open_in_tabs(self):
        targets = {t.target for t in self.tabs()}
        for mod in ("components", "versions", "agent"):
            self.assertIn(mod, targets)
        self.assert_clean("после открытия")

    def test_maximize_restore_and_switch(self):
        for rnd in range(2):
            for on in (True, False):
                self.maximize(on)
                self.assert_clean(f"разворот={on} круг {rnd}")
                for tab in self.tabs():
                    self.select(tab)
                    self.assert_clean(f"разворот={on} вкладка {tab.target or tab.kind}")

    def test_resize_ladder_on_every_tab(self):
        sw, sh = self.screen_size()
        sizes = [(int(sw * f), int(sh * f)) for f in (0.5, 0.95, 0.7, 0.6)]
        for tab in self.tabs():
            self.select(tab)
            for w, h in sizes:
                self.root.geometry(f"{min(w, self.root.winfo_screenwidth())}x{min(h, self.root.winfo_screenheight())}")
                self.settle()
                self.assert_clean(f"{tab.target or tab.kind} {w}x{h}")

    def test_maximize_on_one_tab_then_switch(self):
        for tab in self.tabs():
            self.select(tab)
            self.maximize(True)
            others = [t for t in self.tabs() if t.id != tab.id]
            self.select(others[0])
            self.assert_clean(f"разворот на {tab.target or tab.kind}, переход")
            self.maximize(False)
            self.assert_clean(f"возврат после {tab.target or tab.kind}")

    def test_close_and_reopen_tabs(self):
        for tab in [t for t in self.tabs() if t.kind != "home"]:
            self.win.close_tab(tab.id)
            self.app._sync_all()
            self.settle()
            self.assert_clean(f"закрыта {tab.target}")
        for mod in TAB_MODS:
            self.app.open_mod(mod)
            self.settle()
        self.maximize(True)
        self.assert_clean("открыты заново")

    def test_mouse_wheel_does_not_move_page(self):
        page = self.win.page
        x, y = page.winfo_x(), page.winfo_y()
        for tab in self.tabs():
            self.select(tab)
            self.root.event_generate("<MouseWheel>", delta=-120, x=10, y=10)
            self.settle()
            self.assertEqual((page.winfo_x(), page.winfo_y()), (x, y), "колесо сдвинуло страницу хаба")


@unittest.skipUnless(display_available() and _mods_available(), "нет дисплея или модов")
class Light200Tests(_RealModsBase):
    theme, screen = "light", "2880x1800@200"


@unittest.skipUnless(display_available() and _mods_available(), "нет дисплея или модов")
class Dark200Tests(_RealModsBase):
    theme, screen = "dark", "2880x1800@200"


@unittest.skipUnless(display_available() and _mods_available(), "нет дисплея или модов")
class Light100Tests(_RealModsBase):
    theme, screen = "light", "1920x1080@100"


@unittest.skipUnless(display_available() and _mods_available(), "нет дисплея или модов")
class Dark100Tests(_RealModsBase):
    theme, screen = "dark", "1366x768@100"


if __name__ == "__main__":
    unittest.main()
