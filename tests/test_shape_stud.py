"""Тесты формы «stud» (DIN 976-1, шпилька с резьбой по всей длине) без КОМПАС.

Проверяются таблица, формулы объёма, чертёж и сборка на фейковом КОМПАСе. Живая проверка: tests/test_live_shape_stud.py.
"""

import json
import math
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest import mock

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


class StudCatalogTests(unittest.TestCase):
    def test_catalog_loads_the_stud_without_problems(self):
        c = catalog()
        self.assertFalse([p for p in c.problems if "din-976" in p])
        std = c.standards["din-976"]
        self.assertEqual((std.category, std.subcategory, std.number, std.kind_name, std.full_name, std.section, std.shape),
                         ("screws", "studs", "DIN 976-1", "Шпилька", "Шпилька резьбовая", "standard", "stud"))
        self.assertFalse(std.verified)
        self.assertTrue(std.source.strip())
        self.assertEqual(list(std.classes), ["4.8", "8.8", "10.9", "A2-70", "A4-70"])
        self.assertEqual(std.length_free, (10.0, 3000.0))

    def test_length_presets_are_a_ui_convenience(self):
        data = json.loads((DATA / "standards" / "din-976.json").read_text(encoding="utf-8"))
        self.assertEqual(data["length_free"]["default"], 100)
        self.assertEqual(data["length_free"]["presets"],
                         [20, 30, 40, 50, 60, 80, 100, 150, 200, 250, 300, 500, 1000])

    def test_every_offered_size_and_length_passes_check(self):
        std = catalog().standards["din-976"]
        for size in std.size_labels:
            lengths = std.lengths_for(size)
            self.assertTrue(lengths, size)
            with self.subTest(size=size):
                for length in lengths:
                    std.shape_obj.check(std.dims(size), length)
                    self.assertGreater(std.volume(size, length), 0)

    def test_free_length_limits(self):
        std = catalog().standards["din-976"]
        self.assertTrue(std.length_ok("M8", 10))
        self.assertTrue(std.length_ok("M8", 3000))
        self.assertFalse(std.length_ok("M8", 9.99))
        self.assertFalse(std.length_ok("M8", 3001))
        self.assertFalse(std.length_ok("M68", 11))       # условный минимум 2·P для крупных размеров
        self.assertTrue(std.length_ok("M68", 12))

    def test_volume_matches_an_independent_cylinder_and_frustum_sum(self):
        from mkga_components.shapes import SHAPES
        std = catalog().standards["din-976"]
        for size, length in (("M8", 100), ("M24", 250), ("M68", 20)):
            dims = std.dims(size)
            d, p = dims["d"], dims["P"]
            r, c = d / 2.0, p
            frustum = math.pi * c / 3.0 * ((r - c) ** 2 + (r - c) * r + r ** 2)
            expected = math.pi * r ** 2 * (length - 2.0 * c) + 2.0 * frustum
            with self.subTest(size=size):
                self.assertAlmostEqual(SHAPES["stud"].volume(dims, length), expected, places=9)

    def test_check_rejects_impossible_sizes_and_lengths(self):
        from mkga_components.shapes import SHAPES, ShapeError
        good = dict(d=8, P=1.25)
        SHAPES["stud"].check(good, 10)
        SHAPES["stud"].check(good, 2.5)                       # ровно две фаски: цилиндрической части нет
        for dims, length in ((good, None), (good, 0), (good, 2.0), (dict(d=0, P=1), 10),
                             (dict(d=8, P=0), 10), (dict(d=8), 10), (dict(d=8, P=4), 10)):
            with self.subTest(dims=dims, length=length), self.assertRaises(ShapeError):
                SHAPES["stud"].check(dims, length)

    def test_drawing_and_legend_work_for_every_size(self):
        from mkga_components import drawing
        std = catalog().standards["din-976"]
        for size in std.size_labels:
            lengths = std.lengths_for(size)
            length = lengths[len(lengths) // 2]
            with self.subTest(size=size):
                d = drawing.draw(std.shape, std.dims(size), length)
                self.assertTrue(d.prims)
                self.assertTrue(d.width > 0 and d.height > 0)
                self.assertTrue(all(math.isfinite(v) for v in d.bounds))
                ET.fromstring(drawing.to_svg(d))
                rows = drawing.legend(std.shape, std.dims(size), length)
                self.assertEqual([row[0] for row in rows], ["d", "P", "l"])
                self.assertTrue(all(value for _letter, _meaning, value in rows))

    def test_dimension_labels_show_table_values(self):
        from mkga_components import drawing
        std = catalog().standards["din-976"]
        texts = [p.text for p in drawing.draw(std.shape, std.dims("M8"), 100).prims
                 if isinstance(p, drawing.Text)]
        self.assertIn("d 8", texts)
        self.assertIn("P 1,25", texts)
        self.assertIn("l 100", texts)


class StudBuilderTests(unittest.TestCase):
    def setUp(self):
        from mkga.core.model3d import Part
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.folder = self.tmp / "parts"
        self.folder.mkdir()
        self.ctx, self.kompas = make_ctx(self.tmp)
        # у фейка нет расчёта массы: объём «совпадает» всегда, остальное (имена, свойства, файл, резьба) проверяется
        for name in ("verify_volume", "verify_planar_area"):
            patcher = mock.patch.object(Part, name, lambda self_, expected, tol=1e-6: expected)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.addCleanup(self._tmp.cleanup)
        self.c = catalog()

    def test_every_offered_size_and_length_builds_on_the_fake(self):
        from mkga_components.builder import Request, create_part
        std = self.c.standards["din-976"]
        for size in std.size_labels:
            folder = self.folder / size.replace(".", "_")
            folder.mkdir()
            for length in std.lengths_for(size):
                with self.subTest(size=size, length=length):
                    r = create_part(self.ctx, Request(std, size, length, folder, open_after=False))
                    self.assertTrue(r.path.is_file())
                    self.assertGreater(r.expected_mm3, 0)

    def test_name_title_section_and_full_length_thread(self):
        from mkga.core.model3d import Part
        from mkga_components.builder import Request, create_part
        seen = {}
        original_close = Part.close

        def spy(self_):
            seen["doc"] = self_.doc
            seen["threads"] = [s for s in self_.top.created if s.kind == "thread"]
            original_close(self_)

        with mock.patch.object(Part, "close", spy):
            r = create_part(self.ctx, Request(self.c.standards["din-976"], "M8", 100, self.folder, open_after=False))
        self.assertEqual(r.path.name, "Шпилька DIN 976-1 - M8 x 100.m3d")
        self.assertEqual(r.title, "Шпилька резьбовая DIN 976-1 - M8 x 100")
        doc = seen["doc"]
        self.assertEqual(doc.properties[5], r.title)
        self.assertEqual(doc.properties[14], "Стандартное изделие")
        self.assertEqual(doc.spec_sections, [25])
        self.assertIn('id="SPCSection" value="25"', doc.properties_xml)
        (thread,) = seen["threads"]
        self.assertEqual(thread.BaseObject.Radius, 4.0)
        self.assertTrue(thread.AutoLenght)

    def test_strength_class_goes_into_the_name(self):
        from mkga_components.builder import Request, plan
        p = plan(Request(self.c.standards["din-976"], "M8", 100, self.folder, strength="8.8", open_after=False))
        self.assertEqual(p.file_stem, "Шпилька DIN 976-1 - M8 x 100 - 8.8")

    def test_free_length_outside_presets_builds_on_the_fake(self):
        from mkga_components.builder import Request, create_part
        r = create_part(self.ctx, Request(self.c.standards["din-976"], "M8", 123, self.folder, open_after=False))
        self.assertTrue(r.path.is_file())
        self.assertEqual(r.path.name, "Шпилька DIN 976-1 - M8 x 123.m3d")


if __name__ == "__main__":
    unittest.main()
