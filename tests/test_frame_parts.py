"""Тесты уголка, пластин-соединителей, крепёжных уголков, регулируемых опор, шкивов и трапецеидальных винтов (формы angle_profile,
plate_poly, angle_bracket, leveling_foot, pulley, lead_screw): проверка размеров, объём, таблицы, имена, чертежи. КОМПАС не нужен.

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
IDS = ("angle-alu", "plate-g", "plate-t", "plate-x", "plate-straight", "plate-u", "bracket-sheet-20", "leveling-foot", "pulley-gt2", "ldo-gt2-toothed-idler", "lead-screw", "roller-v", "roller-plain")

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

    def test_ldo_idler_preserves_drawing_dimensions_and_volume(self):
        std = CAT.standards["ldo-gt2-toothed-idler"]
        for belt, total, working in ((6, 10, 7), (9, 14, 11)):
            with self.subTest(belt=belt):
                dims = std.dims(f"20T ось 5 ремень {belt}")
                self.assertEqual((dims["bore"], dims["fd"], dims["od"], dims["tw"]), (5, 15, 12.22, working))
                self.assertEqual(dims["ft1"], dims["ft2"])
                self.assertEqual(dims["ft1"] + dims["tw"] + dims["ft2"], total)
                from mkga_components.shape_pulley_gt2 import _star_area
                teeth = _star_area(12.22 / 2.0, 20)                       # зубчатое сечение вместо гладкого цилиндра
                expected = math.pi / 4 * (15**2 * (total - working) - 5**2 * total) + teeth * working
                self.assertAlmostEqual(std.shape_obj.volume(dims, None), expected, places=6)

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


class PulleyAndScrewTests(unittest.TestCase):
    def test_pulley_volume_by_hand(self):
        d = dict(bore=5, od=12.0, tw=7.0, fd=16.0, ft1=0.0, ft2=1.0, hd=16.0, hl=8.0)
        shapes.SHAPES["pulley"].check(d, None)
        area = lambda dia: math.pi * (dia / 2) ** 2
        expected = (area(16) * 8 + area(12) * 7 + area(16) * 1) - area(5) * 16
        self.assertAlmostEqual(shapes.SHAPES["pulley"].volume(d, None), expected, places=6)

    def test_pulley_errors(self):
        d = dict(bore=5, od=12.0, tw=7.0, fd=16.0, ft1=0.0, ft2=1.0, hd=16.0, hl=8.0)
        for change in ({"bore": 11.5}, {"fd": 10.0}, {"tw": 0}, {"hl": -1}):
            with self.subTest(change=change):
                with self.assertRaises(shapes.ShapeError):
                    shapes.SHAPES["pulley"].check({**d, **change}, None)

    def test_lead_screw(self):
        sh = shapes.SHAPES["lead_screw"]
        self.assertAlmostEqual(sh.volume(dict(d=8, P=2), 220), math.pi * 16 * 220)
        with self.assertRaises(shapes.ShapeError):
            sh.check(dict(d=8, P=5), 100)
        with self.assertRaises(shapes.ShapeError):
            sh.check(dict(d=8, P=2), 0)

    def test_names(self):
        self.assertEqual(CAT.standards["pulley-gt2"].names("20T вал 5").file_stem, "Шкив GT2 20T вал 5")
        self.assertEqual(CAT.standards["lead-screw"].names("Tr8x8(P2)", 220).file_stem, "Винт трапецеидальный Tr8x8(P2) - 220")


class HammerTests(unittest.TestCase):
    NUT = dict(d=5, P=0.8, l=10.0, w=6.0, h=4.5, hb=1.0, bw=6.0, tp=1.6, th=1.8)

    def test_nut_volume_by_hand(self):
        sh = shapes.SHAPES["hammer_nut"]
        sh.check(self.NUT, None)
        body = 10.0 * 3.5 - 2 * 0.5 * 1.6 * 1.8            # прямоугольник тела минус два скоса
        area = body + 6.0 * 1.0
        bore = shapes.internal_minor_diameter(5, 0.8)
        self.assertAlmostEqual(sh.volume(self.NUT, None), area * 6.0 - math.pi * (bore / 2) ** 2 * 4.5, places=6)

    def test_plain_nut_and_bolt_keep_the_old_volume(self):
        plain = dict(d=5, P=0.8, l=10.0, w=6.0, h=4.5)
        bore = shapes.internal_minor_diameter(5, 0.8)
        self.assertAlmostEqual(shapes.SHAPES["hammer_nut"].volume(plain, None), (10 * 6 - math.pi * (bore / 2) ** 2) * 4.5, places=6)
        bolt = dict(d=8, P=1.25, hl=19.0, hw=10.0, hh=5.7)
        self.assertAlmostEqual(shapes.SHAPES["t_bolt"].volume(bolt, 25), 19 * 10 * 5.7 + math.pi * 16 * 25, places=6)

    def test_bolt_collar_and_errors(self):
        sh = shapes.SHAPES["t_bolt"]
        bolt = dict(d=8, P=1.25, hl=19.0, hw=10.0, hh=5.7, hb=3.0, bw=10.0, tp=3.2, th=3.2)
        sh.check(bolt, 25)
        expected = (19 * 5.7 - 3.2 * 3.2 + 10 * 3.0) * 10.0 + math.pi * 16 * (25 - 3.0)
        self.assertAlmostEqual(sh.volume(bolt, 25), expected, places=6)
        for change, length in (({"bw": 6.0}, 25), ({"hb": 30.0}, 25), ({"tp": 0.0}, 25), ({"th": 9.0}, 25), ({"hb": 3.0}, 3)):
            with self.subTest(change=change):
                with self.assertRaises(shapes.ShapeError):
                    sh.check({**bolt, **change}, length)

    def test_nut_errors(self):
        sh = shapes.SHAPES["hammer_nut"]
        for change in ({"hb": 4.5}, {"bw": 12.0}, {"tp": 5.0}, {"th": 0.0}, {"bw": 3.0}):
            with self.subTest(change=change):
                with self.assertRaises(shapes.ShapeError):
                    sh.check({**self.NUT, **change}, None)

    def test_catalog_nuts_are_hammer_shaped(self):
        std = CAT.standards["tnut-slot"]
        self.assertEqual(std.shape, "hammer_nut")
        for size in std.size_labels:
            self.assertGreater(std.dims(size)["tp"], 0, size)
            self.assertGreater(std.dims(size)["hb"], 0, size)
        for size in CAT.standards["t-bolt"].size_labels:
            self.assertGreater(CAT.standards["t-bolt"].dims(size)["hb"], 0, size)


class RollerTests(unittest.TestCase):
    sh = shapes.SHAPES["roller_wheel"]
    V = dict(bore=5.0, D=24.4, W=10.2, rf=10.2, xp=3.1, rg=9.5)

    def test_plain_wheel_volume_by_hand(self):
        d = dict(bore=5.0, D=24.0, W=10.0, rf=9.5, xp=2.5, rg=0.0)
        self.sh.check(d, None)
        cyl = math.pi * 12.0 ** 2 * 5.0                              # средняя часть между вершинами протектора
        cone = math.pi * 2.5 / 3 * (12.0 ** 2 + 12.0 * 9.5 + 9.5 ** 2)  # два усечённых конуса
        expected = cyl + 2 * cone - math.pi * 2.5 ** 2 * 10.0
        self.assertAlmostEqual(self.sh.volume(d, None), expected, places=5)

    def test_groove_removes_material(self):
        self.sh.check(self.V, None)
        plain = self.sh.volume({**self.V, "rg": 0.0}, None)
        self.assertLess(self.sh.volume(self.V, None), plain)

    def test_errors(self):
        for change in ({"rf": 13.0}, {"xp": 6.0}, {"rg": 2.0}, {"rg": 13.0}, {"bore": 30.0}, {"W": 0}):
            with self.subTest(change=change):
                with self.assertRaises(shapes.ShapeError):
                    self.sh.check({**self.V, **change}, None)

    def test_variants_carry_their_own_material(self):
        std = CAT.standards["roller-v"]
        self.assertEqual(std.variant("сталь").material, ("Сталь", 7.85))
        self.assertEqual(std.variant("пластик").material[1], 1.14)
        self.assertEqual(std.names("Ø24 паз 6", variant="сталь").file_stem, "Ролик V-образный Ø24 паз 6 - сталь")

    def test_bad_variant_material_is_reported(self):
        import json
        from mkga_components.catalog import validate
        data = json.loads((MOD / "data" / "standards" / "roller-v.json").read_text(encoding="utf-8"))
        data["variants"]["values"][0]["material"] = {"name": "", "density": 0}
        self.assertTrue(any("material" in e for e in validate(data)))


if __name__ == "__main__":
    unittest.main()
