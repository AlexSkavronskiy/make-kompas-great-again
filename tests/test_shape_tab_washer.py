"""Тесты форм «washer_tab» (DIN 93) и шайб DIN 6798 A/J без КОМПАС.

Проверяются таблицы, формула объёма, чертёж и сборка на фейковом КОМПАСе.
Живая проверка: tests/test_live_shape_tab_washer.py.
"""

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


def offered(std):
    """Пары (типоразмер, длина), которые предлагает каталог (у шайб длины нет)."""
    for size in std.size_labels:
        for length in (std.lengths_for(size) or [None]):
            yield size, length


class TabWasherCatalogTests(unittest.TestCase):
    def test_catalog_loads_the_new_standards_without_problems(self):
        c = catalog()
        self.assertFalse([p for p in c.problems if any(x in p for x in ("din-93", "din-6798"))])
        tab = c.standards["din-93"]
        self.assertEqual((tab.category, tab.subcategory, tab.number, tab.kind_name, tab.full_name, tab.section, tab.shape),
                         ("washers", "lock", "DIN 93", "Шайба", "Шайба стопорная с лапкой", "standard", "washer_tab"))
        self.assertFalse(tab.verified)
        self.assertTrue(tab.source.strip())
        for std_id, number, full_name in (("din-6798-a", "DIN 6798 A", "Шайба зубчатая с наружными зубьями"),
                                           ("din-6798-j", "DIN 6798 J", "Шайба зубчатая с внутренними зубьями")):
            std = c.standards[std_id]
            with self.subTest(standard=std_id):
                self.assertEqual((std.category, std.subcategory, std.number, std.kind_name, std.full_name, std.section,
                                  std.shape),
                                 ("washers", "lock", number, "Шайба", full_name, "standard", "washer_flat"))
                self.assertFalse(std.verified)
                self.assertTrue(std.source.strip())

    def test_every_offered_size_passes_check(self):
        for std_id in ("din-93", "din-6798-a", "din-6798-j"):
            std = catalog().standards[std_id]
            for size, length in offered(std):
                with self.subTest(standard=std_id, size=size):
                    std.shape_obj.check(std.dims(size), length)
                    self.assertGreater(std.shape_obj.volume(std.dims(size), length), 0)

    def test_tab_volume_matches_numerical_integration_of_the_union(self):
        from mkga_components.shapes import SHAPES
        std = catalog().standards["din-93"]
        for size in ("M3", "M8", "M24"):
            dims = std.dims(size)
            r, half_b, d1, s = dims["d2"] / 2.0, dims["b"] / 2.0, dims["d1"], dims["s"]

            def simpson(func, a, b, n=20000):          # n чётное; интервалы без излома и без особой точки на конце
                h = (b - a) / n
                total = func(a) + func(b)
                for i in range(1, n):
                    total += (4 if i % 2 else 2) * func(a + i * h)
                return total * h / 3.0

            circle_half = lambda y: math.sqrt(max(0.0, r * r - y * y))     # половина ширины круга
            outer = simpson(lambda y: 2.0 * circle_half(y), half_b, r)    # |y| > b/2, сверху и снизу одинаково
            area = 2.0 * outer + simpson(lambda y: dims["l"] + circle_half(y), -half_b, half_b)
            expected = (area - math.pi * (d1 / 2.0) ** 2) * s
            with self.subTest(size=size):
                self.assertAlmostEqual(SHAPES["washer_tab"].volume(dims, None), expected, delta=expected * 1e-7)

    def test_tab_check_rejects_impossible_sizes(self):
        from mkga_components.shapes import SHAPES, ShapeError
        good = dict(d1=8.4, d2=22, b=8, l=20, s=0.75)
        SHAPES["washer_tab"].check(good, None)
        for bad in (dict(good, d1=22), dict(good, d1=25), dict(good, b=22), dict(good, l=11), dict(good, s=0),
                    {"d1": 8.4, "d2": 22, "b": 8, "l": 20}):
            with self.subTest(dims=bad), self.assertRaises(ShapeError):
                SHAPES["washer_tab"].check(bad, None)

    def test_drawing_and_legend_work_for_every_size(self):
        from mkga_components import drawing
        for std_id in ("din-93", "din-6798-a", "din-6798-j"):
            std = catalog().standards[std_id]
            for size, length in offered(std):
                with self.subTest(standard=std_id, size=size):
                    d = drawing.draw(std.shape, std.dims(size), length)
                    self.assertTrue(d.prims)
                    self.assertTrue(d.width > 0 and d.height > 0)
                    self.assertTrue(all(math.isfinite(v) for v in d.bounds))
                    ET.fromstring(drawing.to_svg(d))
                    rows = drawing.legend(std.shape, std.dims(size), length)
                    self.assertEqual([row[0] for row in rows],
                                     ["d1", "d2", "b", "l", "s"] if std.shape == "washer_tab" else ["d1", "d2", "h"])
                    self.assertTrue(all(value for _letter, _meaning, value in rows))

    def test_tab_dimension_labels_show_table_values(self):
        from mkga_components import drawing
        std = catalog().standards["din-93"]
        texts = [p.text for p in drawing.draw(std.shape, std.dims("M8"), None).prims
                 if isinstance(p, drawing.Text)]
        for label in ("d1 8,4", "d2 22", "b 8", "l 20", "s 0,75"):
            self.assertIn(label, texts)


class TabWasherBuilderTests(unittest.TestCase):
    def setUp(self):
        from mkga.core.model3d import Part
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.folder = self.tmp / "parts"
        self.folder.mkdir()
        self.ctx, self.kompas = make_ctx(self.tmp)
        # у фейка нет расчёта массы: объём «совпадает» всегда, остальное (имена, свойства, файл) проверяется
        for name in ("verify_volume", "verify_planar_area"):
            patcher = mock.patch.object(Part, name, lambda self_, expected, tol=1e-6: expected)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.addCleanup(self._tmp.cleanup)
        self.c = catalog()

    def test_every_offered_size_and_length_builds_on_the_fake(self):
        from mkga_components.builder import Request, create_part
        for std_id in ("din-93", "din-6798-a", "din-6798-j"):
            std = self.c.standards[std_id]
            for size, length in offered(std):
                with self.subTest(standard=std_id, size=size, length=length):
                    r = create_part(self.ctx, Request(std, size, length, self.folder, open_after=False))
                    self.assertTrue(r.path.is_file())
                    self.assertGreater(r.expected_mm3, 0)

    def test_tab_names_properties_and_no_threads(self):
        from mkga.core.model3d import Part
        from mkga_components.builder import Request, create_part
        seen = {}
        original_close = Part.close

        def spy(self_):
            seen["doc"] = self_.doc
            seen["threads"] = [s for s in self_.top.created if s.kind == "thread"]
            original_close(self_)

        with mock.patch.object(Part, "close", spy):
            r = create_part(self.ctx, Request(self.c.standards["din-93"], "M8", None, self.folder, open_after=False))
        self.assertEqual(r.path.name, "Шайба DIN 93 - M8.m3d")
        self.assertEqual(r.title, "Шайба стопорная с лапкой DIN 93 - M8")
        doc = seen["doc"]
        self.assertEqual(doc.properties[5], r.title)
        self.assertEqual(doc.properties[14], "Стандартное изделие")
        self.assertEqual(doc.spec_sections, [25])
        self.assertIn('id="SPCSection" value="25"', doc.properties_xml)
        self.assertEqual(seen["threads"], [])

    def test_serrated_washer_names_use_the_existing_flat_shape(self):
        from mkga_components.builder import Request, plan
        for std_id, number, full_name in (("din-6798-a", "DIN 6798 A", "Шайба зубчатая с наружными зубьями"),
                                           ("din-6798-j", "DIN 6798 J", "Шайба зубчатая с внутренними зубьями")):
            with self.subTest(standard=std_id):
                p = plan(Request(self.c.standards[std_id], "M8", None, self.folder, open_after=False))
                self.assertEqual(p.file_stem, f"Шайба {number} - M8")
                self.assertEqual(p.title, f"{full_name} {number} - M8")


if __name__ == "__main__":
    unittest.main()
