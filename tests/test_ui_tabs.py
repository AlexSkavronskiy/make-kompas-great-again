"""Полоса вкладок (mkga/ui/tabs.py). Нужен дисплей, без него тесты пропускаются."""

from __future__ import annotations

import gc
import unittest

from tests.test_ui import display_available


@unittest.skipUnless(display_available(), "нет дисплея для tkinter")
class TabStripTests(unittest.TestCase):
    def setUp(self) -> None:
        import tkinter as tk
        from mkga.ui.tabs import TabStrip
        from mkga.ui.theme import LIGHT, apply_theme

        self.tk = tk
        self.root = tk.Tk()
        self.root.geometry("900x120+0+0")
        self.theme = apply_theme(self.root, LIGHT)
        self.events: list = []
        self.strip = TabStrip(
            self.root,
            on_select=lambda key: self.events.append(("select", key)),
            on_close=lambda key: self.events.append(("close", key)),
            on_new=lambda: self.events.append(("new",)),
            on_reorder=lambda keys: self.events.append(("reorder", keys)),
            on_tear_off=lambda key, x, y: self.events.append(("tear", key, x, y)),
            on_context=lambda key, event: self.events.append(("context", key)),
        )
        self.strip.pack(fill="x")
        self.root.update()

    def tearDown(self) -> None:
        self.root.destroy()
        # картинки темы и виджеты держит сам тест: отпустить их здесь, иначе сборщик мусора удалит их
        # позже в чужом потоке (Tcl_AsyncDelete роняет процесс)
        for name in ("strip", "theme", "root", "events"):
            self.__dict__.pop(name, None)
        gc.collect()  # объекты Tk удаляются в главном потоке

    # --- помощники -------------------------------------------------------------------
    def settle(self) -> None:
        self.root.update()
        self.root.update_idletasks()

    def canvas(self):
        return self.strip._canvas

    def center(self, key) -> tuple[int, int]:
        x0, y0, x1, y1 = self.strip._tab_rect(key)
        return (x0 + x1) // 2, (y0 + y1) // 2

    def close_center(self, key) -> tuple[int, int]:
        left, right, _hl, _hr = self.strip._close_geometry(key)
        _x0, y0, _x1, y1 = self.strip._tab_rect(key)
        return (left + right) // 2, (y0 + y1) // 2

    def press(self, x: int, y: int, button: int = 1, release: bool = True) -> None:
        self.canvas().event_generate(f"<ButtonPress-{button}>", x=int(x), y=int(y))
        self.settle()
        if release:
            self.canvas().event_generate(f"<ButtonRelease-{button}>", x=int(x), y=int(y))
            self.settle()

    def drag(self, start: tuple[int, int], points: list[tuple[int, int]]) -> None:
        self.canvas().event_generate("<ButtonPress-1>", x=int(start[0]), y=int(start[1]))
        self.settle()
        for x, y in points:
            self.canvas().event_generate(
                "<B1-Motion>", x=int(x), y=int(y),
                rootx=self.canvas().winfo_rootx() + int(x),
                rooty=self.canvas().winfo_rooty() + int(y),
            )
            self.settle()
        self.canvas().event_generate("<ButtonRelease-1>")
        self.settle()

    def texts(self) -> list[str]:
        canvas = self.canvas()
        return [canvas.itemcget(item, "text") for item in canvas.find_all()
                if canvas.type(item) == "text"]

    # --- API --------------------------------------------------------------------------
    def test_add_select_keys_and_insert_index(self) -> None:
        self.strip.add("home", "")
        self.strip.add("a", "Каталог")
        self.strip.add("b", "GitCAD")
        self.strip.add("c", "Агент", index=1)
        self.assertEqual(self.strip.keys(), ["home", "c", "a", "b"])
        self.assertEqual(self.strip.selected(), "home")
        self.strip.select("a")
        self.assertEqual(self.strip.selected(), "a")
        self.assertEqual(self.events, [])                     # программный выбор без on_select
        self.strip.remove("a")
        self.assertEqual(self.strip.keys(), ["home", "c", "b"])
        self.assertEqual(self.strip.selected(), "b")          # сосед справа
        self.strip.select("home")
        self.strip.remove("home")
        self.assertEqual(self.strip.selected(), "c")

    def test_duplicate_and_missing_keys_raise(self) -> None:
        self.strip.add("a", "A")
        with self.assertRaises(ValueError):
            self.strip.add("a", "Ещё")
        with self.assertRaises(KeyError):
            self.strip.remove("нет")
        with self.assertRaises(KeyError):
            self.strip.select("нет")
        with self.assertRaises(KeyError):
            self.strip.set_title("нет", "x")

    def test_set_title_dirty_and_icon(self) -> None:
        icon = self.tk.PhotoImage(master=self.root, width=16, height=16)
        self.strip.add("a", "Старое")
        self.strip.set_title("a", "Новое")
        self.strip.set_icon("a", icon)
        self.strip.set_dirty("a", True)
        tab = self.strip._tabs["a"]
        self.assertEqual(tab.title, "Новое")
        self.assertIs(tab.icon, icon)
        self.assertTrue(tab.dirty)
        self.assertIn("Новое", self.texts())

    # --- мышь -------------------------------------------------------------------------
    def test_click_selects_and_fires_callback(self) -> None:
        self.strip.add("home", "")
        self.strip.add("a", "Каталог")
        self.strip.add("b", "GitCAD")
        self.settle()
        self.press(*self.center("a"))
        self.assertEqual(self.strip.selected(), "a")
        self.press(*self.center("a"))
        self.press(*self.center("b"))
        self.assertEqual(self.strip.selected(), "b")
        self.assertEqual(self.events, [("select", "a"), ("select", "b")])

    def test_close_cross_middle_and_non_closable(self) -> None:
        self.strip.add("a", "Каталог", closable=True)
        self.strip.add("b", "GitCAD", closable=False)
        self.settle()
        self.press(*self.close_center("a"))
        self.press(*self.center("b"), button=2)  # не закрывается
        self.press(*self.center("a"), button=2)
        self.assertEqual([e for e in self.events if e[0] == "close"],
                         [("close", "a"), ("close", "a")])
        self.assertEqual(self.strip.keys(), ["a", "b"])   # удаляет владелец

    def test_dirty_dot_instead_of_cross_until_hover(self) -> None:
        self.strip.add("a", "Каталог")
        self.strip.add("b", "GitCAD", closable=False)
        self.strip.set_dirty("a", True)
        self.strip.set_dirty("b", True)
        self.assertEqual(self.strip._close_kind("a"), "dot")
        self.assertEqual(self.strip._close_kind("b"), "dot")
        self.strip._hover = ("tab", "a")
        self.assertEqual(self.strip._close_kind("a"), "cross")
        self.strip._hover = ("close", "a")
        self.assertEqual(self.strip._close_kind("a"), "cross")
        self.strip._hover = ("tab", "b")
        self.assertEqual(self.strip._close_kind("b"), "dot")  # закрыть нельзя, точка остаётся
        self.strip.set_dirty("a", False)
        self.strip._hover = None
        self.assertEqual(self.strip._close_kind("a"), "cross")

    def test_context_menu_on_right_click(self) -> None:
        self.strip.add("a", "Каталог")
        self.settle()
        self.press(*self.center("a"), button=3)
        self.assertIn(("context", "a"), self.events)

    def test_new_button(self) -> None:
        self.strip.add("a", "Каталог")
        self.settle()
        layout = self.strip._layout
        self.press(layout["plus_x"] + layout["plus_w"] // 2, layout["h"] // 2)
        self.assertIn(("new",), self.events)

    def test_reorder_by_drag(self) -> None:
        for key, title in (("a", "A"), ("b", "B"), ("c", "C")):
            self.strip.add(key, title)
        self.strip.select("a")
        self.settle()
        start = self.center("a")
        x0, _y0, x1, _y1 = self.strip._tab_rect("c")
        self.drag(start, [(x1 + 2, start[1])])
        reordered = [event[1] for event in self.events if event[0] == "reorder"]
        self.assertTrue(reordered)
        self.assertEqual(reordered[-1], ["b", "c", "a"])
        self.assertEqual(self.strip.keys(), ["b", "c", "a"])
        self.assertFalse([event for event in self.events if event[0] == "tear"])

    def test_drag_onto_tab_center_takes_its_place(self) -> None:
        for key, title in (("a", "A"), ("b", "B"), ("c", "C")):
            self.strip.add(key, title)
        self.strip.select("b")
        self.settle()
        self.drag(self.center("b"), [self.center("a")])
        self.assertEqual(self.strip.keys(), ["b", "a", "c"])
        reordered = [event[1] for event in self.events if event[0] == "reorder"]
        self.assertEqual(reordered[-1], ["b", "a", "c"])

    def test_tear_off_after_vertical_drag(self) -> None:
        self.strip.add("a", "Каталог")
        self.settle()
        start = self.center("a")
        far_y = self.strip._layout["h"] + self.theme.px(45)
        self.drag(start, [(start[0], far_y)])
        tears = [event for event in self.events if event[0] == "tear"]
        self.assertEqual(len(tears), 1)
        key, x_root, y_root = tears[0][1:]
        self.assertEqual(key, "a")
        self.assertGreater(y_root, self.canvas().winfo_rooty() + self.strip._layout["h"])
        self.assertEqual(self.strip.keys(), ["a"])       # порядок не менялся

    def test_small_vertical_drag_does_not_tear_off(self) -> None:
        self.strip.add("a", "Каталог")
        self.settle()
        start = self.center("a")
        near_y = self.strip._layout["h"] + self.theme.px(10)
        self.drag(start, [(start[0], near_y)])
        self.assertFalse([event for event in self.events if event[0] == "tear"])

    # --- прокрутка, elision, координаты ------------------------------------------------
    def test_tabs_shrink_to_min_and_arrows_scroll(self) -> None:
        self.root.geometry("500x120+0+0")
        self.strip.add("home", "")
        for index in range(12):
            self.strip.add(f"m{index}", f"Мод номер {index} с длинным именем")
        self.settle()
        self.assertTrue(self.strip.overflow)
        for key in self.strip.keys():
            minimum = self.theme.px(44) if key == "home" else self.theme.px(110)
            self.assertGreaterEqual(self.strip._tabs[key].width, minimum)
        self.assertEqual(self.strip.scroll_offset, 0)
        layout = self.strip._layout
        self.press(layout["area_x1"] - layout["arrow"] // 2, layout["h"] // 2)
        self.assertGreater(self.strip.scroll_offset, 0)
        self.press(layout["arrow"] // 2, layout["h"] // 2)
        self.assertEqual(self.strip.scroll_offset, 0)
        self.assertEqual(self.strip.insert_index_at(self.canvas().winfo_rootx() + layout["view_x1"] + 1),
                         len(self.strip.keys()))

    def test_home_tab_is_narrow_and_has_house(self) -> None:
        self.strip.add("home", "")
        self.settle()
        self.assertLessEqual(self.strip._tabs["home"].width, self.theme.px(44))
        self.assertIn("⌂", self.texts())

    def test_long_title_elided_on_canvas(self) -> None:
        long_title = "Очень длинное название вкладки, которое никак не помещается"
        self.root.geometry("360x120+0+0")
        self.strip.add("a", long_title)
        self.settle()
        short = self.strip.elide_title(long_title, 90)
        self.assertTrue(short.endswith("…"))
        self.assertNotEqual(short, long_title)
        self.assertLessEqual(self.strip._measure(short), 90)
        self.assertEqual(self.strip.elide_title("Коротко", 500), "Коротко")
        shown = [text for text in self.texts() if text.startswith("Очень")]
        self.assertTrue(shown)
        self.assertTrue(shown[0].endswith("…"))

    def test_drop_target_and_insert_index(self) -> None:
        for key, title in (("a", "A"), ("b", "B"), ("c", "C")):
            self.strip.add(key, title)
        self.settle()
        x0 = self.strip.winfo_rootx()
        y0 = self.strip.winfo_rooty()
        self.assertTrue(self.strip.drop_target_at(x0 + 5, y0 + 5))
        self.assertFalse(self.strip.drop_target_at(x0 - 1, y0 + 5))
        self.assertFalse(self.strip.drop_target_at(x0 + 5, y0 + self.strip.winfo_height() + 1))
        x0, _y0, x1, _y1 = self.strip._tab_rect("a")
        self.assertEqual(self.strip.insert_index_at(self.canvas().winfo_rootx() + x0 + 1), 0)
        self.assertEqual(self.strip.insert_index_at(self.canvas().winfo_rootx() + x1 + 2), 1)
        last = self.strip._tab_rect("c")
        self.assertEqual(self.strip.insert_index_at(self.canvas().winfo_rootx() + last[2] + 2), 3)

    # --- клавиатура и тема --------------------------------------------------------------
    def test_keyboard_shortcuts(self) -> None:
        self.strip.add("home", "")
        self.strip.add("a", "Каталог")
        self.strip.add("b", "GitCAD", closable=False)
        self.strip.bind_shortcuts(self.root)
        self.strip.bind_shortcuts(self.root)  # повторный вызов не должен дублировать обработчики
        self.settle()
        # Нажатия вызываются напрямую: event_generate клавиш зависит от фокуса X (под Xvfb без оконного менеджера
        # фокус бывает у чужого окна, а focus_force иногда роняет Tk). Привязка к окну проверяется отдельно.
        self.assertTrue(self.root.bind("<Control-Tab>"))
        press = lambda seq: self.strip.shortcuts[seq]()  # noqa: E731
        press("<Control-Tab>")
        self.settle()
        self.assertEqual(self.strip.selected(), "a")
        press("<Control-Tab>")
        self.settle()
        self.assertEqual(self.strip.selected(), "b")
        press("<Control-Shift-Tab>")
        self.settle()
        self.assertEqual(self.strip.selected(), "a")
        self.assertIn(("select", "a"), self.events)
        press("<Control-w>")
        self.settle()
        self.assertIn(("close", "a"), self.events)
        self.strip.select("b")
        press("<Control-w>")
        self.settle()
        self.assertEqual(len([e for e in self.events if e[0] == "close"]), 1)
        press("<Control-t>")
        self.settle()
        self.assertIn(("new",), self.events)

    def test_dark_theme_and_refresh(self) -> None:
        from dataclasses import replace
        from mkga.ui.theme import DARK
        self.root._mkga_theme = replace(self.theme, palette=DARK)
        self.strip.refresh_theme()
        self.settle()
        self.assertEqual(self.strip._palette.name, "dark")
        self.assertEqual(str(self.strip._canvas.cget("background")).lower(), DARK.surface.lower())
        self.assertEqual(self.strip._content_bg.lower(), DARK.bg.lower())


if __name__ == "__main__":
    unittest.main()