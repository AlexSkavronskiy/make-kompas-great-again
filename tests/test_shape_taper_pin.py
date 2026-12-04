"""Тесты конического штифта ISO 2339 без КОМПАСа: таблица, проверка размеров, объём, чертёж и сборка на фейке.

Живая проверка: tests/test_live_shape_taper_pin.py (нужен запущенный КОМПАС).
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


def frustum_volume(r1, r2, height):
    """Объём прямого кругового усечённого конуса (независимый расчёт, без теоремы Паппа)."""
    return math.pi * height / 3.0 * (r1 * r1 + r1 * r2 + r2 * r2)


def independent_volume(dims, length):
    """Объём штифта как конус 1:50 минус две фаски 45° (каждая это разность двух усечённых конусов)."""
    d, a = float(dims["d"]), float(dims["a"])
    length = float(length)
    r_small = d / 2.0
    r_big = (d + length / 50.0) / 2.0
    k = 1.0 / 100.0
    h_top = a / (1.0 + k)
    h_bot = a / (1.0 - k)
    joint_top = r_big - k * h_top
    joint_bot = r_small + k * h_bot
    volume = frustum_volume(r_big, r_small, length)
    volume -= frustum_volume(r_big, joint_top, h_top) - frustum_volume(r_big - a, joint_top, h_top)
    volume -= frustum_volume(joint_bot, r_small, h_bot) - frustum_volume(joint_bot, r_small - a, h_bot)
    return volume


def make_ctx(tmp: Path):
    from mkga.core.fake import make_fake_kompas
    from mkga.core.safe_io import BackupStore
    from mkga.runner import ModContext
    kompas = make_fake_kompas()
    ctx = ModContext(mod_dir=MOD_DIR, data_dir=tmp / "data", connect=lambda: kompas, mod_id="components",
                     backups=BackupStore(tmp / "store"))
    return ctx, kompas


class TaperPinTests(unittest.TestCase):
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
        self.std = self.c.standards["iso-2339"]
        self.shape = self.std.shape_obj

    def test_table_loads_with_its_shape_source_and_limits(self):
        self.assertEqual([p for p in self.c.problems if "iso-2339" in p], [])
        self.assertEqual(self.std.shape, "pin_taper")
        self.assertEqual((self.std.category, self.std.subcategory), ("pins", "pins"))
        self.assertEqual((self.std.kind_name, self.std.full_name), ("Штифт", "Штифт конический"))
        self.assertIn("ISO 2339", self.std.source)
        self.assertFalse(self.std.verified)
        self.assertTrue(any("DIN 1" in alias for alias in self.std.aliases))
        self.assertEqual(len(self.std.sizes), 20)
        row = self.std.sizes["Ø6"]
        self.assertEqual((row["d"], row["a"], row["lmin"], row["lmax"]), (6, 0.8, 22, 90))

    def test_every_size_has_lengths_from_its_own_range(self):
        for label, row in self.std.sizes.items():
            lengths = self.std.lengths_for(label)
            with self.subTest(size=label):
                self.assertTrue(lengths, f"для {label} нет ни одной длины")
                self.assertGreaterEqual(min(lengths), row["lmin"])
                self.assertLessEqual(max(lengths), row["lmax"])

    def test_check_accepts_every_size_and_length(self):
        for label in self.std.sizes:
            dims = self.std.dims(label)
            for length in self.std.lengths_for(label):
                with self.subTest(size=label, length=length):
                    self.shape.check(dims, length)

    def test_check_rejects_impossible_sizes(self):
        from mkga_components.shapes import ShapeError
        dims = self.std.dims("Ø6")
        for bad_dims, bad_length in (({**dims, "d": 0}, 30), ({**dims, "a": 0}, 30),
                                     ({**dims, "a": dims["d"] / 2}, 30), (dims, None), (dims, 0), (dims, 1),
                                     ({"d": 6}, 30), ({"a": 0.8}, 30)):
            with self.subTest(dims=bad_dims, length=bad_length), self.assertRaises(ShapeError):
                self.shape.check(bad_dims, bad_length)

    def test_volume_matches_an_independent_frustum_and_chamfer_calculation(self):
        for label, length in (("Ø0.6", 4), ("Ø3", 20), ("Ø6", 30), ("Ø16", 100), ("Ø50", 200)):
            with self.subTest(size=label, length=length):
                dims = self.std.dims(label)
                expected = independent_volume(dims, length)
                self.assertAlmostEqual(self.shape.volume(dims, length), expected, places=9)

    def test_drawing_and_legend_work_for_every_size(self):
        from mkga_components import drawing
        for label in self.std.sizes:
            lengths = self.std.lengths_for(label)
            length = lengths[len(lengths) // 2]
            dims = self.std.dims(label)
            with self.subTest(size=label, length=length):
                view = drawing.draw(self.std.shape, dims, length)
                x0, y0, x1, y1 = view.bounds
                self.assertTrue(all(map(math.isfinite, (x0, y0, x1, y1))))
                self.assertGreater(x1, x0)
                self.assertGreater(y1, y0)
                root = ET.fromstring(drawing.to_svg(view))
                self.assertTrue(root.tag.endswith("svg"))
                rows = {letter: value for letter, _meaning, value in drawing.legend(self.std.shape, dims, length)}
                self.assertEqual(rows["d"], drawing.num(dims["d"]))
                self.assertEqual(rows["a"], drawing.num(dims["a"]))
                self.assertEqual(rows["l"], drawing.num(length))

    def test_every_size_and_length_builds_on_the_fake_with_exact_volume(self):
        from mkga_components.builder import Request, create_part
        count = 0
        for label in self.std.sizes:
            dims = self.std.dims(label)
            for length in self.std.lengths_for(label):
                with self.subTest(size=label, length=length):
                    r = create_part(self.ctx, Request(self.std, label, length, self.folder, open_after=False))
                    self.assertTrue(r.path.is_file())
                    self.assertAlmostEqual(r.expected_mm3, independent_volume(dims, length), places=9)
                    count += 1
        self.assertGreater(count, 100)

    def test_name_file_and_title_follow_the_scheme(self):
        from mkga_components.builder import Request, create_part
        r = create_part(self.ctx, Request(self.std, "Ø6", 30, self.folder, open_after=False))
        self.assertEqual(r.path.name, "Штифт ISO 2339 - Ø6 x 30.m3d")
        self.assertEqual(r.title, "Штифт конический ISO 2339 - Ø6 x 30")

    def test_build_calls_revolve_on_oy_with_the_same_profile(self):
        from mkga.core.model3d import Part
        seen = {}

        def spy(self_, expected, tol=1e-6):
            seen["volume"] = expected
            seen["axes"] = [rotated.Axis.Name for rotated in self_.top.rotateds]
            return expected

        with mock.patch.object(Part, "verify_volume", spy):
            from mkga_components.builder import Request, create_part
            r = create_part(self.ctx, Request(self.std, "Ø8", 50, self.folder, open_after=False))
        self.assertEqual(seen["axes"], ["Ось Y"])
        self.assertAlmostEqual(seen["volume"], independent_volume(self.std.dims("Ø8"), 50), places=9)
        self.assertEqual(r.path.name, "Штифт ISO 2339 - Ø8 x 50.m3d")


if __name__ == "__main__":
    unittest.main()
