"""Тесты пружинного штифта DIN 1481 / ISO 8752 без КОМПАСа: таблица, проверка размеров, объём, чертёж и сборка на фейке.

Живая проверка: tests/test_live_shape_spring_pin.py (нужен запущенный КОМПАС).
"""

import math
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

MOD_DIR = Path(__file__).resolve().parent.parent / "mods" / "components"
DATA = MOD_DIR / "data"


def setUpModule():
    sys.path.insert(0, str(MOD_DIR))
    # Дополнительные формы импортируют drawing; грузим его первым, чтобы избежать кругового импорта.
    from mkga_components import drawing  # noqa: F401


def tearDownModule():
    sys.path.remove(str(MOD_DIR))
    for name in [n for n in sys.modules if n.startswith("mkga_components")]:
        del sys.modules[name]


def catalog():
    from mkga_components.catalog import load_catalog
    return load_catalog(DATA)


def polygon_section_area(r_out: float, r_in: float, gap: float, steps: int = 20000) -> float:
    """Площадь C-сечения по формуле шнурков: дуги заменены ломаными (независимо от расчёта формы)."""
    half = gap / 2.0
    a_out = math.asin(half / r_out)
    a_in = math.asin(half / r_in)
    points = []
    for i in range(steps + 1):                          # наружная дуга в обход прорези
        angle = a_out + (2.0 * math.pi - 2.0 * a_out) * i / steps
        points.append((r_out * math.cos(angle), r_out * math.sin(angle)))
    for i in range(steps + 1):                          # внутренняя дуга обратно, тоже в обход прорези
        angle = (2.0 * math.pi - a_in) - (2.0 * math.pi - 2.0 * a_in) * i / steps
        points.append((r_in * math.cos(angle), r_in * math.sin(angle)))
    area2 = 0.0
    for i, (x1, y1) in enumerate(points):
        x2, y2 = points[(i + 1) % len(points)]
        area2 += x1 * y2 - x2 * y1
    return abs(area2) / 2.0


def make_ctx(tmp: Path):
    from mkga.core.fake import make_fake_kompas
    from mkga.core.safe_io import BackupStore
    from mkga.runner import ModContext
    kompas = make_fake_kompas()
    ctx = ModContext(mod_dir=MOD_DIR, data_dir=tmp / "data", connect=lambda: kompas, mod_id="components",
                     backups=BackupStore(tmp / "store"))
    return ctx, kompas


class SpringPinTests(unittest.TestCase):
    def setUp(self):
        from mkga.core.model3d import Part
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.folder = self.tmp / "parts"
        self.folder.mkdir()
        self.ctx, self.kompas = make_ctx(self.tmp)
        for name in ("verify_volume", "verify_planar_area"):
            patcher = mock.patch.object(Part, name, lambda self_, expected, tol=1e-6: expected)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.addCleanup(self._tmp.cleanup)
        self.c = catalog()
        self.std = self.c.standards["din-1481"]
        self.shape = self.std.shape_obj

    def test_catalog_loads_the_new_standard_without_problems(self):
        self.assertFalse([p for p in self.c.problems if "din-1481" in p])
        self.assertEqual(self.std.shape, "pin_spring")
        self.assertEqual((self.std.category, self.std.subcategory), ("pins", "pins"))
        self.assertEqual(self.std.kind_name, "Штифт")
        self.assertEqual(self.std.full_name, "Штифт пружинный цилиндрический (тяжёлый)")
        self.assertIn("ISO 8752", self.std.aliases)
        self.assertFalse(self.std.verified)

    def test_every_size_and_length_offered_passes_check(self):
        from mkga_components.shapes import ShapeError
        count = 0
        for size in self.std.sizes:
            lengths = self.std.lengths_for(size)
            self.assertTrue(lengths, f"для {size} нет длин")
            for length in lengths:
                with self.subTest(size=size, length=length):
                    try:
                        self.shape.check(self.std.dims(size), length)
                    except ShapeError as e:
                        self.fail(str(e))
                    count += 1
        self.assertGreater(count, 0)

    def test_bad_sizes_are_rejected(self):
        from mkga_components.shapes import ShapeError
        good = {"d1": 4.6, "s": 0.8}
        for dims, length in (({"s": 0.8}, 20), ({"d1": 4.6}, 20), ({"d1": 4.6, "s": 0}, 20),
                             ({"d1": 4.6, "s": 2.3}, 20), ({"d1": 10.0, "s": 1.0, "gap": 9.0}, 20),
                             (good, None), (good, 0), (good, -5)):
            with self.subTest(dims=dims, length=length), self.assertRaises(ShapeError):
                self.shape.check(dims, length)

    def test_volume_matches_an_independent_polygon_calculation(self):
        for size, length in (("Ø4", 20), ("Ø12", 50)):
            with self.subTest(size=size, length=length):
                dims = self.std.dims(size)
                r_out = dims["d1"] / 2.0
                r_in = r_out - dims["s"]
                gap = dims.get("gap", dims["s"])
                expected = polygon_section_area(r_out, r_in, gap) * length
                got = self.shape.volume(dims, length)
                self.assertAlmostEqual(got, expected, delta=expected * 1e-6)

    def test_volume_is_the_section_area_times_length(self):
        dims = self.std.dims("Ø8")
        unit = self.shape.volume(dims, 1.0)
        self.assertAlmostEqual(self.shape.volume(dims, 40), unit * 40.0, places=9)
        ring = math.pi * ((dims["d1"] / 2.0) ** 2 - (dims["d1"] / 2.0 - dims["s"]) ** 2)
        self.assertLess(unit, ring)                         # прорезь уменьшает площадь кольца

    def test_drawing_and_legend_work_for_every_size(self):
        from mkga_components import drawing
        for size in self.std.sizes:
            dims = self.std.dims(size)
            for length in (self.std.lengths_for(size)[0], self.std.lengths_for(size)[-1]):
                with self.subTest(size=size, length=length):
                    picture = drawing.draw("pin_spring", dims, length)
                    self.assertTrue(picture.prims)
                    self.assertGreater(picture.width, 0)
                    self.assertGreater(picture.height, 0)
                    rows = drawing.legend("pin_spring", dims, length)
                    self.assertEqual([row[0] for row in rows], ["d1", "s", "l"])
                    self.assertEqual(rows[-1][2], drawing.num(length))

    def test_every_size_and_length_builds_on_the_fake_kompas(self):
        from mkga.core.model3d import Part
        count = 0
        with Part.new(self.kompas) as part:
            for size in self.std.sizes:
                dims = self.std.dims(size)
                for length in self.std.lengths_for(size):
                    self.shape.build(part, dims, length)
                    count += 1
        self.assertGreater(count, 0)

    def test_create_part_saves_the_expected_name_and_title(self):
        from mkga.core.model3d import Part
        from mkga_components.builder import Request, create_part
        seen = {}
        original_close = Part.close

        def spy(self_):
            seen["doc"] = self_.doc
            seen["threads"] = [s for s in self_.top.created if s.kind == "thread"]
            original_close(self_)

        with mock.patch.object(Part, "close", spy):
            result = create_part(self.ctx, Request(self.std, "Ø4", 20, self.folder, open_after=False))

        self.assertTrue(result.path.is_file())
        self.assertEqual(result.path.name, "Штифт DIN 1481 - Ø4 x 20.m3d")
        self.assertEqual(result.title, "Штифт пружинный цилиндрический (тяжёлый) DIN 1481 - Ø4 x 20")
        self.assertEqual(seen["doc"].properties[5], result.title)
        self.assertEqual(seen["doc"].spec_sections, [25])
        self.assertEqual(seen["threads"], [])
        self.assertAlmostEqual(result.expected_mm3, self.shape.volume(self.std.dims("Ø4"), 20), places=9)


if __name__ == "__main__":
    unittest.main()
