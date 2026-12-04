"""Тесты форм C04 «болт DIN 6921» и «гайка DIN 6923» с фланцем без КОМПАС.

Проверяются таблицы, формулы объёма, чертежи и сборка на фейковом КОМПАСе. Живая проверка:
tests/test_live_shape_flange.py.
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
    # чертёж импортируется первым: модули форм C04 импортируют его, и так нет circular import shapes -> форма -> drawing
    import mkga_components.drawing  # noqa: F401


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


class FlangeCatalogTests(unittest.TestCase):
    def test_catalog_loads_both_standards_without_problems(self):
        c = catalog()
        self.assertFalse([p for p in c.problems if "din-6921" in p or "din-6923" in p], c.problems)
        bolt = c.standards["din-6921"]
        self.assertEqual((bolt.category, bolt.subcategory, bolt.number, bolt.kind_name, bolt.full_name,
                          bolt.section, bolt.shape, tuple(bolt.aliases)),
                         ("screws", "hex-bolts", "DIN 6921", "Болт", "Болт с шестигранной головкой и фланцем",
                          "standard", "hex_flange_bolt", ("EN 1665",)))
        self.assertTrue(bolt.has_length)
        self.assertFalse(bolt.verified)
        self.assertTrue(bolt.source.strip())
        nut = c.standards["din-6923"]
        self.assertEqual((nut.category, nut.subcategory, nut.number, nut.kind_name, nut.full_name,
                          nut.section, nut.shape, tuple(nut.aliases)),
                         ("nuts", "flange", "DIN 6923", "Гайка", "Гайка шестигранная с фланцем",
                          "standard", "nut_hex_flange", ("EN 1661",)))
        self.assertFalse(nut.has_length)
        self.assertFalse(nut.verified)
        self.assertTrue(nut.source.strip())

    def test_json_passes_validation(self):
        import json
        from mkga_components.catalog import validate
        for name in ("din-6921.json", "din-6923.json"):
            data = json.loads((DATA / "standards" / name).read_text(encoding="utf-8"))
            self.assertEqual(validate(data), [], name)

    def test_names_follow_the_table(self):
        c = catalog()
        self.assertEqual(c.standards["din-6921"].names("M8", 25).file_stem, "Болт DIN 6921 - M8 x 25")
        self.assertEqual(c.standards["din-6921"].names("M8", 25).title,
                         "Болт с шестигранной головкой и фланцем DIN 6921 - M8 x 25")
        self.assertEqual(c.standards["din-6923"].names("M8").file_stem, "Гайка DIN 6923 - M8")
        self.assertEqual(c.standards["din-6923"].names("M8").title,
                         "Гайка шестигранная с фланцем DIN 6923 - M8")

    def test_every_offered_size_and_length_passes_check(self):
        c = catalog()
        bolt = c.standards["din-6921"]
        for size in bolt.size_labels:
            lengths = bolt.lengths_for(size)
            self.assertTrue(lengths, size)
            with self.subTest(standard="din-6921", size=size):
                for length in lengths:
                    bolt.shape_obj.check(bolt.dims(size), length)
                    self.assertGreater(bolt.volume(size, length), 0)
        nut = c.standards["din-6923"]
        for size in nut.size_labels:
            with self.subTest(standard="din-6923", size=size):
                nut.shape_obj.check(nut.dims(size), None)
                self.assertGreater(nut.volume(size, None), 0)

    def test_volume_matches_an_independent_sum_of_solids(self):
        from mkga_components.shapes import SHAPES
        c = catalog()
        bolt = c.standards["din-6921"]
        for size, length in (("M8", 40), ("M20", 180)):
            dims = bolt.dims(size)
            d, p, s, k, dc, cc = (dims[x] for x in ("d", "P", "s", "k", "dc", "c"))
            r, r2 = d / 2.0, d / 2.0 - p
            head = math.sqrt(3.0) / 2.0 * s ** 2 * (k - cc)
            flange = math.pi * (dc / 2.0) ** 2 * cc
            shank = math.pi * r ** 2 * (length - p)
            tip = math.pi * p / 3.0 * (r ** 2 + r * r2 + r2 ** 2)
            with self.subTest(standard="din-6921", size=size):
                self.assertAlmostEqual(SHAPES["hex_flange_bolt"].volume(dims, length),
                                       head + flange + shank + tip, places=9)
        nut = c.standards["din-6923"]
        for size in ("M8", "M20"):
            dims = nut.dims(size)
            d, p, s, m, dc, cc = (dims[x] for x in ("d", "P", "s", "m", "dc", "c"))
            head = math.sqrt(3.0) / 2.0 * s ** 2 * (m - cc)
            flange = math.pi * (dc / 2.0) ** 2 * cc
            hole = math.pi * ((d - 1.082532 * p) / 2.0) ** 2 * m
            with self.subTest(standard="din-6923", size=size):
                self.assertAlmostEqual(SHAPES["nut_hex_flange"].volume(dims, None), head + flange - hole, places=9)

    def test_check_rejects_impossible_sizes(self):
        from mkga_components.shapes import SHAPES, ShapeError
        bolt = dict(d=8, P=1.25, s=13, k=8.1, dc=18, c=1.2)
        SHAPES["hex_flange_bolt"].check(bolt, 30)
        for dims, length in ((dict(bolt, dc=13), 30),           # фланец уже шестигранника
                             (dict(bolt, c=8.1), 30),           # фланец по всей высоте головки
                             (dict(bolt, P=4), 30),             # шаг больше радиуса стержня
                             (bolt, None), (bolt, 1.25), (bolt, 1.0),
                             (dict(bolt, k=0), 30), ({k: v for k, v in bolt.items() if k != "dc"}, 30)):
            with self.subTest(dims=dims, length=length), self.assertRaises(ShapeError):
                SHAPES["hex_flange_bolt"].check(dims, length)
        nut = dict(d=8, P=1.25, s=13, m=8, dc=17.9, c=1.2)
        SHAPES["nut_hex_flange"].check(nut, None)
        for dims in (dict(nut, dc=13), dict(nut, c=8), dict(nut, s=5), dict(nut, P=8),
                     {k: v for k, v in nut.items() if k != "m"}):
            with self.subTest(dims=dims), self.assertRaises(ShapeError):
                SHAPES["nut_hex_flange"].check(dims, None)

    def test_drawing_and_legend_work_for_every_size(self):
        from mkga_components import drawing
        c = catalog()
        bolt = c.standards["din-6921"]
        for size in bolt.size_labels:
            lengths = bolt.lengths_for(size)
            length = lengths[len(lengths) // 2]
            with self.subTest(standard="din-6921", size=size):
                d = drawing.draw(bolt.shape, bolt.dims(size), length)
                self.assertTrue(d.prims)
                self.assertTrue(d.width > 0 and d.height > 0)
                self.assertTrue(all(math.isfinite(v) for v in d.bounds))
                ET.fromstring(drawing.to_svg(d))
                rows = drawing.legend(bolt.shape, bolt.dims(size), length)
                self.assertEqual([r[0] for r in rows], ["d", "P", "s", "k", "dc", "c", "b", "l"])
                self.assertTrue(all(value for _letter, _meaning, value in rows))
        nut = c.standards["din-6923"]
        for size in nut.size_labels:
            with self.subTest(standard="din-6923", size=size):
                d = drawing.draw(nut.shape, nut.dims(size), None)
                self.assertTrue(d.prims)
                ET.fromstring(drawing.to_svg(d))
                rows = drawing.legend(nut.shape, nut.dims(size), None)
                self.assertEqual([r[0] for r in rows], ["d", "P", "s", "m", "dc", "c"])
                self.assertTrue(all(value for _letter, _meaning, value in rows))

    def test_dimension_labels_show_table_values(self):
        from mkga_components import drawing
        c = catalog()
        texts = [p.text for p in drawing.draw("hex_flange_bolt", c.standards["din-6921"].dims("M8"), 40).prims
                 if isinstance(p, drawing.Text)]
        for label in ("s 13", "k 8,1", "dc 18", "c 1,2", "d 8", "l 40", "b 22"):
            self.assertIn(label, texts)
        texts = [p.text for p in drawing.draw("nut_hex_flange", c.standards["din-6923"].dims("M8"), None).prims
                 if isinstance(p, drawing.Text)]
        for label in ("s 13", "m 8", "dc 17,9", "c 1,2", "d 8"):
            self.assertIn(label, texts)


class FlangeBuilderTests(unittest.TestCase):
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
        bolt = self.c.standards["din-6921"]
        for size in bolt.size_labels:
            folder = self.folder / ("bolt-" + size.replace(".", "_"))
            folder.mkdir()
            for length in bolt.lengths_for(size):
                with self.subTest(standard="din-6921", size=size, length=length):
                    r = create_part(self.ctx, Request(bolt, size, length, folder, open_after=False))
                    self.assertTrue(r.path.is_file())
                    self.assertGreater(r.expected_mm3, 0)
        nut = self.c.standards["din-6923"]
        for size in nut.size_labels:
            folder = self.folder / ("nut-" + size.replace(".", "_"))
            folder.mkdir()
            with self.subTest(standard="din-6923", size=size):
                r = create_part(self.ctx, Request(nut, size, None, folder, open_after=False))
                self.assertTrue(r.path.is_file())
                self.assertGreater(r.expected_mm3, 0)

    def test_bolt_name_title_section_and_partial_thread(self):
        from mkga.core.model3d import Part
        from mkga_components.builder import Request, create_part
        seen = {}
        original_close = Part.close

        def spy(self_):
            seen["doc"] = self_.doc
            seen["threads"] = [s for s in self_.top.created if s.kind == "thread"]
            original_close(self_)

        with mock.patch.object(Part, "close", spy):
            r = create_part(self.ctx, Request(self.c.standards["din-6921"], "M8", 25, self.folder, open_after=False))
        self.assertEqual(r.path.name, "Болт DIN 6921 - M8 x 25.m3d")
        self.assertEqual(r.title, "Болт с шестигранной головкой и фланцем DIN 6921 - M8 x 25")
        doc = seen["doc"]
        self.assertEqual(doc.properties[5], r.title)
        self.assertEqual(doc.properties[14], "Стандартное изделие")
        self.assertEqual(doc.spec_sections, [25])
        self.assertIn('id="SPCSection" value="25"', doc.properties_xml)
        (thread,) = seen["threads"]
        self.assertEqual(thread.BaseObject.Radius, 4.0)
        self.assertEqual(thread.Lenght, 22)                  # b при l ≤ 125
        self.assertFalse(thread.AutoLenght)

    def test_nut_name_title_section_and_internal_thread(self):
        from mkga.core.model3d import Part
        from mkga_components.builder import Request, create_part
        seen = {}
        original_close = Part.close

        def spy(self_):
            seen["doc"] = self_.doc
            seen["threads"] = [s for s in self_.top.created if s.kind == "thread"]
            original_close(self_)

        with mock.patch.object(Part, "close", spy):
            r = create_part(self.ctx, Request(self.c.standards["din-6923"], "M8", None, self.folder, open_after=False))
        self.assertEqual(r.path.name, "Гайка DIN 6923 - M8.m3d")
        self.assertEqual(r.title, "Гайка шестигранная с фланцем DIN 6923 - M8")
        doc = seen["doc"]
        self.assertEqual(doc.properties[5], r.title)
        self.assertEqual(doc.properties[14], "Стандартное изделие")
        self.assertEqual(doc.spec_sections, [25])
        (thread,) = seen["threads"]
        self.assertAlmostEqual(thread.BaseObject.Radius, (8 - 1.082532 * 1.25) / 2.0)
        self.assertTrue(thread.AutoLenght)


if __name__ == "__main__":
    unittest.main()
