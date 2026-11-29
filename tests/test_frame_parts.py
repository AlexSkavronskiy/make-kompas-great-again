"""Тесты уголка, пластин-соединителей, крепёжных уголков и регулируемых опор (формы angle_profile, plate_poly, angle_bracket,
leveling_foot): проверка размеров, объём, таблицы, имена, чертежи. КОМПАС не нужен.

Живая проверка построения: tests/test_live_components.py (test_frame_parts_*).
"""

import math
import sys
import unittest
from pathlib import Path

MOD = Path(__file__).resolve().parent.parent / "mods" / "components"
sys.path.insert(0, str(MOD))

from mkga_components import drawing, shapes  # noqa: E402
from mkga_components.catalog import load_catalog  # noqa: E402

CAT = load_catalog(MOD / "data")
IDS = ("angle-alu", "plate-g", "plate-t", "plate-x", "plate-straight", "plate-u", "bracket-sheet-20", "leveling-foot")

PLATE = dict(t=2.0, hd=5.2, p1x=0, p1y=0, p2x=40, p2y=0, p3x=40, p3y=20, p4x=0, p4y=20, h1x=10, h1y=10, h2x=30, h2y=10)
BRACKET = dict(w=37, a=18.5, b=18.5, t=2.5, ri=2.0, hd=5.1, hp=20, h0=10, nx=2, na=1, nb=1)
FOOT = dict(d=12, P=1.75, F=60, hp=9, hc=9, dn=30, L=90)


class StandardsTests(unittest.TestCase):
    def test_every_standard_is_valid_and_has_a_drawing(self):
        for sid in IDS:
            std = CAT.standards[sid]
            self.assertFalse(std.verified, sid)
            for size in std.size_labels:
                with self.subTest(std=sid, size=size):
                    dims = std.dims(size)
                    length = 1000 if std.has_length else None
                    std.shape_obj.check(dims, length)
                    self.assertGreater(std.shape_obj.volume(dims, length), 0)
                    dr = drawing.draw(std.shape, dims, length)
                    self.assertGreater(len(dr.prims), 5)

    def test_one_item_per_type_and_size(self):
        """Размеры внутри стандарта не повторяются (по одному изделию на типоразмер)."""
        for sid in ("plate-g", "plate-t", "plate-x", "plate-straight", "plate-u"):
            rows = [tuple(sorted(r.items())) for r in CAT.standards[sid].sizes.values()]
            self.assertEqual(len(rows), len(set(rows)), sid)

    def test_names_have_no_article(self):
        names = CAT.standards["plate-g"].names("60x80 паз 6")
        self.assertEqual(names.file_stem, "Г-соединитель 60x80 паз 6")
        names = CAT.standards["plate-g"].names("60x80 паз 6", variant="чёрная")
        self.assertEqual(names.file_stem, "Г-соединитель 60x80 паз 6 - чёрная")
        self.assertEqual(CAT.standards["leveling-foot"].names("F60 M12x90").file_stem, "Опора регулируемая F60 M12x90")
        self.assertEqual(CAT.standards["bracket-sheet-20"].names("20x40L паз 6").file_stem, "Уголок крепёжный 20x40L паз 6")
        self.assertEqual(CAT.standards["angle-alu"].names("20x20x2", 1000).file_stem, "Уголок алюминиевый 20x20x2 - 1000")

    def test_plate_areas_match_the_manufacturer_model(self):
        """Площадь контура G 40x60 по модели производителя 1727,1 мм² (контур со скруглениями, до отверстий)."""
        dims = CAT.standards["plate-g"].dims("40x60 паз 6")
        sec = shapes._plate_section(dims)
        outline = sec.area() + 4 * math.pi * (dims["hd"] / 2) ** 2
        self.assertAlmostEqual(outline, 1727.1, delta=1.0)


class AngleTests(unittest.TestCase):
    def test_volume_is_exact(self):
        self.assertAlmostEqual(shapes.SHAPES["angle_profile"].volume(dict(a=20, b=30, t=2), 1000), 2 * (20 + 30 - 2) * 1000)

    def test_bad_sizes(self):
        sh = shapes.SHAPES["angle_profile"]
        with self.assertRaises(shapes.ShapeError):
            sh.check(dict(a=20, b=20, t=20), 100)
        with self.assertRaises(shapes.ShapeError):
            sh.check(dict(a=20, b=20, t=2), 0)
        with self.assertRaises(shapes.ShapeError):
            sh.check(dict(a=20, b=20), 100)


class PlateTests(unittest.TestCase):
    sh = shapes.SHAPES["plate_poly"]

    def test_rectangle_volume(self):
        self.sh.check(PLATE, None)
        self.assertAlmostEqual(self.sh.volume(PLATE, None), (40 * 20 - 2 * math.pi * 2.6 ** 2) * 2.0, places=6)

    def test_per_vertex_radius(self):
        sharp = self.sh.volume(PLATE, None)
        rounded = self.sh.volume({**PLATE, "p1r": 3.0}, None)
        self.assertAlmostEqual(sharp - rounded, (9 - math.pi * 9 / 4) * 2.0, places=6)

    def test_errors(self):
        for change, text in (({"h1x": 100.0}, "вне контура"), ({"h1x": 2.0}, "близко к краю"), ({"h2x": 12.0}, "пересека"),
                             ({"t": 0}, "больше нуля")):
            with self.subTest(change=change):
                with self.assertRaisesRegex(shapes.ShapeError, text):
                    self.sh.check({**PLATE, **change}, None)
        bad = {k: v for k, v in PLATE.items() if not k.startswith("h")}
        with self.assertRaises(shapes.ShapeError):
            self.sh.check(bad, None)
        with self.assertRaises(shapes.ShapeError):                 # меньше трёх вершин
            self.sh.check({k: v for k, v in PLATE.items() if not k.startswith(("p3", "p4"))}, None)


class BracketTests(unittest.TestCase):
    sh = shapes.SHAPES["angle_bracket"]

    def test_volume_by_hand(self):
        a, t, ri, w = 18.5, 2.5, 2.0, 37.0
        section = t * (2 * a - t) - (1 - math.pi / 4) * ((ri + t) ** 2 - ri ** 2)     # L минус разница скруглений изгиба
        expected = section * w - 4 * math.pi * (5.1 / 2) ** 2 * t
        self.sh.check(BRACKET, None)
        self.assertAlmostEqual(self.sh.volume(BRACKET, None), expected, places=6)

    def test_errors(self):
        for change in ({"hd": 30}, {"h0": 3.0}, {"nx": 3}, {"na": 0, "nb": 0}, {"nx": 1.5}, {"a": 2.0}):
            with self.subTest(change=change):
                with self.assertRaises(shapes.ShapeError):
                    self.sh.check({**BRACKET, **change}, None)


class FootTests(unittest.TestCase):
    sh = shapes.SHAPES["leveling_foot"]

    def test_volume_by_hand(self):
        d, f, hp, hc, dn, big_l = 12, 60, 9, 9, 30, 90
        cone = math.pi * hc / 3 * ((f / 2) ** 2 + (f / 2) * (dn / 2) + (dn / 2) ** 2)
        expected = (math.pi * (f / 2) ** 2 * hp + cone + math.pi * (d / 2) ** 2 * (big_l - hp - hc))
        self.sh.check(FOOT, None)
        self.assertAlmostEqual(self.sh.volume(FOOT, None), expected, places=5)

    def test_errors(self):
        for change in ({"dn": 10}, {"F": 20}, {"L": 15}, {"d": 0}):
            with self.subTest(change=change):
                with self.assertRaises(shapes.ShapeError):
                    self.sh.check({**FOOT, **change}, None)


if __name__ == "__main__":
    unittest.main()
