"""Тесты наборов крепежа (M03, шаги 2-4) на фейковом КОМПАС: диаметр, высоты опорных граней, места,
сохранение, расстановка набора в отверстия, отмена. Окно проверяется только при наличии дисплея.

Живая проверка: tests/test_live_fastener_sets.py (v25, 11.12.2026; удаление компонента через `IFeature7.Delete`).
"""

import gc
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests.test_ui import display_available

MOD_DIR = Path(__file__).resolve().parent.parent / "mods" / "components"
DATA = MOD_DIR / "data"


def setUpModule():
    sys.path.insert(0, str(MOD_DIR))


def tearDownModule():
    sys.path.remove(str(MOD_DIR))
    for name in [n for n in sys.modules if n.startswith("mkga_components")]:
        del sys.modules[name]


def catalog():
    from mkga_components.catalog import load_catalog
    return load_catalog(DATA)


def make_ctx(tmp: Path):
    from mkga.core.fake import make_fake_kompas
    from mkga.core.safe_io import BackupStore
    from mkga.runner import ModContext
    kompas = make_fake_kompas()
    ctx = ModContext(mod_dir=MOD_DIR, data_dir=tmp / "data", connect=lambda: kompas, mod_id="components",
                     backups=BackupStore(tmp / "store"))
    return ctx, kompas


class SetsTests(unittest.TestCase):
    def setUp(self):
        from mkga_components import sets
        self.sets = sets
        self.c = catalog()

    def test_bearing_heights_follow_the_shape_dims(self):
        expected = {
            "din-912": 6.0,       # cap_screw: k
            "iso-7380-1": 3.3,    # button_screw: k
            "din-933": 4.0,       # hex_bolt: k
            "din-7984": 4.0,      # cap_screw: k
            "din-125-a": 1.6,     # washer_flat: h
            "din-127-b": 1.6,     # washer_spring: s
            "din-9021": 1.6,      # washer_flat: h
            "din-934": 5.0,       # nut_hex: m
            "din-985": 6.0,       # nut_nyloc: h
        }
        for std_id, want in expected.items():
            std = self.c.standards[std_id]
            dims = std.dims("M6")
            with self.subTest(standard=std_id):
                self.assertEqual(self.sets.bearing_height(std, dims, 20.0 if std.has_length else None), want)

    def test_stack_outline_stacks_parts_from_the_plane_up(self):
        fs = self.sets.FastenerSet("t", (self.sets.FastenerItem("din-125-a", "M6"),
                                         self.sets.FastenerItem("din-127-b", "M6"),
                                         self.sets.FastenerItem("din-912", "M6", 20.0)))
        parts = self.sets.stack_outline(self.c.standards, fs)
        self.assertEqual([p["bottom"] for p in parts], [0.0, 1.6, 3.2])
        self.assertEqual([p["height"] for p in parts], [1.6, 1.6, 6.0])
        self.assertEqual(parts[0]["width"], 12.0)                 # шайба DIN 125 по d2
        self.assertEqual(parts[2]["width"], 10.0)                 # винт по головке dk
        self.assertEqual((parts[2]["shank_d"], parts[2]["shank_len"]), (6.0, 20.0))
        self.assertNotIn("shank_len", parts[0])

    def test_washer_on_plane_and_t_nut_under_a_5_mm_wall(self):
        S = self.sets
        tnut = self.c.standards["t-nut-profile"]
        tdims = tnut.dims(tnut.accepts_size("M5 паз 6"))
        fs = S.FastenerSet("профиль", (S.FastenerItem("t-nut-profile", "M5 паз 6", None, 5.0),     # т-гайка, стенка 5 мм
                                       S.FastenerItem("din-125-a", "M5"),
                                       S.FastenerItem("din-912", "M5", 16.0)), seat=1)       # шайба на плоскости
        pos = S.positions(self.c.standards, fs)
        washer_h = self.c.standards["din-125-a"].dims("M5")["h"]
        self.assertEqual(pos[1][0], 0.0)                                   # шайба низом на плоскости
        self.assertAlmostEqual(pos[2][0], washer_h)                        # головка винта на шайбе
        self.assertAlmostEqual(pos[0][1], -5.0)                            # верх т-гайки на 5 мм ниже плоскости
        self.assertAlmostEqual(pos[0][0], -5.0 - tdims["h"])
        off = S.offsets(self.c.standards, fs)
        self.assertAlmostEqual(off[0], -5.0 - tdims["h"] / 2.0)           # т-гайка выдавлена симметрично XOZ
        self.assertAlmostEqual(off[1], washer_h)                           # у шайбы начало на верхней грани
        self.assertAlmostEqual(off[2], washer_h + self.c.standards["din-912"].dims("M5")["k"])   # начало винта на верху головки
        round_trip = S.FastenerSet.from_dict(fs.to_dict())
        self.assertEqual(round_trip, fs)
        m6 = S.with_diameter(self.c.standards, fs, "M6")                  # «паз» сохраняется, зазор и деталь тоже
        self.assertEqual([i.size for i in m6.items], ["M6 паз 8", "M6", "M6"])
        self.assertEqual((m6.items[0].gap, m6.seat), (5.0, 1))

    def test_hex_nut_is_symmetric_about_its_origin(self):
        S = self.sets
        fs = S.FastenerSet("г", (S.FastenerItem("din-125-a", "M6"), S.FastenerItem("din-934", "M6")))
        m = self.c.standards["din-934"].dims("M6")["m"]
        self.assertAlmostEqual(S.offsets(self.c.standards, fs)[1], 1.6 + m / 2.0)

    def test_two_screws_in_one_set_are_refused(self):
        S = self.sets
        fs = S.FastenerSet("2", (S.FastenerItem("din-912", "M6", 20.0), S.FastenerItem("din-933", "M6", 30.0)))
        with self.assertRaises(S.SetError) as ctx:
            S.resolve(self.c.standards, fs)
        self.assertIn("только один винт", str(ctx.exception))

    def test_short_screw_is_reported(self):
        S = self.sets
        fs = S.FastenerSet("к", (S.FastenerItem("din-934", "M6", None, 20.0), S.FastenerItem("din-912", "M6", 10.0)),
                           seat=1)
        self.assertIn("Винт короткий", S.screw_warning(self.c.standards, fs))
        ok = S.FastenerSet("д", (S.FastenerItem("din-934", "M6", None, 5.0), S.FastenerItem("din-912", "M6", 16.0)),
                           seat=1)
        self.assertEqual(S.screw_warning(self.c.standards, ok), "")

    def test_countersunk_screws_are_refused_with_a_clear_reason(self):
        for std_id in ("din-7991", "din-963", "din-965"):
            std = self.c.standards[std_id]
            with self.subTest(standard=std_id), self.assertRaises(self.sets.SetError) as ctx:
                self.sets.bearing_height(std, std.dims("M6"), 20.0)
            self.assertIn("потайной", str(ctx.exception))

    def test_unknown_shape_is_a_clear_error(self):
        from dataclasses import replace
        std = replace(self.c.standards["din-912"], shape="no-such-shape")
        with self.assertRaises(self.sets.SetError) as ctx:
            self.sets.bearing_height(std, std.dims("M6"), 20.0)
        self.assertIn("no-such-shape", str(ctx.exception))

    def test_with_diameter_swaps_every_item_and_keeps_the_screw_length(self):
        std_set = self.sets.default_sets()[1]      # винт + гровер + шайба, M6, длина 20
        updated = self.sets.with_diameter(self.c.standards, std_set, "M8")
        self.assertEqual([i.size for i in updated.items], ["M8", "M8", "M8"])
        screw = updated.items[-1]                   # DIN 912
        self.assertEqual(screw.length, 20.0)

    def test_with_diameter_picks_the_nearest_length_when_the_screw_has_none(self):
        std_set = self.sets.FastenerSet("x", (self.sets.FastenerItem("din-912", "M6", 10.0),))
        updated = self.sets.with_diameter(self.c.standards, std_set, "M8")
        # DIN 912 M8 начинается с 12; у M6 длина 10 есть, у M8 нет, берётся ближайшая
        lengths = self.c.standards["din-912"].lengths_for("M8")
        self.assertNotIn(10.0, lengths)
        self.assertEqual(updated.items[0].length, min(lengths, key=lambda x: abs(x - 10.0)))

    def test_with_diameter_reports_a_missing_diameter(self):
        std_set = self.sets.FastenerSet("x", (self.sets.FastenerItem("din-125-a", "M6"),))
        # DIN 125 A заканчивается на M36, свой диаметр до 2×наибольшего (72): M100 у него нет
        with self.assertRaises(self.sets.SetError) as ctx:
            self.sets.with_diameter(self.c.standards, std_set, "M100")
        self.assertIn("DIN 125", str(ctx.exception))

    def test_with_diameter_reports_an_unknown_standard(self):
        std_set = self.sets.FastenerSet("x", (self.sets.FastenerItem("нет-такого", "M6"),))
        with self.assertRaises(self.sets.SetError):
            self.sets.with_diameter(self.c.standards, std_set, "M8")

    def test_seats_are_cumulative(self):
        c = self.c
        washer = (c.standards["din-125-a"], c.standards["din-125-a"].dims("M6"), None)
        spring = (c.standards["din-127-b"], c.standards["din-127-b"].dims("M6"), None)
        screw = (c.standards["din-912"], c.standards["din-912"].dims("M6"), 20.0)
        self.assertEqual(self.sets.seats([washer, spring, screw]), [1.6, 3.2, 9.2])   # верх каждой детали: шайба 1.6, гровер 1.6, головка k 6

    def test_save_and_load_roundtrip_through_settings(self):
        from mkga.core.settings import Settings
        with tempfile.TemporaryDirectory() as tmp:
            settings = Settings(Path(tmp) / "settings.json")
            std_sets = self.sets.default_sets()
            self.sets.save_sets(settings, std_sets)
            loaded = self.sets.load_sets(Settings(Path(tmp) / "settings.json"))
        self.assertEqual(loaded, std_sets)

    def test_load_returns_defaults_when_there_is_no_data_or_it_is_broken(self):
        from mkga.core.settings import Settings
        with tempfile.TemporaryDirectory() as tmp:
            empty = Settings(Path(tmp) / "a.json")
            self.assertEqual(self.sets.load_sets(empty), self.sets.default_sets())
            broken = Settings(Path(tmp) / "b.json")
            broken.set(self.sets.SETS_KEY, [{"items": [{"standard": "din-912", "size": "M6"}]}])  # нет «name»
            self.assertEqual(self.sets.load_sets(broken), self.sets.default_sets())

    def test_default_sets_have_the_expected_names_and_order(self):
        std_sets = self.sets.default_sets()
        self.assertEqual([s.name for s in std_sets], [
            "Винт DIN 912 + шайба DIN 125",
            "Винт DIN 912 + гровер DIN 127 + шайба DIN 125",
            "Гайка DIN 934 + шайба DIN 125",
        ])
        for std_set in std_sets:
            self.assertTrue(std_set.items)
            self.assertTrue(all(i.size == "M6" for i in std_set.items))


class PlaceTests(unittest.TestCase):
    """Расстановка набора в фейковую сборку: положения = точка отверстия + нормаль·место, отмена."""

    def setUp(self):
        from mkga.core.fake import FakeDocument, make_fake_kompas
        from mkga.core.safe_io import BackupStore
        from mkga.runner import ModContext
        from mkga.core import constants as C
        from mkga.core.model3d import Part
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.folder = self.tmp / "parts"
        self.folder.mkdir()
        self.doc = FakeDocument("Сборка1.a3d")
        self.doc.DocumentType = C.ksDocumentAssembly
        kompas = make_fake_kompas(documents=[self.doc])
        self.kompas = kompas
        self.ctx = ModContext(mod_dir=MOD_DIR, data_dir=self.tmp / "data", connect=lambda: kompas,
                              mod_id="components", backups=BackupStore(self.tmp / "store"))
        self.c = catalog()
        for name in ("verify_volume", "verify_planar_area"):
            patcher = mock.patch.object(Part, name, lambda self_, expected, tol=1e-6: expected)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.addCleanup(self._tmp.cleanup)

    def hole(self):
        from mkga.core.fake import FakeSelectedFace
        return FakeSelectedFace("cylinder", point=(8.0, 5.0, -40.0), radius=3.3, hole=True)

    def plane(self):
        from mkga.core.fake import FakeSelectedFace
        return FakeSelectedFace("plane", point=(0.0, 0.0, 10.0), normal=(0.0, 0.0, 1.0))

    def test_place_set_puts_the_washer_on_the_plane_and_the_screw_on_it(self):
        from mkga_components import place, sets
        std_set = sets.default_sets()[0]      # шайба DIN 125 + винт DIN 912, M6
        comps = place.place_set(self.kompas, self.ctx.session, self.c.standards, self.doc, self.folder,
                                std_set, self.hole(), self.plane())
        self.assertEqual(len(comps), 2)
        self.assertEqual([round(v, 6) for v in comps[0].placement.origin], [8.0, 5.0, 11.6])   # шайба: верх на h = 1.6
        self.assertEqual([round(v, 6) for v in comps[1].placement.origin], [8.0, 5.0, 17.6])   # винт: верх на 1.6 + k 6
        for comp in comps:                                                                    # ось OY по нормали
            self.assertEqual([round(v, 6) for v in comp.placement.axes[1]], [0.0, 0.0, 1.0])
        self.assertEqual(self.doc.TopPart.Parts.Count, 2)

    def test_place_set_reuses_an_existing_part_file(self):
        from mkga_components import place, sets
        std_set = sets.default_sets()[0]
        place.place_set(self.kompas, self.ctx.session, self.c.standards, self.doc, self.folder, std_set,
                        self.hole(), self.plane())
        files_before = set(p.name for p in self.folder.iterdir())
        place.place_set(self.kompas, self.ctx.session, self.c.standards, self.doc, self.folder, std_set,
                        self.hole(), self.plane())
        self.assertEqual(set(p.name for p in self.folder.iterdir()), files_before)   # новых файлов не появилось
        self.assertEqual(self.doc.TopPart.Parts.Count, 4)

    def test_place_many_puts_the_set_into_each_hole(self):
        from mkga.core.fake import FakeSelectedFace
        from mkga_components import place, sets
        std_set = sets.default_sets()[0]
        holes = [FakeSelectedFace("cylinder", point=(x, 5.0, -40.0), radius=3.3, hole=True) for x in (8.0, 20.0)]
        comps = place.place_many(self.kompas, self.ctx.session, self.c.standards, self.doc, self.folder,
                                 std_set, holes, self.plane())
        self.assertEqual(len(comps), 4)                                    # 2 отверстия × 2 детали
        self.assertEqual([round(v, 6) for v in comps[0].placement.origin], [8.0, 5.0, 11.6])
        self.assertEqual([round(v, 6) for v in comps[2].placement.origin], [20.0, 5.0, 11.6])

    def test_undo_last_removes_the_components(self):
        from mkga_components import place, sets
        std_set = sets.default_sets()[0]
        comps = place.place_set(self.kompas, self.ctx.session, self.c.standards, self.doc, self.folder,
                                std_set, self.hole(), self.plane())
        self.assertEqual(self.doc.TopPart.Parts.Count, 2)
        place.undo_last(self.doc, comps)
        self.assertEqual(self.doc.TopPart.Parts.Count, 0)

    def test_place_set_reports_a_missing_folder(self):
        from mkga_components import place, sets
        std_set = sets.default_sets()[0]
        with self.assertRaises(place.PlaceError):
            place.place_set(self.kompas, self.ctx.session, self.c.standards, self.doc, self.tmp / "нет",
                            std_set, self.hole(), self.plane())


@unittest.skipUnless(display_available(), "нет дисплея для tkinter")
class WindowSmokeTests(unittest.TestCase):
    def setUp(self):
        from mkga.core.fake import FakeDocument, make_fake_kompas
        from mkga.core.safe_io import BackupStore
        from mkga.runner import ModContext
        from mkga.core import constants as C
        from mkga.core.model3d import Part
        from mkga_components.ui import ComponentsWindow
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.folder = self.tmp / "parts"
        self.folder.mkdir()
        self.doc = FakeDocument("Сборка1.a3d")
        self.doc.DocumentType = C.ksDocumentAssembly
        kompas = make_fake_kompas(documents=[self.doc])
        self.kompas = kompas
        self.ctx = ModContext(mod_dir=MOD_DIR, data_dir=self.tmp / "data", connect=lambda: kompas,
                              mod_id="components", backups=BackupStore(self.tmp / "store"))
        self.ctx.settings.set("folder", str(self.folder))
        for name in ("verify_volume", "verify_planar_area"):
            patcher = mock.patch.object(Part, name, lambda self_, expected, tol=1e-6: expected)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.win = ComponentsWindow(self.ctx, catalog(), version="0.1.0", user_dir=self.tmp / "user",
                                    builtin_dir=DATA, names_file=self.tmp / "names.json")
        self.addCleanup(self._cleanup)

    def _cleanup(self):
        self.win.close()
        self.win = None
        gc.collect()
        self._tmp.cleanup()

    def test_sets_block_lists_sets_and_changes_diameter(self):
        w = self.win
        self.assertFalse(w._sets_open)                       # свёрнут по умолчанию
        w._toggle_sets()
        self.assertTrue(w._sets_open)
        names = list(w.set_box.cget("values"))
        self.assertEqual(names, [s.name for s in w._fastener_sets])
        self.assertTrue(w.set_name_var.get())
        self.assertTrue(w.set_items_var.get())
        w.set_diameter_var.set("M8")
        w._on_set_diameter_changed()
        self.assertEqual(w._selected_set.items[0].size, "M8")
        self.assertIn("M8", w.set_items_var.get())

    def test_place_and_undo_run_in_the_worker_thread(self):
        from mkga.core.fake import FakeSelectedFace
        w = self.win
        hole = FakeSelectedFace("cylinder", point=(8.0, 5.0, -40.0), radius=3.3, hole=True)
        plane = FakeSelectedFace("plane", point=(0.0, 0.0, 10.0), normal=(0.0, 0.0, 1.0))
        self.doc.select_objects(hole, plane)
        self.assertEqual(self.doc.TopPart.Parts.Count, 0)
        w._place_selected()
        w.wait_idle(10)
        self.assertEqual(self.doc.TopPart.Parts.Count, 2)
        # для отмены хранятся номера и файлы, не COM-объекты рабочего потока
        self.assertEqual(w._last_components["start"], 0)
        self.assertEqual(len(w._last_components["files"]), 2)
        w._undo_place()
        w.wait_idle(10)
        self.assertEqual(self.doc.TopPart.Parts.Count, 0)
        self.assertEqual(w._last_components, {})

    def test_undo_refuses_when_the_assembly_changed(self):
        from mkga.core.fake import FakeSelectedFace
        w = self.win
        hole = FakeSelectedFace("cylinder", point=(8.0, 5.0, -40.0), radius=3.3, hole=True)
        plane = FakeSelectedFace("plane", point=(0.0, 0.0, 10.0), normal=(0.0, 0.0, 1.0))
        self.doc.select_objects(hole, plane)
        w._place_selected()
        w.wait_idle(10)
        parts = self.doc.TopPart.Parts
        parts.AddFromFile(parts.Part(0).FileName)          # человек добавил компонент после расстановки
        w._undo_place()
        w.wait_idle(10)
        self.assertEqual(parts.Count, 3)
        self.assertIn("Состав сборки изменился", w.log_text.get("1.0", "end"))

    def test_place_into_a_part_document_is_explained(self):
        from mkga.core.fake import FakeDocument, FakeSelectedFace
        from mkga.core import constants as C
        w = self.win
        part_doc = FakeDocument("Деталь1.m3d")          # ksDocumentPart
        part_doc.DocumentType = C.ksDocumentPart
        self.kompas.app7.active = part_doc
        hole = FakeSelectedFace("cylinder", point=(8.0, 5.0, -40.0), radius=3.3, hole=True)
        plane = FakeSelectedFace("plane", point=(0.0, 0.0, 10.0), normal=(0.0, 0.0, 1.0))
        part_doc.select_objects(hole, plane)
        w._place_selected()
        w.wait_idle(10)
        self.assertIn("не сборка", w.log_text.get("1.0", "end"))

    def test_editor_creates_reorders_and_saves_a_set(self):
        w = self.win
        w._open_set_editor(False)
        # добавляем шайбу, затем винт; меняем порядок (шайба наверх)
        w._ed_std = w.catalog.standards["din-125-a"]
        w._ed_fill_size()
        w._ed_add_part()
        w._ed_std = w.catalog.standards["din-912"]
        w._ed_fill_size()
        w._ed_add_part()
        self.assertEqual([i.standard for i in w._ed_items], ["din-125-a", "din-912"])
        # список показан стопкой сверху вниз: первым идёт винт
        self.assertEqual(w._ed_parts_tree.get_children(), ("1", "0"))
        # «Вверх» поднимает шайбу над винтом
        w._ed_parts_tree.selection_set("0")
        w._ed_move(1)
        self.assertEqual([i.standard for i in w._ed_items], ["din-912", "din-125-a"])
        # второй винт не добавляется
        w._ed_std = w.catalog.standards["din-933"]
        w._ed_fill_size()
        w._ed_add_part()
        self.assertEqual(len(w._ed_items), 2)
        self.assertIn("второй", w._ed_error_var.get())
        # шайба (теперь наверху, индекс 1) на плоскость, зазор над винтом 3 мм
        w._ed_parts_tree.selection_set("1")
        w._ed_set_seat()
        self.assertEqual(w._ed_seat, 1)
        w._ed_parts_tree.selection_set("0")
        w._ed_gap_var.set("3")
        w._ed_apply_gap()
        self.assertEqual(w._ed_items[0].gap, 3.0)
        w._ed_name_var.set("Мой набор")
        w._ed_save()
        self.assertIn("Мой набор", [s.name for s in w._fastener_sets])
        saved = next(s for s in w._fastener_sets if s.name == "Мой набор")
        self.assertEqual([i.standard for i in saved.items], ["din-912", "din-125-a"])
        # набор сохранён в настройках (переживает перезагрузку)
        from mkga_components import sets as S
        reloaded = S.load_sets(self.ctx.settings)
        self.assertIn("Мой набор", [s.name for s in reloaded])

    def test_editor_save_edits_and_reports_validation_errors(self):
        from mkga_components import sets as S
        w = self.win
        washer = S.FastenerItem("din-125-a", "M6")
        screw = S.FastenerItem("din-912", "M6", 20.0)
        self.assertEqual(w._save_set("Мой набор", [washer, screw], None), "")
        mine = next(s for s in w._fastener_sets if s.name == "Мой набор")
        # изменение: переставить и переименовать
        self.assertEqual(w._save_set("Мой набор 2", [screw, washer], mine), "")
        self.assertNotIn("Мой набор", [s.name for s in w._fastener_sets])
        edited = next(s for s in w._fastener_sets if s.name == "Мой набор 2")
        self.assertEqual([i.standard for i in edited.items], ["din-912", "din-125-a"])
        # ошибки валидации (понятный русский текст)
        self.assertEqual(w._save_set("", [washer], None), "Введите название набора.")
        self.assertEqual(w._save_set("Пусто", [], None), "Добавьте хотя бы одну деталь в набор.")
        self.assertEqual(w._save_set("Мой набор 2", [washer], None), "Набор с таким названием уже есть.")
        self.assertEqual(w._save_set("Плохой", [S.FastenerItem("нет-такого", "M6")], None),
                         "в наборе есть стандарт «нет-такого», которого нет в каталоге")
        self.assertEqual(w._save_set("Без длины", [S.FastenerItem("din-912", "M6")], None),
                         "для DIN 912 M6 нужна длина винта")

    def test_delete_set_removes_it(self):
        w = self.win
        first = w._fastener_sets[0].name
        n = len(w._fastener_sets)
        with mock.patch("mkga_components.ui.messagebox.askyesno", return_value=True):
            w._delete_set()
        self.assertEqual(len(w._fastener_sets), n - 1)
        self.assertNotIn(first, [s.name for s in w._fastener_sets])

    def test_selection_status_texts(self):
        from mkga.core.fake import FakeDocument, FakeSelectedFace
        from mkga.core import constants as C
        w = self.win
        hole = FakeSelectedFace("cylinder", point=(8.0, 5.0, -40.0), radius=3.3, hole=True)
        plane = FakeSelectedFace("plane", point=(0.0, 0.0, 10.0), normal=(0.0, 0.0, 1.0))
        # ничего не выделено
        self.doc.select_objects()
        status, valid = w._describe_selection(self.kompas)
        self.assertIn("Ничего не выделено", status)
        self.assertFalse(valid)
        # только отверстие
        self.doc.select_objects(hole)
        status, valid = w._describe_selection(self.kompas)
        self.assertIn("Не хватает плоской грани", status)
        self.assertFalse(valid)
        # отверстие + плоскость
        self.doc.select_objects(hole, plane)
        status, valid = w._describe_selection(self.kompas)
        self.assertIn("можно ставить", status)
        self.assertTrue(valid)
        # активный документ не сборка
        part_doc = FakeDocument("Деталь1.m3d")
        part_doc.DocumentType = C.ksDocumentPart
        self.kompas.app7.active = part_doc
        status, valid = w._describe_selection(self.kompas)
        self.assertEqual(status, "Активный документ не сборка")
        self.assertFalse(valid)

    def test_selection_status_for_edges_planes_and_tree(self):
        from types import SimpleNamespace

        from mkga.core import constants as C
        from mkga.core.fake import FakeSelectedEdge, FakeSelectedPlane

        self.doc.select_objects(FakeSelectedEdge("line"), FakeSelectedEdge("line"))
        status, valid = self.win._describe_selection(self.kompas)
        self.assertIn("2 ребра", status)
        self.assertIn("круглую кромку", status)
        self.assertFalse(valid)

        self.doc.select_objects(SimpleNamespace(ModelObjectType=C.o3d_holeOperation))
        status, valid = self.win._describe_selection(self.kompas)
        self.assertIn("операция в дереве", status)
        self.assertFalse(valid)

        edge = FakeSelectedEdge("circle", radius=3.3, center=(8.0, 5.0, 10.0))
        self.doc.select_objects(edge, FakeSelectedPlane(point=(0.0, 0.0, 10.0)))
        status, valid = self.win._describe_selection(self.kompas)
        self.assertIn("можно ставить", status)
        self.assertTrue(valid)

        self.doc.select_objects(edge, FakeSelectedPlane(normal=(1.0, 0.0, 0.0)))
        status, valid = self.win._describe_selection(self.kompas)
        self.assertIn("не перпендикулярна", status)
        self.assertFalse(valid)

    def test_place_button_enabled_only_for_a_valid_selection(self):
        w = self.win
        w._selection_valid = False
        w._update_place_button()
        self.assertTrue(w.place_btn.instate(["disabled"]))
        w._on_sets_status("Сейчас выделено: 1 отверстие ✓, плоскость ✓ — можно ставить", True)
        self.assertFalse(w.place_btn.instate(["disabled"]))
        w._on_sets_status("Не хватает плоской грани: выделите ровно одну опорную плоскость", False)
        self.assertTrue(w.place_btn.instate(["disabled"]))


if __name__ == "__main__":
    unittest.main()
