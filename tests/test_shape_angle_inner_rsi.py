"""Проверка геометрии внутренних уголков Р.С.И. по опорным размерам STEP."""
import sys
import unittest
from pathlib import Path

from tests.csg_eval import record

MOD_DIR = Path(__file__).resolve().parents[1] / "mods" / "components"
CASES = (("rsi-2033-slot-angle", "2033 (паз 10)"),
         ("rsi-inner-flat-angle", "325.1200A.01 (паз 8)"))


def setUpModule():
    sys.path.insert(0, str(MOD_DIR))


def tearDownModule():
    sys.path.remove(str(MOD_DIR))
    for name in tuple(sys.modules):
        if name == "mkga_components" or name.startswith("mkga_components."):
            del sys.modules[name]


class InnerRsiGeometryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from mkga_components.catalog import load_catalog

        cls.catalog = load_catalog(MOD_DIR / "data")

    def geometry(self, index):
        std_id, size = CASES[index]
        std = self.catalog.standards[std_id]
        dims = std.dims(size)
        std.shape_obj.check(dims, None)
        return std.shape_obj, dims, record(std.shape_obj, dims)

    def test_2033_has_distinct_shoulders_and_heel_chamfers(self):
        _, _, body = self.geometry(0)
        for side in (-1, 1):
            y = side * 8
            with self.subTest(side=side):
                self.assertTrue(body.inside(4, y, 12.01))
                self.assertFalse(body.inside(4, y, 11.99))
                self.assertTrue(body.inside(29.9, y, 6.49))
                self.assertFalse(body.inside(29.9, y, 6.51))
                self.assertFalse(body.inside(1, y, 25))

    def test_325_has_raised_bosses_pilot_holes_and_relief(self):
        _, _, body = self.geometry(1)
        self.assertTrue(body.inside(18.95, 3.89, 11))
        self.assertFalse(body.inside(18.95, 3.91, 11))
        self.assertFalse(body.inside(18.95, 3, 10.64))
        self.assertTrue(body.inside(18.95, 3, 10.66))
        self.assertFalse(body.inside(15, 1, 15))

    def test_recorded_volume_matches_formula(self):
        for index, (_, size) in enumerate(CASES):
            shape, dims, body = self.geometry(index)
            with self.subTest(size=size):
                expected = shape.volume(dims, None)
                self.assertAlmostEqual(body.volume(300_000, seed=11), expected, delta=expected * 0.022)
