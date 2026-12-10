"""Тесты вплавляемой резьбовой вставки (insert-heatset) без КОМПАС: таблица, проверка размеров, объём, чертёж,
сборка на фейке. Живая проверка: tests/test_live_shape_insert_knurled.py (нужен запущенный КОМПАС).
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
    from mkga_components import drawing  # noqa: F401  (грузим чертежи раньше форм, чтобы не было кругового импорта)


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


def star_area_closed_form(ro: float, r_v: float, n: int) -> float:
    """Площадь рифлёного сечения (N рёбер, вершины на ro, впадины на r_v) по замкнутой формуле N·ro·r_v·sin(π/N)."""
    return n * ro * r_v * math.sin(math.pi / n)


def independent_volume(dims: dict) -> float:
    """Независимый расчёт объёма: рифлёная призма минус проточка, заход (цилиндр + усечённый конус) и отверстие.

    Площадь сечения считаем замкнутой формулой (а не шнуровкой, как в форме), вырезы — как цилиндры и конусы.
    """
    from mkga_components.shapes import _insert_knurl, internal_minor_diameter
    ro, r_v, n, l_lead, c_h, r_lead, w_g = _insert_knurl(dims)
    rb = internal_minor_diameter(dims["d"], dims["P"]) / 2.0
    l = dims["l"]
    area = star_area_closed_form(ro, r_v, n)
    v = area * l
    v -= (area - math.pi * r_v ** 2) * w_g                                              # проточка
    v -= (area - math.pi * r_lead ** 2) * (l_lead - c_h)                                # заход: цилиндр
    v -= area * c_h - math.pi * c_h * (r_lead ** 2 + r_lead * r_v + r_v ** 2) / 3.0     # заход: фаска
    v -= math.pi * rb ** 2 * l                                                          # отверстие
    return v


class InsertKnurledTests(unittest.TestCase):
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
        self.std = self.c.standards["insert-heatset"]
        self.shape = self.std.shape_obj

    def test_catalog_loads_insert_heatset_without_problems(self):
        self.assertFalse([p for p in self.c.problems if "insert-heatset" in p])
        self.assertEqual(self.std.shape, "insert_knurled")
        self.assertEqual(self.std.category, "inserts")
        self.assertEqual(self.std.section, "other")
        self.assertEqual(self.std.kind_name, "Вставка")
        self.assertEqual(self.std.full_name, "Вставка резьбовая латунная для вплавления в пластик")
        self.assertFalse(self.std.verified)

    def test_every_size_passes_check(self):
        from mkga_components.shapes import ShapeError
        count = 0
        for size in self.std.sizes:
            with self.subTest(size=size):
                try:
                    self.shape.check(self.std.dims(size), None)
                except ShapeError as e:
                    self.fail(str(e))
                count += 1
        self.assertGreater(count, 0)

    def test_bad_sizes_are_rejected(self):
        from mkga_components.shapes import ShapeError
        good = {"d": 4.0, "P": 0.7, "od": 6.3, "l": 6.4}
        for dims in ({"P": 0.7, "od": 6.3, "l": 6.4},            # нет d
                     {"d": 4.0, "od": 6.3, "l": 6.4},            # нет P
                     {"d": 4.0, "P": 0.7, "l": 6.4},             # нет od
                     {"d": 4.0, "P": 0.7, "od": 6.3},            # нет l
                     {"d": 4.0, "P": 0.7, "od": 0, "l": 6.4},    # od = 0
                     {"d": 4.0, "P": 0.7, "od": 2.0, "l": 6.4},  # od меньше отверстия под резьбу
                     {"d": 4.0, "P": 0.7, "od": 6.3, "l": 0}):   # l = 0
            with self.subTest(dims=dims), self.assertRaises(ShapeError):
                self.shape.check(dims, None)
        self.shape.check(good, None)

    def test_knurl_polygon_area_matches_the_closed_form(self):
        from mkga_components.shapes import _insert_knurl, _insert_area, _insert_profile
        for size in ("M2 x 2.5", "M6 x 12.7", "M8 x 12.7"):
            with self.subTest(size=size):
                dims = self.std.dims(size)
                ro, r_v, n, *_ = _insert_knurl(dims)
                self.assertAlmostEqual(_insert_area(_insert_profile(dims)),
                                       star_area_closed_form(ro, r_v, n), places=12)

    def test_volume_matches_an_independent_calculation(self):
        for size in ("M4 x 6.4", "M8 x 12.7"):
            with self.subTest(size=size):
                dims = self.std.dims(size)
                expected = independent_volume(dims)
                got = self.shape.volume(dims, None)
                self.assertAlmostEqual(got, expected, delta=expected * 1e-6)

    def test_volume_is_positive_and_below_a_plain_tube(self):
        from mkga_components.shapes import internal_minor_diameter
        for size in self.std.sizes:
            with self.subTest(size=size):
                dims = self.std.dims(size)
                v = self.shape.volume(dims, None)
                ro = dims["od"] / 2.0
                rb = internal_minor_diameter(dims["d"], dims["P"]) / 2.0
                plain = math.pi * (ro ** 2 - rb ** 2) * dims["l"]
                self.assertGreater(v, 0.0)
                self.assertLess(v, plain)          # накатка, проточка и заход уменьшают объём гладкой трубки

    def test_drawing_and_legend_work_for_every_size(self):
        from mkga_components import drawing
        for size in self.std.sizes:
            with self.subTest(size=size):
                dims = self.std.dims(size)
                picture = drawing.draw("insert_knurled", dims, None)
                self.assertTrue(picture.prims)
                self.assertGreater(picture.width, 0)
                self.assertGreater(picture.height, 0)
                rows = drawing.legend("insert_knurled", dims, None)
                self.assertEqual([row[0] for row in rows], ["d", "P", "od", "l"])
                self.assertEqual(rows[-1][2], drawing.num(dims["l"]))

    def test_every_size_builds_on_the_fake_kompas(self):
        from mkga.core.model3d import Part
        count = 0
        with Part.new(self.kompas) as part:
            for size in self.std.sizes:
                self.shape.build(part, self.std.dims(size), None)
                count += 1
        self.assertGreater(count, 0)

    def test_create_part_saves_the_expected_name_title_section_and_thread(self):
        from mkga.core.model3d import Part
        from mkga_components.builder import Request, create_part
        seen = {}
        original_close = Part.close

        def spy(self_):
            seen["doc"] = self_.doc
            seen["threads"] = [s for s in self_.top.created if s.kind == "thread"]
            original_close(self_)

        with mock.patch.object(Part, "close", spy):
            result = create_part(self.ctx, Request(self.std, "M4 x 6.4", None, self.folder, open_after=False))

        self.assertTrue(result.path.is_file())
        self.assertEqual(result.path.name, "Вставка (вплавляемая) - M4 x 6,4.m3d")
        self.assertEqual(result.title, "Вставка резьбовая латунная для вплавления в пластик (вплавляемая) - M4 x 6,4")
        self.assertEqual(seen["doc"].properties[5], result.title)
        self.assertEqual(seen["doc"].spec_sections, [30])          # «Прочие изделия»
        from mkga_components.shapes import internal_minor_diameter
        self.assertEqual([t.BaseObject.Radius for t in seen["threads"]],
                         [internal_minor_diameter(4.0, 0.7) / 2.0])
        self.assertAlmostEqual(result.expected_mm3, self.shape.volume(self.std.dims("M4 x 6.4"), None), places=9)


if __name__ == "__main__":
    unittest.main()
