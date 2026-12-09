"""Тесты логики домашней страницы: без Tk, дисплей не нужен."""

import json
import unittest

from mkga.home_model import HomeTile, build_tiles, pin, touch_recent, unpin, updates_line
from mkga.hub_model import ModRow
from mkga.manifest import parse_manifest
from mkga.updater import Release
from tests.helpers import good_manifest


def manifest(mod_id, name=None, description="Описание", icon=None, **kw):
    data = good_manifest(id=mod_id, name=name or mod_id, description=description, **kw)
    if icon is not None:
        data["icon"] = icon
    return parse_manifest(data)


class HomeTilesTests(unittest.TestCase):
    def setUp(self):
        self.mods = [
            manifest("alpha", "Альфа", "Винты и гайки", icon="icon.png"),
            manifest("beta", "Бета", "Чертёж детали"),
            manifest("gamma", "Гамма", "Работа с КОМПАС"),
            manifest("delta", "Дельта", "Ещё один мод"),
        ]

    def test_order_pinned_recent_then_name(self):
        tiles = build_tiles(self.mods, ["delta", "alpha"], {"beta": 200, "gamma": 100, "delta": 300})
        self.assertEqual([t.mod_id for t in tiles], ["delta", "alpha", "beta", "gamma"])
        self.assertEqual([t.pinned for t in tiles], [True, True, False, False])
        self.assertEqual(tiles[0].last_opened, 300)     # время открытия есть и у закреплённой плитки
        self.assertIsNone(tiles[1].last_opened)
        self.assertEqual(tiles[0].icon, "")
        self.assertEqual(tiles[1].icon, "icon.png")

    def test_recent_sorted_by_time_and_name(self):
        tiles = build_tiles(self.mods, [], {"alpha": 1, "gamma": 3, "beta": 2})
        self.assertEqual([t.mod_id for t in tiles], ["gamma", "beta", "alpha", "delta"])
        self.assertEqual([t.last_opened for t in tiles[:3]], [3, 2, 1])

    def test_missing_and_duplicate_ids_do_not_break_order(self):
        tiles = build_tiles(self.mods, ["нет", "beta", "beta"], {"нет": 5, "delta": 1})
        self.assertEqual([t.mod_id for t in tiles], ["beta", "delta", "alpha", "gamma"])

    def test_query_filters_id_name_description_russian_case(self):
        self.assertEqual([t.mod_id for t in build_tiles(self.mods, [], {}, "ВИНТЫ")], ["alpha"])
        self.assertEqual([t.mod_id for t in build_tiles(self.mods, [], {}, "альфа")], ["alpha"])
        self.assertEqual([t.mod_id for t in build_tiles(self.mods, [], {}, "КОМПАС")], ["gamma"])
        self.assertEqual([t.mod_id for t in build_tiles(self.mods, [], {}, "чЕрТЁж ДЕТАЛИ")], ["beta"])
        self.assertEqual(build_tiles(self.mods, [], {}, "нет такого"), [])

    def test_description_becomes_one_line(self):
        mod = manifest("multi", "Много", "Первая строка\n  вторая   строка\t")
        (tile,) = build_tiles([mod], [], {})
        self.assertEqual(tile.description, "Первая строка вторая строка")

    def test_accepts_dicts_and_hub_rows(self):
        mods = {"xx": {"name": "Икс", "description": "Описание"}, "yy": manifest("yy", "Игрек")}
        tiles = build_tiles(mods, [], {})
        self.assertEqual([(t.mod_id, t.name) for t in tiles], [("yy", "Игрек"), ("xx", "Икс")])
        row = ModRow(id="row", name="Строка", description="Из каталога", tags=(), state="installed")
        (tile,) = build_tiles([row], [], {})
        self.assertEqual((tile.mod_id, tile.name), ("row", "Строка"))

    def test_tile_aliases(self):
        tile = HomeTile("m", "Мод", "Описание", "icon.png", True, 1.5)
        self.assertEqual((tile.id, tile.icon_spec), ("m", "icon.png"))


class HomeStateTests(unittest.TestCase):
    def test_pin_unpin_and_touch_keep_json_state(self):
        state = {"other": 1}
        self.assertIs(pin(state, "a"), state)
        pin(state, "b")
        pin(state, "a")
        self.assertEqual(state["pinned"], ["a", "b"])
        unpin(state, "a")
        unpin(state, "нет")
        self.assertEqual(state["pinned"], ["b"])
        touch_recent(state, "b", 123.5)
        self.assertEqual(state["recent"], {"b": 123.5})
        touch_recent(state, "a", timestamp=5)
        self.assertEqual(state["recent"]["a"], 5)
        json.dumps(state)                                   # всё сериализуется
        self.assertEqual(state["other"], 1)                 # чужие ключи не затираются

    def test_touch_uses_current_time_by_default(self):
        state = {}
        touch_recent(state, "a")
        self.assertIsInstance(state["recent"]["a"], float)
        self.assertGreater(state["recent"]["a"], 0)


class UpdatesLineTests(unittest.TestCase):
    def test_nothing(self):
        self.assertIsNone(updates_line(None, []))
        self.assertIsNone(updates_line("", None))
        self.assertIsNone(updates_line(None, [None]))

    def test_hub_and_pairs(self):
        self.assertEqual(
            updates_line("v0.3.3", [("Каталог комплектующих", "v0.16.1")]),
            "Есть обновления: хаб 0.3.3, Каталог комплектующих 0.16.1")
        self.assertEqual(updates_line("0.3.3", ("Каталог", "0.16.1")),
                         "Есть обновления: хаб 0.3.3, Каталог 0.16.1")

    def test_only_mods_and_mapping(self):
        self.assertEqual(updates_line(None, {"Каталог": "v0.16.1", "GitCAD": "0.3.0"}),
                         "Есть обновления: Каталог 0.16.1, GitCAD 0.3.0")
        self.assertEqual(updates_line(None, [{"name": "GitCAD", "version": "0.3.0"}]),
                         "Есть обновления: GitCAD 0.3.0")

    def test_accepts_release_and_hub_rows(self):
        release = Release(tag="v0.3.3", version="0.3.3", notes="", zip_name="x.zip", zip_url="",
                          zip_size=0, sums_url="", page_url="")
        row = ModRow(id="catalog", name="Каталог", description="", tags=(), state="update",
                     latest_tag="v0.16.1")
        self.assertEqual(updates_line(release, [row]), "Есть обновления: хаб 0.3.3, Каталог 0.16.1")