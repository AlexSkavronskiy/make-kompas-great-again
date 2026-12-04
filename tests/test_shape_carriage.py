"""Тесты формы C04 «болт с полукруглой головкой и квадратным подголовком» (DIN 603) без КОМПАС."""

import math
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest import mock

MOD_DIR = Path(__file__).resolve().parent.parent / "mods" / "components"
DATA = MOD_DIR / "data"
SHAPE = "carriage_bolt"
STANDARD = "din-603"


def setUpModule():
    sys.path.insert(0, str(MOD_DIR))
    # Сначала чертёж: он загружает формы в порядке, безопасном при круговом импорте модулей форм.
    import mkga_components.drawing  # noqa: F401


def tearDownModule():
    sys.path.remove(str(MOD_DIR))
    for name in [n for n in sys.modules if n.startswith("mkga_components")]:
        del sys.modules[name]


def catalog(user=None):
    from mkga_components.catalog import load_catalog
    return load_catalog(DATA, user)


def make_ctx(tmp: Path):
    from mkga.core.fake import make_fake_kompas
    from mkga.core.safe_io import BackupStore
    from mkga.runner import ModContext
    kompas = make_fake_kompas()
    ctx = ModContext(mod_dir=MOD_DIR, data_dir=tmp / "data", connect=lambda: kompas, mod_id="components",
                     backups=BackupStore(tmp / "store"))
    return ctx, kompas


def independent_volume(dims, length: float) -> float:
    """Независимый расчёт: сегмент шара по R, квадратная призма и цилиндр с фаской-усечённым конусом."""
    d, p, dk, k, f, v = (dims[x] for x in ("d", "P", "dk", "k", "f", "v"))
    radius = dk / 2.0
    sphere = (radius ** 2 + k ** 2) / (2.0 * k)
    cap = math.pi * k ** 2 * (3.0 * sphere - k) / 3.0
    square = v ** 2 * f
    shank = length - f
    r, r_tip = d / 2.0, d / 2.0 - p
    cylinder = math.pi * r ** 2 * (shank - p) + math.pi * p / 3.0 * (r ** 2 + r * r_tip + r_tip ** 2)
    return cap + square + cylinder


class CatalogTests(unittest.TestCase):
    def test_standard_loads_without_errors_and_has_the_expected_names(self):
        from mkga_components.catalog import validate
        import json
        data = json.loads((DATA / "standards" / f"{STANDARD}.json").read_text(encoding="utf-8"))
        self.assertEqual(validate(data), [])
        c = catalog()
        self.assertFalse([p for p in c.problems if STANDARD in p])
        std = c.standards[STANDARD]
        self.assertEqual((std.shape, std.category, std.subcategory), (SHAPE, "screws", "special"))
        self.assertEqual((std.kind_name, std.number), ("Болт", "DIN 603"))
        self.assertFalse(std.verified)
        self.assertIn("ISO 8677", " ".join(std.aliases))

    def test_every_size_and_length_is_accepted_and_builds_on_the_fake(self):
        from mkga.core.model3d import Part
        from mkga_components.builder import Request, create_part
        with tempfile.TemporaryDirectory() as tmp_name:
            tmp = Path(tmp_name)
            folder = tmp / "parts"
            folder.mkdir()
            ctx, _kompas = make_ctx(tmp)
            patcher = mock.patch.object(Part, "verify_volume", lambda self_, expected, tol=1e-6: expected)
            patcher.start()
            self.addCleanup(patcher.stop)
            std = catalog().standards[STANDARD]
            self.assertTrue(std.has_length)
            for size in std.size_labels:
                lengths = std.lengths_for(size)
                self.assertTrue(lengths, f"{size}: нет допустимых длин")
                for length in lengths:
                    with self.subTest(size=size, length=length):
                        std.shape_obj.check(std.dims(size), length)
                        r = create_part(ctx, Request(std, size, length, folder, open_after=False))
                        self.assertTrue(r.path.is_file())
                        self.assertGreater(r.expected_mm3, 0)

    def test_check_rejects_missing_and_impossible_sizes(self):
        from mkga_components.shapes import SHAPES, ShapeError
        dims = dict(catalog().standards[STANDARD].dims("M8"))
        SHAPES[SHAPE].check(dims, 50)
        bad = [dict(dims), dict(dims, d=-1), dict(dims, v=dims["d"]), dict(dims, v=dims["dk"]),
               dict(dims, f=0), dict(dims, P=0)]
        del bad[0]["f"]
        for row in bad:
            with self.subTest(dims=row), self.assertRaises(ShapeError):
                SHAPES[SHAPE].check(row, 50)
        for length in (None, 6.85, 5, 0):
            with self.subTest(length=length), self.assertRaises(ShapeError):
                SHAPES[SHAPE].check(dims, length)

    def test_volume_matches_an_independent_calculation(self):
        from mkga_components.shapes import SHAPES
        std = catalog().standards[STANDARD]
        for size, length in (("M8", 50), ("M16", 120)):
            with self.subTest(size=size, length=length):
                dims = std.dims(size)
                self.assertAlmostEqual(SHAPES[SHAPE].volume(dims, length), independent_volume(dims, length), places=9)
                self.assertAlmostEqual(std.volume(size, length), independent_volume(dims, length), places=9)


class DrawingTests(unittest.TestCase):
    def test_drawing_and_legend_work_for_every_size(self):
        from mkga_components import drawing
        std = catalog().standards[STANDARD]
        for size in std.size_labels:
            lengths = std.lengths_for(size)
            length = lengths[len(lengths) // 2]
            with self.subTest(size=size):
                d = drawing.draw(SHAPE, std.dims(size), length)
                self.assertTrue(d.prims)
                self.assertTrue(d.width > 0 and d.height > 0)
                self.assertTrue(all(math.isfinite(v) for v in d.bounds))
                ET.fromstring(drawing.to_svg(d))
                rows = drawing.legend(SHAPE, std.dims(size), length)
                self.assertTrue(rows)
                self.assertTrue(all(value for _letter, _meaning, value in rows))

    def test_thread_dimension_follows_b_and_b2(self):
        from mkga_components import drawing
        std = catalog().standards[STANDARD]
        texts = lambda length: [p.text for p in drawing.draw(SHAPE, std.dims("M8"), length).prims
                                if isinstance(p, drawing.Text)]
        self.assertIn("b 22", texts(50))
        self.assertNotIn("b 22", texts(20))          # короткий болт: резьба на весь стержень
        self.assertIn("b 28", texts(150))            # 125 < l ≤ 200: длина b2
        self.assertIn("l 50", texts(50))


class BuilderTests(unittest.TestCase):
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

    def request(self, size="M8", length=50, **kw):
        from mkga_components.builder import Request
        kw.setdefault("open_after", False)
        return Request(catalog().standards[STANDARD], size, length, self.folder, **kw)

    def test_file_and_title(self):
        from mkga_components.builder import create_part
        r = create_part(self.ctx, self.request())
        self.assertEqual(r.path.name, "Болт DIN 603 - M8 x 50.m3d")
        self.assertEqual(r.title, "Болт с полукруглой головкой и квадратным подголовком DIN 603 - M8 x 50")

    def test_thread_is_conditional_and_starts_at_the_tip(self):
        from mkga.core.model3d import Part
        from mkga_components.builder import create_part
        seen = {}
        original_close = Part.close

        def spy(self_):
            seen["threads"] = [s for s in self_.top.created if s.kind == "thread"]
            seen["extrusions"] = [s for s in self_.top.created if s.kind == "extrusion"]
            original_close(self_)

        with mock.patch.object(Part, "close", spy):
            create_part(self.ctx, self.request(length=50))
        (thread,) = seen["threads"]
        self.assertEqual(thread.BaseObject.Radius, 4.0)
        self.assertEqual(thread.Lenght, 22)          # b из таблицы 
