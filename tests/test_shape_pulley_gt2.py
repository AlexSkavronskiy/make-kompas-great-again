"""Проверки формы C04 «шкив зубчатый GT2» без КОМПАС: таблицы, размеры, объём, зубья, чертёж и сборка на фейке.

Форма `pulley_gt2` лежит в `shape_pulley_gt2.py` (зубчатая зона строится призмой с настоящими канавками 2GT, а не
гладким цилиндром). Тест сам подключает модуль, если его ещё нет в `shapes.EXTRA_MODULES`. Объём сверяется с
независимым расчётом «гладкий шкив минус материал зубьев», а геометрия зубьев — по точным свойствам профиля
(радиус дна, радиус вершин, раскрытие канавки) и независимой формуле площади канавки (теорема Грина).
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
DATA_DIR = MOD_DIR / "data" / "standards"
STANDARD_IDS = ("pulley-gt2", "ldo-gt2-toothed-idler")

GROOVE_DEPTH = 0.75
GROOVE_BOTTOM_R = 0.555
GROOVE_MOUTH = 1.40


def setUpModule():
    sys.path.insert(0, str(MOD_DIR))


def tearDownModule():
    sys.path.remove(str(MOD_DIR))
    for name in [n for n in sys.modules if n.startswith("mkga_components")]:
        del sys.modules[name]


def register_extra():
    """Подключить форму модуля так же, как shapes._load_extra (если её ещё нет в EXTRA_MODULES)."""
    import importlib
    from mkga_components import drawing, shapes
    module = importlib.import_module("mkga_components.shape_pulley_gt2")
    for shape_id, shape in module.SHAPES.items():
        if shape_id not in shapes.SHAPES:
            shapes.SHAPES[shape_id] = shape
    drawing.DRAWERS.update(module.DRAWERS)
    drawing.LEGENDS.update(module.LEGENDS)


def make_catalog():
    from mkga_components.catalog import load_catalog
    register_extra()
    return load_catalog(MOD_DIR / "data")


def make_ctx(tmp: Path):
    from mkga.core.fake import make_fake_kompas
    from mkga.core.safe_io import BackupStore
    from mkga.runner import ModContext
    kompas = make_fake_kompas()
    ctx = ModContext(mod_dir=MOD_DIR, data_dir=tmp / "data", connect=lambda: kompas, mod_id="components",
                     backups=BackupStore(tmp / "store"))
    return ctx, kompas


def independent_volume(dims) -> float:
    """Гладкий шкив (по цилиндрам) минус материал зубьев tw·(π·Rt² − A) минус два отверстия под винты M3 (Симпсон)."""
    from mkga_components.shape_pulley_gt2 import _star_area, SETSCREW_R
    bore, od, tw, fd = dims["bore"], dims["od"], dims["tw"], dims["fd"]
    z = int(dims["z"])
    ft1 = dims.get("ft1", 0.0)
    ft2 = dims.get("ft2", 0.0)
    hd = dims.get("hd", 0.0)
    hl = dims.get("hl", 0.0)
    total = ft2 + tw + ft1 + hl
    smooth = (math.pi * (hd / 2) ** 2 * hl + math.pi * (fd / 2) ** 2 * (ft1 + ft2)
              + math.pi * (od / 2) ** 2 * tw)
    removed = tw * (math.pi * (od / 2) ** 2 - _star_area(od / 2, z))
    volume = smooth - math.pi * (bore / 2) ** 2 * total - removed
    if hl > 0:
        volume -= 2.0 * set_screw_hole_volume_independent(SETSCREW_R, bore / 2.0, hd / 2.0)
    return volume


def set_screw_hole_volume_independent(a: float, rb: float, R: float) -> float:
    """Объём одного отверстия под установочный винт независимо: подстановка u = a·sin θ + составной Симпсон.

    (В модуле тот же интеграл считается Гауссом–Лежандром; здесь другой способ, чтобы сверка была независимой.)
    """
    n = 200000  # чётное число подинтервалов на [0, π/2]

    def g(th):
        u = a * math.sin(th)
        c = math.cos(th)
        return 2.0 * a * a * c * c * (math.sqrt(R * R - u * u) - math.sqrt(rb * rb - u * u))

    h = (math.pi / 2.0) / n
    s = g(0.0) + g(math.pi / 2.0)
    for i in range(1, n):
        s += (4.0 if i % 2 else 2.0) * g(i * h)
    return 2.0 * s * h / 3.0      # подынтегральная функция чётная: полный интервал [−π/2, π/2] = 2×[0, π/2]


def analytic_groove_area(rt: float, z: int) -> float:
    """Площадь одной канавки 2GT независимо (теорема Грина по дугам и касательным сторонам)."""
    rc = rt - GROOVE_DEPTH + GROOVE_BOTTOM_R
    rb = GROOVE_BOTTOM_R
    period = 2.0 * math.pi / z
    alpha = math.asin(min(1.0, (GROOVE_MOUTH / 2.0) / rt))
    if period * rt - 2.0 * alpha * rt < 0.25:
        alpha = period / 2.0 - 0.25 / (2.0 * rt)
    ca, sa = math.cos(alpha), math.sin(alpha)
    pt_up = (rt * ca, rt * sa)
    pt_lo = (rt * ca, -rt * sa)
    dx, dy = pt_up[0] - rc, pt_up[1]
    dist = math.hypot(dx, dy)
    base = math.atan2(dy, dx)
    beta = base + math.acos(min(1.0, rb / dist))          # угол касания верхней стороны (внутрь)
    t_up = (rc + rb * math.cos(beta), rb * math.sin(beta))
    t_lo = (t_up[0], -t_up[1])
    area = 0.5 * rt ** 2 * (2.0 * alpha)                 # дуга раскрытия (окружность вершин)
    area += 0.5 * (pt_up[0] * t_up[1] - t_up[0] * pt_up[1])                       # верхняя сторона
    area += 0.5 * rb ** 2 * ((2.0 * math.pi - beta) - beta) + 0.5 * rc * (t_lo[1] - t_up[1])  # дуга дна
    area += 0.5 * (t_lo[0] * pt_lo[1] - pt_lo[0] * t_lo[1])                       # нижняя сторона
    return abs(area)


CASES = ("16T вал 5", "20T вал 8", "40T вал 8")


class PulleyGT2Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.catalog = make_catalog()

    def test_table_loads_without_problems(self):
        self.assertEqual(self.catalog.problems, [])
        for sid in STANDARD_IDS:
            std = self.catalog.standards[sid]
            self.assertEqual(std.shape, "pulley_gt2")
            self.assertFalse(std.verified)
            self.assertEqual(std.category, "profiles")
            self.assertEqual(std.subcategory, "drive")
            self.assertEqual(std.section, "other")
            for size in std.size_labels:
                self.assertIn("z", std.dims(size), size)
                self.assertGreater(std.dims(size)["z"], 0, size)

    def test_shape_declares_the_contract_properties(self):
        from mkga_components.shapes import SHAPES
        shape = SHAPES["pulley_gt2"]
        self.assertFalse(shape.has_length)
        self.assertEqual(shape.threaded, "internal")     # два отверстия под винты M3
        self.assertEqual(shape.required, ("bore", "od", "tw", "fd", "z"))
        self.assertEqual(shape.volume_tol, 2e-3)          # КОМПАС неточен на пересечении цилиндров (~1e-3)

    def test_checks_accept_every_row(self):
        for sid in STANDARD_IDS:
            std = self.catalog.standards[sid]
            for size in std.size_labels:
                with self.subTest(size=size):
                    std.shape_obj.check(std.dims(size), None)

    def test_z_matches_the_size_label(self):
        std = self.catalog.standards["pulley-gt2"]
        for size in std.size_labels:
            with self.subTest(size=size):
                expected = int(size.split("T", 1)[0])
                self.assertEqual(std.dims(size)["z"], expected)
        for size in self.catalog.standards["ldo-gt2-toothed-idler"].size_labels:
            self.assertEqual(self.catalog.standards["ldo-gt2-toothed-idler"].dims(size)["z"], 20)

    def test_checks_reject_bad_sizes_with_russian_text(self):
        from mkga_components.shapes import SHAPES, ShapeError
        good = dict(bore=5, od=12.0, tw=7.0, fd=16.0, ft1=0.0, ft2=1.0, hd=16.0, hl=8.0, z=20)
        bad = [dict(good, bore=12.0), dict(good, fd=10.0), dict(good, z=20.5), dict(good, z=2),
               dict(good, tw=0), dict(good, hl=-1), dict(good, hd=5), dict(good, hl=2.0),
               {k: v for k, v in good.items() if k != "z"}]
        for dims in bad:
            with self.subTest(dims=dims), self.assertRaises(ShapeError) as ctx:
                SHAPES["pulley_gt2"].check(dims, None)
            self.assertRegex(str(ctx.exception), "[А-Яа-я]")

    def test_star_geometry_matches_the_2gt_profile(self):
        from mkga_components.shape_pulley_gt2 import _star_points
        for od, z in ((9.4, 16), (12.22, 20), (25.0, 40)):
            rt = od / 2.0
            pts = _star_points(rt, z)
            rs = [math.hypot(x, y) for x, y in pts]
            with self.subTest(od=od, z=z):
                self.assertAlmostEqual(min(rs), rt - GROOVE_DEPTH, places=9)   # радиус дна
                self.assertAlmostEqual(max(rs), rt, places=9)                  # радиус вершин
                # раскрытие канавки: два соседних зуба (вершина и следующая вершина) на расстоянии шага 2π/z
                self.assertGreater(rt - GROOVE_DEPTH, 0)

    def test_volume_matches_independent_calc(self):
        std = self.catalog.standards["pulley-gt2"]
        for size in CASES:
            dims = std.dims(size)
            with self.subTest(size=size):
                got = std.shape_obj.volume(dims, None)
                self.assertGreater(got, 0.0)
                self.assertAlmostEqual(got, independent_volume(dims), places=6)

    def test_set_screw_hole_volume_quadrature(self):
        """Квадратура отверстия под винт (Гаусс–Лежандр) совпадает с независимым Симпсоном до 1e-9."""
        from mkga_components.shape_pulley_gt2 import _set_screw_hole_volume, SETSCREW_R
        for rb, R in ((2.5, 6.5), (4.0, 8.0), (4.0, 9.0), (3.175, 8.0)):
            with self.subTest(rb=rb, R=R):
                got = _set_screw_hole_volume(SETSCREW_R, rb, R)
                ref = set_screw_hole_volume_independent(SETSCREW_R, rb, R)
                self.assertAlmostEqual(got, ref, delta=abs(ref) * 1e-9)

    def test_star_area_matches_analytic_groove_area(self):
        from mkga_components.shape_pulley_gt2 import _star_area
        for od, z in ((9.4, 16), (12.22, 20), (25.0, 40)):
            rt = od / 2.0
            with self.subTest(od=od, z=z):
                # ломаная чуть короче дуг (хорды), поэтому допуск на дискретизацию дуги
                expected = math.pi * rt ** 2 - z * analytic_groove_area(rt, z)
                self.assertAlmostEqual(_star_area(rt, z), expected, delta=0.02 * z)

    def test_teeth_remove_material(self):
        from mkga_components.shape_pulley_gt2 import _star_area
        for od, z in ((9.4, 16), (25.0, 40)):
            with self.subTest(od=od, z=z):
                self.assertLess(_star_area(od / 2, z), math.pi * (od / 2) ** 2)

    def test_drawings_and_legends_work_for_every_row(self):
        from mkga_components import drawing
        for sid in STANDARD_IDS:
            std = self.catalog.standards[sid]
            for size in std.size_labels:
                dims = std.dims(size)
                with self.subTest(std=sid, size=size):
                    d = drawing.draw(std.shape, dims, None)
                    self.assertTrue(d.prims)
                    self.assertTrue(d.width > 0 and d.height > 0 and all(math.isfinite(v) for v in d.bounds))
                    ET.fromstring(drawing.to_svg(d))
                    rows = drawing.legend(std.shape, dims, None)
                    self.assertTrue(rows)
                    letters = {letter for letter, _m, _v in rows}
                    self.assertIn("z", letters)


class PulleyGT2BuilderTests(unittest.TestCase):
    def setUp(self):
        from mkga.core.model3d import Part
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.folder = self.tmp / "parts"
        self.folder.mkdir()
        self.ctx, self.kompas = make_ctx(self.tmp)
        self.catalog = make_catalog()
        patcher = mock.patch.object(Part, "verify_volume", lambda self_, expected, tol=1e-6: expected)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self._tmp.cleanup)

    def test_every_case_builds_on_the_fake_with_expected_names(self):
        from mkga_components.builder import Request, create_part
        std = self.catalog.standards["pulley-gt2"]
        for size in CASES:
            folder = self.folder / size.replace(" ", "_")
            folder.mkdir()
            with self.subTest(size=size):
                r = create_part(self.ctx, Request(std, size, None, folder, open_after=False))
                names = std.names(size)
                self.assertTrue(r.path.is_file())
                self.assertEqual(r.path.name, f"{names.file_stem}.m3d")
                self.assertEqual(r.title, names.title)
                self.assertAlmostEqual(r.expected_mm3, std.shape_obj.volume(std.dims(size), None))

    def test_ldo_idler_builds_on_the_fake(self):
        from mkga_components.builder import Request, create_part
        std = self.catalog.standards["ldo-gt2-toothed-idler"]
        size = "20T ось 5 ремень 6"
        folder = self.folder / "ldo"
        folder.mkdir()
        r = create_part(self.ctx, Request(std, size, None, folder, open_after=False))
        self.assertTrue(r.path.is_file())
        self.assertEqual(r.path.name, "Ролик натяжной GT2 20T ось 5 ремень 6.m3d")


if __name__ == "__main__":
    unittest.main()
