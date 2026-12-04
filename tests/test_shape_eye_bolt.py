"""Тесты рым-болта DIN 580 (форма eye_bolt) без КОМПАСа: таблица, объём, чертёж, сборка на фейке."""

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


def catalog(user=None):
    from mkga_components.catalog import load_catalog
    return load_catalog(DATA, user)


def independent_volume(dims):
    """Независимый расчёт: тор, шейка, бурт-цилиндр и стержень (цилиндр + усечённый конус фаски)."""
    d, p, d2, d3, d4, e, h, k, l, m = (dims[x] for x in ("d", "P", "d2", "d3", "d4", "e", "h", "k", "l", "m"))
    torus = 2.0 * math.pi ** 2 * ((d3 + d4) / 4.0) * (k / 2.0) ** 2
    neck = math.pi * (m / 2.0) ** 2 * max(0.0, h - d3)
    collar = math.pi * (d2 / 2.0) ** 2 * e
    r1, r2 = d / 2.0, d / 2.0 - p
    cylinder = math.pi * r1 ** 2 * (l - p)
    chamfer = math.pi * p / 3.0 * (r1 ** 2 + r1 * r2 + r2 ** 2)
    return torus + neck + collar + cylinder + chamfer


class EyeBoltCatalogTests(unittest.TestCase):
    def test_catalog_loads_and_the_standard_is_named_as_requested(self):
        c = catalog()
        self.assertEqual(c.problems, [])
        std = c.standards["din-580"]
        self.assertEqual((std.category, std.subcategory), ("screws", "special"))
        self.assertEqual((std.number, std.kind_name, std.full_name), ("DIN 580", "Рым-болт", "Рым-болт"))
        self.assertEqual(std.aliases, ("ГОСТ 4751 (близкий аналог)",))
        self.assertEqual((std.section, std.shape), ("standard", "eye_bolt"))
        self.assertFalse(std.verified)
        self.assertTrue(std.source.strip())
        self.assertIn("условно", std.notes)
        self.assertFalse(std.has_length)                 # l задана в таблице для каждого типоразмера
        self.assertEqual(std.lengths_for("M6"), [])
        self.assertEqual(len(std.sizes), 25)

    def test_names_have_size_but_no_length(self):
        std = catalog().standards["din-580"]
        self.assertEqual(std.names("M8").file_stem, "Рым-болт DIN 580 - M8")
        self.assertEqual(std.names("M72x6").title, "Рым-болт DIN 580 - M72x6")

    def test_pitch_is_the_iso_261_coarse_pitch(self):
        std = catalog().standards["din-580"]
        expected = {"M6": 1, "M8": 1.25, "M10": 1.5, "M12": 1.75, "M16": 2, "M20": 2.5, "M24": 3,
                    "M30": 3.5, "M36": 4, "M42": 4.5, "M48": 5, "M56": 5.5, "M64": 6, "M72x6": 6,
                    "M80x6": 6, "M100x6": 6}
        for size, pitch in expected.items():
            self.assertEqual(std.dims(size)["P"], pitch, size)


class EyeBoltGeometryTests(unittest.TestCase):
    def setUp(self):
        self.c = catalog()
        self.std = self.c.standards["din-580"]

    def test_every_size_passes_check_and_has_the_exact_volume(self):
        for size in self.std.size_labels:
            with self.subTest(size=size):
                dims = self.std.dims(size)
                self.std.shape_obj.check(dims, None)
                got = self.std.shape_obj.volume(dims, None)
                self.assertGreater(got, 0)
                self.assertAlmostEqual(got, independent_volume(dims), delta=max(1.0, got) * 1e-12)

    def test_check_rejects_impossible_sizes(self):
        from mkga_components.shapes import ShapeError
        good = self.std.dims("M8")
        bad_rows = [
            {k: v for k, v in good.items() if k != "P"},                  # нет шага
            dict(good, d3=good["d4"]),                                    # кольцо без отверстия
            dict(good, k=good["k"] + 1),                                  # k не равен (d3-d4)/2
            dict(good, m=good["d4"]),                                     # шейка не входит в отверстие
            dict(good, d2=good["m"]),                                     # бурт не шире шейки
            dict(good, d=good["d2"]),                                     # резьба не тоньше бурта
            dict(good, P=good["d"]),                                      # шаг больше резьбы
            dict(good, l=good["P"]),                                      # резьба короче фаски
            dict(good, e=-1),                                             # отрицательная высота бурта
        ]
        for dims in bad_rows:
            with self.subTest(dims=dims), self.assertRaises(ShapeError):
                self.std.shape_obj.check(dims, None)

    def test_drawing_and_legend_work_for_every_size(self):
        from mkga_components import drawing
        for size in self.std.size_labels:
            with self.subTest(size=size):
                d = drawing.draw("eye_bolt", self.std.dims(size), None)
                self.assertTrue(d.prims)
                self.assertTrue(d.width > 0 and d.height > 0)
                self.assertTrue(all(math.isfinite(v) for v in d.bounds))
                ET.fromstring(drawing.to_svg(d))
                rows = drawing.legend("eye_bolt", self.std.dims(size), None)
                self.assertTrue(rows)
                self.assertTrue(all(value for _letter, _meaning, value in rows), rows)


class EyeBoltBuilderTests(unittest.TestCase):
    def setUp(self):
        from mkga.core.fake import make_fake_kompas
        from mkga.core.safe_io import BackupStore
        from mkga.runner import ModContext
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.folder = self.tmp / "parts"
        self.folder.mkdir()
        kompas = make_fake_kompas()
        self.kompas = kompas
        self.ctx = ModContext(mod_dir=MOD_DIR, data_dir=self.tmp / "data", connect=lambda: kompas,
                              mod_id="components", backups=BackupStore(self.tmp / "store"))
        self.addCleanup(self._tmp.cleanup)
        self.c = catalog()
        self.std = self.c.standards["din-580"]

    def test_every_size_builds_on_the_fake(self):
        from mkga_components.builder import Request, create_part
        for size in self.std.size_labels:
            with self.subTest(size=size):
                result = create_part(self.ctx, Request(self.std, size, None, self.folder, open_after=False))
                self.assertTrue(result.path.is_file())
                self.assertEqual(result.path.name, f"Рым-болт DIN 580 - {size}.m3d")
                self.assertEqual(result.title, f"Рым-болт DIN 580 - {size}")
                self.assertAlmostEqual(result.volume_mm3, result.expected_mm3, delta=max(1.0, result.expected_mm3) * 1e-9)
        self.assertEqual(self.kompas.app7.Documents.Count, 0)     # скрытые документы закрыты

    def test_title_type_section_and_thread_are_recorded(self):
        from mkga.core.model3d import Part
        from mkga_components.builder import Request, create_part
        seen = {}
        original_close = Part.close

        def spy(self_):
            seen["doc"] = self_.doc
            seen["threads"] = [s for s in self_.top.created if s.kind == "thread"]
            original_close(self_)

        with mock.patch.object(Part, "close", spy):
            create_part(self.ctx, Request(self.std, "M8", None, self.folder, open_after=False))
        doc = seen["doc"]
        self.assertEqual(doc.properties[5], "Рым-болт DIN 580 - M8")
        self.assertEqual(doc.properties[14], "Стандартное изделие")
        self.assertEqual(doc.spec_sections, [25])
        (thread,) = seen["threads"]
        self.assertEqual(thread.BaseObject.Radius, 4.0)
        self.assertTrue(thread.AutoLenght)                        # условная резьба на всю длину l


if __name__ == "__main__":
    unittest.main()
