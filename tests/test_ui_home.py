"""Тесты виджета домашней страницы. Нужен дисплей, без него пропускаются."""

import gc
import unittest

from tests.test_ui import display_available


@unittest.skipUnless(display_available(), "нет дисплея для tkinter")
class HomePageTests(unittest.TestCase):
    def setUp(self):
        import tkinter as tk
        from mkga.home_model import HomeTile
        from mkga.ui.home import HomePage
        from mkga.ui.theme import LIGHT, apply_theme

        self.tk = tk
        self.HomeTile = HomeTile
        self.HomePage = HomePage
        self.root = tk.Tk()
        self.theme = apply_theme(self.root, LIGHT)
        self.calls = {"mods": [], "services": [], "updates": 0, "pins": [], "queries": []}
        self.page = HomePage(
            self.root, self.theme,
            on_open_mod=self.calls["mods"].append,
            on_open_service=self.calls["services"].append,
            on_update=lambda: self.calls.__setitem__("updates", self.calls["updates"] + 1),
            on_pin=lambda mod_id, pinned: self.calls["pins"].append((mod_id, pinned)),
            on_search=self.calls["queries"].append,
        )
        self.page.grid(sticky="nsew")
        self.root.columnconfigure(0, weight=1)
        self.root.rowconfigure(0, weight=1)
        self.tiles = [
            HomeTile("alpha", "Альфа", "Винты и гайки", "", False, 2),
            HomeTile("beta", "Бета", "Чертёж детали", "", True, 3),
            HomeTile("gamma", "Гамма", "Работа с КОМПАС", "", False, None),
        ]

    def tearDown(self):
        self.root.destroy()
        for name in ("page", "theme", "root", "tiles"):   # отпустить объекты Tk в главном потоке
            self.__dict__.pop(name, None)
        gc.collect()

    def update(self):
        self.root.update()

    def test_refresh_shows_tiles_updates_and_links(self):
        self.page.refresh(self.tiles, "Есть обновления: хаб 0.3.3")
        self.update()
        self.assertEqual(len(self.page._tile_cards), 3)
        self.assertTrue(self.page.updates_row.winfo_manager())
        self.assertIn("0.3.3", self.page.updates_label.cget("text"))
        self.assertEqual(set(self.page.links), {"Каталог модов", "История изменений", "Журнал", "Настройки"})

    def test_click_tile_opens_mod(self):
        self.page.refresh(self.tiles, None)
        self.page._open_mod("alpha")
        self.assertEqual(self.calls["mods"], ["alpha"])

    def test_search_filters_by_name_description_and_id(self):
        self.page.refresh(self.tiles, None)
        self.page.search_var.set("ВИНТЫ")
        self.assertEqual([t.mod_id for t in self.page.visible_tiles()], ["alpha"])
        self.assertEqual(self.calls["queries"][-1], "ВИНТЫ")
        self.page.search_var.set("бета")
        self.assertEqual([t.mod_id for t in self.page.visible_tiles()], ["beta"])
        self.page.search_var.set("GAMMA")
        self.assertEqual([t.mod_id for t in self.page.visible_tiles()], ["gamma"])
        self.page.search_var.set("")
        self.assertEqual(len(self.page.visible_tiles()), 3)

    def test_updates_button_and_hide(self):
        self.page.refresh(self.tiles, None)
        self.assertFalse(self.page.updates_row.winfo_manager())
        self.page.refresh(self.tiles, "Есть обновления: Каталог 0.16.1")
        self.assertTrue(self.page.updates_row.winfo_manager())
        self.page.update_button.invoke()
        self.assertEqual(self.calls["updates"], 1)
        self.page.refresh(self.tiles, None)
        self.assertFalse(self.page.updates_row.winfo_manager())

    def test_service_links_call_callback(self):
        for title in ("Каталог модов", "История изменений", "Журнал", "Настройки"):
            self.page.links[title].invoke()
        self.assertEqual(self.calls["services"],
                         ["Каталог модов", "История изменений", "Журнал", "Настройки"])

    def test_pin_toggle_updates_tile_and_callback(self):
        self.page.refresh(self.tiles, None)
        self.page._toggle_pin("alpha")
        self.assertEqual(self.calls["pins"], [("alpha", True)])
        alpha = next(t for t in self.page._tiles if t.mod_id == "alpha")
        self.assertTrue(alpha.pinned)
        self.page._toggle_pin("beta")
        self.assertEqual(self.calls["pins"][-1], ("beta", False))

    def test_columns_follow_width(self):
        self.page.refresh(self.tiles, None)
        one = self.page._columns_for_width(100)
        many = self.page._columns_for_width(1200)
        self.assertEqual(one, 1)
        self.assertGreater(many, one)
        self.page._on_tiles_configure(type("E", (), {"width": 1200})())
        self.assertEqual(self.page.columns, many)
        self.page._on_tiles_configure(type("E", (), {"width": 100})())
        self.assertEqual(self.page.columns, 1)

    def test_refresh_accepts_dicts(self):
        self.page.refresh([{"mod_id": "xx", "name": "Икс", "description": "Первая\nвторая"}], None)
        self.assertEqual(self.page.visible_tiles()[0].description, "Первая вторая")
        self.assertEqual(self.page.visible_tiles()[0].mod_id, "xx")