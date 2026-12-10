"""Тесты формы «Гайка барашковая» DIN 315 без КОМПАСа: таблица, объём, чертёж, сборка на фейке."""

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
    # drawing загружается первым: он сам обходит EXTRA_MODULES и не должен попасть в незавершённый импорт другого модуля.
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


def slab_circle_area_numeric(width, thickness, radius, n=20000):
    """Независимый расчёт площади пересечения пластины с кругом: интеграл хорды по толщине (метод середины)."""
    a = thickness / 2.0
    step = 2.0 * a / n
    total = 0.0
    for i in range(n):
        z = -a + (i + 0.5) * step
        half = min(width / 2.0, math.sqrt(max(0.0, radius * radius - z * z)))
        total += 2.0 * half * step
    return total


def _shoelace(points):
    acc = 0.0
    n = len(points)
    for i in range(n):
        x1, y1 = points[i]
        x2, y2 = points[(i + 1) % n]
        acc += x1 * y2 - x2 * y1
    return abs(acc) / 2.0


def wing_outline_area(dims):
    """Независимая площадь контура крыльев: центральный прямоугольник над ступицей + два крыла,
    каждое из прямоугольника и верха (четырёхугольник с хордой + вписанная в угол ломаная).
    Вписанная ломаная угла считается суммой треугольников (не шнуровкой, как в форме)."""
    d2, e, h, m = dims["d2"], dims["e"], dims["h"], dims["m"]
    r = d2 / 2.0
    v = h - m
    w = e / 2.0 - r
    cr = 0.5 * min(w, v)             # радиус скругления вершины (условный, как в форме)
    steps = 16                        # отрезков на угол (как _CORNER_STEPS в форме)
    central = d2 * m                  # x ∈ [-r, r], y ∈ [-h, -v]
    rect = w * m                      # крыло ниже верха ступицы
    # Верх крыла: четырёхугольник (r,-v)-(e/2-cr,0)-(e/2,-cr)-(e/2,-v) с хордой...
    top = _shoelace([(r, -v), (e / 2.0 - cr, 0.0), (e / 2.0, -cr), (e / 2.0, -v)])
    # ...плюс область между хордой и вписанной ломаной: сумма треугольников минус треугольник хорды.
    corner = 0.0
    for i in range(steps):
        corner += 0.5 * cr * cr * math.sin(math.pi / 2.0 / steps)
    corner -= 0.5 * cr * cr           # треугольник хорды (центр, (e/2,-cr), (e/2-cr,0))
    return central + 2.0 * (rect + top + corner)


class WingNutShapeTests(unittest.TestCase):
    def test_catalog_loads_din315_without_problems(self):
        c = catalog()
        self.assertIn("din-315", c.standards)
        self.assertFalse([p for p in c.problems if "din-315" in p], c.problems)
        std = c.standards["din-315"]
        self.assertEqual((std.shape, std.category, std.subcategory), ("wing_nut", "nuts", "wing"))
        self.assertEqual((std.kind_name, std.full_name), ("Гайка", "Гайка барашковая"))
        self.assertFalse(std.has_length)
        self.assertEqual(std.lengths_for("M8"), [])
        self.assertEqual(std.names("M8").file_stem, "Гайка DIN 315 - M8")
        self.assertEqual(std.names("M8").title, "Гайка барашковая DIN 315 - M8")

    def test_every_size_passes_check(self):
        from mkga_components.shapes import SHAPES
        std = catalog().standards["din-315"]
        for size in std.size_labels:
            with self.subTest(size=size):
                SHAPES["wing_nut"].check(std.dims(size), None)

    def test_check_rejects_impossible_sizes(self):
        from mkga_components.shapes import SHAPES, ShapeError
        good = dict(d=8, P=1.25, d2=16, e=39, h=20, g=2.8, m=10)
        SHAPES["wing_nut"].check(good, None)
        bad = [dict(good, e=16),                 # крылья не выходят за ступицу
               dict(good, g=16),                 # крыло толще ступицы
               dict(good, m=21),                 # ступица выше общей высоты
               dict(good, m=20),                 # ступица равна общей высоте (крылья не поднимаются)
               dict(good, d2=5),                 # отверстие не помещается в ступицу
               dict(good, g=0),                  # нулевая толщина
               dict(good, P=10)]                 # шаг больше диаметра: D1 < 0
        for dims in bad:
            with self.subTest(dims=dims), self.assertRaises(ShapeError):
                SHAPES["wing_nut"].check(dims, None)
        for key in ("d", "P", "d2", "e", "h", "g", "m"):
            dims = dict(good)
            del dims[key]
            with self.subTest(missing=key), self.assertRaises(ShapeError):
                SHAPES["wing_nut"].check(dims, None)

    def test_volume_matches_independent_integration(self):
        from mkga_components.shapes import SHAPES, internal_minor_diameter
        std = catalog().standards["din-315"]
        for size in ("M8", "M24"):
            dims = std.dims(size)
            d, p, d2, e, h, g, m = (dims[k] for k in ("d", "P", "d2", "e", "h", "g", "m"))
            r = d2 / 2.0
            rb = internal_minor_diameter(d, p) / 2.0
            boss = math.pi * r * r * m
            slab = wing_outline_area(dims) * g
            overlap = slab_circle_area_numeric(e, g, r) * m
            hole = math.pi * rb * rb * m
            expected = boss + slab - overlap - hole
            with self.subTest(size=size):
                self.assertAlmostEqual(SHAPES["wing_nut"].volume(dims, None), expected,
                                       delta=max(1e-6, expected * 1e-9))

    def test_every_size_has_a_drawing_and_a_full_legend(self):
        from mkga_components import drawing
        std = catalog().standards["din-315"]
        for size in std.size_labels:
            with self.subTest(size=size):
                d = drawing.draw(std.shape, std.dims(size), None)
                self.assertTrue(d.prims)
                self.assertTrue(d.width > 0 and d.height > 0)
                self.assertTrue(all(math.isfinite(v) for v in d.bounds))
                ET.fromstring(drawing.to_svg(d))
                rows = drawing.legend(std.shape, std.dims(size), None)
                self.assertTrue(rows)
                self.assertTrue(all(value for _letter, _meaning, value in rows))


class WingNutBuilderTests(unittest.TestCase):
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

    def test_every_size_builds_on_the_fake(self):
        from mkga_components.builder import Request, create_part
        std = self.c.standards["din-315"]
        for size in std.size_labels:
            folder = self.folder / size
            folder.mkdir()
            with self.subTest(size=size):
                r = create_part(self.ctx, Request(std, size, None, folder, open_after=False))
                self.assertTrue(r.path.is_file())

    def test_name_title_section_and_thread_on_the_fake(self):
        from mkga.core.model3d import Part
        from mkga_components.builder import Request, create_part
        std = self.c.standards["din-315"]
        seen = {}
        original_close = Part.close

        def spy(self_):
            seen["doc"] = self_.doc
            seen["threads"] = [s for s in self_.top.created if s.kind == "thread"]
            original_close(self_)

        with mock.patch.object(Part, "close", spy):
            r = create_part(self.ctx, Request(std, "M8", None, self.folder, open_after=False))
        self.assertEqual(r.path.name, "Гайка DIN 315 - M8.m3d")
        self.assertEqual(r.title, "Гайка барашковая DIN 315 - M8")
        doc = seen["doc"]
        self.assertEqual(doc.properties[5], r.title)
        self.assertEqual(doc.properties[14], "Стандартное изделие")
        self.assertEqual(doc.spec_sections, [25])
        (thread,) = seen["threads"]
        self.assertAlmostEqual(thread.BaseObject.Radius, (8 - 1.082532 * 1.25) / 2.0, places=6)


if __name__ == "__main__":
    unittest.main()
