"""Модель вкладок хаба (T10): окна, экземпляры модов, служебные страницы, события и восстановление без Tk."""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from mkga.tabs_model import (
    HOME, MOD, SERVICE, SERVICES, RESTORE_NOTE, HubWindow, Tab, TabsModel, TabKind, default_path, display_title,
    restore_note,
)


class TabsModelTestCase(unittest.TestCase):
    def setUp(self):
        self.model = TabsModel()
        self.main = self.model.main_window
        self.home = self.main.tabs[0]

    def open_mod(self, mod_id="components", title="Каталог", window_id=None):
        return self.model.open_mod(mod_id, title, window_id)

    def ids(self, window):
        return [t.id for t in window.tabs]

    def kinds(self, window):
        return [t.kind for t in window.tabs]


class InitialStateTests(TabsModelTestCase):
    def test_main_window_has_home_first_and_active(self):
        self.assertEqual(len(self.model.windows), 1)
        self.assertTrue(self.main.main)
        self.assertEqual(self.kinds(self.main), [HOME])
        self.assertEqual(self.home.target, "")
        self.assertEqual(self.main.active, self.home.id)
        self.assertEqual(self.home.instance, 1)
        self.assertFalse(self.home.dirty)
        self.assertEqual(self.home.state, {})

    def test_kinds_and_service_pages(self):
        self.assertEqual((TabKind.HOME.value, TabKind.MOD.value, TabKind.SERVICE.value),
                         ("home", "mod", "service"))
        self.assertEqual((HOME, MOD, SERVICE), ("home", "mod", "service"))
        self.assertEqual(SERVICES, ("catalog", "history", "log", "settings"))

    def test_home_cannot_be_closed(self):
        self.assertFalse(self.model.close(self.home.id))
        self.assertEqual(self.main.tabs, [self.home])
        self.assertFalse(self.model.close("нет такой вкладки"))

    def test_given_windows_are_normalized(self):
        home = Tab("h", HOME, "", "Дом")
        mod = Tab("m", MOD, "components", "Каталог")
        main = HubWindow("main", [mod, home], active="h", main=True)
        extra = HubWindow("extra", [Tab("x", HOME, "", "Чужая домашняя")], active="x", main=True)
        model = TabsModel([extra, main])
        self.assertEqual([w.id for w in model.windows], ["extra", "main"])  # порядок сохранён
        self.assertEqual([w.id for w in model.windows if w.main], ["extra"])
        self.assertEqual(model.main_window.tabs[0].id, "x")                 # домашняя всегда первая
        self.assertEqual(model.windows[1].tabs[0].id, "m")                  # второе «главное» стало обычным, его home убрана
        self.assertEqual(model.windows[1].tabs[0].kind, MOD)


class OpenTests(TabsModelTestCase):
    def test_mod_opens_new_tab_and_activates(self):
        tab = self.open_mod()
        self.assertEqual(tab.kind, MOD)
        self.assertEqual(tab.target, "components")
        self.assertEqual(tab.instance, 1)
        self.assertEqual(self.main.tabs[-1], tab)
        self.assertEqual(self.main.active, tab.id)
        self.assertEqual(self.model.display_title(tab), "Каталог")

    def test_second_mod_tab_gets_number_two(self):
        first = self.open_mod()
        second = self.open_mod()
        third = self.open_mod("agent", "ИИ-агент")
        self.assertEqual((first.instance, second.instance, third.instance), (1, 2, 1))
        self.assertEqual(self.model.display_title(second), "Каталог (2)")
        self.assertEqual(self.model.display_title(third), "ИИ-агент")
        self.assertEqual(display_title(second), "Каталог (2)")

    def test_instance_numbers_count_all_windows(self):
        first = self.open_mod()
        second = self.open_mod()
        torn = self.model.move(second.id, None)
        third = self.open_mod()
        self.assertEqual(third.instance, 3)
        self.assertIn(torn, self.model.windows)
        self.model.close(first.id)                    # освободился номер 1
        fourth = self.open_mod()
        self.assertEqual(fourth.instance, 1)

    def test_service_is_one_per_window_and_second_call_activates(self):
        service = self.model.open_service("settings", "Настройки", self.main.id)
        other = self.open_mod()
        self.assertEqual(self.main.active, other.id)
        again = self.model.open_service("settings", "Настройки", self.main.id)
        self.assertIs(again, service)
        self.assertEqual(self.main.active, service.id)
        self.assertEqual(len([t for t in self.main.tabs if t.kind == SERVICE]), 1)
        # другое окно: своя служебная страница
        torn = self.model.move(service.id, None)
        in_main = self.model.open_service("settings", "Настройки", self.main.id)
        self.assertIsNot(in_main, service)
        self.assertIn(in_main, self.main.tabs)
        self.assertIn(service, torn.tabs)

    def test_services_can_be_opened_in_given_window(self):
        torn = self.model.move(self.open_mod().id, None)
        for name in SERVICES:
            tab = self.model.open_service(name, name, torn.id)
            self.assertEqual((tab.kind, tab.target, tab.instance), (SERVICE, name, 1))


class CloseTests(TabsModelTestCase):
    def test_close_active_selects_right_neighbour_then_left(self):
        first = self.open_mod("a", "A")
        second = self.open_mod("b", "B")
        third = self.open_mod("c", "C")
        self.model.activate(second.id)
        self.assertTrue(self.model.close(second.id))
        self.assertEqual(self.main.active, third.id)
        self.assertTrue(self.model.close(third.id))
        self.assertEqual(self.main.active, first.id)

    def test_closing_inactive_tab_keeps_active(self):
        first = self.open_mod("a", "A")
        second = self.open_mod("b", "B")
        self.model.activate(first.id)
        self.model.close(second.id)
        self.assertEqual(self.main.active, first.id)

    def test_last_tab_of_non_main_window_removes_window(self):
        tab = self.open_mod()
        torn = self.model.move(tab.id, None)
        self.assertIn(torn.id, [w.id for w in self.model.windows])
        self.assertTrue(self.model.close(tab.id))
        self.assertNotIn(torn.id, [w.id for w in self.model.windows])
        self.assertEqual(len(self.model.windows), 1)
        self.assertTrue(self.model.main_window.main)

    def test_main_window_keeps_home_after_all_other_tabs_closed(self):
        tab = self.open_mod()
        self.model.close(tab.id)
        self.assertEqual(self.main.tabs, [self.home])
        self.assertEqual(self.main.active, self.home.id)


class ActivateAndCycleTests(TabsModelTestCase):
    def test_activate(self):
        first = self.open_mod("a", "A")
        second = self.open_mod("b", "B")
        self.assertIs(self.model.activate(first.id), first)
        self.assertEqual(self.main.active, first.id)
        self.assertIsNone(self.model.activate("нет"))
        self.assertEqual(self.main.active, first.id)
        self.assertIs(self.model.activate(second.id), second)

    def test_next_tab_cycles_both_ways(self):
        first = self.open_mod("a", "A")
        second = self.open_mod("b", "B")
        self.model.activate(self.home.id)
        self.assertIs(self.model.next_tab(self.main.id), first)
        self.assertIs(self.model.next_tab(self.main.id), second)
        self.assertIs(self.model.next_tab(self.main.id), self.home)   # по кругу
        self.assertIs(self.model.next_tab(self.main.id, step=-1), second)
        self.assertIs(self.model.next_tab(self.main.id, step=2), first)

    def test_next_tab_in_unknown_window(self):
        with self.assertRaises(KeyError):
            self.model.next_tab("нет")


class MoveTests(TabsModelTestCase):
    def test_tear_off_creates_non_main_window(self):
        tab = self.open_mod()
        torn = self.model.move(tab.id, None)
        self.assertFalse(torn.main)
        self.assertEqual(torn.tabs, [tab])
        self.assertEqual(torn.active, tab.id)
        self.assertNotIn(tab, self.main.tabs)
        self.assertIn(self.home, self.main.tabs)

    def test_move_to_existing_window_and_back(self):
        first = self.open_mod("a", "A")
        second = self.open_mod("b", "B")
        torn = self.model.move(second.id, None)
        self.model.move(first.id, torn.id, index=0)
        self.assertEqual(torn.tabs, [first, second])
        self.assertEqual(torn.active, first.id)
        self.assertEqual(self.main.tabs, [self.home])
        back = self.model.move(first.id, self.main.id, index=0)
        self.assertIs(back, self.main)
        self.assertEqual(self.main.tabs[0], self.home)      # домашняя всегда первая
        self.assertEqual(self.main.tabs[1], first)
        self.assertEqual(self.main.active, first.id)

    def test_source_non_main_window_removed_after_last_tab_moved(self):
        tab = self.open_mod()
        torn = self.model.move(tab.id, None)
        self.model.move(tab.id, self.main.id)
        self.assertNotIn(torn.id, [w.id for w in self.model.windows])
        self.assertIn(tab, self.main.tabs)

    def test_move_within_window_uses_final_index(self):
        first = self.open_mod("a", "A")
        second = self.open_mod("b", "B")
        third = self.open_mod("c", "C")
        self.model.move(first.id, self.main.id, index=2)
        self.assertEqual(self.main.tabs, [self.home, second, first, third])
        self.model.move(first.id, self.main.id, index=0)
        self.assertEqual(self.main.tabs, [self.home, first, second, third])

    def test_home_does_not_move(self):
        before = list(self.main.tabs)
        self.assertIs(self.model.move(self.home.id, None), self.main)
        self.assertEqual(self.main.tabs, before)
        with self.assertRaises(KeyError):
            self.model.move("нет", None)


class DuplicateTests(TabsModelTestCase):
    def test_duplicate_copies_state_and_gets_next_instance(self):
        tab = self.open_mod()
        tab.dirty = True
        tab.state = {"standard": "DIN 912", "fields": {"size": "M8"}}
        copy = self.model.duplicate(tab.id)
        self.assertEqual(copy.instance, 2)
        self.assertEqual(copy.title, tab.title)
        self.assertEqual(copy.target, tab.target)
        self.assertTrue(copy.dirty)
        self.assertEqual(copy.state, tab.state)
        self.assertIsNot(copy.state, tab.state)
        self.assertIsNot(copy.state["fields"], tab.state["fields"])
        copy.state["fields"]["size"] = "M10"
        self.assertEqual(tab.state["fields"]["size"], "M8")
        self.assertEqual(self.main.tabs.index(copy), self.main.tabs.index(tab) + 1)
        self.assertEqual(self.main.active, copy.id)

    def test_duplicate_uses_lowest_free_instance_across_windows(self):
        first = self.open_mod()
        second = self.model.duplicate(first.id)
        self.model.move(first.id, None)
        third = self.model.duplicate(second.id)
        self.assertEqual(third.instance, 3)
        self.model.close(first.id)
        fourth = self.model.duplicate(second.id)
        self.assertEqual(fourth.instance, 1)

    def test_only_mod_tabs_can_be_duplicated(self):
        with self.assertRaises(ValueError):
            self.model.duplicate(self.home.id)
        service = self.model.open_service("log", "Журнал", self.main.id)
        with self.assertRaises(ValueError):
            self.model.duplicate(service.id)
        with self.assertRaises(KeyError):
            self.model.duplicate("нет")


class CloseOthersAndReorderTests(TabsModelTestCase):
    def test_close_others_keeps_home_and_tab(self):
        first = self.open_mod("a", "A")
        second = self.open_mod("b", "B")
        self.model.open_service("log", "Журнал", self.main.id)
        self.model.activate(first.id)
        self.assertTrue(self.model.close_others(first.id))
        self.assertEqual(self.main.tabs, [self.home, first])
        self.assertEqual(self.main.active, first.id)
        self.assertFalse(self.model.close_others(first.id))      # ничего не изменилось
        self.assertTrue(self.model.close_others(self.home.id))   # закрылись все, кроме домашней
        self.assertEqual(self.main.tabs, [self.home])
        self.assertFalse(self.model.close_others("нет"))

    def test_close_others_does_not_touch_other_windows(self):
        tab = self.open_mod("a", "A")
        other = self.open_mod("b", "B")
        torn = self.model.move(tab.id, None)
        self.model.close_others(other.id)
        self.assertEqual(self.main.tabs, [self.home, other])
        self.assertEqual(torn.tabs, [tab])

    def test_reorder_keeps_home_first_and_ignores_garbage(self):
        first = self.open_mod("a", "A")
        second = self.open_mod("b", "B")
        third = self.open_mod("c", "C")
        self.model.reorder(self.main.id, [third.id, self.home.id, "нет", first.id, third.id])
        self.assertEqual(self.main.tabs, [self.home, third, first, second])  # пропущенная дописана в конец
        self.assertEqual(self.main.active, third.id)
        self.model.reorder(self.main.id, [second.id, first.id, third.id])
        self.assertEqual(self.main.tabs, [self.home, second, first, third])

    def test_reorder_unknown_window(self):
        with self.assertRaises(KeyError):
            self.model.reorder("нет", [])


class EventTests(TabsModelTestCase):
    def test_listener_gets_event_and_payload_after_change(self):
        events = []
        unsubscribe = self.model.subscribe(lambda name, payload: events.append((name, payload)))
        tab = self.open_mod()
        self.assertEqual(events[-1], ("open", tab))
        self.model.activate(self.home.id)
        self.assertEqual(events[-1], ("activate", self.home))
        self.model.next_tab(self.main.id)
        self.assertEqual(events[-1], ("activate", tab))
        self.model.activate(tab.id)                 # уже активна: события нет
        self.assertEqual(len(events), 3)
        self.model.close(tab.id)
        self.assertEqual(events[-1], ("close", tab))
        unsubscribe()
        self.open_mod()
        self.assertEqual(len(events), 4)

    def test_service_second_call_emits_activate_only_when_needed(self):
        events = []
        self.model.subscribe(lambda name, payload: events.append((name, payload)))
        service = self.model.open_service("settings", "Настройки", self.main.id)
        self.open_mod()
        self.model.open_service("settings", "Настройки", self.main.id)
        self.assertEqual(events[-1], ("activate", service))
        self.model.open_service("settings", "Настройки", self.main.id)
        self.assertEqual(len(events), 3)

    def test_move_duplicate_close_others_reorder_events(self):
        events = []
        self.model.subscribe(lambda name, payload: events.append((name, payload)))
        first = self.open_mod("a", "A")
        second = self.open_mod("b", "B")
        torn = self.model.move(second.id, None)
        self.assertEqual(events[-1], ("move", torn))
        dup = self.model.duplicate(first.id)
        self.assertEqual(events[-1], ("duplicate", dup))
        self.model.close_others(dup.id)
        self.assertEqual(events[-1][0], "close_others")
        self.assertIs(events[-1][1], dup)
        extra = self.open_mod("c", "C")
        window = self.model.reorder(self.main.id, [extra.id, dup.id])
        self.assertEqual(events[-1], ("reorder", window))


class PersistenceTests(TabsModelTestCase):
    def setUp(self):
        super().setUp()
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_to_dict_has_version_and_window_order(self):
        first = self.open_mod("a", "A")
        second = self.open_mod("b", "B")
        second.dirty = True
        second.state = {"выбор": "M8"}
        torn = self.model.move(second.id, None)
        service = self.model.open_service("catalog", "Каталог модов", torn.id)
        data = self.model.to_dict()
        self.assertEqual(data["version"], 1)
        self.assertEqual([w["id"] for w in data["windows"]], [self.main.id, torn.id])
        self.assertEqual(data["windows"][0]["tabs"][0]["kind"], "home")
        saved = {t["id"]: t for w in data["windows"] for t in w["tabs"]}
        self.assertEqual(saved[first.id]["kind"], "mod")
        self.assertEqual(saved[second.id]["state"], {"выбор": "M8"})
        self.assertTrue(saved[second.id]["dirty"])
        self.assertEqual(saved[service.id]["target"], "catalog")

    def test_roundtrip_from_dict_preserves_everything(self):
        first = self.open_mod("a", "A")
        second = self.open_mod("a", "A")
        second.state = {"nested": [1, 2]}
        torn = self.model.move(second.id, None)
        self.model.open_service("history", "История", torn.id)
        self.model.activate(first.id)
        data = self.model.to_dict()
        data["windows"][1]["active"] = second.id
        restored = TabsModel.from_dict(data)
        self.assertEqual(restored.to_dict(), data)
        self.assertEqual([w.id for w in restored.windows], [self.main.id, torn.id])
        self.assertEqual(restored.main_window.tabs[0].kind, HOME)
        self.assertEqual(restored.main_window.active, first.id)
        self.assertEqual(restored.windows[1].active, second.id)
        self.assertEqual(restored.windows[1].tabs[0].state, {"nested": [1, 2]})

    def test_from_dict_drops_mods_that_are_not_installed(self):
        keep = self.open_mod("keep", "Останется")
        drop = self.open_mod("drop", "Удалится")
        torn = self.model.move(drop.id, None)
        self.model.open_service("settings", "Настройки", torn.id)
        restored = TabsModel.from_dict(self.model.to_dict(), installed={"keep"})
        self.assertEqual([t.target for t in restored.main_window.tabs if t.kind == MOD], ["keep"])
        self.assertIn(torn.id, [w.id for w in restored.windows])   # служебная страница осталась
        self.assertEqual([t.target for t in restored.windows[1].tabs], ["settings"])
        self.assertEqual(keep.instance, 1)

    def test_window_with_only_dropped_mod_is_removed(self):
        tab = self.open_mod("drop", "Удалится")
        torn = self.model.move(tab.id, None)
        restored = TabsModel.from_dict(self.model.to_dict(), installed=set())
        self.assertEqual([w.id for w in restored.windows], [self.main.id])
        self.assertNotIn(torn.id, [w.id for w in restored.windows])
        self.assertEqual(restored.main_window.tabs, [restored.main_window.tabs[0]])
        self.assertEqual(restored.main_window.tabs[0].kind, HOME)

    def test_garbage_entries_are_ignored(self):
        data = {
            "version": 1,
            "windows": [
                "строка вместо окна",
                {"id": "", "tabs": []},
                {"id": "bad-tabs", "tabs": "нет"},
                {"id": "bad-main", "main": "да", "tabs": []},
                {
                    "id": "main",
                    "main": True,
                    "active": "нет такой",
                    "tabs": [
                        {"id": "home2", "kind": "home", "target": "лишнее", "title": ""},
                        {"id": "bad-kind", "kind": "unknown", "target": "x", "title": "X"},
                        {"id": "bad-service", "kind": "service", "target": "unknown", "title": "?"},
                        {"id": "bad-state", "kind": "mod", "target": "a", "title": "A", "state": []},
                        {"id": "bad-instance", "kind": "mod", "target": "a", "title": "A", "instance": True},
                        {"id": "ok", "kind": "mod", "target": "a", "title": "A", "instance": 2,
                         "dirty": True, "state": {"x": 1}},
                        {"id": "ok", "kind": "mod", "target": "b", "title": "Дубль"},
                    ],
                },
                {"id": "main", "tabs": []},
                {"id": "non-main", "tabs": [{"id": "h", "kind": "home", "target": "", "title": "Дом"}]},
            ],
        }
        restored = TabsModel.from_dict(data)
        self.assertEqual([w.id for w in restored.windows], ["main"])
        main = restored.main_window
        self.assertEqual([t.id for t in main.tabs], ["home2", "bad-instance", "ok"])
        self.assertEqual(main.tabs[0].kind, HOME)
        self.assertEqual(main.tabs[0].target, "")
        self.assertEqual(main.tabs[0].title, "Главная")
        self.assertEqual(main.active, "home2")
        self.assertEqual(main.tabs[1].instance, 1)     # True это не номер экземпляра
        self.assertFalse(main.tabs[1].dirty)
        self.assertEqual(main.tabs[2].instance, 2)
        self.assertEqual(main.tabs[2].state, {"x": 1})
        self.assertTrue(TabsModel.from_dict({"windows": "мусор"}).main_window.main)
        self.assertTrue(TabsModel.from_dict(None).main_window.main)

    def test_save_is_atomic_and_load_roundtrip(self):
        first = self.open_mod("a", "A")
        self.open_mod("b", "B")
        self.model.activate(first.id)
        path = self.tmp / "nested" / "hub-tabs.json"
        seen = []
        real_replace = os.replace

        def spy(src, dst):
            seen.append((Path(src), Path(dst)))
            return real_replace(src, dst)

        self.assertEqual(self.model.save(path), path)
        with mock.patch("mkga.tabs_model.os.replace", side_effect=spy):
            self.model.save(path)
        self.assertTrue(path.is_file())
        self.assertEqual(len(seen), 1)
        self.assertEqual(seen[0][0].parent, path.parent)       # временный файл в той же папке
        self.assertEqual(seen[0][1], path)
        self.assertEqual(list(path.parent.glob("*.tmp")), [])
        data = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(data["version"], 1)
        restored = TabsModel.load(path)
        self.assertEqual(restored.to_dict(), self.model.to_dict())

    def test_save_replaces_existing_file(self):
        path = self.tmp / "hub-tabs.json"
        path.write_text("старое", encoding="utf-8")
        self.model.save(path)
        self.assertIn('"version": 1', path.read_text(encoding="utf-8"))

    def test_save_and_load_use_default_path(self):
        self.open_mod()
        with mock.patch.dict(os.environ, {"MKGA_HOME": str(self.tmp)}, clear=True):
            self.model.save()
            self.assertTrue((self.tmp / "hub-tabs.json").is_file())
            restored = TabsModel.load(installed={"components"})
            self.assertEqual([t.target for t in restored.main_window.tabs if t.kind == MOD], ["components"])
            dropped = TabsModel.load(installed=set())
            self.assertEqual([t.kind for t in dropped.main_window.tabs], [HOME])

    def test_load_missing_or_broken_file_gives_initial_state(self):
        for path in (self.tmp / "нет.json", self.tmp / "битый.json"):
            if path.name == "битый.json":
                path.write_text("{не json", encoding="utf-8")
            model = TabsModel.load(path)
            self.assertEqual(len(model.windows), 1)
            self.assertEqual(model.main_window.tabs[0].kind, HOME)

    def test_default_path(self):
        with mock.patch.dict(os.environ, {"MKGA_HOME": str(self.tmp)}, clear=True):
            self.assertEqual(default_path(), self.tmp / "hub-tabs.json")
            self.assertEqual(TabsModel.default_path(), self.tmp / "hub-tabs.json")
        with mock.patch.dict(os.environ, {"APPDATA": "A", "XDG_DATA_HOME": "X"}, clear=True):
            self.assertEqual(default_path().parts[-2:], ("MKGA", "hub-tabs.json"))


class RestoreNoteTests(unittest.TestCase):
    def test_note(self):
        tab = Tab("t", MOD, "agent", "ИИ-агент", dirty=True)
        self.assertEqual(restore_note(tab), RESTORE_NOTE)
        self.assertEqual(restore_note(tab), "Работа прервалась при закрытии хаба")
        self.assertEqual(TabsModel.restore_note(tab), RESTORE_NOTE)


if __name__ == "__main__":
    unittest.main()